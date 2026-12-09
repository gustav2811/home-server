#!/usr/bin/python3
"""Emergency root elevation for the devops agent (root side). Phase 3 of the chat plan.

  elevation.py decisions       apply decisions relayed by the approval page (path unit)
  elevation.py passkey-enrol   open a 10 minute window to register the owner's passkey; prints the URL
  elevation.py totp-enrol      create the TOTP secret for the chat fallback; prints it once
  elevation.py revoke          end every grant and kill running root commands now
  elevation.py status          show pending approvals, grants and enrolment

Flow: the agent calls `ops exec '<command>'` alone in a turn. The root-owned PreToolUse hook
(elevation_hook.py) defers it, the worker records an approval request here and alerts the owner.
The owner approves with a passkey on the tailnet page (verified HERE, not by the web process)
or with a TOTP code in chat. That writes a grant for that one session, valid 30 minutes or until
the run ends, and the session resumes. `ops exec` re-checks the grant before running anything.
"""
import base64
import hashlib
import hmac
import json
import os
import pwd
import re
import secrets
import signal
import struct
import sys
import time
from pathlib import Path

import devops_events

ETC = Path(os.environ.get("ELEV_ETC", "/etc/home-server-devops"))
CONFIG = ETC / "elevation.json"
PASSKEYS = ETC / "passkeys.json"
TOTP_SECRET = ETC / "totp-secret"
GRANTS = Path(os.environ.get("ELEV_GRANTS", "/var/lib/home-server-devops-grants"))
SPOOL = Path(os.environ.get("ELEV_SPOOL", "/var/spool/home-server-devops-approve"))
EXEC_PIDS = devops_events.VAR / "exec-pids"
WEB_USER = "home-server-devops-approve"
WORKER_UNIT = "home-server-devops-worker.service"

REQUEST_TTL = 15 * 60
GRANT_TTL = 30 * 60
ENROL_TTL = 10 * 60
TOTP_STEP, TOTP_DIGITS, TOTP_MAX_FAILS, TOTP_FAIL_WINDOW = 30, 6, 5, 15 * 60
EXEC_PATTERN = re.compile(r"^\s*sudo\s+-n\s+/opt/home-server-devops/bin/ops\s+(exec|elevate)\b")
TASK_PREFIX = "TASK: "  # an `ops elevate` request: the owner approves a goal and plan, not one command
TOKEN = re.compile(r"^[A-Za-z0-9_-]{32}$")
SESSION = re.compile(r"^[0-9a-f-]{36}$")
MAX_DECISION_BYTES = 16384

SCHEMA = """
CREATE TABLE IF NOT EXISTS approvals(
  id TEXT PRIMARY KEY, session TEXT NOT NULL, command TEXT NOT NULL, description TEXT,
  origin TEXT NOT NULL, challenge TEXT NOT NULL, created REAL NOT NULL, expires REAL NOT NULL,
  status TEXT NOT NULL DEFAULT 'pending', decided REAL, method TEXT);
"""


class Refused(Exception):
    pass


def b64u(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


def unb64u(text: str) -> bytes:
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))


def config() -> dict:
    return json.loads(CONFIG.read_text())


def start_worker() -> None:
    if os.geteuid() == 0:
        import subprocess
        subprocess.run(["systemctl", "start", "--no-block", WORKER_UNIT], capture_output=True, timeout=30)


def is_exec_request(deferred: dict | None) -> bool:
    return bool(deferred) and deferred.get("name") == "Bash" and bool(EXEC_PATTERN.match(str((deferred.get("input") or {}).get("command", ""))))


def task_of(command: str) -> str | None:
    """The goal-and-plan text of `sudo -n .../ops elevate '<task>'`, else None."""
    import shlex
    try:
        words = shlex.split(command)
    except ValueError:
        return None
    if len(words) == 5 and words[:3] == ["sudo", "-n", "/opt/home-server-devops/bin/ops"] and words[3] == "elevate":
        return words[4][:1500]
    return None


