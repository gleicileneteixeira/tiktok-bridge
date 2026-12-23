"""Login manual do TikTok em tela ao vivo (prova de conceito isolada).

Uma conta nova, uma janela, um prazo. A pessoa faz TODO o login na mão
no Chromium headed exibido via noVNC; este processo não preenche campo,
não clica e não arrasta nada. Ele só observa se a sessão apareceu,
confere o perfil/@ e grava o storage_state criptografado no mesmo
formato do AuthState do TikSocket (state.bin Fernet + profile.json).

Segurança:
- VNC (5900) e websockify/noVNC (6081) só escutam em 127.0.0.1.
- A única porta do contêiner é o gateway (8080), atrás de token forte,
  cookie HttpOnly de sessão única e expiração curta.
- Nada de teclas, senha, código, cookies, prints ou vídeo em log/disco.
- Recusa sobrescrever conta que já tem sessão salva.
"""

from __future__ import annotations

import asyncio
import hmac
import http.client
import mimetypes
import json
import logging
import os
import re
import secrets
import socket
import threading
import time
from dataclasses import dataclass, field
from http import HTTPStatus
from http.cookies import SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlparse

log = logging.getLogger("manual-login")

LOGIN_URL = "https://www.tiktok.com/login/qrcode"
HOME_URL = "https://www.tiktok.com/"
ACCOUNT_URL = (
    "https://www.tiktok.com/passport/web/account/info/"
    "?aid=1459&app_name=tiktok_web"
)
ACCOUNT_RE = re.compile(r"^[A-Za-z0-9_.-]{1,40}$")
TERMINAL = {"connected", "expired", "cancelled", "error"}


@dataclass(frozen=True)
class Config:
    account: str
    access_token: str
    tiksocket_key: str
    data_dir: Path = Path("/data")
    expected_username: str = ""
    ttl_seconds: int = 600
    host: str = "0.0.0.0"
    port: int = 8080
    novnc_host: str = "127.0.0.1"
    novnc_port: int = 6081
    timezone: str = "America/Sao_Paulo"
    locale: str = "pt-BR"

    @classmethod
    def from_env(cls, env: dict | None = None) -> "Config":
        env = os.environ if env is None else env
        cfg = cls(
            account=(env.get("MANUAL_LOGIN_ACCOUNT") or "").strip(),
            access_token=env.get("MANUAL_LOGIN_TOKEN") or "",
            tiksocket_key=env.get("TIKSOCKET_KEY") or "",
            data_dir=Path(env.get("MANUAL_LOGIN_DATA_DIR") or "/data"),
            expected_username=(env.get("MANUAL_LOGIN_EXPECTED_USERNAME") or "")
            .strip()
            .lstrip("@"),
            ttl_seconds=int(env.get("MANUAL_LOGIN_TTL_SECONDS") or "600"),
            host=env.get("MANUAL_LOGIN_HOST") or "0.0.0.0",
            port=int(env.get("MANUAL_LOGIN_PORT") or "8080"),
            timezone=env.get("TIKSOCKET_TZ") or "America/Sao_Paulo",
            locale=env.get("MANUAL_LOGIN_LOCALE") or "pt-BR",
        )
        cfg.validate()
        return cfg

    def validate(self) -> None:
        if not ACCOUNT_RE.match(self.account) or self.account in {".", ".."}:
            raise ValueError(
                "MANUAL_LOGIN_ACCOUNT inválida: use letras, números, ponto, hífen ou _"
            )
        if len(self.access_token) < 32:
            raise ValueError(
                "MANUAL_LOGIN_TOKEN precisa ter pelo menos 32 caracteres"
            )
        if not self.tiksocket_key:
            raise ValueError("TIKSOCKET_KEY é obrigatória (mesma chave do TikSocket)")
        if not 60 <= self.ttl_seconds <= 1800:
            raise ValueError("MANUAL_LOGIN_TTL_SECONDS deve ficar entre 60 e 1800")
        if not 1 <= self.port <= 65535:
            raise ValueError("MANUAL_LOGIN_PORT inválida")

    @property
    def account_dir(self) -> Path:
        return self.data_dir / self.account


