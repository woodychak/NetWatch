"""Mock websites for NetWatch URL monitoring demos (SPEC §5).

Sites (inside the docker "simnet" network):
  shop      http://shop.acme.test:8081/            HTML shop front
  api       http://api.acme.test:8082/health       JSON {"status": "healthy"}
  portal    https://portal.acme.test:8443/         HTTPS, certificate valid ~1 year
  intranet  https://intranet.globex.test:8444/     HTTPS, certificate expiring in EXPIRING_CERT_DAYS (default 7)

Each site can be switched between modes:
  up | down (HTTP 503) | offline (connection refused) | slow (response after 15 s) | bad_content (200, wrong body)

Control page / API (published to the Mac on 127.0.0.1:8090 only):
  GET  /                                   HTML control panel
  GET  /api/sites                          JSON state
  POST /api/sites/{site}/{mode}            switch mode
"""
import asyncio
import json
import logging
import os
import ssl
import tempfile
from datetime import datetime, timedelta, timezone

from aiohttp import web
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
log = logging.getLogger("mockweb")
MODES = ["up", "down", "offline", "slow", "bad_content"]
CERT_DIR = tempfile.mkdtemp(prefix="mockweb-")


def make_cert(hostname: str, days_valid: float, ca_key, ca_cert) -> ssl.SSLContext:
    key = ec.generate_private_key(ec.SECP256R1())
    now = datetime.now(timezone.utc)
    cert = (x509.CertificateBuilder()
            .subject_name(x509.Name([x509.NameAttribute(NameOID.ORGANIZATION_NAME, "Mock Web (dev)"),
                                     x509.NameAttribute(NameOID.COMMON_NAME, hostname)]))
            .issuer_name(ca_cert.subject).public_key(key.public_key())
            .serial_number(x509.random_serial_number())
            .not_valid_before(now - timedelta(days=30)).not_valid_after(now + timedelta(days=days_valid))
            .add_extension(x509.SubjectAlternativeName([x509.DNSName(hostname)]), critical=False)
            .sign(ca_key, hashes.SHA256()))
    cp, kp = os.path.join(CERT_DIR, hostname + ".crt"), os.path.join(CERT_DIR, hostname + ".key")
    with open(cp, "wb") as f:
        f.write(cert.public_bytes(serialization.Encoding.PEM))
    with open(kp, "wb") as f:
        f.write(key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                                  serialization.NoEncryption()))
    ctx = ssl.create_default_context(ssl.Purpose.CLIENT_AUTH)
    ctx.load_cert_chain(cp, kp)
    log.info("certificate for %s expires %s", hostname, cert.not_valid_after_utc.isoformat())
    return ctx


def make_ca():
    key = ec.generate_private_key(ec.SECP256R1())
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "Mock Web Dev CA")])
    now = datetime.now(timezone.utc)
    cert = (x509.CertificateBuilder().subject_name(name).issuer_name(name).public_key(key.public_key())
            .serial_number(x509.random_serial_number()).not_valid_before(now - timedelta(days=30))
            .not_valid_after(now + timedelta(days=3650))
            .add_extension(x509.BasicConstraints(ca=True, path_length=None), critical=True).sign(key, hashes.SHA256()))
    return key, cert


SHOP_HTML = """<!doctype html><html><head><title>Acme Shop</title></head><body>
<h1>Acme Shop</h1><p>Welcome! 128 products in stock.</p></body></html>"""
PORTAL_HTML = """<!doctype html><html><head><title>Acme Staff Portal</title></head><body>
<h1>Acme Staff Portal</h1><p>Please sign in with your corporate account.</p></body></html>"""
INTRANET_HTML = """<!doctype html><html><head><title>Globex Intranet</title></head><body>
<h1>Globex Intranet</h1><p>Company news and HR forms.</p></body></html>"""


class Site:
    def __init__(self, key: str, title: str, host: str, port: int, path: str, ctx: ssl.SSLContext | None,
                 body: str, content_type: str, bad_body: str) -> None:
        self.key, self.title, self.host, self.port, self.path = key, title, host, port, path
        self.ctx, self.body, self.content_type, self.bad_body = ctx, body, content_type, bad_body
        self.mode = "up"
        self.hits = 0
        self.runner: web.AppRunner | None = None
        self.site: web.TCPSite | None = None
        self.cert_expiry: str | None = None

    @property
    def url(self) -> str:
        return f"{'https' if self.ctx else 'http'}://{self.host}:{self.port}{self.path}"

    async def handler(self, request: web.Request) -> web.Response:
        self.hits += 1
        if self.mode == "down":
            return web.Response(status=503, text="503 Service Unavailable (mock)")
        if self.mode == "slow":
            await asyncio.sleep(15)
        if self.mode == "bad_content":
            return web.Response(text=self.bad_body, content_type=self.content_type)
        return web.Response(text=self.body, content_type=self.content_type)

    async def start(self) -> None:
        if self.runner is None:
            app = web.Application()
            app.router.add_route("GET", "/{tail:.*}", self.handler)
            self.runner = web.AppRunner(app, access_log=None)
            await self.runner.setup()
        self.site = web.TCPSite(self.runner, "0.0.0.0", self.port, ssl_context=self.ctx)
        await self.site.start()

    async def stop(self) -> None:
        if self.site:
            await self.site.stop()
            self.site = None

    async def set_mode(self, mode: str) -> None:
        if mode == "offline" and self.site:
            await self.stop()
        elif mode != "offline" and not self.site:
            await self.start()
        self.mode = mode
        log.warning("site %s -> %s", self.key, mode)

    def state(self) -> dict:
        return {"key": self.key, "title": self.title, "url": self.url, "mode": self.mode, "hits": self.hits,
                "cert_expires": self.cert_expiry}


