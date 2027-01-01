"""Servidor HTTP da ponte (só stdlib).

Rotas:
- GET  /health            -> {"status": "ok"} (para o healthcheck do Docker)
- GET  /                  -> página de status (QR, verificação, contadores, log)
- GET  /login             -> estado do login em JSON (para o Chatwoot)
- GET  /login/screenshot  -> foto do quebra-cabeça (via TikSocket)
- POST /login/email       -> toca na opção "Email" e pede o código por email
- POST /login/code        -> envia o código de verificação ao TikTok
- GET  /login/code-screenshot -> foto da tela do TikTok com o código digitado
- POST /login/tap         -> arrasta no quebra-cabeça (coordenadas 0 a 1)
- POST /login/press       -> clica um botão do TikTok pelo número
  (Email, Next... — sem coordenadas, não erra quando o modal muda de lugar)
- POST /login/qr          -> pede um QR novo
- POST /session/reload    -> recarrega sessao salva (cookie/Bearer, retomada manual)
- GET  /caixinha          -> Caixinha visual (DMs, responder, configurações)
- POST /caixinha/enviar-dm -> responde DM pela mesma fila da ponte
- GET  /caixinha/api/eventos -> pop-ups de DM nova (mesma escuta SSE)
- POST /webhook/chatwoot  -> recebe message_created do Chatwoot
- POST /register-inbox    -> cadastro automático da caixa TikTok Lite
  (o Chatwoot entrega identifier e secret ao criar a caixa)

O webhook é autenticado pela assinatura HMAC do Chatwoot:
  X-Chatwoot-Signature: sha256=<HMAC-SHA256(secret, "<timestamp>.<corpo>")>
  X-Chatwoot-Timestamp: <unix>
com tolerância de 5 minutos para o relógio. Sem assinatura válida, 401.

O painel é protegido por usuário/senha (padrão admin/adminadmin,
trocável na stack/.env e em Configurações): sem login, cai em
/entrar. Token não vai em URL; APIs de máquina aceitam Bearer ou
cookie do login.
"""

import hashlib
import hmac
import html
import json
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlencode, urlparse

from . import panel_auth
from .caixinha import (FAVICON_LINK, PANEL_STYLE, LocalUI,
                       _account_selector_html, _brand_html,
                       _card_head, _empty_html, _robot_button_html,
                       _tabs_html, _top_links_html, _update_banner_html,
                       auth_cookie_headers,
                       auth_cookie_ok, clear_cookie_headers, render_caixinha_page,
                       render_comments_page, render_documentation_page)

_SIGNATURE_TOLERANCE_SECONDS = 300


def verify_signature_reason(secret, timestamp_header, signature_header, body):
    """Motivo seguro (sem segredo/assinatura) da conferência HMAC.

    Caixa API: secret=channel.secret, headers X-Chatwoot-Timestamp e
    X-Chatwoot-Signature=sha256=HMAC_SHA256(secret, "<ts>.<corpo cru>").
    hmac_token é só identidade do contato, não assina webhook.
    """
    if not secret: return "sem_segredo_configurado"
    if not timestamp_header or not signature_header: return "sem_headers_assinatura"
    try: timestamp=int(timestamp_header)
    except (TypeError,ValueError): return "timestamp_invalido"
    if abs(int(time.time())-timestamp)>_SIGNATURE_TOLERANCE_SECONDS:
        return "timestamp_fora_da_tolerancia"
    expected="sha256="+hmac.new(secret.encode(),f"{timestamp}.".encode()+body,hashlib.sha256).hexdigest()
    return "ok" if hmac.compare_digest(expected,signature_header.strip()) else "assinatura_nao_confere"

def verify_signature(secret,timestamp_header,signature_header,body):
    return verify_signature_reason(secret,timestamp_header,signature_header,body)=="ok"


def _esc(value):
    return html.escape(str(value if value is not None else ""))


def _image_content_type(image):
    """Tipo real da foto do quebra-cabeça, ou None se não for imagem.

    Sem isso, uma resposta vazia/HTML do TikSocket era entregue como
    "image/jpeg" e a página mostrava só o ícone de imagem quebrada,
    sem nenhum aviso. PNG também é aceito (o TikSocket pode mudar o
    formato da foto).
    """
    if not image or not isinstance(image, (bytes, bytearray)):
        return None
    data = bytes(image)
    if data.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if data.startswith((b"GIF87a", b"GIF89a")):
        return "image/gif"
    if len(data) >= 12 and data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "image/webp"
    return None


def _coords_validas(coords):
    return all(0.0 <= value <= 1.0 for value in coords)