def write_public(path: Path, data: dict, owner: str | None = None, mode: int = 0o644) -> None:
    tmp = path.with_name(f".{path.name}.tmp")
    tmp.write_text(json.dumps(data))
    os.chmod(tmp, mode)
    if owner and os.geteuid() == 0:
        pw = pwd.getpwnam(owner)
        os.chown(tmp, 0, pw.pw_gid)
    tmp.replace(path)


# ---------- approval requests ----------

def create_approval(session: str, deferred: dict, origin: dict, now: float | None = None) -> dict:
    """Record a request for the deferred `ops exec` call and publish it for the approval page."""
    now = now or time.time()
    token, challenge = secrets.token_urlsafe(24), b64u(secrets.token_bytes(32))
    inp = deferred.get("input") or {}
    command, description = str(inp.get("command", ""))[:2000], str(inp.get("description", ""))[:300]
    task = task_of(command)
    if task is not None:
        command = TASK_PREFIX + task
    with devops_events.opened() as c:
        c.executescript(SCHEMA)
        c.execute("UPDATE approvals SET status='superseded' WHERE session=? AND status='pending'", (session,))
        c.execute("INSERT INTO approvals(id, session, command, description, origin, challenge, created, expires) VALUES (?,?,?,?,?,?,?,?)",
                  (token, session, command, description, json.dumps(origin), challenge, now, now + REQUEST_TTL))
    publish_pending(token, command, description, challenge, now + REQUEST_TTL)
    cfg = config()
    return {"token": token, "command": command, "description": description, "url": f"{cfg['base_url']}/approve/{token}",
            "expires": now + REQUEST_TTL}


def publish_pending(token: str, command: str, description: str, challenge: str, expires: float) -> None:
    cfg = config()
    creds = [c["id"] for c in load_passkeys()]
    write_public(SPOOL / "pending" / f"{token}.json", {"kind": "approve", "command": command, "description": description,
                 "challenge": challenge, "expires": expires, "rp_id": cfg["rp_id"], "credentials": creds}, owner=WEB_USER, mode=0o640)


def unpublish(token: str) -> None:
    (SPOOL / "pending" / f"{token}.json").unlink(missing_ok=True)


def get_approval(token: str):
    with devops_events.opened() as c:
        c.executescript(SCHEMA)
        return c.execute("SELECT * FROM approvals WHERE id=?", (token,)).fetchone()


def latest_pending(now: float | None = None):
    now = now or time.time()
    with devops_events.opened() as c:
        c.executescript(SCHEMA)
        return c.execute("SELECT * FROM approvals WHERE status='pending' AND expires>? ORDER BY created DESC LIMIT 1", (now,)).fetchone()


def decide(token: str, approve: bool, method: str, now: float | None = None) -> dict:
    """Apply a verified decision exactly once: write the grant (or the deny marker) and queue the resume."""
    now = now or time.time()
    with devops_events.opened() as c:
        c.executescript(SCHEMA)
        c.execute("BEGIN IMMEDIATE")
        row = c.execute("SELECT * FROM approvals WHERE id=?", (token,)).fetchone()
        if row is None or row["status"] != "pending":
            c.execute("COMMIT")
            raise Refused("request is not pending (already decided, expired or superseded)")
        if row["expires"] <= now:
            c.execute("UPDATE approvals SET status='expired', decided=? WHERE id=?", (now, token))
            c.execute("COMMIT")
            approve, method = False, "expired"
        else:
            c.execute("UPDATE approvals SET status=?, decided=?, method=? WHERE id=?",
                      ("approved" if approve else "denied", now, method, token))
            c.execute("COMMIT")
    unpublish(token)
    GRANTS.mkdir(mode=0o755, exist_ok=True)
    if approve:
        write_public(GRANTS / f"{row['session']}.json", {"session": row["session"], "approval": token, "expires": now + GRANT_TTL})
        (GRANTS / f"{row['session']}.denied").unlink(missing_ok=True)
    else:
        write_public(GRANTS / f"{row['session']}.denied", {"session": row["session"], "approval": token, "reason": method})
    devops_events.enqueue("resume", {"session": row["session"], "approval": token, "approved": approve,
                                     "origin": json.loads(row["origin"])}, dedup=f"resume-{token}", now=now)
    start_worker()
    return {"session": row["session"], "approved": approve, "command": row["command"], "method": method}