CONTROL_HTML = """<!doctype html><html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><title>Mock Websites</title>
<style>
:root{--bg:#f6f7f9;--card:#fff;--fg:#1d2330;--mut:#667085;--line:#e4e7ec;--acc:#2563eb;--ok:#15803d;--bad:#b42318;--warn:#b54708}
@media (prefers-color-scheme:dark){:root{--bg:#0f1218;--card:#171b23;--fg:#e6e8ec;--mut:#98a2b3;--line:#2a303b;--acc:#60a5fa;--ok:#4ade80;--bad:#f87171;--warn:#fbbf24}}
body{margin:0;background:var(--bg);color:var(--fg);font:14px/1.5 system-ui,-apple-system,sans-serif}
main{max-width:880px;margin:0 auto;padding:24px 16px}h1{font-size:20px;margin:0 0 4px}p{color:var(--mut);margin:0 0 20px}
.card{background:var(--card);border:1px solid var(--line);border-radius:10px;padding:14px 16px;margin-bottom:12px}
.row{display:flex;flex-wrap:wrap;gap:8px;align-items:center;justify-content:space-between}
code{font-size:12px;color:var(--mut);word-break:break-all}.badge{font-weight:600;text-transform:uppercase;font-size:12px}
.up{color:var(--ok)}.down,.offline{color:var(--bad)}.slow,.bad_content{color:var(--warn)}
button{border:1px solid var(--line);background:transparent;color:var(--fg);border-radius:6px;padding:5px 10px;cursor:pointer;font:inherit}
button.on{background:var(--acc);border-color:var(--acc);color:#fff}
</style></head><body><main>
<h1>Mock websites</h1><p>Switch the simulated sites watched by NetWatch URL monitoring. Changes apply immediately;
NetWatch alerts only after the per-URL down-duration threshold.</p><div id="list"></div></main>
<script>
const MODES=%MODES%;
async function load(){const r=await fetch('api/sites');const sites=await r.json();
document.getElementById('list').innerHTML=sites.map(s=>`<div class="card"><div class="row"><div>
<b>${s.title}</b> <span class="badge ${s.mode}">${s.mode.replace('_',' ')}</span><br><code>${s.url}</code>
${s.cert_expires?`<br><code>TLS certificate expires ${s.cert_expires.slice(0,10)}</code>`:''}</div>
<div>${MODES.map(m=>`<button class="${m===s.mode?'on':''}" onclick="setMode('${s.key}','${m}')">${m.replace('_',' ')}</button>`).join(' ')}</div>
</div></div>`).join('');}
async function setMode(k,m){await fetch(`api/sites/${k}/${m}`,{method:'POST'});load();}
load();setInterval(load,5000);
</script></body></html>"""


async def main() -> None:
    ca_key, ca_cert = make_ca()
    expiring_days = float(os.environ.get("EXPIRING_CERT_DAYS", "7"))
    portal_ctx = make_cert("portal.acme.test", 365, ca_key, ca_cert)
    intranet_ctx = make_cert("intranet.globex.test", expiring_days, ca_key, ca_cert)
    sites = {s.key: s for s in [
        Site("shop", "Acme Shop", "shop.acme.test", 8081, "/", None, SHOP_HTML, "text/html",
             "<html><body>Maintenance</body></html>"),
        Site("api", "Acme Orders API", "api.acme.test", 8082, "/health", None,
             json.dumps({"status": "healthy", "version": "2.4.1"}), "application/json",
             json.dumps({"status": "degraded", "db": "timeout"})),
        Site("portal", "Acme Staff Portal", "portal.acme.test", 8443, "/", portal_ctx, PORTAL_HTML, "text/html",
             "<html><body>Error 1042</body></html>"),
        Site("intranet", "Globex Intranet (expiring cert)", "intranet.globex.test", 8444, "/", intranet_ctx,
             INTRANET_HTML, "text/html", "<html><body>Oops</body></html>"),
    ]}
    now = datetime.now(timezone.utc)
    sites["portal"].cert_expiry = (now + timedelta(days=365)).isoformat()
    sites["intranet"].cert_expiry = (now + timedelta(days=expiring_days)).isoformat()
    for s in sites.values():
        await s.start()
        log.info("serving %s on %s", s.key, s.url)

    async def index(_):
        return web.Response(text=CONTROL_HTML.replace("%MODES%", json.dumps(MODES)), content_type="text/html")

    async def list_sites(_):
        return web.json_response([s.state() for s in sites.values()])

    async def set_mode(request):
        s = sites.get(request.match_info["site"])
        mode = request.match_info["mode"]
        if not s or mode not in MODES:
            return web.json_response({"error": f"unknown site or mode; modes: {MODES}"}, status=404)
        await s.set_mode(mode)
        return web.json_response(s.state())

    ctl = web.Application()
    ctl.add_routes([web.get("/", index), web.get("/api/sites", list_sites),
                    web.post("/api/sites/{site}/{mode}", set_mode)])
    runner = web.AppRunner(ctl, access_log=None)
    await runner.setup()
    await web.TCPSite(runner, "0.0.0.0", 8090).start()
    log.info("control panel on :8090")
    await asyncio.Event().wait()


if __name__ == "__main__":
    asyncio.run(main())