@dataclass
class LoginState:
    status: str = "starting"  # starting|waiting|connected|expired|cancelled|error
    profile: dict = field(default_factory=dict)
    error: str = ""
    deadline: float = 0.0
    _lock: threading.Lock = field(default_factory=threading.Lock, repr=False)

    def set(self, status: str, *, profile: dict | None = None, error: str = "") -> None:
        with self._lock:
            if self.status in TERMINAL:
                return
            self.status = status
            if profile is not None:
                self.profile = dict(profile)
            self.error = error
        log.info("estado do login manual: %s", status)

    def snapshot(self) -> dict:
        with self._lock:
            return {
                "status": self.status,
                "profile": dict(self.profile),
                "error": self.error,
                "expires_in": max(0, int(self.deadline - time.time()))
                if self.deadline
                else 0,
            }

    @property
    def terminal(self) -> bool:
        with self._lock:
            return self.status in TERMINAL


def has_session_cookie(cookies: list[dict]) -> bool:
    return any(
        c.get("name") in ("sessionid", "sessionid_ss") and c.get("value")
        for c in cookies
        if isinstance(c, dict)
    )


def parse_profile(body: object) -> dict | None:
    """Mesmo formato de Profile.to_dict() do TikSocket."""
    data = body.get("data") if isinstance(body, dict) else None
    if not isinstance(data, dict):
        return None
    username = str(data.get("username") or "")
    user_id = str(data.get("user_id_str") or data.get("user_id") or "")
    if not username and not user_id:
        return None
    return {
        "id": user_id,
        "username": username,
        "nickname": str(data.get("screen_name") or ""),
        "avatar": str(data.get("avatar_url") or ""),
    }


def ensure_clean_account_dir(folder: Path) -> None:
    """POC é para conta nova: nunca sobrescreve sessão existente."""
    for name in ("state.bin", "profile.json", "browser"):
        if (folder / name).exists():
            raise FileExistsError(
                "a conta já tem sessão/perfil salvo; use um nome de conta novo "
                "para a prova ou trate a reconexão numa etapa própria"
            )