def expire_due(now: float | None = None) -> list[dict]:
    """Called by the dispatcher: unanswered requests become denials so the agent can report."""
    now = now or time.time()
    with devops_events.opened() as c:
        c.executescript(SCHEMA)
        due = [r["id"] for r in c.execute("SELECT id FROM approvals WHERE status='pending' AND expires<=?", (now,))]
    out = []
    for token in due:
        try:
            out.append(decide(token, False, "expired", now))
        except Refused:
            pass
    return out


# ---------- grants ----------

def grant_for(session: str, now: float | None = None) -> dict | None:
    if not SESSION.fullmatch(session or ""):
        return None
    try:
        g = json.loads((GRANTS / f"{session}.json").read_text())
    except (OSError, ValueError):
        return None
    if g.get("session") != session or float(g.get("expires", 0)) <= (now or time.time()):
        return None
    row = get_approval(g.get("approval", ""))
    if row is None or row["status"] != "approved" or row["session"] != session:
        return None
    return g


def end_session(session: str | None) -> None:
    """A grant lives at most until the run that asked for it ends."""
    if session and SESSION.fullmatch(session):
        (GRANTS / f"{session}.json").unlink(missing_ok=True)
        (GRANTS / f"{session}.denied").unlink(missing_ok=True)


def revoke_all() -> tuple[int, int]:
    grants = 0
    if GRANTS.exists():
        for p in GRANTS.iterdir():
            if p.suffix in (".json", ".denied"):
                p.unlink(missing_ok=True)
                grants += p.suffix == ".json"
    killed = 0
    if EXEC_PIDS.exists():
        for p in EXEC_PIDS.iterdir():
            try:
                os.killpg(int(p.name), signal.SIGTERM)
                killed += 1
            except (ValueError, ProcessLookupError, PermissionError):
                pass
            p.unlink(missing_ok=True)
    with devops_events.opened() as c:
        c.executescript(SCHEMA)
        pending = [r["id"] for r in c.execute("SELECT id FROM approvals WHERE status='pending'")]
    for token in pending:
        try:
            decide(token, False, "revoked")
        except Refused:
            pass
    return grants, killed


# ---------- TOTP fallback ----------

def totp_at(secret: bytes, counter: int) -> str:
    mac = hmac.new(secret, struct.pack(">Q", counter), hashlib.sha1).digest()
    off = mac[-1] & 0x0F
    return str((struct.unpack(">I", mac[off:off + 4])[0] & 0x7FFFFFFF) % 10 ** TOTP_DIGITS).zfill(TOTP_DIGITS)


