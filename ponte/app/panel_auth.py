"""Login do painel do robô: usuário e senha, sem link com token.

Pedido da Gleice (2026-12-28): procurar o token toda vez é difícil.
Agora abre o painel, cai na tela de entrar e digita usuário/senha.

- Padrão de fábrica: usuário ``admin``, senha ``adminadmin``.
- Trocável na stack/.env: ``BRIDGE_PANEL_USER`` e
  ``BRIDGE_PANEL_PASSWORD`` (reiniciar ponte/caixinha depois).
  Trocar a senha derruba os cookies antigos, porque a assinatura do
  cookie usa a senha atual junto do token de status.
- Senha fraca configurada (curta, igual ao usuário ou conhecida)
  NÃO entra: a tela mostra o erro de configuração, visível, em vez
  de aceitar calada. O padrão adminadmin é a exceção combinada —
  troque assim que puder, o painel é público pelo túnel.
- Tentativas erradas têm trava: 5 erros em 5 minutos bloqueiam
  novas tentativas por 5 minutos (por endereço de quem tenta).
- O token de status continua existindo só para máquina
  (Authorization: Bearer do ATTO/cadastro); ele não vai mais em URL
  nem é a senha do painel.
"""

import hashlib
import hmac
import html
import os
import secrets
import threading
import time
import urllib.parse

DEFAULT_USER = "admin"
DEFAULT_PASSWORD = "adminadmin"
MIN_PASSWORD = 8
_WEAK = {
    "admin", "admin123", "administrador", "password", "senha",
    "senha123", "12345678", "123456789", "qwerty123", "tiktok",
    "chatwoot", "ponte123", "robo1234",
}
_PLACEHOLDERS = {"", "COLE_AQUI"}


def panel_user(values=None):
    raw = (values or os.environ).get("BRIDGE_PANEL_USER", "")
    user = str(raw or "").strip()
    return user if user not in _PLACEHOLDERS else DEFAULT_USER


def panel_password(values=None):
    raw = (values or os.environ).get("BRIDGE_PANEL_PASSWORD", "")
    password = str(raw or "")
    return password if password.strip() not in _PLACEHOLDERS \
        else DEFAULT_PASSWORD


def using_default_password(values=None):
    return panel_password(values) == DEFAULT_PASSWORD and \
        str((values or os.environ).get(
            "BRIDGE_PANEL_PASSWORD", "") or "").strip() in _PLACEHOLDERS


def password_config_error(values=None):
    """Erro visível quando a senha configurada é fraca demais.

    O padrão de fábrica passa (foi o combinado); senha escolhida
    fraca não passa — melhor travar com explicação do que deixar o
    painel público com senha que qualquer um adivinha.
    """
    if using_default_password(values):
        return None
    user = panel_user(values)
    password = panel_password(values)
    if len(password) < MIN_PASSWORD:
        return (f"A senha do painel está curta demais: use pelo menos "
                f"{MIN_PASSWORD} caracteres e reinicie o robô.")
    if password.lower() == user.lower() or password.lower() in _WEAK:
        return ("A senha do painel está fraca demais (conhecida ou "
                "igual ao usuário): escolha outra e reinicie o robô.")
    return None


def hash_password(password):
    """Hash PBKDF2 para guardar a senha trocada na tela (nunca o texto)."""
    salt = secrets.token_bytes(16)
    digest = hashlib.pbkdf2_hmac(
        "sha256", str(password).encode("utf-8"), salt, 200_000)
    return f"pbkdf2$200000${salt.hex()}${digest.hex()}"


def verify_stored_password(password, stored):
    try:
        scheme, iterations, salt_hex, digest_hex = str(stored).split("$")
        if scheme != "pbkdf2":
            return False
        digest = hashlib.pbkdf2_hmac(
            "sha256", str(password or "").encode("utf-8"),
            bytes.fromhex(salt_hex), int(iterations))
    except (ValueError, TypeError):
        return False
    return hmac.compare_digest(digest.hex(), digest_hex)


def validate_new_password(user, password):
    """Regra da senha escolhida na tela; devolve erro ou None."""
    password = str(password or "")
    if len(password) < MIN_PASSWORD:
        return (f"Senha curta demais: use pelo menos {MIN_PASSWORD} "
                "caracteres.")
    if password.lower() == str(user or "").strip().lower() \
            or password.lower() in _WEAK \
            or password == DEFAULT_PASSWORD:
        return ("Essa senha é conhecida/fraca demais. Escolha outra, "
                "que só você saiba.")
    return None


def check_credentials(user, password, values=None, stored_user=None,
                      stored_hash=None):
    """Confere usuário/senha sem vazar qual errou.

    Senha trocada na tela (hash guardado no robô) vale mais que a da
    stack/.env, que é só a inicial/padrão.
    """
    expected_user = (str(stored_user).strip() if stored_user
                     else panel_user(values))
    user_ok = hmac.compare_digest(
        str(user or "").strip().lower(), expected_user.lower())
    if stored_hash:
        pass_ok = verify_stored_password(password, stored_hash)
    elif password_config_error(values):
        return False
    else:
        pass_ok = hmac.compare_digest(
            str(password or ""), panel_password(values))
    return bool(user_ok and pass_ok)