def _atomic_write(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        os.chmod(path.parent, 0o700)
    except OSError:
        pass
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_bytes(data)
    os.chmod(tmp, 0o600)
    tmp.replace(path)


def save_session(folder: Path, storage_state: dict, profile: dict, encrypt) -> None:
    """Grava igual ao AuthState: state.bin Fernet + profile.json."""
    ensure_clean_account_dir(folder)
    _atomic_write(folder / "state.bin", encrypt(json.dumps(storage_state).encode()))
    _atomic_write(
        folder / "profile.json",
        json.dumps(profile, ensure_ascii=False).encode(),
    )


def fernet_encryptor(key: str):
    from cryptography.fernet import Fernet

    fernet = Fernet(key.encode())
    return fernet.encrypt


class BrowserSupervisor(threading.Thread):
    """Abre o Chromium headed e só observa. Não interage com a página."""

    def __init__(self, cfg: Config, state: LoginState):
        super().__init__(name="manual-login-browser", daemon=True)
        self.cfg = cfg
        self.state = state
        self._cancel = threading.Event()

    def cancel(self) -> None:
        self._cancel.set()

    def run(self) -> None:
        try:
            asyncio.run(self._run())
        except Exception as exc:  # motivo genérico, sem detalhe sensível
            log.warning("login manual falhou: %s", type(exc).__name__)
            self.state.set("error", error=f"falha ao abrir/concluir o login: {type(exc).__name__}")

    async def _run(self) -> None:
        cfg, state = self.cfg, self.state
        ensure_clean_account_dir(cfg.account_dir)
        encrypt = fernet_encryptor(cfg.tiksocket_key)  # valida a chave cedo

        from playwright.async_api import async_playwright

        state.deadline = time.time() + cfg.ttl_seconds
        async with async_playwright() as pw:
            browser = await pw.chromium.launch(
                headless=False,
                args=[
                    "--no-sandbox",
                    "--disable-dev-shm-usage",
                    "--no-first-run",
                    "--window-size=1280,860",
                ],
            )
            context = await browser.new_context(
                viewport={"width": 1280, "height": 800},
                locale=cfg.locale,
                timezone_id=cfg.timezone,
            )
            try:
                page = await context.new_page()
                await page.goto(LOGIN_URL, wait_until="domcontentloaded", timeout=60000)
                state.set("waiting")
                while time.time() < state.deadline:
                    if self._cancel.is_set():
                        state.set("cancelled")
                        return
                    cookies = await context.cookies(HOME_URL)
                    if has_session_cookie(cookies):
                        profile = await self._fetch_profile(context)
                        if profile:
                            username = profile.get("username") or ""
                            if (
                                cfg.expected_username
                                and username.lower() != cfg.expected_username.lower()
                            ):
                                state.set(
                                    "error",
                                    profile=profile,
                                    error=(
                                        f"conta conectada (@{username}) diferente da "
                                        f"esperada (@{cfg.expected_username}); nada foi salvo"
                                    ),
                                )
                                return
                            await asyncio.sleep(3)
                            storage_state = await context.storage_state()
                            save_session(
                                cfg.account_dir, storage_state, profile, encrypt
                            )
                            state.set("connected", profile=profile)
                            return
                    await asyncio.sleep(2)
                state.set("expired", error="tempo da janela esgotado; tente de novo quando quiser")
            finally:
                await context.close()
                await browser.close()

    @staticmethod
    async def _fetch_profile(context) -> dict | None:
        for _ in range(5):
            try:
                response = await context.request.get(ACCOUNT_URL, timeout=20000)
                profile = parse_profile(await response.json())
                if profile:
                    return profile
            except Exception:
                pass
            await asyncio.sleep(2)
        return None


class Gateway:
    """Autenticação, expiração, exclusividade e proxy interno do noVNC."""

    def __init__(self, cfg: Config, state: LoginState, supervisor: BrowserSupervisor):
        self.cfg = cfg
        self.state = state
        self.supervisor = supervisor
        self._lock = threading.Lock()
        self._session_id = ""
        self._session_expires = 0.0

    def authenticate(self, token: str) -> str | None:
        if self.state.terminal:
            return None
        if not hmac.compare_digest(token or "", self.cfg.access_token):
            return None
        now = time.time()
        with self._lock:
            if self._session_id and self._session_expires > now:
                return None  # janela exclusiva: já há uma sessão ativa
            self._session_id = secrets.token_urlsafe(32)
            self._session_expires = min(
                now + self.cfg.ttl_seconds,
                self.state.deadline or now + self.cfg.ttl_seconds,
            )
            return self._session_id

    def authorized(self, cookie_header: str | None) -> bool:
        if self.state.terminal:
            return False
        cookie = SimpleCookie()
        try:
            cookie.load(cookie_header or "")
        except Exception:
            return False
        morsel = cookie.get("manual_login")
        if not morsel:
            return False
        with self._lock:
            return bool(
                self._session_id
                and self._session_expires > time.time()
                and hmac.compare_digest(morsel.value, self._session_id)
            )

    def handler_class(self):
        gateway = self

        class Handler(BaseHTTPRequestHandler):
            server_version = "manual-login"
            sys_version = ""
            protocol_version = "HTTP/1.1"

            def log_message(self, fmt, *args):  # sem URL/token em log
                log.info("gateway %s", self.command)

            def _send(self, code, body: bytes, content_type="text/html; charset=utf-8", extra=None):
                self.send_response(code)
                self.send_header("Content-Type", content_type)
                self.send_header("Content-Length", str(len(body)))
                self.send_header("Cache-Control", "no-store")
                self.send_header("X-Content-Type-Options", "nosniff")
                self.send_header("Referrer-Policy", "no-referrer")
                for key, value in (extra or {}).items():
                    self.send_header(key, value)
                self.end_headers()
                self.wfile.write(body)

            def _json(self, code, payload: dict, extra=None):
                self._send(
                    code,
                    json.dumps(payload, ensure_ascii=False).encode(),
                    "application/json; charset=utf-8",
                    extra,
                )

            def _authorized(self) -> bool:
                return gateway.authorized(self.headers.get("Cookie"))

            def do_GET(self):
                path = urlparse(self.path).path
                if path == "/health":
                    return self._json(200, {"ok": True})
                if path in ("/package.json", "/vnc/package.json"):
                    return self._json(200, {"name": "novnc", "version": "1.6.0"})
                if path == "/":
                    return self._send(200, LANDING.encode())
                if path == "/status":
                    # Status também exige auth, exceto estado terminal sem perfil.
                    if not self._authorized() and not gateway.state.terminal:
                        return self._json(401, {"error": "unauthorized"})
                    snap = gateway.state.snapshot()
                    snap["account"] = gateway.cfg.account
                    return self._json(200, snap)
                if path.startswith("/vnc/"):
                    if not self._authorized():
                        return self._json(401, {"error": "unauthorized"})
                    return self._proxy_http(path.removeprefix("/vnc"))
                return self._json(404, {"error": "not_found"})

            def do_POST(self):
                path = urlparse(self.path).path
                length = min(int(self.headers.get("Content-Length") or 0), 8192)
                raw = self.rfile.read(length) if length else b""
                try:
                    payload = json.loads(raw or b"{}")
                except ValueError:
                    payload = {}
                if path == "/auth":
                    session = gateway.authenticate(str(payload.get("token") or ""))
                    if not session:
                        return self._json(401, {"error": "token inválido ou janela já em uso"})
                    max_age = max(1, int(gateway._session_expires - time.time()))
                    return self._json(
                        200,
                        {"ok": True},
                        {
                            "Set-Cookie": (
                                f"manual_login={session}; Path=/; Max-Age={max_age}; "
                                "HttpOnly; SameSite=Strict"
                            )
                        },
                    )
                if path == "/cancel":
                    if not self._authorized():
                        return self._json(401, {"error": "unauthorized"})
                    gateway.supervisor.cancel()
                    gateway.state.set("cancelled")
                    return self._json(200, {"ok": True})
                return self._json(404, {"error": "not_found"})

            def _proxy_http(self, upstream_path: str):
                conn = http.client.HTTPConnection(
                    gateway.cfg.novnc_host, gateway.cfg.novnc_port, timeout=15
                )
                try:
                    conn.request("GET", upstream_path or "/")
                    resp = conn.getresponse()
                    body = resp.read()
                    headers = {
                        k: v
                        for k, v in resp.getheaders()
                        if k.lower() in ("content-type", "cache-control")
                    }
                    ctype = headers.get("Content-Type", "")
                    if not ctype or ctype.startswith("application/octet-stream"):
                        guessed, _ = mimetypes.guess_type(urlparse(upstream_path).path)
                        ctype = guessed or "application/octet-stream"
                    self._send(resp.status, body, ctype)
                except OSError:
                    self._json(502, {"error": "janela ainda não está pronta"})
                finally:
                    conn.close()

            def handle_websocket(self):
                self.close_connection = False
                if not self._authorized():
                    return self._json(401, {"error": "unauthorized"})
                upstream = socket.create_connection(
                    (gateway.cfg.novnc_host, gateway.cfg.novnc_port), timeout=15
                )
                try:
                    request = (
                        "GET /websockify HTTP/1.1\r\n"
                        f"Host: {gateway.cfg.novnc_host}:{gateway.cfg.novnc_port}\r\n"
                        "Upgrade: websocket\r\nConnection: Upgrade\r\n"
                        f"Sec-WebSocket-Key: {self.headers.get('Sec-WebSocket-Key', '')}\r\n"
                        f"Sec-WebSocket-Version: {self.headers.get('Sec-WebSocket-Version', '13')}\r\n"
                        "Sec-WebSocket-Protocol: binary\r\n\r\n"
                    )
                    upstream.sendall(request.encode())
                    # Repassa a resposta do handshake sem interpretar frames.
                    buffer = b""
                    while b"\r\n\r\n" not in buffer:
                        chunk = upstream.recv(4096)
                        if not chunk:
                            return
                        buffer += chunk
                    head, rest = buffer.split(b"\r\n\r\n", 1)
                    self.wfile.write(head + b"\r\n\r\n" + rest)
                    self.wfile.flush()
                    self._relay(upstream)
                finally:
                    upstream.close()

            def _relay(self, upstream: socket.socket):
                import select

                self.connection.setblocking(False)
                upstream.setblocking(False)
                queues = {self.connection: bytearray(), upstream: bytearray()}
                peers = {self.connection: upstream, upstream: self.connection}
                try:
                    while not gateway.state.terminal:
                        writable = [s for s, q in queues.items() if q]
                        readable, ready, _ = select.select(list(queues), writable, [], 5)
                        for sock in readable:
                            try:
                                data = sock.recv(65536)
                            except (BlockingIOError, InterruptedError):
                                continue
                            if not data:
                                return
                            queues[peers[sock]].extend(data)
                        for sock in ready:
                            try:
                                sent = sock.send(queues[sock])
                            except (BlockingIOError, InterruptedError):
                                continue
                            del queues[sock][:sent]
                except OSError:
                    return

        return Handler

    def serve(self) -> None:
        handler = self.handler_class()

        class Server(ThreadingHTTPServer):
            daemon_threads = True

            def process_request(self, request, client_address):
                # Intercepta o upgrade antes do parser HTTP comum tratar
                # o corpo como requisição; o handler decide pela 1ª linha.
                super().process_request(request, client_address)

        # BaseHTTPRequestHandler não tem do_GET para upgrade com path
        # /websockify tratado à parte: registramos via monkeypatch local.
        original_get = handler.do_GET

        def do_get_with_ws(self):
            if urlparse(self.path).path == "/websockify":
                return self.handle_websocket()
            return original_get(self)

        handler.do_GET = do_get_with_ws
        server = Server((self.cfg.host, self.cfg.port), handler)
        log.info("gateway do login manual ouvindo na porta %s", self.cfg.port)
        server.serve_forever()


LANDING = """<!doctype html>
<html lang="pt-BR"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Conectar TikTok</title>
<style>body{font-family:system-ui;margin:0;background:#111;color:#fff}
main{max-width:1100px;margin:auto;padding:16px}iframe{width:100%;height:78vh;border:0;background:#000}
button{font-size:16px;padding:10px 16px;border-radius:8px;border:0}</style></head>
<body><main><h1>Conectar TikTok</h1>
<p id="msg">Preparando a janela segura…</p>
<div id="box" hidden>
<iframe id="frame" title="Login manual do TikTok"></iframe>
<p><button id="cancel" type="button">Cancelar</button></p></div>
<script>
const msg=document.getElementById('msg'), box=document.getElementById('box');
async function auth(){
  const token=new URLSearchParams(location.hash.slice(1)).get('token')||'';
  history.replaceState(null,'',location.pathname);
  if(token){
    const r=await fetch('/auth',{method:'POST',headers:{'Content-Type':'application/json'},
      body:JSON.stringify({token})});
    if(!r.ok){msg.textContent='Link inválido, expirado ou janela já em uso.';return;}
  }
  document.getElementById('frame').src='/vnc/vnc.html?autoconnect=true&resize=scale&path=websockify';
  box.hidden=false; msg.textContent='Faça o login na janela abaixo. Ela fecha sozinha ao conectar.';
  poll();
}
async function poll(){
  try{
    const r=await fetch('/status'); const s=await r.json();
    if(s.status==='connected'){box.hidden=true;
      msg.textContent='Conectado como @'+(s.profile.username||'')+'. Pode fechar esta página.';return;}
    if(['expired','cancelled','error'].includes(s.status)){box.hidden=true;
      msg.textContent=s.error||('Janela encerrada: '+s.status);return;}
  }catch(e){}
  setTimeout(poll,3000);
}
document.getElementById('cancel').onclick=async()=>{
  await fetch('/cancel',{method:'POST'}); box.hidden=true;
  msg.textContent='Login cancelado. Nada foi salvo.';};
auth();
</script></main></body></html>
"""


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    cfg = Config.from_env()
    state = LoginState()
    supervisor = BrowserSupervisor(cfg, state)
    supervisor.start()
    Gateway(cfg, state, supervisor).serve()


if __name__ == "__main__":
    main()