def verify_totp(code: str, now: float | None = None) -> bool:
    """One-time: a code (or an older one) can never be used twice. Five failures lock it for 15 minutes."""
    now = now or time.time()
    state_path = devops_events.VAR / "totp-state.json"
    try:
        state = json.loads(state_path.read_text())
    except (OSError, ValueError):
        state = {}
    fails = [t for t in state.get("fails", []) if now - t < TOTP_FAIL_WINDOW]
    if len(fails) >= TOTP_MAX_FAILS:
        raise Refused("too many wrong codes; wait 15 minutes")
    secret = base64.b32decode("".join(TOTP_SECRET.read_text().split()).upper())
    counter = int(now // TOTP_STEP)
    ok = None
    if re.fullmatch(r"\d{6}", code or ""):
        for c in (counter - 1, counter, counter + 1):
            if c > state.get("last_counter", -1) and hmac.compare_digest(totp_at(secret, c), code):
                ok = c
    if ok is None:
        state["fails"] = fails + [now]
    else:
        state["fails"], state["last_counter"] = [], ok
    write_public(state_path, state, mode=0o600)
    return ok is not None


# ---------- WebAuthn (passkeys) ----------

def cbor_decode(data: bytes, i: int = 0):
    """Minimal CBOR decoder for WebAuthn structures. Returns (value, next_index)."""
    ib = data[i]
    major, info = ib >> 5, ib & 0x1F
    i += 1
    if info < 24:
        val = info
    elif info in (24, 25, 26, 27):
        n = 1 << (info - 24)
        val = int.from_bytes(data[i:i + n], "big")
        i += n
    else:
        raise ValueError("unsupported CBOR length")
    if major == 0:
        return val, i
    if major == 1:
        return -1 - val, i
    if major in (2, 3):
        raw = data[i:i + val]
        if len(raw) != val:
            raise ValueError("truncated CBOR")
        return (raw if major == 2 else raw.decode()), i + val
    if major == 4:
        out = []
        for _ in range(val):
            v, i = cbor_decode(data, i)
            out.append(v)
        return out, i
    if major == 5:
        out = {}
        for _ in range(val):
            k, i = cbor_decode(data, i)
            v, i = cbor_decode(data, i)
            out[k] = v
        return out, i
    if major == 7 and info in (20, 21, 22):
        return {20: False, 21: True, 22: None}[info], i
    raise ValueError("unsupported CBOR item")


def parse_auth_data(auth: bytes, rp_id: str, need_attested: bool = False) -> dict:
    if len(auth) < 37 or not hmac.compare_digest(auth[:32], hashlib.sha256(rp_id.encode()).digest()):
        raise Refused("passkey is for a different site")
    flags = auth[32]
    if not flags & 0x01 or not flags & 0x04:
        raise Refused("passkey did not confirm user presence and verification (Face ID)")
    out = {"sign_count": int.from_bytes(auth[33:37], "big")}
    if need_attested:
        if not flags & 0x40:
            raise Refused("no credential data in registration")
        n = int.from_bytes(auth[53:55], "big")
        out["cred_id"] = auth[55:55 + n]
        out["cose"], _ = cbor_decode(auth, 55 + n)
    return out


def check_client_data(raw: bytes, typ: str, challenge: str, origin: str) -> None:
    cd = json.loads(raw)
    if cd.get("type") != typ or cd.get("challenge") != challenge or cd.get("origin") != origin:
        raise Refused("passkey response does not match this request")


def cose_to_key(cose: dict):
    from cryptography.hazmat.primitives.asymmetric import ec
    if cose.get(1) != 2 or cose.get(3) != -7 or cose.get(-1) != 1:
        raise Refused("only ES256 (P-256) passkeys are supported")
    x, y = cose[-2], cose[-3]
    return ec.EllipticCurvePublicNumbers(int.from_bytes(x, "big"), int.from_bytes(y, "big"), ec.SECP256R1()).public_key()


def load_passkeys() -> list[dict]:
    try:
        return json.loads(PASSKEYS.read_text())
    except (OSError, ValueError):
        return []


def verify_assertion(resp: dict, challenge: str, cfg: dict) -> str:
    """Verify a navigator.credentials.get() response. Returns the credential id used."""
    from cryptography.exceptions import InvalidSignature
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import ec
    keys = {k["id"]: k for k in load_passkeys()}
    cred = keys.get(resp.get("id", ""))
    if cred is None:
        raise Refused("unknown passkey")
    client, auth, sig = unb64u(resp["clientDataJSON"]), unb64u(resp["authenticatorData"]), unb64u(resp["signature"])
    check_client_data(client, "webauthn.get", challenge, cfg["origin"])
    info = parse_auth_data(auth, cfg["rp_id"])
    key = serialization.load_der_public_key(base64.b64decode(cred["public_key"]))
    try:
        key.verify(sig, auth + hashlib.sha256(client).digest(), ec.ECDSA(hashes.SHA256()))
    except InvalidSignature:
        raise Refused("passkey signature is invalid") from None
    if info["sign_count"] and info["sign_count"] <= cred.get("sign_count", 0):
        raise Refused("passkey signature counter went backwards (possible clone)")
    cred["sign_count"] = info["sign_count"]
    write_public(PASSKEYS, list(keys.values()), mode=0o600)
    return cred["id"]


def register_passkey(resp: dict, challenge: str, cfg: dict, label: str) -> str:
    from cryptography.hazmat.primitives import serialization
    client = unb64u(resp["clientDataJSON"])
    check_client_data(client, "webauthn.create", challenge, cfg["origin"])
    att, _ = cbor_decode(unb64u(resp["attestationObject"]))
    info = parse_auth_data(att["authData"], cfg["rp_id"], need_attested=True)
    key = cose_to_key(info["cose"])
    der = key.public_bytes(serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo)
    keys = [k for k in load_passkeys() if k["id"] != b64u(info["cred_id"])]
    keys.append({"id": b64u(info["cred_id"]), "public_key": base64.b64encode(der).decode(), "sign_count": info["sign_count"],
                 "label": label[:60], "created": int(time.time())})
    write_public(PASSKEYS, keys, mode=0o600)
    return keys[-1]["id"]


# ---------- decisions relayed by the web process ----------

def read_decision(path: Path, web_uid: int) -> dict | None:
    if not re.fullmatch(r"[0-9]{10,}-[0-9a-f]{8}\.json", path.name):
        return None
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except OSError:
        return None
    try:
        st = os.fstat(fd)
        if not (st.st_mode & 0o170000 == 0o100000) or st.st_uid != web_uid or st.st_size > MAX_DECISION_BYTES:
            return None
        d = json.loads(os.read(fd, MAX_DECISION_BYTES + 1))
    except (OSError, ValueError):
        return None
    finally:
        os.close(fd)
    return d if isinstance(d, dict) and TOKEN.fullmatch(str(d.get("token", ""))) else None


def apply_decision(d: dict, now: float | None = None) -> str:
    """Re-verify everything the web process relayed; it is not trusted to have checked anything."""
    now = now or time.time()
    cfg = config()
    if cfg.get("tailscale_login") and d.get("tailscale_login") != cfg["tailscale_login"]:
        raise Refused("request did not come from the owner's tailnet login")
    if d.get("kind") in ("tg-enrol", "tg-approve"):
        return apply_telegram(d, now)
    if d.get("kind") == "enrol":
        try:
            enrol = json.loads((devops_events.VAR / "passkey-enrol.json").read_text())
        except (OSError, ValueError):
            raise Refused("no enrolment window is open") from None
        if d["token"] != enrol.get("token") or now > enrol.get("expires", 0):
            raise Refused("enrolment window closed")
        (devops_events.VAR / "passkey-enrol.json").unlink()
        unpublish(d["token"])
        return "registered passkey " + register_passkey(d["response"], enrol["challenge"], cfg, str(d.get("label", "phone")))
    row = get_approval(d["token"])
    if row is None:
        raise Refused("unknown request")
    if d.get("kind") == "deny":
        decide(d["token"], False, "denied on page", now)
        return "denied"
    if d.get("kind") != "approve" or not isinstance(d.get("response"), dict):
        raise Refused("malformed decision")
    cred = verify_assertion(d["response"], row["challenge"], cfg)
    decide(d["token"], True, f"passkey {cred[:8]}", now)
    return "approved"


def drain_decisions() -> list[str]:
    from chat_root import audit, queue_message
    web_uid = pwd.getpwnam(WEB_USER).pw_uid
    out = []
    for path in sorted((SPOOL / "decisions").iterdir()):
        d = read_decision(path, web_uid)
        path.unlink(missing_ok=True)
        if d is None:
            audit("elevation-decision-rejected", file=path.name[:60])
            continue
        try:
            result = apply_decision(d)
        except (Refused, KeyError, ValueError, TypeError, OSError) as exc:
            result = f"refused: {exc}"
        queue_message({"approved": "Root approved for 30 minutes (this run only). Every command will show here; send revoke to end it.",
                       "registered Face ID in Telegram": "Face ID in Telegram is set up. Root requests now have an Approve with Face ID button that stays in Telegram.",
                       "denied": "Root request denied. The agent will report without it."}.get(result, f"Elevation page: {result}"))
        audit("elevation-decision", kind=d.get("kind"), result=result)
        out.append(result)
    return out


# ---------- Face ID inside Telegram (a Mini App with Telegram's biometric store) ----------
# Enrolment: the owner opens the Mini App from Marvin's chat; Telegram asks for Face ID and keeps a random
# secret the page made in its biometric store (per device and bot); root stores only its SHA-256.
# Approval: Face ID releases the secret; root checks Telegram's signature on the Mini App's init data
# (HMAC with Marvin's bot token, owner's user id, at most 2 minutes old) and the secret's hash. The web
# process relays both and verifies nothing, as with passkeys.

TG_FACEID = ETC / "telegram-faceid.json"
TG_ENROL = devops_events.VAR / "telegram-enrol.json"
TG_BOT_TOKEN = ETC / "telegram-marvin-token"
CHAT_CONFIG = ETC / "chat.json"
TG_MAX_AGE = 120
HEX64 = re.compile(r"^[0-9a-f]{64}$")
SECRET_B64 = re.compile(r"^[A-Za-z0-9_-]{43}$")  # 32 random bytes, base64url without padding


def verify_init_data(init_data: str, now: float | None = None) -> dict:
    """Telegram Mini App init data: the signature (bot token HMAC), freshness, and that it is the owner."""
    from urllib.parse import parse_qsl
    now = now or time.time()
    if not isinstance(init_data, str) or not 10 < len(init_data) < 4096:
        raise Refused("no Telegram data")
    fields = dict(parse_qsl(init_data, keep_blank_values=True, strict_parsing=True))
    given = fields.pop("hash", "")
    check = "\n".join(f"{k}={v}" for k, v in sorted(fields.items()))
    token = "".join(TG_BOT_TOKEN.read_text().split())
    secret = hmac.new(b"WebAppData", token.encode(), hashlib.sha256).digest()
    if not hmac.compare_digest(hmac.new(secret, check.encode(), hashlib.sha256).hexdigest(), given):
        raise Refused("Telegram's signature does not match")
    try:
        auth = int(fields.get("auth_date", "0"))
        user = json.loads(fields.get("user", "{}"))
        owner = json.loads(CHAT_CONFIG.read_text())["owner_user_id"]
    except (ValueError, KeyError, OSError):
        raise Refused("Telegram data incomplete") from None
    if not -60 < now - auth <= TG_MAX_AGE:
        raise Refused("Telegram data too old; open the button again")
    if user.get("id") != owner:
        raise Refused("not the owner's Telegram account")
    return user


def telegram_enrolled() -> bool:
    try:
        return bool(HEX64.fullmatch(json.loads(TG_FACEID.read_text()).get("hash", "")))
    except (OSError, ValueError):
        return False


def telegram_enrol() -> str:
    """Open a 10-minute window to register Face ID in Telegram; returns the Mini App URL for the chat button."""
    cfg = config()
    token = secrets.token_urlsafe(24)
    write_public(TG_ENROL, {"token": token, "expires": time.time() + ENROL_TTL}, mode=0o600)
    write_public(SPOOL / "pending" / f"{token}.json", {"kind": "tg-enrol", "expires": time.time() + ENROL_TTL}, owner=WEB_USER, mode=0o640)
    return f"{cfg['base_url']}/tg/enrol/{token}"


def apply_telegram(d: dict, now: float) -> str:
    resp = d.get("response") if isinstance(d.get("response"), dict) else {}
    verify_init_data(str(resp.get("init_data", "")), now)
    if d["kind"] == "tg-enrol":
        try:
            enrol = json.loads(TG_ENROL.read_text())
        except (OSError, ValueError):
            raise Refused("no Face ID enrolment is open") from None
        if d["token"] != enrol.get("token") or now > enrol.get("expires", 0):
            raise Refused("Face ID enrolment window closed")
        digest = str(resp.get("secret_hash", ""))
        if not HEX64.fullmatch(digest):
            raise Refused("malformed enrolment")
        TG_ENROL.unlink(missing_ok=True)
        unpublish(d["token"])
        write_public(TG_FACEID, {"hash": digest, "enrolled": now}, mode=0o600)
        return "registered Face ID in Telegram"
    row = get_approval(d["token"])
    if row is None:
        raise Refused("unknown request")
    secret = str(resp.get("secret", ""))
    try:
        stored = json.loads(TG_FACEID.read_text())["hash"]
    except (OSError, ValueError, KeyError):
        raise Refused("Face ID in Telegram is not enrolled; send /enrolfaceid to Marvin") from None
    if not SECRET_B64.fullmatch(secret) or not hmac.compare_digest(hashlib.sha256(secret.encode()).hexdigest(), stored):
        raise Refused("Face ID secret does not match this phone's enrolment")
    decide(d["token"], True, "telegram face id", now)
    return "approved"


# ---------- enrolment (run by the owner over SSH) ----------

def passkey_enrol() -> str:
    cfg = config()
    token, challenge = secrets.token_urlsafe(24), b64u(secrets.token_bytes(32))
    write_public(devops_events.VAR / "passkey-enrol.json", {"token": token, "challenge": challenge, "expires": time.time() + ENROL_TTL}, mode=0o600)
    write_public(SPOOL / "pending" / f"{token}.json", {"kind": "enrol", "challenge": challenge, "expires": time.time() + ENROL_TTL,
                 "rp_id": cfg["rp_id"], "user_id": b64u(hashlib.sha256(cfg["rp_id"].encode()).digest()[:16])}, owner=WEB_USER, mode=0o640)
    return f"{cfg['base_url']}/enrol/{token}"


def totp_enrol(force: bool = False) -> str:
    if TOTP_SECRET.exists() and not force:
        raise Refused("a TOTP secret already exists; use totp-enrol --force to replace it")
    secret = base64.b32encode(secrets.token_bytes(20)).decode()
    TOTP_SECRET.write_text(secret + "\n")
    os.chmod(TOTP_SECRET, 0o600)
    return f"otpauth://totp/home-server-devops?secret={secret}&issuer=home-server&digits=6&period=30"


def main(argv: list[str]) -> int:
    if os.geteuid() != 0 or not argv:
        print(__doc__, file=sys.stderr)
        return 2
    cmd = argv[0]
    try:
        if cmd == "decisions":
            drain_decisions()
        elif cmd == "passkey-enrol":
            print("Open this on your phone (Tailscale on) within 10 minutes and follow the prompt:\n" + passkey_enrol())
        elif cmd == "telegram-enrol":
            print("Open this from Telegram within 10 minutes (better: send /enrolfaceid to Marvin):\n" + telegram_enrol())
        elif cmd == "totp-enrol":
            uri = totp_enrol(force="--force" in argv)
            print("Add this to your authenticator app (scan with `qrencode -t ansiutf8` or enter the secret by hand).\n"
                  "It is shown once and stored root-only:\n" + uri)
        elif cmd == "revoke":
            g, k = revoke_all()
            print(f"revoked {g} grant(s), stopped {k} root command(s)")
        elif cmd == "status":
            with devops_events.opened() as c:
                c.executescript(SCHEMA)
                for r in c.execute("SELECT id, session, status, method, command FROM approvals ORDER BY created DESC LIMIT 10"):
                    print(f"{r['id'][:6]}… {r['status']:10} {r['method'] or '':18} {r['command'][:80]}")
            print("grants:", [p.name for p in GRANTS.glob("*.json")] if GRANTS.exists() else [])
            print("passkeys:", [k.get("label") for k in load_passkeys()], "| totp:", TOTP_SECRET.exists(),
                  "| telegram face id:", telegram_enrolled())
        else:
            print(__doc__, file=sys.stderr)
            return 2
    except Refused as exc:
        print(f"REFUSED: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