class BridgeHTTPServer:
    def __init__(self, config, service, account_manager=None):
        self.config = config
        self.service = service
        self.account_manager = account_manager
        self.caixinha_ui = LocalUI(service.tiktok)

    def build_server(self):
        config = self.config
        manager = self.account_manager
        default_service = self.service
        # Multi-contas: `service` é um despachante por requisição —
        # ?conta=<id> (ou cookie ponte_conta) escolhe a conta, e cada
        # conta tem serviço/sessão/caixa/painel separados. Sem conta
        # pedida, é a atual, exatamente como antes. O webhook NÃO usa
        # cookie: ele é roteado pela assinatura da caixa (ver
        # _handle_webhook).
        _local = threading.local()
        _ui_cache = {}
        _ui_lock = threading.Lock()

        def _current():
            return getattr(_local, "service", None) or default_service

        class _ServiceProxy:
            def __getattr__(self, name):
                return getattr(_current(), name)

            def __setattr__(self, name, value):
                setattr(_current(), name, value)

        service = _ServiceProxy()

        def _ui_for(svc):
            key = id(svc)
            with _ui_lock:
                ui = _ui_cache.get(key)
                if ui is None:
                    ui = LocalUI(svc.tiktok)
                    _ui_cache[key] = ui
                return ui

        caixinha_ui = _ui_for(default_service)

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, *args):  # noqa: D102 - silencia o log padrão
                pass

            # -- helpers -------------------------------------------------

            def _send(self, status, body, content_type="text/html; charset=utf-8", headers=None):
                if isinstance(body, str):
                    body = body.encode("utf-8")
                self.send_response(status)
                self.send_header("Content-Type", content_type)
                self.send_header("Content-Length", str(len(body)))
                for name, value in (headers or {}).items():
                    self.send_header(name, value)
                self.end_headers()
                self.wfile.write(body)

            def _send_json(self, status, payload):
                self._send(status, json.dumps(payload), "application/json")

            def _redirect(self, location):
                self.send_response(303)
                self.send_header("Location", location)
                self.send_header("Content-Length", "0")
                self.end_headers()

            def _read_body(self):
                length = int(self.headers.get("Content-Length") or 0)
                return self.rfile.read(length) if length else b""

            def _panel_values(self):
                return {"BRIDGE_PANEL_USER": config.panel_user,
                        "BRIDGE_PANEL_PASSWORD": config.panel_password}

            def _stored_panel(self):
                """Usuário/hash trocados na tela, guardados no robô."""
                try:
                    store = default_service.store
                    return (store.get_state("panel_user") or None,
                            store.get_state("panel_password_hash") or None)
                except Exception:  # noqa: BLE001 - sem banquinho, vale env
                    return None, None

            def _cookie_secret(self):
                _user, stored_hash = self._stored_panel()
                return panel_auth.cookie_secret(
                    self.config_status_token, self._panel_values(),
                    stored_hash)

            def _status_token_ok(self):
                token = self.config_status_token
                if not token:
                    return True
                auth = self.headers.get("Authorization", "").removeprefix("Bearer ").strip()
                if auth and hmac.compare_digest(auth, token):
                    return True
                # Cookie do login usuário/senha (os dois nomes, Domain
                # compartilhado): entrar num subdomínio vale no outro,
                # o QR não pede login de novo ao trocar de endereço.
                return auth_cookie_ok(
                    self.headers.get("Cookie", ""), self._cookie_secret())

            def _send_auth_cookies(self):
                for cookie in auth_cookie_headers(
                        self._cookie_secret(),
                        self.headers.get("Host", ""),
                        self.headers.get("X-Forwarded-Proto", "")):
                    self.send_header("Set-Cookie", cookie)

            def _redirect_login(self, next_path):
                self._redirect("/entrar?" + urlencode(
                    {"next": panel_auth.safe_next(next_path)}))

            def _handle_panel_login_page(self):
                query = parse_qs(urlparse(self.path).query)
                next_path = panel_auth.safe_next(
                    (query.get("next") or ["/"])[0])
                if self._status_token_ok():
                    self._redirect(next_path)
                    return
                _user, stored_hash = self._stored_panel()
                error = (None if stored_hash else
                         panel_auth.password_config_error(
                             self._panel_values()))
                self._send(200, panel_auth.render_login_page(
                    next_path, error=error))

            def _handle_panel_login_submit(self):
                form = parse_qs(
                    self._read_body().decode("utf-8", "replace"))
                next_path = panel_auth.safe_next(
                    (form.get("next") or ["/"])[0])
                user = (form.get("usuario") or [""])[0]
                password = (form.get("senha") or [""])[0]
                key = panel_auth.client_key(
                    self.headers, self.client_address[0])
                wait = panel_auth.LIMITER.retry_after(key)
                if wait:
                    self._send(429, panel_auth.render_login_page(
                        next_path, user=user,
                        error=f"Muitas tentativas erradas. Espere {wait} "
                              "segundos e tente de novo."))
                    return
                stored_user, stored_hash = self._stored_panel()
                if not stored_hash:
                    config_error = panel_auth.password_config_error(
                        self._panel_values())
                    if config_error:
                        self._send(500, panel_auth.render_login_page(
                            next_path, user=user, error=config_error))
                        return
                if not panel_auth.check_credentials(
                        user, password, self._panel_values(),
                        stored_user, stored_hash):
                    panel_auth.LIMITER.record_failure(key)
                    self._send(401, panel_auth.render_login_page(
                        next_path, user=user,
                        error="Usuário ou senha não conferem. Confira "
                              "e tente de novo."))
                    return
                panel_auth.LIMITER.record_success(key)
                self.send_response(303)
                self.send_header("Location", next_path)
                self._send_auth_cookies()
                self.send_header("Content-Length", "0")
                self.end_headers()

            def _handle_panel_logout(self):
                self.send_response(303)
                self.send_header("Location", "/entrar")
                for cookie in clear_cookie_headers(
                        self.headers.get("Host", ""),
                        self.headers.get("X-Forwarded-Proto", "")):
                    self.send_header("Set-Cookie", cookie)
                self.send_header("Content-Length", "0")
                self.end_headers()

            def _handle_panel_password(self):
                """Trocar usuário/senha pelo bonequinho de usuário no topo.

                Vale na hora, sem mexer na stack: hash guardado no
                banquinho do robô, cookies antigos derrubados e o
                desta tela já reemitido. O token de máquina
                (BRIDGE_STATUS_TOKEN, usado pelo ATTO) NÃO muda aqui:
                trocar ele sozinho quebraria a conexão com o ATTO.
                """
                if not self._caixinha_auth_or_401():
                    return
                form = parse_qs(
                    self._read_body().decode("utf-8", "replace"),
                    keep_blank_values=True)
                # Senha mora no bonequinho do topo: volta para a
                # tela onde a pessoa estava (só caminho interno).
                voltar = panel_auth.safe_next(
                    (form.get("voltar") or ["/"])[0])
                current = (form.get("senha_atual") or [""])[0]
                new_user = (form.get("novo_usuario") or [""])[0].strip()
                new_password = (form.get("nova_senha") or [""])[0]
                confirm = (form.get("confirmar_senha") or [""])[0]
                stored_user, stored_hash = self._stored_panel()
                effective_user = stored_user or panel_auth.panel_user(
                    self._panel_values())
                if not panel_auth.check_credentials(
                        effective_user, current, self._panel_values(),
                        stored_user, stored_hash):
                    self._redirect(voltar + ("&" if "?" in voltar else "?") + urlencode(
                        {"erro": "Senha atual não confere; nada foi "
                                 "trocado."}))
                    return
                new_user = new_user or effective_user
                if new_password != confirm:
                    self._redirect(voltar + ("&" if "?" in voltar else "?") + urlencode(
                        {"erro": "A nova senha e a confirmação não são "
                                 "iguais; nada foi trocado."}))
                    return
                error = panel_auth.validate_new_password(
                    new_user, new_password)
                if error:
                    self._redirect(voltar + ("&" if "?" in voltar else "?") + urlencode(
                        {"erro": error + " Nada foi trocado."}))
                    return
                store = default_service.store
                store.set_state("panel_user", new_user)
                store.set_state(
                    "panel_password_hash",
                    panel_auth.hash_password(new_password))
                self.send_response(303)
                self.send_header("Location", voltar + ("&" if "?" in voltar else "?") + urlencode(
                    {"aviso": "Senha do painel trocada e já valendo. "
                              "Outros aparelhos vão pedir login de novo."}))
                self._send_auth_cookies()
                self.send_header("Content-Length", "0")
                self.end_headers()

            def _token_suffix(self):
                # Token nunca mais em link/formulario: cookie HttpOnly.
                return ""

            def _select_account(self):
                """Escolhe a conta desta requisição (?conta= ou cookie).

                Devolve o id pedido na URL (para gravar o cookie), ou
                None. Conta desconhecida/preparada cai na atual.
                """
                _local.service = default_service
                if manager is None:
                    return None
                query = parse_qs(urlparse(self.path).query)
                asked = (query.get("conta") or [None])[0]
                chosen = asked
                if chosen is None:
                    for part in (self.headers.get("Cookie") or "").split(";"):
                        name, _, value = part.strip().partition("=")
                        if name == "ponte_conta":
                            chosen = value
                if chosen is not None:
                    _local.service = manager.get(chosen)
                return asked

            def _account_cookie(self, asked):
                if asked is None or manager is None:
                    return {}
                return {"Set-Cookie":
                        f"ponte_conta={_current().account_id}; Path=/; "
                        "HttpOnly; SameSite=Strict; Max-Age=28800"}

            def _ui(self):
                return _ui_for(_current())

            # -- rotas ---------------------------------------------------

            def do_GET(self):
                self._asked_conta = self._select_account()
                parsed = urlparse(self.path)
                if parsed.path == "/entrar":
                    self._handle_panel_login_page()
                    return
                if parsed.path == "/health":
                    self._send_json(200, {"status": "ok"})
                    return
                if parsed.path == "/login":
                    self._handle_login_state()
                    return
                if parsed.path == "/login/screenshot":
                    self._handle_screenshot()
                    return
                if parsed.path == "/login/code-screenshot":
                    self._handle_code_screenshot()
                    return
                if parsed.path == "/":
                    self._handle_status_page()
                    return
                if parsed.path in ("/caixinha", "/caixinha/"):
                    self._handle_caixinha_page()
                    return
                if parsed.path == "/caixinha/documentacao":
                    self._handle_documentation_page()
                    return
                if parsed.path == "/caixinha/comentarios":
                    self._handle_caixinha_comments()
                    return
                if parsed.path == "/caixinha/api/eventos":
                    self._handle_caixinha_events()
                    return
                self._send_json(404, {"error": "not_found"})

            def do_POST(self):
                self._asked_conta = self._select_account()
                parsed = urlparse(self.path)
                if parsed.path == "/entrar":
                    self._handle_panel_login_submit()
                    return
                if parsed.path == "/sair":
                    self._handle_panel_logout()
                    return
                if parsed.path == "/caixinha/senha-painel":
                    self._handle_panel_password()
                    return
                if parsed.path == "/webhook/chatwoot":
                    self._handle_webhook()
                    return
                if parsed.path == "/register-inbox":
                    self._handle_register_inbox()
                    return
                if parsed.path == "/session/reload":
                    self._handle_session_reload()
                    return
                if parsed.path == "/robo":
                    self._handle_robo()
                    return
                if parsed.path == "/leituras-pesadas":
                    self._handle_heavy_reads()
                    return
                if parsed.path == "/atualizar":
                    self._handle_atualizar()
                    return
                if parsed.path in ("/login/code", "/login/tap", "/login/press", "/login/qr", "/login/email", "/login/delete-session"):
                    self._handle_login_action(parsed.path)
                    return
                if parsed.path == "/caixinha/enviar-dm":
                    self._handle_caixinha_send(form=True)
                    return
                if parsed.path == "/caixinha/api/enviar-dm":
                    self._handle_caixinha_send(form=False)
                    return
                if parsed.path == "/caixinha/configuracoes":
                    self._handle_caixinha_settings()
                    return
                if parsed.path == "/caixinha/contas":
                    self._handle_create_account()
                    return
                if parsed.path == "/caixinha/responder-comentario":
                    self._handle_caixinha_reply_comment()
                    return
                if parsed.path == "/caixinha/responder-aguardando-comentarios":
                    self._handle_caixinha_comment_backlog()
                    return
                if parsed.path == "/caixinha/comentarios-so-daqui-pra-frente":
                    self._handle_caixinha_comment_dismiss()
                    return
                if parsed.path == "/caixinha/comentarios-automacao":
                    self._handle_caixinha_comment_automation()
                    return
                if parsed.path == "/caixinha/comentarios-atto":
                    self._handle_caixinha_comment_atto()
                    return
                if parsed.path == "/caixinha/comentarios-retomar":
                    self._handle_caixinha_comment_resume()
                    return
                if parsed.path == "/caixinha/curtir-comentario":
                    self._handle_caixinha_comment_like()
                    return
                if parsed.path == "/caixinha/comentarios-ia":
                    self._handle_caixinha_comment_ai()
                    return
                if parsed.path == "/caixinha/chamar-dm-comentario":
                    self._handle_caixinha_comment_call_dm()
                    return
                if parsed.path == "/caixinha/responder-chamar-curtir":
                    self._handle_caixinha_comment_combined()
                    return
                if parsed.path == "/atto/comment-action":
                    self._handle_atto_comment_action()
                    return
                self._send_json(404, {"error": "not_found"})

            # -- página de status ----------------------------------------

            def _handle_session_reload(self):
                """POST /session/reload: recarrega sessao do login manual.

                Autenticado por cookie/Bearer (nunca token na URL). E
                retomada manual explicita; nao marca conectado sem
                leitura autenticada (trava de status).
                """
                if not self._status_token_ok():
                    self._send_json(401, {"error": "unauthorized"})
                    return
                try:
                    result = service.reload_session(manual=True)
                except Exception as exc:  # noqa: BLE001
                    self._send_json(502, {"error": str(exc)[:200]})
                    return
                self._send_json(200 if result.get("probe_ok") else 409, result)

            def _handle_robo(self):
                """POST /robo: botão ligar/desligar do painel.

                Desligar não faz logout nem apaga sessão/volume: só para
                escuta/varredura/automática/envios. Ligar retoma com a
                sessão guardada e sincroniza o que chegou.
                """
                if not self._caixinha_auth_or_401():
                    return
                form = parse_qs(self._read_body().decode("utf-8", "replace"))
                enabled = (form.get("enabled") or [""])[0] == "1"
                voltar = (form.get("voltar") or ["/"])[0]
                if voltar != "/" and not voltar.startswith("/caixinha"):
                    voltar = "/"
                service.set_robot_enabled(enabled)
                aviso = ("Robô ligado: retomando com a sessão guardada."
                         if enabled else
                         "Robô desligado: sessão guardada, nada foi apagado.")
                sep = "&" if "?" in voltar else "?"
                self._redirect(voltar + sep + urlencode({"aviso": aviso}))

            def _handle_heavy_reads(self):
                """POST /leituras-pesadas: modo leve do painel.

                Pausar não desliga o robô nem as DMs: só para em
                fundo comentários/visto/solicitações. Ligar retoma
                espaçado (comentários 1x/hora).
                """
                if not self._caixinha_auth_or_401():
                    return
                form = parse_qs(self._read_body().decode("utf-8", "replace"))
                enabled = (form.get("enabled") or [""])[0] == "1"
                voltar = (form.get("voltar") or ["/"])[0]
                if voltar != "/" and not voltar.startswith("/caixinha"):
                    voltar = "/"
                service.set_heavy_reads_enabled(enabled)
                aviso = ("Leituras pesadas ligadas, bem espaçadas."
                         if enabled else
                         "Modo leve: leituras pesadas pausadas; DMs normais.")
                sep = "&" if "?" in voltar else "?"
                self._redirect(voltar + sep + urlencode({"aviso": aviso}))

            def _handle_atualizar(self):
                """POST /atualizar: botão Atualizar versão do painel.

                A ponte não tem acesso ao Docker: pede ao serviço
                atualizador (rede interna, token próprio), que baixa
                a imagem nova do repositório e recria robô+ponte
                preservando .env, volumes e sessão. Falha volta
                visível no banner, nunca só botão girando.
                """
                if not self._caixinha_auth_or_401():
                    return
                from . import updater as _updater
                form = parse_qs(self._read_body().decode("utf-8", "replace"))
                voltar = (form.get("voltar") or ["/"])[0]
                if voltar != "/" and not voltar.startswith("/caixinha"):
                    voltar = "/"
                try:
                    _updater.start_update()
                    query = {"aviso": "Atualização iniciada: buscando "
                                      "a versão nova no repositório…"}
                except _updater.UpdateError as exc:
                    query = {"erro": f"Não consegui atualizar: {exc}"}
                sep = "&" if "?" in voltar else "?"
                self._redirect(voltar + sep + urlencode(query))

            def _handle_status_page(self):
                query = parse_qs(urlparse(self.path).query)
                if not self._status_token_ok():
                    # Sem login (ou link antigo com token, ignorado):
                    # tela de usuário/senha, voltando para cá depois.
                    self._redirect_login(self.path)
                    return
                view = service.login_display()
                notice = None
                if (query.get("code_sent") or [""])[0] == "1":
                    # Só o fato do envio volta na URL — nunca o código.
                    notice = (
                        "✓ Código enviado. Aguarde a confirmação do TikTok "
                        "e atualize a página se o estado não mudar."
                    )
                elif (query.get("aviso") or [""])[0]:
                    notice = (query.get("aviso") or [""])[0][:300]
                elif (query.get("erro") or [""])[0]:
                    notice = "⚠ " + (query.get("erro") or [""])[0][:300]
                elif (query.get("puzzle_sent") or [""])[0] == "1":
                    notice = (
                        "✓ Arraste do quebra-cabeça enviado. Aguarde a "
                        "confirmação do TikTok e atualize a página se o "
                        "estado não mudar."
                    )
                self._send(
                    200,
                    render_status_page(
                        _current(), view,
                        (f"?conta={_current().account_id}"
                         if manager and _current() is not default_service
                         else self._token_suffix()),
                        notice=notice,
                        lista=(query.get("lista") or [""])[0],
                        filtro=(query.get("filtro") or ["todas"])[0],
                        eventos=(query.get("eventos") or ["10"])[0],
                        accounts=(manager.accounts() if manager else []),
                        account_id=getattr(_current(), "account_id", None),
                    ),
                    headers=self._account_cookie(
                        getattr(self, "_asked_conta", None)),
                )

            def _handle_login_state(self):
                """GET /login: estado do login em JSON, para o Chatwoot
                mostrar o QR e a verificação dentro dele, sem abrir a
                página de status. Mesmo token da página de status."""
                if not self._status_token_ok():
                    self._send_json(401, {"error": "unauthorized"})
                    return
                view = service.login_display()
                if not isinstance(view, dict):
                    view = {"error": "resposta inesperada do TikSocket"}
                prompt = view.get("prompt") or {}
                # O TikSocket nem sempre marca needs_code quando a
                # verificação é por código (ex.: código de 6 dígitos por
                # e-mail): em estado "verify" o código é o caminho real,
                # então o flag é derivado aqui para o Chatwoot (e a
                # página) mostrarem o campo sempre.
                if (view.get("state") or "") in ("verify", "verificacao"):
                    prompt = dict(prompt)
                    prompt["needs_code"] = True
                payload = {
                    "state": view.get("state") or "",
                    "status": view.get("status") or "",
                    "profile": view.get("profile") or {},
                    "qr": view.get("qr") or {},
                    "prompt": prompt,
                    # True enquanto um envio de código está em andamento
                    # no robô: quem consulta sabe que é para aguardar,
                    # não clicar de novo.
                    "busy": bool(view.get("busy")),
                    # Status real: Conectado só após leitura autenticada
                    # recente; open sozinho não é conectado.
                    "guard_status": view.get("guard_status")
                    or service.guard.status_text(),
                    "guard_connected": bool(
                        view.get("guard_connected", service.guard.is_connected())
                    ),
                    "guard_stopped": bool(
                        view.get("guard_stopped", not service.guard.allow_query())
                    ),
                    "robot_enabled": service.robot_enabled(),
                }
                if view.get("error"):
                    payload["error"] = view.get("error")
                self._send_json(200, payload)

            def _handle_screenshot(self):
                if not self._status_token_ok():
                    self._send_json(401, {"error": "unauthorized"})
                    return
                # O TikSocket às vezes devolve 500 transitório ("Server got
                # itself in trouble") e a imagem do quebra-cabeça não
                # carrega: tenta de novo UMA vez após ~1 s antes de
                # desistir.
                last_exc = None
                for attempt in range(2):
                    try:
                        image = service.tiktok.puzzle_screenshot()
                        content_type = _image_content_type(image)
                        if content_type is None:
                            raise ValueError("foto do quebra-cabeça vazia ou inválida")
                    except Exception as exc:  # noqa: BLE001
                        last_exc = exc
                        if attempt == 0:
                            time.sleep(1)
                        continue
                    self._send(
                        200,
                        image,
                        content_type,
                        headers={"Cache-Control": "no-store"},
                    )
                    return
                self._send_json(
                    502, {"error": f"screenshot_unavailable: {last_exc}"}
                )

            def _handle_code_screenshot(self):
                """Foto da tela do TikTok com o código digitado (prova
                visual do envio). Só em memória na ponte, com token e
                sem cache; o código nunca vai para log."""
                if not self._status_token_ok():
                    self._send_json(401, {"error": "unauthorized"})
                    return
                image = service.code_screenshot_image()
                if not image:
                    self._send_json(404, {"error": "no_code_screenshot"})
                    return
                self._send(
                    200,
                    image,
                    _image_content_type(image) or "image/jpeg",
                    headers={"Cache-Control": "no-store"},
                )

            @staticmethod
            def _parse_tap_json(payload):
                """Lê as coordenadas do corpo JSON de /login/tap.

                Devolve (x, y) ou (x, y, x2, y2); None quando algum número
                é inválido. x/y ausentes valem 0.5, como no formulário;
                x2 ausente (ou null) significa um toque só.
                """

                def _num(value, default=None):
                    if value is None:
                        return default
                    if isinstance(value, bool):
                        return None
                    try:
                        return float(value)
                    except (TypeError, ValueError):
                        return None

                x = _num(payload.get("x"), 0.5)
                y = _num(payload.get("y"), 0.5)
                if x is None or y is None:
                    return None
                if payload.get("x2") is not None:
                    x2 = _num(payload.get("x2"))
                    y2 = _num(payload.get("y2"), 0.5)
                    if x2 is None or y2 is None:
                        return None
                    return (x, y, x2, y2)
                return (x, y)

            def _handle_login_action(self, path):
                if not self._status_token_ok():
                    self._send_json(401, {"error": "unauthorized"})
                    return
                if not service.robot_enabled():
                    self._send_json(409, {
                        "error": "robô desligado no painel; toque em "
                                 "Ligar robô primeiro (a sessão continua "
                                 "guardada)"})
                    return
                body = self._read_body()
                content_type = (self.headers.get("Content-Type") or "").lower()
                if "application/json" in content_type:
                    # Modo JSON (Chatwoot): responde JSON, sem redirect.
                    try:
                        payload = json.loads(body) if body else {}
                    except ValueError:
                        self._send_json(400, {"error": "invalid_json"})
                        return
                    if not isinstance(payload, dict):
                        self._send_json(400, {"error": "invalid_json"})
                        return
                    result = None
                    try:
                        if path == "/login/code":
                            code = str(payload.get("code") or "").strip()
                            if not code:
                                self._send_json(400, {"error": "missing_code"})
                                return
                            result = service.submit_code(code)
                        elif path == "/login/tap":
                            coords = self._parse_tap_json(payload)
                            if coords is None or not _coords_validas(coords):
                                self._send_json(400, {"error": "invalid_numbers"})
                                return
                            service.tiktok.tap(*coords)
                        elif path == "/login/press":
                            try:
                                index = int(payload.get("index"))
                            except (TypeError, ValueError):
                                self._send_json(400, {"error": "invalid_index"})
                                return
                            service.tiktok.press(index)
                        elif path == "/login/qr":
                            service.request_new_qr()
                        elif path == "/login/delete-session":
                            if str(payload.get("confirm") or "") != "1":
                                self._send_json(400, {"error":
                                    "confirme a exclusão da sessão primeiro"})
                                return
                            result = service.delete_session_and_new_qr()
                        elif path == "/login/email":
                            service.tap_email_option()
                    except Exception as exc:  # noqa: BLE001
                        self._send_json(502, {"error": str(exc)})
                        return
                    payload_out = {"ok": True}
                    if isinstance(result, dict):
                        payload_out.update(result)
                    self._send_json(200, payload_out)
                    return
                # Modo formulário (página de status): comportamento antigo.
                form = parse_qs(body.decode("utf-8", "replace"))
                try:
                    if path == "/login/code":
                        code = (form.get("code") or [""])[0].strip()
                        if not code:
                            self._send(
                                400,
                                "<h1>Faltou o código</h1>"
                                "<p>Digite o código recebido e envie de novo.</p>"
                                f'<p><a href="/{self._token_suffix()}">Voltar</a></p>',
                            )
                            return
                        service.submit_code(code)
                    elif path == "/login/tap":
                        x = float((form.get("x") or ["0.5"])[0])
                        y = float((form.get("y") or ["0.5"])[0])
                        x2_raw = (form.get("x2") or [""])[0]
                        y2_raw = (form.get("y2") or [""])[0]
                        coords = (
                            (x, y, float(x2_raw), float(y2_raw or "0.5"))
                            if x2_raw
                            else (x, y)
                        )
                        if not _coords_validas(coords):
                            self._send(
                                400,
                                "<h1>✗ Posição inválida</h1>"
                                "<p>As coordenadas vão de 0 a 1. "
                                "Arraste na imagem e tente de novo.</p>"
                                f'<p><a href="/{self._token_suffix()}">Voltar</a></p>',
                            )
                            return
                        service.tiktok.tap(*coords)
                    elif path == "/login/press":
                        service.tiktok.press(int((form.get("index") or ["0"])[0]))
                    elif path == "/login/qr":
                        service.request_new_qr()
                    elif path == "/login/delete-session":
                        if (form.get("confirm") or [""])[0] != "1":
                            raise ValueError(
                                "confirme a exclusão da sessão primeiro")
                        service.delete_session_and_new_qr()
                    elif path == "/login/email":
                        service.tap_email_option()
                except Exception as exc:  # noqa: BLE001
                    if path in ("/login/email", "/login/press", "/login/qr", "/login/delete-session"):
                        # Erro volta para o painel, visível, sem página
                        # morta: ela vê que o clique não foi aceito.
                        suffix = self._token_suffix()
                        separator = "&" if suffix else "?"
                        self._redirect(
                            f"/{suffix}{separator}"
                            + urlencode({"erro": str(exc)[:300]}))
                        return
                    self._send(
                        502,
                        "<h1>✗ Não deu certo</h1>"
                        f"<p>{_esc(exc)}</p>"
                        "<p>Confira e tente de novo.</p>"
                        f'<p><a href="/{self._token_suffix()}">Voltar</a></p>',
                    )
                    return
                if path in ("/login/qr", "/login/delete-session"):
                    suffix = self._token_suffix()
                    separator = "&" if suffix else "?"
                    aviso = ("Sessão excluída. QR novo pedido — se ele não "
                             "aparecer, o TikTok ainda pode estar no "
                             "limite; espere e toque em Pedir novo QR."
                             if path == "/login/delete-session" else
                             "QR novo pedido — aguarde alguns segundos; "
                             "se não aparecer, espere o limite do TikTok "
                             "liberar e toque de novo.")
                    self._redirect(
                        f"/{suffix}{separator}" + urlencode({"aviso": aviso}))
                    return
                if path == "/login/email":
                    suffix = self._token_suffix()
                    separator = "&" if suffix else "?"
                    self._redirect(
                        f"/{suffix}{separator}" + urlencode({"aviso":
                            "Pedido de código por email enviado ao robô. "
                            "Se o TikTok aceitar, o código chega no email; "
                            "o estado abaixo muda para aguardando código."}))
                    return
                if path in ("/login/code", "/login/tap"):
                    suffix = self._token_suffix()
                    separator = "&" if suffix else "?"
                    flag = "code_sent=1" if path == "/login/code" else "puzzle_sent=1"
                    self._redirect(f"/{suffix}{separator}{flag}")
                    return
                self._redirect("/" + self._token_suffix())

            # -- Caixinha visual unificada --------------------------------

            def _caixinha_auth_or_401(self, api=False):
                """Login usuário/senha (cookie) ou Bearer de máquina.

                Página (GET) sem login cai na tela /entrar voltando
                para cá; ação/API sem login responde 401 visível.
                Token na URL não entra mais: é ignorado.
                """
                if self._status_token_ok():
                    return True
                if api or self.command != "GET":
                    if api:
                        self._send_json(
                            401, {"ok": False, "erro": "não autorizado"})
                    else:
                        self._send(
                            401,
                            "<h1>Não autorizado</h1>"
                            "<p>Entre no painel com usuário e senha.</p>",
                        )
                else:
                    self._redirect_login(self.path)
                return False

            def _handle_caixinha_page(self):
                if not self._caixinha_auth_or_401():
                    return
                params = parse_qs(urlparse(self.path).query)
                try:
                    page = render_caixinha_page(params, _current(), self._ui())
                except Exception as exc:  # noqa: BLE001 - falha visível
                    self._send(500, f"<h1>Erro na Caixinha</h1><pre>{_esc(exc)}</pre>")
                    return
                self._send(200, page, headers=self._account_cookie(
                    getattr(self, "_asked_conta", None)))

            def _handle_documentation_page(self):
                if not self._caixinha_auth_or_401():
                    return
                query = parse_qs(urlparse(self.path).query)
                self._send(200, render_documentation_page(
                    _current(),
                    aviso=(query.get("aviso") or [""])[0][:300],
                    erro=(query.get("erro") or [""])[0][:300]))

            def _handle_create_account(self):
                """Adicionar conta no mesmo robô/painel.

                Com identificador+segredo da caixa dela no ATTO, a
                conta nasce ATIVA: serviço/sessão/caixa próprios sobem
                na hora e o painel dela abre em ?conta=<id> para ler o
                QR dela. Sem os dois, nasce preparada e desligada,
                como antes. A conta atual nunca é tocada.
                """
                if not self._caixinha_auth_or_401():
                    return
                form = parse_qs(
                    self._read_body().decode("utf-8", "replace"),
                    keep_blank_values=True)
                name = (form.get("account_name") or [""])[0]
                username = (form.get("account_username") or [""])[0]
                identifier = (form.get("account_inbox_identifier")
                              or [""])[0].strip()
                secret = (form.get("account_webhook_secret")
                          or [""])[0].strip()
                try:
                    if identifier and secret:
                        if manager is None:
                            raise ValueError(
                                "multi-contas não está ligado nesta "
                                "ponte; conta não foi criada")
                        account = manager.add_account(
                            name, username,
                            inbox_identifier=identifier,
                            webhook_secret=secret)
                        self._redirect("/caixinha/?" + urlencode({
                            "aba": "configuracoes",
                            "conta": account["id"],
                            "aviso": (
                                f"Conta {account['name']} adicionada e "
                                "ativa, com sessão e caixa próprias. "
                                "Abra a aba Principal dela para ler o "
                                "QR; a conta atual segue igual.")}))
                        return
                    if identifier or secret:
                        raise ValueError(
                            "cole os dois: identificador da caixa dela "
                            "e segredo do webhook dela — ou deixe os "
                            "dois vazios para só preparar a conta")
                    if manager is not None:
                        manager._check_limit()
                    account = default_service.create_prepared_account(
                        name, username)
                except ValueError as exc:
                    self._redirect("/caixinha/?" + urlencode(
                        {"aba": "configuracoes", "erro": str(exc)}))
                    return
                self._redirect("/caixinha/?" + urlencode({
                    "aba": "configuracoes",
                    "aviso": (
                        f"Conta {account['name']} preparada e desligada: "
                        "nada foi logado e a conta atual segue igual.")}))

            def _handle_caixinha_comments(self):
                if not self._caixinha_auth_or_401():
                    return
                # Sempre viva para leitura, automática ligada ou não.
                params = parse_qs(urlparse(self.path).query)
                try:
                    page = render_comments_page(params, _current(), self._ui())
                except Exception as exc:  # noqa: BLE001
                    self._send(500, f"<h1>Erro</h1><pre>{_esc(exc)}</pre>")
                    return
                self._send(200, page)

            def _handle_caixinha_events(self):
                if not self._caixinha_auth_or_401(api=True):
                    return
                params = parse_qs(urlparse(self.path).query)
                raw = (params.get("since") or [""])[0]
                try:
                    since = int(raw) if raw != "" else None
                except ValueError:
                    since = None
                seq, eventos = service.caixinha_events(since)
                self._send(
                    200,
                    json.dumps({"seq": seq, "eventos": eventos}, ensure_ascii=False),
                    "application/json; charset=utf-8",
                    headers={"Cache-Control": "no-store"},
                )

            def _handle_caixinha_send(self, form):
                if not self._caixinha_auth_or_401(api=not form):
                    return
                body = self._read_body()
                if form:
                    data = parse_qs(body.decode("utf-8", "replace"))
                    chat_id = (data.get("chat_id") or [""])[0]
                    text = (data.get("text") or [""])[0]
                    client_id = (data.get("client_id") or [""])[0]
                else:
                    try:
                        payload = json.loads(body or b"{}")
                    except ValueError:
                        payload = {}
                    if not isinstance(payload, dict):
                        payload = {}
                    chat_id = payload.get("chat_id") or ""
                    text = payload.get("text") or ""
                    client_id = payload.get("client_id") or ""
                result = service.send_dm_from_caixinha(chat_id, text, client_id)
                if not form:
                    self._send_json(200 if result.get("ok") else 502, result)
                    return
                query = {}
                if chat_id:
                    query["chat"] = str(chat_id)
                if result.get("ok"):
                    query["aviso"] = "DM enviada"
                else:
                    query["erro"] = f"Não consegui enviar a DM: {result.get('erro')}"
                self._redirect("/caixinha/?" + urlencode(query))

            def _handle_caixinha_settings(self):
                if not self._caixinha_auth_or_401():
                    return
                # keep_blank_values: apagar um campo na tela apaga de
                # verdade (exemplo não ressuscita nem valor antigo fica).
                form = parse_qs(
                    self._read_body().decode("utf-8", "replace"),
                    keep_blank_values=True)
                try:
                    service.update_caixinha_settings(
                        enter_to_send=(form.get("enter_to_send") or [""])[0] == "1",
                        auto_enabled=(form.get("auto_message_enabled") or [""])[0] == "1",
                        auto_text=(form.get("auto_message_text") or [""])[0],
                        auto_delay_minutes=(form.get("auto_message_delay_minutes") or [None])[0],
                        auto_cooldown_minutes=(form.get("auto_message_cooldown_minutes") or [None])[0],
                        auto_mode=(form.get("auto_message_mode") or [None])[0],
                        comment_auto_enabled=(form.get("comment_auto_enabled") or [""])[0] == "1",
                        comment_auto_keywords=(form.get("comment_auto_keywords") or [None])[0],
                        comment_auto_text=(form.get("comment_auto_text") or [None])[0],
                        comment_auto_mode=(form.get("comment_auto_mode") or [None])[0],
                        comment_dm_text=(form.get("comment_dm_text") or [None])[0],
                        comment_dm_notice_text=(form.get("comment_dm_notice_text") or [None])[0],
                        comment_dm_fallback=(form.get("comment_dm_fallback") or [None])[0],
                        comment_like_enabled=(form.get("comment_like_enabled") or [""])[0] == "1",
                        comment_auto_period_days=(form.get("comment_auto_period_days") or [None])[0],
                        comment_atto_filter=(form.get("comment_atto_filter") or [None])[0],
                        accept_message_requests=(form.get("accept_message_requests") or [""])[0] == "1",
                        auto_trigger_type=(form.get("auto_trigger_type") or [None])[0],
                        auto_trigger_keywords=(form.get("auto_trigger_keywords") or [None])[0],
                        auto_trigger_regex=(form.get("auto_trigger_regex") or [None])[0],
                        comment_trigger_type=(form.get("comment_trigger_type") or [None])[0],
                        comment_trigger_regex=(form.get("comment_trigger_regex") or [None])[0],
                        auto_expire_minutes=(form.get("auto_expire_minutes") or [None])[0],
                        auto_debounce_seconds=(form.get("auto_debounce_seconds") or [None])[0],
                        auto_typing_delay_ms=(form.get("auto_typing_delay_ms") or [None])[0],
                        auto_unknown_text=(form.get("auto_unknown_text") or [None])[0],
                        auto_finish_keywords=(form.get("auto_finish_keywords") or [None])[0],
                        auto_listening_from_me=(form.get("auto_listening_from_me") or [""])[0] == "1",
                        auto_stop_bot_from_me=(form.get("auto_stop_bot_from_me") or [""])[0] == "1",
                        auto_keep_open=(form.get("auto_keep_open") or [""])[0] == "1",
                        auto_ignore_list=(form.get("auto_ignore_list") or [None])[0],
                        comment_ai_provider=(form.get("comment_ai_provider") or [None])[0],
                        comment_ai_model=(form.get("comment_ai_model") or [None])[0],
                        comment_ai_base_url=(form.get("comment_ai_base_url") or [None])[0],
                        comment_ai_api_key=(form.get("comment_ai_api_key") or [None])[0],
                        comment_ai_remove_key=(form.get("comment_ai_remove_key") or [""])[0] == "1",
                        comment_macro_enabled=(form.get("comment_macro_enabled") or [""])[0] == "1",
                        comment_macro_reply=(form.get("comment_macro_reply") or [""])[0] == "1",
                        comment_macro_dm=(form.get("comment_macro_dm") or [""])[0] == "1",
                        comment_macro_like=(form.get("comment_macro_like") or [""])[0] == "1",
                        comment_macro_limit=(form.get("comment_macro_limit") or [None])[0],
                        comment_macro_pause_seconds=(form.get("comment_macro_pause_seconds") or [None])[0],
                        comment_action_source=(form.get("comment_action_source") or [None])[0],
                    )
                except ValueError as exc:
                    self._redirect("/caixinha?" + urlencode(
                        {"aba": "fluxo", "erro": str(exc)}))
                    return
                query = {"aba": "fluxo",
                         "aviso": "Fluxo/automação salvo"}
                conta = (parse_qs(urlparse(self.path).query)
                         .get("conta") or [None])[0]
                if conta:
                    query["conta"] = conta
                self._redirect("/caixinha?" + urlencode(query))

            def _handle_caixinha_reply_comment(self):
                if not self._caixinha_auth_or_401():
                    return
                form = parse_qs(self._read_body().decode("utf-8", "replace"))
                posts_limit = (form.get("posts") or ["3"])[0]
                filtro = (form.get("filtro") or ["todos"])[0]
                conta = (parse_qs(urlparse(self.path).query)
                         .get("conta") or [None])[0]
                back = {"aba": "comentarios", "posts": posts_limit,
                        "filtro": filtro}
                if conta:
                    back["conta"] = conta
                if not service.robot_enabled():
                    self._redirect("/caixinha?" + urlencode({
                        **back,
                        "erro": "Robô desligado no painel; toque em "
                                "Ligar robô para responder."}))
                    return
                query = dict(back)
                try:
                    service.reply_comment_manual(
                        (form.get("post_id") or [""])[0].strip(),
                        (form.get("comment_id") or [""])[0].strip(),
                        (form.get("text") or [""])[0].strip(),
                        author=(form.get("author") or [""])[0].strip(),
                        nickname=(form.get("nickname") or [""])[0].strip(),
                        comment_text=(form.get("comment_text") or [""])[0],
                        caption=(form.get("caption") or [""])[0],
                        post_url=(form.get("post_url") or [""])[0])
                    query["aviso"] = (
                        "Resposta de comentário enviada e marcada como "
                        "já respondido")
                except Exception as exc:  # noqa: BLE001 - falha visível
                    service.counters["erro"] += 1
                    service.last_error = str(exc)
                    service._guard_logged_out(exc, "caixinha-comentario")
                    query["erro"] = (
                        "Não consegui responder o comentário: "
                        f"{service._friendly_error(exc)}")
                self._redirect("/caixinha?" + urlencode(query))

            def _handle_caixinha_comment_backlog(self):
                if not self._caixinha_auth_or_401():
                    return
                form = parse_qs(self._read_body().decode("utf-8", "replace"))
                conta = (parse_qs(urlparse(self.path).query)
                         .get("conta") or [None])[0]
                back = {"aba": "comentarios", "filtro": "aguardando"}
                if conta:
                    back["conta"] = conta
                if not service.robot_enabled():
                    self._redirect("/caixinha?" + urlencode({
                        **back, "erro": "Robô desligado no painel; "
                        "toque em Ligar robô para responder."}))
                    return
                try:
                    limit = int((form.get("limit") or ["10"])[0])
                except ValueError:
                    limit = 10
                result = service.respond_comment_backlog(limit=limit)
                back["aviso"] = (
                    f"Rodada do backlog: {result['sent']} respondido(s), "
                    f"{result['failed']} falha(s), "
                    f"{result['skipped']} pulado(s) de "
                    f"{result['total']} aguardando no período")
                self._redirect("/caixinha?" + urlencode(back))

            def _handle_caixinha_comment_dismiss(self):
                if not self._caixinha_auth_or_401():
                    return
                self._read_body()
                conta = (parse_qs(urlparse(self.path).query)
                         .get("conta") or [None])[0]
                back = {"aba": "comentarios", "filtro": "todos"}
                if conta:
                    back["conta"] = conta
                count = service.dismiss_comment_backlog()
                back["aviso"] = (
                    f"{count} aguardando deixado(s) para trás: "
                    "só daqui para frente")
                self._redirect("/caixinha?" + urlencode(back))

            def _handle_caixinha_comment_automation(self):
                if not self._caixinha_auth_or_401():
                    return
                form = parse_qs(self._read_body().decode("utf-8", "replace"))
                conta = (parse_qs(urlparse(self.path).query)
                         .get("conta") or [None])[0]
                back = {"aba": "comentarios", "filtro": "todos"}
                if conta:
                    back["conta"] = conta
                enabled = (form.get("comment_auto_enabled")
                           or [""])[0] == "1"
                period = (form.get("comment_auto_period_days")
                          or [None])[0]
                try:
                    service.set_comment_automation(enabled, period)
                except ValueError as exc:
                    back["erro"] = str(exc)
                else:
                    back["aviso"] = (
                        "Respostas automáticas de comentários ligadas; "
                        "lendo os comentários em segundo plano"
                        if enabled else
                        "Respostas automáticas de comentários "
                        "desligadas; a aba continua mostrando chegando")
                self._redirect("/caixinha?" + urlencode(back))

            def _handle_caixinha_comment_atto(self):
                if not self._caixinha_auth_or_401():
                    return
                form = parse_qs(self._read_body().decode("utf-8", "replace"))
                conta = (parse_qs(urlparse(self.path).query)
                         .get("conta") or [None])[0]
                back = {"aba": "comentarios", "filtro": "todos"}
                if conta:
                    back["conta"] = conta
                try:
                    service.set_comment_atto_filter(
                        (form.get("comment_atto_filter") or [None])[0])
                except ValueError as exc:
                    back["erro"] = str(exc)
                else:
                    back["aviso"] = (
                        "Comentários no ATTO salvo; quem for cai em "
                        "conversa separada identificada como comentário")
                self._redirect("/caixinha?" + urlencode(back))

            def _handle_caixinha_comment_resume(self):
                if not self._caixinha_auth_or_401():
                    return
                self._read_body()
                conta = (parse_qs(urlparse(self.path).query)
                         .get("conta") or [None])[0]
                back = {"aba": "comentarios", "filtro": "todos",
                        "aviso": "Leitura de comentários retomada; "
                                 "TikTok Studio, sem varrer vídeos"}
                if conta:
                    back["conta"] = conta
                service.resume_comment_reading()
                self._redirect("/caixinha?" + urlencode(back))


            def _comment_back(self, form):
                conta = (parse_qs(urlparse(self.path).query)
                         .get("conta") or [None])[0]
                back = {"aba": "comentarios",
                        "filtro": (form.get("filtro") or ["todos"])[0]}
                if conta:
                    back["conta"] = conta
                return back

            def _handle_caixinha_comment_like(self):
                if not self._caixinha_auth_or_401():
                    return
                form = parse_qs(self._read_body().decode("utf-8", "replace"))
                back = self._comment_back(form)
                result = service.like_comment_manual(
                    (form.get("post_id") or [""])[0].strip(),
                    (form.get("comment_id") or [""])[0].strip())
                back["aviso" if result.get("ok") else "erro"] = (
                    "Comentário curtido" if result.get("ok")
                    else "Não consegui curtir: "
                    + str(result.get("error") or "erro"))
                self._redirect("/caixinha?" + urlencode(back))

            def _handle_caixinha_comment_ai(self):
                if not self._caixinha_auth_or_401():
                    return
                form = parse_qs(self._read_body().decode("utf-8", "replace"))
                back = self._comment_back(form)
                result = service.suggest_comment_reply(
                    (form.get("comment_id") or [""])[0].strip(),
                    draft=(form.get("text") or [""])[0])
                back["aviso" if result.get("ok") else "erro"] = (
                    "Sugestão da IA pronta na caixa: confira, edite "
                    "e só envie se gostar. Nada foi enviado."
                    if result.get("ok") else
                    "Responder com IA: "
                    + str(result.get("error") or "erro"))
                self._redirect("/caixinha?" + urlencode(back))

            def _handle_caixinha_comment_call_dm(self):
                if not self._caixinha_auth_or_401():
                    return
                form = parse_qs(self._read_body().decode("utf-8", "replace"))
                back = self._comment_back(form)
                result = service.call_dm_from_comment(
                    comment_id=(form.get("comment_id") or [""])[0].strip(),
                    author=(form.get("author") or [""])[0].strip(),
                    text=(form.get("dm_text") or [""])[0])
                back["aviso" if result.get("ok") else "erro"] = (
                    "DM enviado para quem comentou"
                    if result.get("ok") else
                    "Não consegui chamar no DM: "
                    + str(result.get("error") or "erro"))
                self._redirect("/caixinha?" + urlencode(back))

            def _handle_caixinha_comment_combined(self):
                if not self._caixinha_auth_or_401():
                    return
                form = parse_qs(self._read_body().decode("utf-8", "replace"))
                back = self._comment_back(form)
                result = service.comment_combined_action(
                    (form.get("post_id") or [""])[0].strip(),
                    (form.get("comment_id") or [""])[0].strip(),
                    reply_text=(form.get("text") or [""])[0],
                    dm_text=(form.get("dm_text") or [""])[0],
                    author=(form.get("author") or [""])[0].strip(),
                    nickname=(form.get("nickname") or [""])[0].strip(),
                    comment_text=(form.get("comment_text") or [""])[0],
                    caption=(form.get("caption") or [""])[0],
                    post_url=(form.get("post_url") or [""])[0])
                steps = result.get("steps") or {}
                resumo = ", ".join(
                    f"{name}={'ok' if step.get('ok') else 'falhou'}"
                    for name, step in steps.items())
                back["aviso" if result.get("ok") else "erro"] = (
                    "Responder + chamar no DM + curtir: " + resumo)
                self._redirect("/caixinha?" + urlencode(back))

            def _handle_atto_comment_action(self):
                # Botões do ATTO na conversa de comentário: mesmo
                # token de máquina da página de status, nunca URL.
                if not self._status_token_ok():
                    self._send_json(401, {"error": "unauthorized"})
                    return
                try:
                    payload = json.loads(self._read_body() or b"{}")
                except ValueError:
                    payload = {}
                if not isinstance(payload, dict):
                    payload = {}
                result = service.comment_action_from_atto(
                    str(payload.get("action") or ""),
                    display_id=payload.get("display_id"),
                    reply_text=str(payload.get("reply_text") or ""),
                    dm_text=str(payload.get("dm_text") or ""))
                self._send_json(200 if result.get("ok") else 502, result)

            # -- cadastro da caixa (endpoint do Chatwoot) ----------------

            def _handle_register_inbox(self):
                # Falhar fechado: sem BRIDGE_STATUS_TOKEN configurado o
                # endpoint fica desativado — nunca aceitar cadastro sem
                # autenticação.
                token = self.config_status_token
                auth = self.headers.get("Authorization", "").removeprefix("Bearer ").strip()
                if not token or not auth or not hmac.compare_digest(auth, token):
                    self._send_json(401, {"error": "unauthorized"})
                    return
                body = self._read_body()
                try:
                    payload = json.loads(body)
                except ValueError:
                    self._send_json(400, {"error": "invalid_json"})
                    return
                if not isinstance(payload, dict):
                    self._send_json(400, {"error": "invalid_json"})
                    return
                identifier = (payload.get("identifier") or "").strip()
                secret = (payload.get("secret") or "").strip()
                if not identifier or not secret:
                    self._send_json(400, {"error": "missing_fields"})
                    return
                # Cadastro automático é da conta atual; conta nova
                # entra pelo painel com a caixa dela.
                default_service.register_inbox(
                    identifier,
                    secret,
                    webhook_url=payload.get("webhook_url"),
                    inbox_name=payload.get("inbox_name"),
                )
                self._send_json(200, {"ok": True})

            # -- webhook do Chatwoot --------------------------------------

            def _handle_webhook(self):
                body = self._read_body()
                # Multi-contas: o webhook vai para a conta cuja caixa
                # assinou (secret dela), nunca pelo cookie do painel.
                # Sem assinatura válida de nenhuma caixa, recusa tudo.
                candidates = (manager.services() if manager
                              else [default_service])
                matched = None
                reasons = []
                secrets_count = 0
                for candidate in candidates:
                    cand_secrets = (
                        candidate.effective_webhook_secrets()
                        if hasattr(candidate, "effective_webhook_secrets")
                        else [candidate.effective_webhook_secret()])
                    secrets_count += len(cand_secrets)
                    cand_reasons = [
                        verify_signature_reason(
                            secret,
                            self.headers.get("X-Chatwoot-Timestamp"),
                            self.headers.get("X-Chatwoot-Signature"),
                            body)
                        for secret in cand_secrets]
                    reasons.extend(cand_reasons)
                    if "ok" in cand_reasons and matched is None:
                        matched = candidate
                secrets = [None] * secrets_count
                if matched is not None:
                    _local.service = matched
                    reasons = ["ok"]
                if "ok" not in reasons:
                    # Diagnóstico sem segredo/corpo: evento/caixa são só
                    # leitura para log; nada é executado sem assinatura.
                    event=inbox_id=message_type="?"
                    try:
                        raw=json.loads(body); event=raw.get("event") or "?"; message_type=raw.get("message_type") or "?"; inbox_id=(raw.get("inbox") or {}).get("id") or raw.get("inbox_id") or "?"
                    except Exception: pass
                    service.note(f"Webhook recusado 401: motivo={reasons[0]} evento={event} caixa={inbox_id} tipo={message_type} segredos_testados={len(secrets)}")
                    self._send_json(401, {"error": "invalid_signature", "reason": reasons[0]})
                    return
                try:
                    payload = json.loads(body)
                except ValueError:
                    self._send_json(400, {"error": "invalid_json"})
                    return
                threading.Thread(
                    target=service.handle_outbound, args=(payload,), daemon=True
                ).start()
                self._send_json(200, {"ok": True})

        Handler.config_status_token = config.bridge_status_token
        server = ThreadingHTTPServer((config.bridge_host, config.bridge_port), Handler)
        server.daemon_threads = True
        return server

    def start(self):
        server = self.build_server()
        self.service.note(
            f"Ponte ouvindo em {self.config.bridge_host}:{self.config.bridge_port}"
        )
        server.serve_forever()


