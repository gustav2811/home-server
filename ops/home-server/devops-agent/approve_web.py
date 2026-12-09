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
.safari{{display:none;margin:0 0 14px;padding:14px;border-radius:10px;background:#fff4d6;color:#5a4300}} .safari a{{display:block;margin-top:10px;
text-align:center;padding:14px;border-radius:10px;background:#0a66d8;color:#fff;font-weight:600;text-decoration:none}}
@media (prefers-color-scheme:dark){{.safari{{background:#3a3220;color:#f3e3b5}}}}
</style></head><body><div class="card"><div class="safari" id="safari">Face ID passkeys don't work inside Telegram's
browser (Apple only allows them in real browsers). Open this page in Safari to approve.<a id="safari-link" href="#">Open in Safari</a></div>
{body}<div id="msg" role="status"></div></div>
<script nonce="{nonce}">
const D={data};
const b64u=b=>btoa(String.fromCharCode(...new Uint8Array(b))).replace(/\\+/g,'-').replace(/\\//g,'_').replace(/=+$/,'');
const unb64u=s=>Uint8Array.from(atob(s.replace(/-/g,'+').replace(/_/g,'/')+'==='.slice((s.length+3)%4)),c=>c.charCodeAt(0));
const say=t=>document.getElementById('msg').textContent=t;
const IN_APP=/Telegram|FBAN|FBAV|Instagram|Line\\/|; wv\\)/i.test(navigator.userAgent)||(/iPhone|iPad/.test(navigator.userAgent)&&!/Safari\\//.test(navigator.userAgent));
const toSafari=()=>{{const box=document.getElementById('safari');document.getElementById('safari-link').href='x-safari-'+location.href;box.style.display='block';}};
if(IN_APP)toSafari();
async function post(path,body){{const r=await fetch(path,{{method:'POST',headers:{{'Content-Type':'application/json'}},body:JSON.stringify(body)}});
  const j=await r.json().catch(()=>({{message:'error'}})); say(j.message); document.querySelectorAll('button').forEach(b=>b.disabled=true);}}
async function approve(){{try{{const c=await navigator.credentials.get({{publicKey:{{challenge:unb64u(D.challenge),rpId:D.rp_id,
  allowCredentials:D.credentials.map(id=>({{type:'public-key',id:unb64u(id)}})),userVerification:'required',timeout:120000}}}});
  await post('/api/approve/'+D.token,{{response:{{id:c.id,clientDataJSON:b64u(c.response.clientDataJSON),
  authenticatorData:b64u(c.response.authenticatorData),signature:b64u(c.response.signature)}}}});}}catch(e){{say('Passkey cancelled or failed: '+e.name);
  if(e.name!=='AbortError')toSafari();}}}}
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


# The Telegram Mini App: Face ID through Telegram's own biometric store (no passkey, so it works inside Telegram).
# It talks to Telegram through the client's bridge directly (no third-party script on an approval page).
TG_PAGE = """<!doctype html><html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1"><title>{title}</title>
<style>
body{{font:16px/1.45 -apple-system,system-ui,sans-serif;margin:0;padding:18px;background:var(--tg-theme-bg-color,#f6f7f8);color:var(--tg-theme-text-color,#1b1d1f)}}
@media (prefers-color-scheme:dark){{body{{background:var(--tg-theme-bg-color,#141618);color:var(--tg-theme-text-color,#e8eaed)}}}}
h1{{font-size:20px;margin:4px 0 12px}} .why{{margin:12px 0;opacity:.75;white-space:pre-wrap}} code{{display:block;padding:12px;border-radius:8px;
background:#8882;white-space:pre-wrap;word-break:break-all;font-size:14px}} button{{font-size:17px;padding:15px;border-radius:12px;border:0;width:100%;margin-top:12px}}
.ok{{background:var(--tg-theme-button-color,#1f7a3d);color:var(--tg-theme-button-text-color,#fff)}} .no{{background:#8883;color:inherit}}
#msg{{margin-top:16px;font-weight:600}}
</style></head><body>{body}<div id="msg" role="status"></div>
<script nonce="{nonce}">
const D={data};
const INIT=new URLSearchParams(location.hash.slice(1)).get('tgWebAppData')||'';
const say=t=>document.getElementById('msg').textContent=t;
const waiting={{}};
function emit(type,data){{const s=data===undefined?'':JSON.stringify(data);
  if(window.TelegramWebviewProxy&&window.TelegramWebviewProxy.postEvent)window.TelegramWebviewProxy.postEvent(type,s);
  else if(window.external&&window.external.notify)window.external.notify(JSON.stringify({{eventType:type,eventData:data}}));
  else window.parent.postMessage(JSON.stringify({{eventType:type,eventData:data}}),'*');}}
function receive(type,data){{const w=waiting[type];if(w){{delete waiting[type];w(data||{{}});}}}}
window.Telegram={{WebView:{{receiveEvent:receive}}}};window.TelegramGameProxy={{receiveEvent:receive}};
window.addEventListener('message',e=>{{try{{const m=JSON.parse(e.data);receive(m.eventType,m.eventData);}}catch(_){{}}}});
const ask=(type,data,answer)=>new Promise((ok,fail)=>{{waiting[answer]=ok;emit(type,data);
  setTimeout(()=>{{if(waiting[answer]){{delete waiting[answer];fail(new Error('Telegram did not answer'));}}}},90000);}});
const b64u=b=>btoa(String.fromCharCode(...new Uint8Array(b))).replace(/\\+/g,'-').replace(/\\//g,'_').replace(/=+$/,'');
const hex=b=>[...new Uint8Array(b)].map(x=>x.toString(16).padStart(2,'0')).join('');
async function post(path,body){{const r=await fetch(path,{{method:'POST',headers:{{'Content-Type':'application/json'}},body:JSON.stringify(body)}});
  const j=await r.json().catch(()=>({{message:'error'}}));say(j.message);document.querySelectorAll('button').forEach(b=>b.disabled=true);
  if(r.ok)setTimeout(()=>emit('web_app_close'),2500);}}
async function biometry(){{const info=await ask('web_app_biometry_get_info',undefined,'biometry_info_received');
  if(!info.available)throw new Error('Face ID is not available to Telegram on this phone (Telegram needs Face ID permission in iOS Settings).');
  if(!info.access_granted){{const again=await ask('web_app_biometry_request_access',{{reason:'Approve root requests for your home server'}},'biometry_info_received');
    if(!again.access_granted)throw new Error('Telegram was not allowed to use Face ID.');return again;}}
  return info;}}
async function enrol(){{try{{if(!INIT)throw new Error('Open this from the button in Telegram.');await biometry();
  const scan=await ask('web_app_biometry_request_auth',{{reason:'Confirm it is you before saving the approval key'}},'biometry_auth_requested');
  if(scan.status!=='authorized')throw new Error('Face ID was cancelled; nothing was saved.');
  const secret=b64u(crypto.getRandomValues(new Uint8Array(32)));
  const r=await ask('web_app_biometry_update_token',{{token:secret,reason:'Save the key that approves root requests'}},'biometry_token_updated');
  if(r.status!=='updated')throw new Error('Face ID was cancelled; nothing was saved.');
  const digest=hex(await crypto.subtle.digest('SHA-256',new TextEncoder().encode(secret)));
  await post('/api/tg/enrol/'+D.token,{{response:{{init_data:INIT,secret_hash:digest}}}});}}catch(e){{say(e.message);}}}}
async function approve(){{try{{if(!INIT)throw new Error('Open this from the button in Telegram.');const info=await biometry();
  if(!info.token_saved)throw new Error('Face ID is not set up on this phone yet: send /enrolfaceid to Marvin first.');
  const r=await ask('web_app_biometry_request_auth',{{reason:'Approve root for Marvin'}},'biometry_auth_requested');
  if(r.status!=='authorized'||!r.token)throw new Error('Face ID was cancelled; nothing was approved.');
  await post('/api/tg/approve/'+D.token,{{response:{{init_data:INIT,secret:r.token}}}});}}catch(e){{say(e.message);}}}}
document.getElementById('enrol')?.addEventListener('click',enrol);
document.getElementById('approve')?.addEventListener('click',approve);
document.getElementById('deny')?.addEventListener('click',()=>post('/api/deny/'+D.token,{{}}));
emit('web_app_ready');emit('web_app_expand');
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

    def tg_page(self, kind: str, token: str):
        """The Mini App: /tg/enrol/<token> (Face ID setup) or /tg/approve/<token> (a pending root request)."""
        p = pending(token)
        if not p or p.get("kind") != ("tg-enrol" if kind == "enrol" else "approve"):
            return self.send(404, "This request does not exist, was already decided, or expired.", "text/plain")
        nonce = secrets.token_urlsafe(16)
        if kind == "enrol":
            body = ("<h1>Face ID for root approvals</h1><div class=why>Telegram asks for Face ID and keeps a key on this phone. "
                    "After this, root requests from Marvin can be approved here with Face ID, without leaving Telegram.</div>"
                    "<button id=enrol class=ok>Set up with Face ID</button>")
            title = "Set up Face ID"
        else:
            task = p["command"][6:] if p["command"].startswith("TASK: ") else None
            body = ((f"<h1>🔐 Root for a task</h1><div class=why>{html.escape(task)}</div>" if task else
                     f"<h1>🔐 Root requested</h1><code>{html.escape(p['command'])}</code>"
                     f"<div class=why>{html.escape(p.get('description') or 'No reason given.')}</div>")
                    + f"<div class=why>Root for this run only, up to 30 minutes; you see every command. Expires "
                    f"{time.strftime('%H:%M', time.localtime(p['expires']))}.</div>"
                    "<button id=approve class=ok>Approve with Face ID</button><button id=deny class=no>Deny</button>")
            title = "Approve root"
        data = json.dumps({"token": token}).replace("<", "\\u003c")
        self.send(200, TG_PAGE.format(title=title, body=body, nonce=nonce, data=data), nonce=nonce)

    def do_GET(self):
        if not self.login():
            return self.send(403, "Open this through the tailnet.", "text/plain")
        tg = re.fullmatch(r"/tg/(approve|enrol)/([A-Za-z0-9_-]{32})", self.path.split("#", 1)[0].split("?", 1)[0])
        if tg:
            return self.tg_page(*tg.groups())
        m = re.fullmatch(r"/(approve|enrol)/([A-Za-z0-9_-]{32})", self.path)
        p = pending(m.group(2)) if m else None
        if not p or p.get("kind") != m.group(1):
            return self.send(404, "This request does not exist, was already decided, or expired.", "text/plain")
        nonce = secrets.token_urlsafe(16)
        data = {"token": m.group(2), "challenge": p["challenge"], "rp_id": p["rp_id"],
                "credentials": p.get("credentials", []), "user_id": p.get("user_id", "")}
        if p["kind"] == "approve":
            task = p["command"][6:] if p["command"].startswith("TASK: ") else None
            head = (f"<h1>Root for a task</h1><div class=why>{html.escape(task)}</div>" if task else
                    f"<h1>Root requested</h1><code>{html.escape(p['command'])}</code>"
                    f"<div class=why>{html.escape(p.get('description') or 'No reason given.')}</div>")
            body = (head +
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
        m = re.fullmatch(r"/api/(approve|deny|enrol|tg/approve|tg/enrol)/([A-Za-z0-9_-]{32})", self.path)
        if not login or not m:
            return self.send(403, json.dumps({"message": "forbidden"}), "application/json")
        kind, token = m.groups()
        kind = kind.replace("/", "-")  # tg/approve -> tg-approve
        p = pending(token)
        if not p or p.get("kind") != {"enrol": "enrol", "tg-enrol": "tg-enrol"}.get(kind, "approve"):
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
               "enrol": "Sent. The server is registering your passkey; the result appears in Telegram.",
               "tg-approve": "Approved with Face ID. The server is checking it; the result appears in the chat.",
               "tg-enrol": "Saved. The server is registering Face ID; the result appears in the chat."}[kind]
        self.send(200, json.dumps({"message": msg}), "application/json")


def main() -> int:
    ThreadingHTTPServer(("127.0.0.1", PORT), Handler).serve_forever()
    return 0


if __name__ == "__main__":
    sys.exit(main())