def cookie_secret(status_token, values=None, stored_hash=None):
    """Segredo que assina o cookie de sessão do painel.

    Junta token de status + senha atual: trocar a senha (ou o token)
    na stack/.env invalida os cookies já emitidos.
    """
    material = stored_hash or panel_password(values)
    return hashlib.sha256(
        f"{status_token or ''}\n{material}".encode("utf-8")
    ).hexdigest()


def safe_next(raw):
    """Destino pós-login: só caminho interno do painel, sem token."""
    path = str(raw or "/").strip()
    if not path.startswith("/") or path.startswith("//"):
        return "/"
    parsed = urllib.parse.urlparse(path)
    if parsed.scheme or parsed.netloc:
        return "/"
    if parsed.path not in ("/", "/caixinha", "/caixinha/",
                           "/caixinha/documentacao",
                           "/caixinha/comentarios", "/comentarios"):
        return "/"
    query = [(k, v) for k, v in urllib.parse.parse_qsl(parsed.query)
             if k != "token"]
    clean = parsed.path
    if query:
        clean += "?" + urllib.parse.urlencode(query)
    return clean


class LoginRateLimiter:
    """Trava de tentativas: N erros na janela -> bloqueio temporário."""

    def __init__(self, max_failures=5, window=300, lock=300):
        self.max_failures = max_failures
        self.window = window
        self.lock = lock
        self._failures = {}
        self._locked_until = {}
        self._guard = threading.Lock()

    def retry_after(self, key, now=None):
        now = time.time() if now is None else now
        with self._guard:
            until = self._locked_until.get(key, 0)
            return max(0, int(until - now)) if until > now else 0

    def record_failure(self, key, now=None):
        now = time.time() if now is None else now
        with self._guard:
            recent = [t for t in self._failures.get(key, [])
                      if now - t < self.window]
            recent.append(now)
            self._failures[key] = recent
            if len(recent) >= self.max_failures:
                self._locked_until[key] = now + self.lock
                self._failures[key] = []

    def record_success(self, key):
        with self._guard:
            self._failures.pop(key, None)
            self._locked_until.pop(key, None)


LIMITER = LoginRateLimiter()


def client_key(headers, remote=""):
    """Chave da trava: IP real atrás do túnel/proxy, senão o remoto."""
    for name in ("CF-Connecting-IP", "X-Forwarded-For"):
        value = (headers.get(name) or "").split(",")[0].strip()
        if value:
            return value
    return str(remote or "desconhecido")


def render_login_page(next_path="/", error=None, user=""):
    esc = html.escape
    error_html = (f'<p class="erro" role="alert">{esc(error)}</p>'
                  if error else "")
    return f"""<!doctype html>
<html lang="pt-BR"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Entrar — Robô TikTok</title>
<style>
*{{box-sizing:border-box}}body{{margin:0;min-height:100vh;display:grid;
place-items:center;padding:20px;font-family:system-ui,sans-serif;
color:#f5f3ff;background:radial-gradient(900px 500px at 20% 0%,#312e81,transparent),
radial-gradient(800px 500px at 90% 100%,#831843,transparent),#0b0714}}
.card{{width:min(400px,100%);background:rgba(24,16,43,.92);border:1px solid #4c1d95;
border-radius:20px;padding:28px;box-shadow:0 20px 60px rgba(0,0,0,.5)}}
.logo{{width:56px;height:56px;border-radius:14px;background:#000;display:grid;
place-items:center;font-size:32px;margin-bottom:14px}}
h1{{margin:0 0 6px;font-size:26px}}p.sub{{margin:0 0 20px;color:#c4b5fd}}
label{{display:block;font-weight:600;margin:14px 0 6px}}
input{{width:100%;padding:13px 14px;border-radius:12px;border:1px solid #6d28d9;
background:#150d29;color:#fff;font-size:17px}}
button{{width:100%;margin-top:22px;padding:14px;border:0;border-radius:12px;
font-size:17px;font-weight:700;color:#fff;cursor:pointer;
background:linear-gradient(90deg,#2563eb,#7c3aed,#db2777)}}
.erro{{background:#450a0a;border:1px solid #dc2626;color:#fecaca;
padding:12px;border-radius:12px}}
.dica{{color:#a78bfa;font-size:14px;margin:16px 0 0;text-align:center}}
.dica summary{{cursor:pointer;list-style:none}}
.dica summary::-webkit-details-marker{{display:none}}
.dica summary:hover{{color:#ddd6fe;text-decoration:underline}}
.dica p{{margin:8px 0 0}}
</style></head><body>
<main class="card">
<div class="logo" aria-hidden="true">♪</div>
<h1>Robô TikTok</h1>
<p class="sub">Entre com seu usuário e senha.</p>
{error_html}
<form method="post" action="/entrar">
<input type="hidden" name="next" value="{esc(safe_next(next_path), quote=True)}">
<label for="usuario">Usuário</label>
<input id="usuario" name="usuario" autocomplete="username"
 value="{esc(user, quote=True)}" required autofocus>
<label for="senha">Senha</label>
<input id="senha" name="senha" type="password"
 autocomplete="current-password" required>
<button type="submit">Entrar</button>
</form>
<details class="dica"><summary>Esqueceu sua senha?</summary>
<p>Peça para quem instalou o robô redefinir a senha para você.</p>
</details>
</main></body></html>"""