def render_status_page(service, view, token_suffix, notice=None, lista="", filtro="todas", eventos=10, accounts=None, account_id=None):
    """Página simples, pensada para abrir no celular (é por ela que o QR é
    escaneado). Sem dependência externa; o JavaScript embutido só mostra
    o código sendo digitado e o estado do envio (verificando/sucesso/
    erro) e o arraste do quebra-cabeça direto na imagem (marcadores,
    posição, enviando/sucesso/erro) — sem ele, os formulários continuam
    funcionando pelo redirect.
    O código nunca vai para log nem para a URL."""
    # Com uma conta só, nenhum link ganha ?conta= (igual a antes).
    if not accounts or len(accounts) < 2:
        account_id = None
    try:
        eventos = int(eventos)
    except (TypeError, ValueError):
        eventos = 10
    if eventos not in (10, 100, 1000):
        eventos = 10
    state = _esc(view.get("state") or service.connection)
    status = _esc(view.get("status") or "")
    profile = view.get("profile") or {}
    username = _esc(profile.get("username") or profile.get("nickname") or "")
    qr = view.get("qr") or {}
    prompt = view.get("prompt") or {}
    error = view.get("error")

    guard_status = view.get("guard_status") or service.guard.status_text()
    guard_connected = bool(
        view.get("guard_connected", service.guard.is_connected())
    )
    guard_stopped = bool(
        view.get("guard_stopped", not service.guard.allow_query())
    )
    robot_enabled = service.robot_enabled() \
        if hasattr(service, "robot_enabled") else True
    if not robot_enabled:
        state_text = (
            "Robô desligado no painel — escuta, varredura, automática "
            "e envios parados. A sessão continua guardada: toque em "
            "Ligar robô para voltar sem apagar nada."
        )
    elif state in ("verify", "verificacao"):
        # Verificação na frente do "desconectado": é aqui que ela digita
        # o código do e-mail; esconder atrás da queda foi o relato ReLttk.
        state_text = "Verificação — o TikTok pediu para confirmar que é você."
    elif guard_stopped or guard_status == "Desconectado":
        state_text = (
            "Desconectado — a sessão do TikTok caiu e as consultas estão "
            "paradas. Peça um QR novo para retomar manualmente."
        )
    elif guard_connected:
        state_text = "Conectado — leitura autenticada recente confirmou o login."
    elif state == "open":
        # Aberto sem leitura autenticada recente não é prova de login.
        state_text = (
            "Desconhecido — o robô abriu, mas ainda não houve leitura "
            "autenticada recente para confirmar o login."
        )
    elif state == "qr":
        state_text = "Aguardando login — escaneie o QR abaixo com o celular."
    elif state == "starting":
        state_text = "Iniciando login..."
    else:
        state_text = f"Estado: {state or service.connection}"

    qr_html = ""
    if not robot_enabled:
        qr_html = ""
    # QR só fora de conectado/verificação: em "verify" o QR já foi
    # consumido e mostrá-lo de novo (fantasma) faz escanear código morto.
    if robot_enabled and qr.get("image") and state not in ("open", "aberto", "verify", "verificacao"):
        qr_html = (
            '<p>Escaneie com o TikTok no celular: Perfil, ícone de escanear no canto superior.</p>'
            f'<img src="{_esc(qr["image"])}" alt="QR de login do TikTok" class="qr">'
            '<form class="once-form" method="post" action="/login/qr' + token_suffix + '">'
            '<button type="submit">Gerar outro QR</button></form>'
        )
    elif robot_enabled and not guard_connected and state not in ("verify", "verificacao"):
        # Sem QR ainda (ex.: estado "none", login nunca iniciado): o botão
        # precisa aparecer aqui também, senão não há como pedir o QR.
        qr_html = (
            '<p>O QR ainda não apareceu. Toque em Pedir QR, aguarde alguns segundos e atualize a página.</p>'
            '<form class="once-form" method="post" action="/login/qr' + token_suffix + '">'
            '<button type="submit">Pedir QR</button></form>'
        )

    prompt_html = ""
    # A seção de verificação aparece com prompt OU em estado "verify"
    # mesmo sem prompt: o TikSocket nem sempre manda o prompt quando a
    # verificação é por código, e sem o campo não há como enviar.
    if prompt or state in ("verify", "verificacao"):
        title = _esc(prompt.get("title") or "Verificação do TikTok")
        lines = "".join(f"<li>{_esc(line)}</li>" for line in prompt.get("lines") or [])
        # Os botões do TikTok viram botões de verdade na página: cada um
        # clica pelo número que o TikSocket detectou (sem coordenadas, não
        # erra quando o modal muda de lugar). O número vem no 'i' de cada
        # botão; sem ele, vale a posição na lista.
        buttons_html = ""
        for pos, button in enumerate(prompt.get("buttons") or []):
            label = button.get("label") or button.get("text") or ""
            if not label:
                continue
            idx = button.get("i")
            if idx is None:
                idx = pos
            buttons_html += (
                '<form class="once-form" method="post" action="/login/press' + token_suffix + '" style="display:inline;">'
                f'<input type="hidden" name="index" value="{int(idx)}">'
                f'<button type="submit">{_esc(label)}</button></form> '
            )
        prompt_html = f"<h2>{title}</h2><ul>{lines}</ul>"
        if buttons_html:
            prompt_html += f"<p>Botões: </p><p>{buttons_html}</p>"
        # Botão para pedir o código por email: toca na opção "Email" da
        # janela de verificação (pelo número quando o TikTok lista os
        # botões, por coordenada quando não lista). Fica acima da caixa
        # do código, para o fluxo ser: clicar aqui, receber o código,
        # digitar na caixa abaixo e enviar.
        prompt_html += (
            '<form class="once-form" method="post" action="/login/email' + token_suffix + '">'
            '<button type="submit">Enviar código por email</button></form>'
        )
        # Sair da verificação presa / limite de tentativas: estes dois
        # botões ficam SEMPRE visíveis nesta tela (antes não existiam
        # aqui e não havia como pedir QR nem excluir a sessão).
        prompt_html += (
            '<p>Se o código não chega ou o TikTok barrou por excesso '
            'de tentativas:</p>'
            '<form class="once-form" method="post" action="/login/qr' + token_suffix + '">'
            '<button type="submit">Pedir novo QR</button></form>'
            '<form class="once-form" method="post" action="/login/delete-session' + token_suffix + '" '
            'onsubmit="return confirm(\'Excluir a sessão salva do robô '
            'e gerar um QR novo? Isso não apaga conversas nem dados do '
            'ATTO. Você vai precisar ler o QR de novo.\')">'
            '<input type="hidden" name="confirm" value="1">'
            '<button type="submit">Excluir sessão e gerar novo QR</button></form>'
        )
        # O campo de código aparece sempre que há um prompt de verificação:
        # o estado do TikSocket pode atrasar em relação à tela real do
        # TikTok (a tela de código já pode estar aberta enquanto o estado
        # ainda diz "qr") — e sem o campo não há como enviar o código.
        prompt_html += (
            '<form id="code-form" method="post" action="/login/code' + token_suffix + '">'
            '<label>Código recebido por SMS ou e-mail: '
            '<input id="code-input" name="code" inputmode="numeric" '
            'autocomplete="one-time-code"></label> '
            '<button id="code-button" type="submit">Enviar código</button>'
            '<p id="code-echo" class="code-echo" aria-live="polite">'
            "Digite o código: ele aparece aqui para você conferir.</p>"
            '<p id="code-status" class="code-status" aria-live="polite"></p>'
            "</form>"
            '<div id="code-proof"></div>'
        )
        if service.code_screenshot_image():
            prompt_html += (
                "<h3>Foto da tela do TikTok com o código digitado</h3>"
                "<p>Prova do envio: é a tela do robô no TikTok, com o "
                "campo do código preenchido (borrado na foto, para não "
                "vazar o código).</p>"
                f'<img src="/login/code-screenshot{token_suffix}" '
                'alt="Tela do TikTok com o código de verificação digitado" '
                'class="captcha">'
            )
        if prompt.get("captcha") or prompt.get("has_screenshot"):
            prompt_html += (
                "<h3>Quebra-cabeça</h3>"
                "<p><strong>Toque na peça, arraste até o buraco e solte.</strong> "
                "O marcador azul mostra onde começou e o rosa onde soltou. "
                "Depois toque em <strong>Arrastar peça</strong> para enviar.</p>"
                '<p id="puzzle-loading" class="code-status verificando" aria-live="polite">'
                "⏳ Carregando a imagem do quebra-cabeça...</p>"
                '<div id="puzzle-stage" class="puzzle-stage">'
                f'<img id="puzzle-img" src="/login/screenshot{token_suffix}" '
                'alt="Quebra-cabeça do TikTok: arraste a peça até o buraco" draggable="false">'
                '<svg class="puzzle-line" viewBox="0 0 100 100" preserveAspectRatio="none" aria-hidden="true">'
                '<line id="puzzle-line" x1="0" y1="0" x2="0" y2="0" style="display:none"></line></svg>'
                '<span id="puzzle-start" class="puzzle-marker puzzle-start" style="display:none">1</span>'
                '<span id="puzzle-end" class="puzzle-marker puzzle-end" style="display:none">2</span>'
                "</div>"
                '<p id="puzzle-position" class="puzzle-position" aria-live="polite">'
                "Posição: ainda não arrastou. Toque na peça e arraste até o buraco.</p>"
                '<p id="puzzle-status" class="code-status" aria-live="polite"></p>'
                '<button id="puzzle-retry" type="button" style="display:none">'
                "Carregar a imagem de novo</button>"
                '<form id="puzzle-form" method="post" action="/login/tap' + token_suffix + '">'
                '<label>De x: <input id="puzzle-x" name="x" value="0.3" size="4"></label> '
                '<label>y: <input id="puzzle-y" name="y" value="0.5" size="4"></label><br>'
                '<label>Para x: <input id="puzzle-x2" name="x2" value="0.7" size="4"></label> '
                '<label>y: <input id="puzzle-y2" name="y2" value="0.5" size="4"></label> '
                '<button id="puzzle-button" type="submit">Arrastar peça</button></form>'
            )

    error_html = f'<div class="banner err">Erro: {_esc(error)}</div>' if error else ""
    inbox_id = service.effective_inbox_identifier()
    if inbox_id:
        registered = service.store.registered_inbox() or {}
        inbox_name = registered.get("inbox_name") or ""
        label = f"{_esc(inbox_name)} ({_esc(inbox_id)})" if inbox_name else _esc(inbox_id)
        inbox_html = f"<p>Caixa do Chatwoot: <strong>{label}</strong></p>"
    else:
        inbox_html = (
            "<p><strong>Nenhuma caixa cadastrada</strong> — crie a caixa "
            "TikTok Lite no Chatwoot; o cadastro é automático.</p>"
        )
    counters = service.counters
    lista_html=""
    if lista in ("recebidas","enviadas"):
        if filtro not in ("todas","respondidas","nao_respondidas"): filtro="todas"
        items=service.message_list(lista,filtro) if hasattr(service,"message_list") else []
        rows="".join(f'<div class="msg-row"><strong>{_esc(x.get('name') or x.get('chat_id'))}</strong> · {_esc(x.get('at'))}<br>{_esc(x.get('text'))}<br><em>{'Respondida' if x.get('respondida') else 'Não respondida'}</em></div>' for x in items) or _empty_html("Nenhuma mensagem nessa lista ainda.")
        chips="".join(
            f'<a class="chip{" active" if filtro==valor else ""}" '
            f'href="/?lista={lista}&filtro={valor}&eventos={eventos}">{rotulo}</a>'
            for valor, rotulo in (("todas","Todas"),
                                  ("respondidas","Respondidas"),
                                  ("nao_respondidas","Não respondidas")))
        lista_html=(f'<section class="card">'
                    + _card_head('Recebidas' if lista=='recebidas' else 'Enviadas',
                                 'Toque num filtro para ver só essas mensagens.')
                    + f'<div class="chips">{chips}</div>{rows}</section>')
    all_lines = list(service.recent_lines)
    shown_lines = list(reversed(all_lines[-eventos:]))
    lines = "".join(f"<li>{_esc(line)}</li>" for line in shown_lines)
    _lista_qs = (f"lista={lista}&filtro={filtro}&"
                 if lista in ("recebidas", "enviadas") else "")
    eventos_chips = "".join(
        f'<a class="chip{" active" if eventos == valor else ""}" '
        + ('aria-current="true" ' if eventos == valor else "")
        + f'href="/?{_lista_qs}eventos={valor}#eventos">Últimos {valor}</a>'
        for valor in (10, 100, 1000))
    eventos_html = (
        f'<div class="chips" role="group" '
        f'aria-label="Quantos eventos mostrar">{eventos_chips}</div>'
        f'<p class="muted">Mostrando {len(shown_lines)} de '
        f'{len(all_lines)} evento(s) guardado(s) '
        f'(até 1000 na memória; reiniciar a ponte limpa).</p>')
    notice_html = (
        f'<p class="code-status ok">{_esc(notice)}</p>' if notice else ""
    )
    # Script embutido (sem dependência): ecoa o código digitado para a
    # pessoa conferir dígito a dígito, mostra "verificando" durante o
    # envio e sucesso/erro ao terminar, sem recarregar a página e sem
    # deixar clicar duas vezes. O código só aparece nesta tela — não é
    # gravado em log, URL nem armazenamento do navegador.
    page_script = """
<script>
(function () {
  var form = document.getElementById('code-form');
  var input = document.getElementById('code-input');
  var button = document.getElementById('code-button');
  var echo = document.getElementById('code-echo');
  var status = document.getElementById('code-status');
  var busy = false;
  var puzzleBusy = false;
  var puzzleDragging = false;
  function codeValue() { return input ? input.value.replace(/\\s+/g, '') : ''; }
  function showEcho() {
    if (!echo || !input) return;
    var code = codeValue();
    if (!code) {
      echo.textContent = 'Digite o código: ele aparece aqui para você conferir.';
      return;
    }
    echo.textContent = 'Você digitou: ' + code.split('').join(' ') +
      ' (' + code.length + (code.length === 1 ? ' dígito' : ' dígitos') + ')';
  }
  function showStatus(text, kind) {
    if (!status) return;
    status.textContent = text;
    status.className = 'code-status' + (kind ? ' ' + kind : '');
  }
  if (form && input && button && window.fetch) {
    input.addEventListener('input', showEcho);
    showEcho();
    form.addEventListener('submit', function (event) {
      event.preventDefault();
      if (busy) return;
      var code = codeValue();
      if (!code) {
        showStatus('✗ Faltou o código: digite o código recebido e envie de novo.', 'erro');
        input.focus();
        return;
      }
      busy = true;
      input.disabled = true;
      button.disabled = true;
      button.textContent = 'Verificando...';
      showStatus('⏳ Verificando o código ' + code.split('').join(' ') +
        '... aguarde, não clique de novo.', 'verificando');
      fetch(form.action, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ code: code })
      }).then(function (response) {
        return response.json().catch(function () { return {}; }).then(function (data) {
          if (response.ok && data.ok) {
            var hora = new Date().toLocaleTimeString('pt-BR');
            // Desfecho observado na tela do TikTok, não só "clicou":
            // recusado reabilita para enviar outro; aceito/avançou e
            // aguardando retomam a atualização automática da página
            // (antes travava em "enviado ✓" para sempre).
            if (data.outcome === 'rejected') {
              busy = false;
              input.disabled = false;
              button.disabled = false;
              button.textContent = 'Enviar código';
              showStatus('✗ O TikTok recusou o código (errado ou ' +
                'expirado) às ' + hora + '. Confira os dígitos, peça ' +
                'um código novo se precisar e envie de novo.', 'erro');
              input.focus();
            } else if (data.state === 'open') {
              var conta = data.profile && data.profile.username
                ? ' Conta @' + data.profile.username + '.' : '';
              // Aberto não é conectado: só leitura autenticada confirma.
              showStatus('✓ Código aceito às ' + hora + ' — aguardando ' +
                'leitura autenticada para confirmar o login.' + conta +
                ' A página atualiza sozinha em alguns segundos.', 'ok');
              button.textContent = 'Aguardando confirmação...';
              window.setTimeout(function () { window.location.reload(); }, 4000);
            } else if (data.outcome === 'accepted_or_advanced') {
              showStatus('✓ Código ' + code.split('').join(' ') +
                ' digitado e confirmado às ' + hora + ' — a tela do ' +
                'TikTok avançou. A página atualiza sozinha em alguns ' +
                'segundos para mostrar o próximo passo.', 'ok');
              button.textContent = 'Código enviado ✓';
              window.setTimeout(function () { window.location.reload(); }, 5000);
            } else {
              showStatus('⏳ Código ' + code.split('').join(' ') +
                ' digitado e botão clicado às ' + hora + ', aguardando ' +
                'a confirmação do TikTok. Não clique de novo: a página ' +
                'atualiza sozinha em alguns segundos.', 'verificando');
              button.textContent = 'Aguardando confirmação...';
              window.setTimeout(function () { window.location.reload(); }, 8000);
            }
            if (data.has_code_screenshot) {
              var proof = document.getElementById('code-proof');
              if (proof) {
                var sep = form.action.indexOf('?') >= 0 ? '&' : '?';
                proof.innerHTML = '<h3>Foto da tela do TikTok com o código digitado</h3>' +
                  '<p>Prova do envio: é a tela do robô no TikTok, com o campo do código preenchido (borrado na foto).</p>' +
                  '<img alt="Tela do TikTok com o código de verificação digitado" ' +
                  'class="captcha">';
                proof.querySelector('img').src =
                  form.action.replace('/login/code', '/login/code-screenshot') +
                  sep + 't=' + Date.now();
              }
            }
            return;
          }
          throw new Error(data.error || ('resposta ' + response.status));
        });
      }).catch(function (error) {
        busy = false;
        input.disabled = false;
        button.disabled = false;
        button.textContent = 'Enviar código';
        showStatus('✗ Não foi aceito: ' + error.message +
          '. Confira os dígitos acima e tente de novo.', 'erro');
        input.focus();
      });
    });
  }

  // Quebra-cabeça: imagem com carregamento/erro visível e nova
  // tentativa, arrastar direto na foto (marcadores 1 e 2 + posição em
  // %), e envio com verificando/sucesso/erro sem recarregar. Só as
  // coordenadas vão no pedido — nenhum código, nada em log da página.
  var puzzleImg = document.getElementById('puzzle-img');
  var puzzleStage = document.getElementById('puzzle-stage');
  var puzzleLoading = document.getElementById('puzzle-loading');
  var puzzleRetry = document.getElementById('puzzle-retry');
  var puzzleForm = document.getElementById('puzzle-form');
  var puzzleButton = document.getElementById('puzzle-button');
  var puzzlePosition = document.getElementById('puzzle-position');
  var puzzleStatus = document.getElementById('puzzle-status');
  var puzzleStartMark = document.getElementById('puzzle-start');
  var puzzleEndMark = document.getElementById('puzzle-end');
  var puzzleLine = document.getElementById('puzzle-line');
  var puzzleInputs = {
    x: document.getElementById('puzzle-x'),
    y: document.getElementById('puzzle-y'),
    x2: document.getElementById('puzzle-x2'),
    y2: document.getElementById('puzzle-y2')
  };
  var puzzleLoaded = false;
  var puzzleAttempts = 0;
  var puzzleFrom = null;
  var puzzleTo = null;
  function puzzlePct(value) { return Math.round(value * 100) + '%'; }
  function puzzleShowStatus(text, kind) {
    if (!puzzleStatus) return;
    puzzleStatus.textContent = text;
    puzzleStatus.className = 'code-status' + (kind ? ' ' + kind : '');
  }
  function puzzleShowLoading(text, kind) {
    if (!puzzleLoading) return;
    puzzleLoading.textContent = text;
    puzzleLoading.className = 'code-status ' + (kind || 'verificando');
  }
  function puzzlePlace(mark, point) {
    if (!mark || !point) return;
    mark.style.display = 'block';
    mark.style.left = (point.x * 100) + '%';
    mark.style.top = (point.y * 100) + '%';
  }
  function puzzleDraw() {
    puzzlePlace(puzzleStartMark, puzzleFrom);
    puzzlePlace(puzzleEndMark, puzzleTo);
    if (puzzleLine && puzzleFrom && puzzleTo) {
      puzzleLine.style.display = '';
      puzzleLine.setAttribute('x1', puzzleFrom.x * 100);
      puzzleLine.setAttribute('y1', puzzleFrom.y * 100);
      puzzleLine.setAttribute('x2', puzzleTo.x * 100);
      puzzleLine.setAttribute('y2', puzzleTo.y * 100);
    }
    if (puzzleFrom && puzzleInputs.x) {
      puzzleInputs.x.value = puzzleFrom.x.toFixed(3);
      puzzleInputs.y.value = puzzleFrom.y.toFixed(3);
    }
    if (puzzleTo && puzzleInputs.x2) {
      puzzleInputs.x2.value = puzzleTo.x.toFixed(3);
      puzzleInputs.y2.value = puzzleTo.y.toFixed(3);
    }
  }
  function puzzleDistance() {
    if (!puzzleFrom || !puzzleTo) return 0;
    var dx = puzzleTo.x - puzzleFrom.x;
    var dy = puzzleTo.y - puzzleFrom.y;
    return Math.sqrt(dx * dx + dy * dy);
  }
  function puzzlePoint(event) {
    var rect = puzzleStage.getBoundingClientRect();
    return {
      x: Math.min(1, Math.max(0, (event.clientX - rect.left) / rect.width)),
      y: Math.min(1, Math.max(0, (event.clientY - rect.top) / rect.height))
    };
  }
  function puzzleLoadImage() {
    if (!puzzleImg) return;
    puzzleLoaded = false;
    puzzleAttempts += 1;
    if (puzzleRetry) puzzleRetry.style.display = 'none';
    puzzleImg.style.opacity = '0.35';
    puzzleShowLoading('⏳ Carregando a imagem do quebra-cabeça... tentativa ' +
      puzzleAttempts + ' de 3. Aguarde a imagem aparecer.');
    var base = puzzleImg.getAttribute('data-src') || puzzleImg.src;
    puzzleImg.setAttribute('data-src', base);
    puzzleImg.src = base + (base.indexOf('?') >= 0 ? '&' : '?') +
      'foto=' + Date.now();
  }
  if (puzzleImg && puzzleStage && puzzleForm && window.fetch) {
    if (puzzleButton) puzzleButton.disabled = true;
    puzzleImg.addEventListener('load', function () {
      puzzleLoaded = true;
      puzzleImg.style.opacity = '1';
      if (puzzleRetry) puzzleRetry.style.display = 'none';
      puzzleShowLoading('✓ Imagem do quebra-cabeça carregada. ' +
        'Toque na peça, arraste até o buraco e solte.', 'ok');
    });
    puzzleImg.addEventListener('error', function () {
      puzzleLoaded = false;
      puzzleImg.style.opacity = '0.35';
      if (puzzleAttempts < 3) {
        puzzleShowLoading('⚠ A imagem não carregou. Tentando de novo...', 'erro');
        window.setTimeout(puzzleLoadImage, 1500);
      } else {
        puzzleShowLoading('✗ A imagem do quebra-cabeça não carregou. ' +
          'Toque em “Carregar a imagem de novo”.', 'erro');
        if (puzzleRetry) puzzleRetry.style.display = '';
      }
    });
    if (puzzleImg.complete && puzzleImg.naturalWidth > 0) {
      puzzleLoaded = true;
      puzzleShowLoading('✓ Imagem do quebra-cabeça carregada. ' +
        'Toque na peça, arraste até o buraco e solte.', 'ok');
    } else if (puzzleImg.complete) {
      puzzleLoadImage();
    } else {
      puzzleAttempts = 1;
      puzzleShowLoading('⏳ Carregando a imagem do quebra-cabeça... ' +
        'tentativa 1 de 3. Aguarde a imagem aparecer.');
    }
    if (puzzleRetry) {
      puzzleRetry.addEventListener('click', function () {
        puzzleBusy = false;
        puzzleAttempts = 0;
        Object.keys(puzzleInputs).forEach(function (key) {
          puzzleInputs[key].disabled = false;
        });
        puzzleFrom = null;
        puzzleTo = null;
        if (puzzleStartMark) puzzleStartMark.style.display = 'none';
        if (puzzleEndMark) puzzleEndMark.style.display = 'none';
        if (puzzleLine) puzzleLine.style.display = 'none';
        if (puzzleButton) {
          puzzleButton.disabled = true;
          puzzleButton.textContent = 'Arrastar peça';
        }
        puzzleShowStatus('', '');
        if (puzzlePosition) {
          puzzlePosition.textContent =
            'Posição: ainda não arrastou. Toque na peça e arraste até o buraco.';
        }
        puzzleLoadImage();
      });
    }
    puzzleStage.addEventListener('pointerdown', function (event) {
      if (puzzleBusy) return;
      if (!puzzleLoaded) {
        puzzleShowStatus('⚠ Aguarde a imagem carregar para arrastar a peça.', 'erro');
        return;
      }
      event.preventDefault();
      puzzleDragging = true;
      puzzleFrom = puzzlePoint(event);
      puzzleTo = puzzleFrom;
      if (puzzleStage.setPointerCapture) {
        try { puzzleStage.setPointerCapture(event.pointerId); } catch (e) {}
      }
      puzzleDraw();
      puzzleShowStatus('', '');
      if (puzzlePosition) {
        puzzlePosition.textContent = 'Começou na peça: ' +
          puzzlePct(puzzleFrom.x) + ' da esquerda, ' + puzzlePct(puzzleFrom.y) +
          ' do topo. Agora arraste até o buraco e solte.';
      }
    });
    puzzleStage.addEventListener('pointermove', function (event) {
      if (!puzzleDragging || puzzleBusy) return;
      event.preventDefault();
      puzzleTo = puzzlePoint(event);
      puzzleDraw();
      if (puzzlePosition) {
        puzzlePosition.textContent = 'Arrastando: da peça (' +
          puzzlePct(puzzleFrom.x) + ', ' + puzzlePct(puzzleFrom.y) +
          ') até (' + puzzlePct(puzzleTo.x) + ', ' + puzzlePct(puzzleTo.y) +
          '). Solte no buraco.';
      }
    });
    function puzzleFinish(event) {
      if (!puzzleDragging) return;
      puzzleDragging = false;
      if (event && event.clientX !== undefined) puzzleTo = puzzlePoint(event);
      puzzleDraw();
      if (puzzleDistance() < 0.02) {
        if (puzzleButton) puzzleButton.disabled = true;
        puzzleShowStatus('✗ Arraste um pouco mais: toque na peça, ' +
          'arraste até o buraco e solte.', 'erro');
        return;
      }
      if (puzzleButton) puzzleButton.disabled = false;
      if (puzzlePosition) {
        puzzlePosition.textContent = 'Posição marcada: da peça (' +
          puzzlePct(puzzleFrom.x) + ', ' + puzzlePct(puzzleFrom.y) +
          ') até o buraco (' + puzzlePct(puzzleTo.x) + ', ' +
          puzzlePct(puzzleTo.y) + ').';
      }
      puzzleShowStatus('✓ Posição marcada. Toque em “Arrastar peça” ' +
        'para enviar esse arraste.', 'ok');
    }
    puzzleStage.addEventListener('pointerup', puzzleFinish);
    puzzleStage.addEventListener('pointercancel', puzzleFinish);
    puzzleForm.addEventListener('submit', function (event) {
      event.preventDefault();
      if (puzzleBusy) return;
      var coords = {
        x: parseFloat(puzzleInputs.x.value),
        y: parseFloat(puzzleInputs.y.value),
        x2: parseFloat(puzzleInputs.x2.value),
        y2: parseFloat(puzzleInputs.y2.value)
      };
      var valid = [coords.x, coords.y, coords.x2, coords.y2].every(function (v) {
        return isFinite(v) && v >= 0 && v <= 1;
      });
      if (!valid || !puzzleFrom || puzzleDistance() < 0.02) {
        puzzleShowStatus('✗ Falta marcar a posição: arraste a peça ' +
          'na imagem até o buraco e solte.', 'erro');
        return;
      }
      puzzleBusy = true;
      puzzleButton.disabled = true;
      puzzleButton.textContent = 'Enviando arraste...';
      Object.keys(puzzleInputs).forEach(function (key) {
        puzzleInputs[key].disabled = true;
      });
      puzzleShowStatus('⏳ Enviando o arraste da peça (' +
        puzzlePct(coords.x) + ', ' + puzzlePct(coords.y) + ') até (' +
        puzzlePct(coords.x2) + ', ' + puzzlePct(coords.y2) +
        ')... aguarde, não clique de novo.', 'verificando');
      fetch(puzzleForm.action, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(coords)
      }).then(function (response) {
        return response.json().catch(function () { return {}; }).then(function (data) {
          if (response.ok && data.ok) {
            var hora = new Date().toLocaleTimeString('pt-BR');
            puzzleShowStatus('✓ Arraste enviado às ' + hora +
              '. Aguarde a confirmação do TikTok; se o quebra-cabeça ' +
              'continuar, toque em “Carregar a imagem de novo” e arraste ' +
              'na imagem nova.', 'ok');
            puzzleButton.textContent = 'Arraste enviado ✓';
            if (puzzleRetry) puzzleRetry.style.display = '';
            return;
          }
          throw new Error(data.error || ('resposta ' + response.status));
        });
      }).catch(function (error) {
        puzzleBusy = false;
        puzzleButton.disabled = false;
        puzzleButton.textContent = 'Arrastar peça';
        Object.keys(puzzleInputs).forEach(function (key) {
          puzzleInputs[key].disabled = false;
        });
        puzzleShowStatus('✗ Não foi aceito: ' + error.message +
          '. A posição continua marcada; tente enviar de novo ou ' +
          'arraste de novo na imagem.', 'erro');
      });
    });
  }
  // Botões de uso único (Email, QR, botões do TikTok): desabilita no
  // primeiro toque, para duplo clique não disparar duas ações na tela
  // do TikTok. Sem JavaScript, o formulário continua funcionando.
  document.querySelectorAll('form.once-form').forEach(function (onceForm) {
    onceForm.addEventListener('submit', function () {
      onceForm.querySelectorAll('button').forEach(function (onceButton) {
        onceButton.disabled = true;
        onceButton.textContent = 'Aguarde...';
      });
    });
  });
  // Atualiza sozinha a cada 15 s, mas nunca enquanto algo estiver
  // sendo digitado, verificando ou com sucesso/erro na tela.
  setInterval(function () {
    if (busy || puzzleBusy || puzzleDragging) return;
    if (document.querySelector('.user-menu[open]')) return;
    // Com quebra-cabeça na tela, nunca recarregar sozinha: a foto
    // mudaria no meio do arraste. O aviso de sucesso pede Atualizar.
    if (puzzleImg) return;
    var active = document.activeElement;
    if (active && (active.tagName === 'INPUT' || active.tagName === 'TEXTAREA')) return;
    if (codeValue()) return;
    if (status && status.textContent) return;
    window.location.reload();
  }, 15000);
})();
</script>"""

    status_css = "ok" if guard_connected else "err"
    return f"""<!DOCTYPE html>
<html lang="pt-BR">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta name="color-scheme" content="dark">
<title>TikTok — ponte para o Chatwoot</title>
{FAVICON_LINK}
<style>{PANEL_STYLE}</style>
</head>
<body>
<header>{_brand_html("TikTok — ponte para o Chatwoot", "Motor TikTok · painel do robô")}{_robot_button_html(robot_enabled, f"/?conta={account_id}" if account_id else "/")}{_top_links_html(f"/?conta={account_id}" if account_id else "/")}</header>
<main>
{_account_selector_html(accounts or [], account_id, "principal")}
{_tabs_html("principal", account_id)}
{_update_banner_html()}
<section class="card">
{_card_head("Conexão", "Estado do robô e login da conta do TikTok.")}
<p class="status-line {status_css}"><strong>{state_text}</strong>{f" ({status})" if status else ""}</p>
{f"<p>Conta: @{username}</p>" if username else ""}
{inbox_html}
{notice_html}
{error_html}
{qr_html}
{prompt_html}
</section>
<section class="card">
{_card_head("Números", "Toque em recebidas ou enviadas para ver quais mensagens são.")}
<div class="stats">
<a class="stat" href="/?lista=recebidas&eventos={eventos}{f'&conta={account_id}' if account_id and accounts and len(accounts)>1 else ''}">DMs recebidas: {counters["dm_recebida"]} — ver</a>
<div class="stat">Comentários recebidos: {counters["comentario_recebido"]}</div>
<a class="stat" href="/?lista=enviadas&eventos={eventos}{f'&conta={account_id}' if account_id and accounts and len(accounts)>1 else ''}">Respostas enviadas: {counters["enviada"]} — ver</a>
<div class="stat">Erros: {counters["erro"]}</div>
<div class="stat">Última DM: {_esc(service.last_dm_at or "-")}</div>
<div class="stat">Último comentário: {_esc(service.last_comment_at or "-")}</div>
<div class="stat">Último envio: {_esc(service.last_send_at or "-")}</div>
</div>
</section>
{lista_html}
<section class="card" id="eventos">
{_card_head("Últimos eventos", "O que o robô fez por último, do mais novo para o mais antigo.")}
{eventos_html}
<div class="log-wrap"><ul class="log">{lines or "<li>Nada ainda.</li>"}</ul></div>
</section>
<p><a class="refresh" href="/?eventos={eventos}{f'&conta={account_id}' if account_id and accounts and len(accounts)>1 else ''}">Atualizar</a></p>
</main>
{page_script}
</body>
</html>"""
