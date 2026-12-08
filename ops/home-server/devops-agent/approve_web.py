#!/usr/bin/python3
"""Approval page for emergency root (runs as the unprivileged user home-server-devops-approve).

Listens on 127.0.0.1 only; Tailscale Serve publishes it tailnet-only over HTTPS and adds the
Tailscale-User-Login header. It shows a pending request (published by root in the pending spool),
runs the WebAuthn ceremony in the browser, and relays the browser's response to root through the
decisions spool. It verifies nothing and decides nothing: root (elevation.py) checks the passkey
signature, the challenge, the origin, the login and expiry. A compromised page cannot approve.
"""
import html
import json
import os
import re
import secrets
import sys
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

SPOOL = Path(os.environ.get("ELEV_SPOOL", "/var/spool/home-server-devops-approve"))
PORT = int(os.environ.get("APPROVE_PORT", "8787"))
TOKEN = re.compile(r"^[A-Za-z0-9_-]{32}$")
MAX_BODY = 12000

PAGE = """<!doctype html><html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1"><title>{title}</title>
<style>
body{{font:16px/1.45 -apple-system,system-ui,sans-serif;margin:0;padding:20px;background:#f6f7f8;color:#1b1d1f}}
@media (prefers-color-scheme:dark){{body{{background:#141618;color:#e8eaed}}.card{{background:#1e2124!important}}code{{background:#2a2e33!important}}}}
.card{{background:#fff;border-radius:14px;padding:20px;max-width:560px;margin:0 auto;box-shadow:0 1px 3px #0002}}
h1{{font-size:20px;margin:0 0 12px}} code{{display:block;background:#eef0f2;padding:12px;border-radius:8px;white-space:pre-wrap;word-break:break-all;font-size:14px}}
.why{{margin:12px 0;color:#666}} button{{font-size:17px;padding:14px;border-radius:10px;border:0;width:100%;margin-top:12px}}
.ok{{background:#1f7a3d;color:#fff}} .no{{background:#e3e5e8;color:#1b1d1f}} #msg{{margin-top:14px;font-weight:600}}
</style></head><body><div class="card">{body}<div id="msg" role="status"></div></div>
<script nonce="{nonce}">
const D={data};
const b64u=b=>btoa(String.fromCharCode(...new Uint8Array(b))).replace(/\\+/g,'-').replace(/\\//g,'_').replace(/=+$/,'');
const unb64u=s=>Uint8Array.from(atob(s.replace(/-/g,'+').replace(/_/g,'/')+'==='.slice((s.length+3)%4)),c=>c.charCodeAt(0));
const say=t=>document.getElementById('msg').textContent=t;
async function post(path,body){{const r=await fetch(path,{{method:'POST',headers:{{'Content-Type':'application/json'}},body:JSON.stringify(body)}});
  const j=await r.json().catch(()=>({{message:'error'}})); say(j.message); document.querySelectorAll('button').forEach(b=>b.disabled=true);}}
async function approve(){{try{{const c=await navigator.credentials.get({{publicKey:{{challenge:unb64u(D.challenge),rpId:D.rp_id,
  allowCredentials:D.credentials.map(id=>({{type:'public-key',id:unb64u(id)}})),userVerification:'required',timeout:120000}}}});
  await post('/api/approve/'+D.token,{{response:{{id:c.id,clientDataJSON:b64u(c.response.clientDataJSON),
  authenticatorData:b64u(c.response.authenticatorData),signature:b64u(c.response.signature)}}}});}}catch(e){{say('Passkey cancelled or failed: '+e.name);}}}}
async function enrol(){{try{{const c=await navigator.credentials.create({{publicKey:{{challenge:unb64u(D.challenge),
  rp:{{id:D.rp_id,name:'Home server devops'}},user:{{id:unb64u(D.user_id),name:'owner',displayName:'Home server owner'}},
  pubKeyCredParams:[{{type:'public-key',alg:-7}}],authenticatorSelection:{{residentKey:'preferred',userVerification:'required'}},
  attestation:'none',timeout:120000}}}});
  await post('/api/enrol/'+D.token,{{label:navigator.platform||'phone',response:{{clientDataJSON:b64u(c.response.clientDataJSON),
  attestationObject:b64u(c.response.attestationObject)}}}});}}catch(e){{say('Passkey cancelled or failed: '+e.name);}}}}
document.getElementById('approve')?.addEventListener('click',approve);
document.getElementById('enrol')?.addEventListener('click',enrol);
document.getElementById('deny')?.addEventListener('click',()=>post('/api/deny/'+D.token,{{}}));
</script></body></html>"""


def pending(token: str) -> dict | None:
    if not TOKEN.fullmatch(token):
        return None
    try:
        p = json.loads((SPOOL / "pending" / f"{token}.json").read_text())
    except (OSError, ValueError):
        return None
    return p if time.time() < float(p.get("expires", 0)) else None


def relay(kind: str, token: str, body: dict, login: str) -> None:
    name = f"{time.time_ns()}-{secrets.token_hex(4)}.json"  # ns: strict send order
    tmp = SPOOL / "tmp" / name
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, "w") as fh:
        json.dump({"kind": kind, "token": token, "response": body.get("response"), "label": str(body.get("label", ""))[:60],
                   "tailscale_login": login}, fh)
    os.replace(tmp, SPOOL / "decisions" / name)


class Handler(BaseHTTPRequestHandler):
    server_version = "approve"
    sys_version = ""

    def log_message(self, fmt, *args):  # tokens are in paths: log the method and status only
        print(f"{self.command} {args[1] if len(args) > 1 else ''}", file=sys.stderr, flush=True)

    def send(self, code: int, body: str, ctype: str = "text/html; charset=utf-8", nonce: str = "") -> None:
        data = body.encode()
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Frame-Options", "DENY")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("Content-Security-Policy", f"default-src 'none'; style-src 'unsafe-inline'; script-src 'nonce-{nonce}'; connect-src 'self'; form-action 'none'; frame-ancestors 'none'")
        self.end_headers()
        self.wfile.write(data)

    def login(self) -> str | None:
        return self.headers.get("Tailscale-User-Login") or None  # set by Tailscale Serve; absent means not via the tailnet

    def do_GET(self):
        if not self.login():
            return self.send(403, "Open this through the tailnet.", "text/plain")
        m = re.fullmatch(r"/(approve|enrol)/([A-Za-z0-9_-]{32})", self.path)
        p = pending(m.group(2)) if m else None
        if not p or p.get("kind") != m.group(1):
            return self.send(404, "This request does not exist, was already decided, or expired.", "text/plain")
        nonce = secrets.token_urlsafe(16)
        data = {"token": m.group(2), "challenge": p["challenge"], "rp_id": p["rp_id"],
                "credentials": p.get("credentials", []), "user_id": p.get("user_id", "")}
        if p["kind"] == "approve":
            body = (f"<h1>Root requested</h1><code>{html.escape(p['command'])}</code>"
                    f"<div class=why>{html.escape(p.get('description') or 'No reason given.')}</div>"
                    f"<div class=why>Grants root for this run only, up to 30 minutes. Expires "
                    f"{time.strftime('%H:%M', time.localtime(p['expires']))}.</div>"
                    "<button id=approve class=ok>Approve with Face ID</button><button id=deny class=no>Deny</button>")
            title = "Approve root"
        else:
            body = "<h1>Register passkey</h1><div class=why>Creates the passkey that approves root requests from the devops agent.</div><button id=enrol class=ok>Register with Face ID</button>"
            title = "Register passkey"
        self.send(200, PAGE.format(title=title, body=body, nonce=nonce, data=json.dumps(data).replace("<", "\\u003c")), nonce=nonce)

    def do_POST(self):
        login = self.login()
        m = re.fullmatch(r"/api/(approve|deny|enrol)/([A-Za-z0-9_-]{32})", self.path)
        if not login or not m:
            return self.send(403, json.dumps({"message": "forbidden"}), "application/json")
        kind, token = m.groups()
        p = pending(token)
        if not p or p.get("kind") != ("enrol" if kind == "enrol" else "approve"):
            return self.send(404, json.dumps({"message": "Request no longer pending."}), "application/json")
        length = int(self.headers.get("Content-Length") or 0)
        if not 0 <= length <= MAX_BODY:
            return self.send(413, json.dumps({"message": "too large"}), "application/json")
        try:
            body = json.loads(self.rfile.read(length) or b"{}")
        except ValueError:
            return self.send(400, json.dumps({"message": "bad request"}), "application/json")
        relay(kind, token, body if isinstance(body, dict) else {}, login)
        msg = {"approve": "Sent. The server is verifying your passkey; the result appears in Telegram.",
               "deny": "Denied. The agent will report without root.",
               "enrol": "Sent. The server is registering your passkey; the result appears in Telegram."}[kind]
        self.send(200, json.dumps({"message": msg}), "application/json")


def main() -> int:
    ThreadingHTTPServer(("127.0.0.1", PORT), Handler).serve_forever()
    return 0


if __name__ == "__main__":
    sys.exit(main())
