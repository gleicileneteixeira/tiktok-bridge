"""Coração da ponte: liga os eventos do TikTok às conversas do Chatwoot.

Fluxos:
- DM chegando: SSE messages.upsert -> contato + conversa + mensagem no
  Chatwoot (API pública). Imagem recebida vai como anexo.
- Comentário chegando: DESLIGADO por padrão (DM-only, decisão da Gleice
  em 2026-12-24). Só com COMMENTS_ENABLED=true o poll de 5 min varre
  notificações e vídeos recentes; cada comentário vira uma conversa
  própria, com o link do vídeo na primeira mensagem.
- Resposta saindo: webhook message_created do Chatwoot -> envia no TikTok.
  DM só aceita texto; resposta de comentário só aceita até 150 caracteres.

Regras de segurança do fluxo:
- mensagem só é marcada como entregue depois que o Chatwoot confirma;
- na primeira varredura, comentários antigos são marcados como vistos sem
  criar conversa (senão a primeira ligada inundaria o Chatwoot);
- a ponte nunca envia nada que a agente não tenha digitado, e nunca toca
  em curtir/seguir/postar.
"""

import base64
import logging
import os
import re
import threading
import time
import uuid
from collections import deque

from .caixinha import EventInbox
from .status_guard import StatusGuard

COMMENT_MAX_CHARS = 150
STATUS_SOURCE_ID = "tiktok-status"
# O QR segurado por este tempo: cada consulta ao TikSocket pode devolver
# um QR novo e a página ficaria trocando o código na tela, sem tempo de
# escanear. Só troca antes disso se o TikTok disser que expirou, se um
# evento de QR novo chegar ou se pedir outro QR no botão.
QR_CACHE_SECONDS = 90
# Estabilidade da sessao (2026-12-24): apos login, varreduras de
# comentario/video esperam; 429 gera espera crescente; um unico fluxo
# de login por vez; logged_out so para tudo apos confirmacao.
POST_LOGIN_SCAN_PAUSE_SECONDS = 180
RATE_LIMIT_BACKOFF_START_SECONDS = 300
RATE_LIMIT_BACKOFF_MAX_SECONDS = 1800
LOGIN_FLOW_SINGLE_SECONDS = 90

_FRIENDLY_ERRORS = {
    "request_pending": "a pessoa ainda não aceitou sua mensagem (só dá para mandar 1 mensagem até ela aceitar)",
    "rate_limited": "o TikTok pediu para esperar um pouco (limite de ritmo)",
    "logged_out": "a sessão do robô caiu — é preciso escanear o QR de novo na página de status",
    "captcha": "o TikTok pediu verificação — veja a página de status da ponte",
    "not_delivered": "o TikTok recusou a mensagem",
    "not_found": "não achei essa conversa/comentário no TikTok (pode ter sido apagado)",
    "changed": "o TikTok mudou a página e o robô quebrou — é preciso atualizar o TikSocket",
}


class BridgeService:
    def __init__(self, config, store, tiktok, chatwoot):
        self.config = config
        self.store = store
        self.tiktok = tiktok
        self.chatwoot = chatwoot
        self.log = logging.getLogger("ponte")
        self.connection = "desconhecido"
        self.last_error = ""
        self.last_dm_at = None
        self.last_comment_at = None
        self.last_send_at = None
        self.counters = {
            "dm_recebida": 0,
            "comentario_recebido": 0,
            "enviada": 0,
            "erro": 0,
        }
        self.recent_lines = deque(maxlen=100)
        self.last_qr = None
        self.last_prompt = None
        # Último estado/vista do login: serve para não reinjetar QR ou
        # prompt fantasma fora do estado deles e para a página continuar
        # mostrando algo enquanto um envio de código está em andamento.
        self._last_login_state = ""
        self._last_login_view = None
        # Serializa as ações de login (enviar código, pedir QR, tocar em
        # Email): dois toques ao mesmo tempo não podem disputar a tela
        # do TikTok. RLock porque tap_email_option chama login_display.
        self._login_lock = threading.RLock()
        # Foto da tela do TikTok com o código digitado (prova visual do
        # envio): só em memória, expira em 10 min, nunca vai para log
        # nem para disco. O código em si também nunca é registrado.
        self.code_screenshot = None
        self.code_screenshot_at = 0.0
        self._qr_cache = None
        self._qr_cache_at = 0.0
        self._stop = threading.Event()
        self._my_username = None
        self._disconnect_alert_sent = False
        self._outbound_seen = set()
        self._outbound_lock = threading.Lock()
        # Pop-ups da caixinha: alimentados pelo listener único da ponte.
        self.dm_inbox = EventInbox()
        # Cache curto dos comentários da caixinha (quando religados).
        self._caixinha_comments_lock = threading.Lock()
        self._caixinha_comments_cache = {}
        # Prioridade máxima do envio (2026-12-24): resposta da agente
        # nunca espera atrás de varredura de comentário/vídeo/notificação.
        # Varredura não inicia enquanto há envio ativo; envio não espera
        # varredura já em andamento aqui na ponte (quem serializa a tela
        # é o TikSocket, com a mesma prioridade no patch 0005).
        self._send_priority = threading.Condition()
        self._sends_active = 0
        self._scan_pause_until = 0.0
        self._scan_backoff_until = 0.0
        self._rate_limit_backoff = RATE_LIMIT_BACKOFF_START_SECONDS
        self._login_flow_started_at = 0.0
        self._confirming_logged_out = False
        self._scan_pause_logged = False
        self._comments_bootstrapped = (
            self.store.get_state("comments_bootstrapped") == "1"
        )
        # Trava de status real: "Conectado" só após leitura autenticada
        # recente; logged_out para consultas e avisa uma vez (ordem da
        # Gleice, 2026-12-24). Aviso único vai para a equipe no Chatwoot.
        self.guard = StatusGuard(alert=lambda _msg: self._disconnect_alert())
        try:
            self.guard.log_volume(
                os.path.ismount(getattr(config, "data_dir", "/data") or "/data"),
                process="ponte",
            )
        except Exception:  # noqa: BLE001 - registro nunca derruba a ponte
            pass
        self._block_words = [
            word.strip().lower()
            for word in (config.comment_block_words or "").split(",")
            if word.strip()
        ]

    # -- cadastro da caixa (endpoint /register-inbox) --------------------

    def effective_inbox_identifier(self):
        """Identifier da caixa a usar agora: env primeiro, senão o cadastro
        feito pelo endpoint. String vazia quando não há caixa nenhuma."""
        if self.config.chatwoot_inbox_identifier:
            return self.config.chatwoot_inbox_identifier
        registered = self.store.registered_inbox()
        return (registered or {}).get("identifier") or ""

    def effective_webhook_secret(self):
        """Secret do webhook a usar agora: env primeiro, senão o cadastro
        feito pelo endpoint. String vazia quando não há caixa nenhuma."""
        if self.config.chatwoot_webhook_secret:
            return self.config.chatwoot_webhook_secret
        registered = self.store.registered_inbox()
        return (registered or {}).get("secret") or ""

    def has_inbox(self):
        return bool(self.effective_inbox_identifier())

    def register_inbox(self, identifier, secret, webhook_url=None, inbox_name=None):
        """Grava o cadastro vindo do Chatwoot (POST /register-inbox)."""
        self.store.save_registered_inbox(identifier, secret, webhook_url, inbox_name)
        label = inbox_name or identifier
        self.note(f"Caixa cadastrada pelo Chatwoot: {label} (identifier {identifier})")

    # -- utilidades -----------------------------------------------------

    def note(self, message):
        line = f"{time.strftime('%Y-%m-%d %H:%M:%S')} {message}"
        self.recent_lines.append(line)
        self.log.info(message)

    def stop(self):
        self._stop.set()

    @staticmethod
    def _now():
        return time.strftime("%Y-%m-%d %H:%M:%S")

    def _friendly_error(self, exc):
        code = getattr(exc, "code", "") or ""
        if code in _FRIENDLY_ERRORS:
            return _FRIENDLY_ERRORS[code]
        text = str(exc)[:200]
        return text or "erro desconhecido"

    # -- trava de status real -------------------------------------------

    @staticmethod
    def _is_logged_out(exc):
        code = str(getattr(exc, "code", "") or "").lower()
        text = str(exc or "").lower()
        return code == "logged_out" or any(
            marker in text
            for marker in ("logged_out", "login expired", "session ended")
        )

    def _confirm_logged_out(self, process):
        """Confirma queda com leitura autenticada de verdade.

        Sinal espurio do listener/poll nao derruba sessao boa: se me()
        responde, ignora e registra. So falha logged_out na prova
        para tudo. Erro de ritmo/rede nao confirma nem conecta.
        """
        if self._confirming_logged_out:
            return False
        self._confirming_logged_out = True
        try:
            self.tiktok.me()
        except Exception as exc:  # noqa: BLE001
            if self._is_logged_out(exc):
                self.connection = "fechado"
                self.guard.on_logged_out(process=process)
                self.guard.log_outbound(
                    "logged_out_confirmado", process=process,
                    motivo="leitura_autenticada_falhou")
                return True
            self.guard.log_outbound(
                "logged_out_nao_confirmado", process=process,
                motivo=str(getattr(exc, "code", "") or "erro_leitura")[:40])
            return False
        finally:
            self._confirming_logged_out = False
        if not self.guard.mark_authenticated_read(process="ponte-confirmacao"):
            # Trava ja parada por logged_out: leitura nao religa sozinha
            # nem pode registrar "sessao viva" falsa.
            self.connection = "fechado"
            return False
        self.connection = "aberto"
        self.guard.log_outbound(
            "logged_out_suspeito_ignorado", process=process,
            motivo="leitura_autenticada_ok")
        self.note("Sinal de queda ignorado: leitura autenticada confirmou sessao viva")
        return False

    def _guard_logged_out(self, exc, process, suspect=False):
        if not self._is_logged_out(exc):
            return False
        if suspect:
            return self._confirm_logged_out(process)
        # Falha logged_out numa leitura central (chats/envio/reload)
        # ja e a confirmacao: para tudo sem consultar de novo.
        self.connection = "fechado"
        self.guard.on_logged_out(process=process)
        return True

    def _pause_scans_after_login(self):
        self._scan_pause_until = time.monotonic() + POST_LOGIN_SCAN_PAUSE_SECONDS
        self._scan_pause_logged = False
        self.guard.log_outbound(
            "varredura_pausada_pos_login",
            pausa_s=POST_LOGIN_SCAN_PAUSE_SECONDS)

    def status_text(self):
        return self.guard.status_text()

    def reload_session(self, manual=False):
        """Recarrega a sessao salva e prova com leitura autenticada.

        Respeita a trava: parado por logged_out, so entra como retomada
        manual explicita (manual=True, acao autenticada da dona); sem
        isso falha visivel sem consultar. Recarregar NAO marca
        conectado: so a leitura autenticada (chats) marca.
        """
        if not self.guard.allow_query():
            if not manual:
                return {"reloaded": False, "probe_ok": False,
                        "error": "parado por logged_out: recarga so como retomada manual"}
            self.guard.manual_resume()
        try:
            result = self.tiktok.reload_session()
        except Exception as exc:  # noqa: BLE001
            self._guard_logged_out(exc, "ponte-reload")
            return {"reloaded": False, "probe_ok": False, "error": str(exc)[:200]}
        try:
            self.tiktok.chats()
        except Exception as exc:  # noqa: BLE001
            self._guard_logged_out(exc, "ponte-reload-prova")
            return {"reloaded": True, "probe_ok": False, "error": str(exc)[:200],
                    "result": result}
        self.guard.mark_authenticated_read(process="ponte-reload")
        self.connection = "aberto"
        self.last_error = ""
        return {"reloaded": True, "probe_ok": True, "result": result}

    # -- escuta de DMs (SSE) --------------------------------------------

    def sse_loop(self):
        backoff = 5
        while not self._stop.is_set():
            if not self.guard.allow_query():
                # Parado por logged_out: zero reconexão/consulta até a
                # retomada manual dela (pedir QR/enviar código).
                self._stop.wait(5)
                continue
            try:
                self.note("Conectando ao TikSocket (eventos)...")
                for event, payload in self.tiktok.events():
                    if self._stop.is_set():
                        return
                    backoff = 5
                    self.handle_event(event, payload)
                # O stream fechou sem erro: espera antes de reconectar.
                self.note(f"Stream de eventos fechou; reconectando em {backoff}s")
            except Exception as exc:  # noqa: BLE001 - reconectar sempre
                self.last_error = f"eventos: {exc}"
                if self._guard_logged_out(exc, "ponte-sse"):
                    self.note("Sessão caiu (logged_out): consultas paradas até retomada manual")
                    continue
                self.note(f"Eventos do TikTok caíram ({exc}); tentando de novo em {backoff}s")
            self._stop.wait(backoff)
            backoff = min(backoff * 2, 60)

    def handle_event(self, event, payload):
        if event == "_connected":
            self.connection = "aberto"
            self.resync()
            return
        if event == "connection.update":
            connection = (payload or {}).get("connection", "")
            reason = str((payload or {}).get("reason") or "").lower()
            if connection == "open":
                # "open" sozinho NÃO é prova de login: conectado só após
                # leitura autenticada (resync/chats, me, poll ok).
                self.connection = "aberto"
                self.last_error = ""
                self.last_qr = None
                self.last_prompt = None
                if self._login_flow_started_at:
                    self._pause_scans_after_login()
                    self._login_flow_started_at = 0.0
                # Prova a sessão de verdade depois do open (inclusive no
                # login novo por QR); resync só marca conectado se chats ok.
                self.resync()
            elif connection == "close":
                if reason == "logged_out":
                    # O listener do TikSocket só emite close/logged_out
                    # quando a sessão do inbox caiu de verdade. Consultar
                    # /me aqui reabria a sessão do app.py (open) e
                    # reiniciava o listener em loop; para tudo na hora.
                    self.connection = "fechado"
                    self.last_qr = None
                    self.last_prompt = None
                    self.guard.on_logged_out(process="ponte-eventos")
                    self.guard.log_outbound(
                        "logged_out_confirmado", process="ponte-eventos",
                        motivo="listener_logged_out")
                else:
                    self._confirm_logged_out("ponte-eventos")
            elif connection:
                self.connection = str(connection)
            return
        if event == "qr":
            self.connection = "qr"
            self.last_prompt = None
            self.note("TikTok pediu novo login por QR — veja a página de status")
            return
        if event == "qr.status":
            return
        if event == "verify":
            self.connection = "verificacao"
            self.last_prompt = payload if isinstance(payload, dict) else None
            self.note("TikTok pediu verificação — veja a página de status")
            return
        if event == "messages.upsert":
            if self.guard.allow_query():
                self.guard.mark_authenticated_read(process="ponte-listener")
            chat = (payload or {}).get("chat") or {}
            for message in (payload or {}).get("messages") or []:
                self.handle_dm_message(chat, message)
            return
        if event == "chats.update":
            # O listener do TikSocket relê as conversas a cada ~25s; cada
            # rodada bem-sucedida é leitura autenticada de verdade. Sem
            # isso o status expirava em 10 min parado e a página pedia QR
            # mesmo com a sessão aberta.
            if self.guard.allow_query():
                self.guard.mark_authenticated_read(process="ponte-listener")
            return
        # comments.upsert só existe para comentários feitos por nós mesmos.
        # Comentários de outras pessoas chegam pelo poll de 5 min.

    def resync(self):
        """Depois de (re)conectar, busca o que chegou enquanto estava fora."""
        if not self.guard.allow_query():
            return
        try:
            chats = self.tiktok.chats()
        except Exception as exc:  # noqa: BLE001
            if self._guard_logged_out(exc, "ponte-resync"):
                self.note("Sessão caiu (logged_out) no resync: consultas paradas")
                return
            self.note(f"Não consegui listar as conversas para sincronizar: {exc}")
            return
        if isinstance(chats, list):
            # Leitura autenticada de verdade: só agora pode ser Conectado.
            self.guard.mark_authenticated_read(process="ponte-resync")
            self._disconnect_alert_sent = False
        if not isinstance(chats, list):
            return
        for chat in chats:
            if not isinstance(chat, dict) or not chat.get("unread"):
                continue
            chat_id = chat.get("id")
            if not chat_id:
                continue
            try:
                messages = self.tiktok.messages(chat_id)
            except Exception as exc:  # noqa: BLE001
                if self._guard_logged_out(exc, "ponte-resync"):
                    return
                self.note(f"Não consegui ler as mensagens de {chat_id}: {exc}")
                continue
            for message in messages or []:
                self.handle_dm_message(chat, message)

    # -- DM chegando ------------------------------------------------------

    def handle_dm_message(self, chat, message):
        if not isinstance(message, dict):
            return
        if message.get("from_me"):
            return
        self.dm_inbox.publish(chat, message)
        msg_id = str(message.get("id") or message.get("server_id") or "")
        if not msg_id:
            return
        if self.store.was_delivered("dm", msg_id):
            return
        chat_id = str(chat.get("id") or message.get("chat_id") or "")
        if not chat_id:
            return
        kind = message.get("kind") or "text"
        text = (message.get("text") or "").strip()
        attachments = []
        if kind == "image" and message.get("image"):
            data = self._download_image(message.get("image"))
            if data:
                attachments.append(("imagem.jpg", "image/jpeg", data))
            if not text:
                text = "[imagem]"
        elif kind == "sticker":
            text = text or "[figurinha]"
        elif kind == "video_share":
            text = text or "[vídeo compartilhado]"
        elif kind == "unsupported":
            text = text or "[mensagem não suportada pelo robô]"
        if not text and not attachments:
            return
        if not self.has_inbox():
            # Sem caixa cadastrada (nem env, nem endpoint): aguarda. Não
            # marca como entregue — tenta de novo na próxima sincronização.
            self.note(f"DM {msg_id} aguardando: nenhuma caixa cadastrada ainda")
            return
        peer = chat.get("name") or "TikTok"
        source_id = f"tiktok-chat-{chat_id}"
        try:
            self.chatwoot.ensure_contact(
                source_id,
                str(peer),
                avatar_url=chat.get("avatar") or None,
                custom_attributes={
                    "tiktok_chat_id": chat_id,
                    "tiktok_username": str(chat.get("name") or ""),
                },
            )
            display_id = self.store.get_conversation(chat_id)
            if not display_id:
                display_id = self.chatwoot.ensure_conversation(
                    source_id, {"tiktok_tipo": "dm", "tiktok_chat_id": chat_id}
                )
                if display_id:
                    self.store.save_conversation(chat_id, source_id, display_id)
            if not display_id:
                self.note(f"Não consegui abrir a conversa no Chatwoot (chat {chat_id})")
                return
            created = self.chatwoot.create_message(
                source_id,
                display_id,
                text,
                echo_id=f"tiktok-dm-{msg_id}",
                attachments=attachments or None,
            )
            chatwoot_id = created.get("id") if isinstance(created, dict) else None
            self.store.mark_delivered("dm", msg_id, chatwoot_id)
            self.counters["dm_recebida"] += 1
            self.last_dm_at = self._now()
            self.note(f"DM entregue no Chatwoot (chat {chat_id}, msg {msg_id})")
        except Exception as exc:  # noqa: BLE001 - tenta de novo na próxima sincronização
            self.counters["erro"] += 1
            self.last_error = str(exc)
            self.note(f"Falha ao entregar DM {msg_id}: {exc}")

    def _download_image(self, url):
        try:
            return self.tiktok.download(url)
        except Exception as exc:  # noqa: BLE001
            self.note(f"Não consegui baixar a imagem da DM ({url}): {exc}")
            return None

    # -- prioridade do envio sobre varreduras -----------------------------

    def _send_begin(self):
        with self._send_priority:
            self._sends_active += 1

    def _send_end(self):
        with self._send_priority:
            self._sends_active = max(0, self._sends_active - 1)
            self._send_priority.notify_all()

    def _wait_scan_turn(self, what):
        """Varredura espera o envio terminar; nunca o contrário."""
        started = time.monotonic()
        with self._send_priority:
            while self._sends_active > 0 and not self._stop.is_set():
                self._send_priority.wait(timeout=1.0)
        waited = time.monotonic() - started
        if waited >= 1.0:
            self.guard.log_outbound(
                "varredura_pausada_envio", tipo=what,
                espera_s=round(waited, 1),
            )
        return not self._stop.is_set()

    # -- caixinha: mesma sessão/cliente da ponte (só a tela é separada) ----

    def _caixinha_guard(self):
        if not self.guard.allow_query():
            raise RuntimeError(
                "sessão do TikTok desconectada — escaneie o QR de novo na página de status"
            )

    def caixinha_chats(self):
        self._caixinha_guard()
        try:
            chats = self.tiktok.chats()
        except Exception as exc:  # noqa: BLE001
            self._guard_logged_out(exc, "ponte-caixinha")
            raise
        if not isinstance(chats, list):
            raise RuntimeError("resposta inesperada ao listar as conversas")
        self.guard.mark_authenticated_read(process="ponte-caixinha")
        return chats

    def caixinha_messages(self, chat_id):
        self._caixinha_guard()
        try:
            messages = self.tiktok.messages(chat_id)
        except Exception as exc:  # noqa: BLE001
            self._guard_logged_out(exc, "ponte-caixinha")
            raise
        if not isinstance(messages, list):
            raise RuntimeError("resposta inesperada ao ler as mensagens")
        self.guard.mark_authenticated_read(process="ponte-caixinha")
        return messages

    def caixinha_send_dm(self, chat_id, text):
        self._caixinha_guard()
        client_id = f"caixinha-{uuid.uuid4().hex[:16]}"
        self._send_begin()
        try:
            for attempt in (1, 2):
                try:
                    result = self.tiktok.send_message(chat_id, text, client_id=client_id)
                    pending = isinstance(result, dict) and bool(result.get("pending"))
                    self.counters["enviada"] += 1
                    self.last_send_at = self._now()
                    self.note(
                        f"Resposta enviada pelo painel (chat ...{str(chat_id)[-4:]})"
                        + (" — bolha apareceu; confirmação do servidor pendente" if pending else "")
                    )
                    return result
                except Exception as exc:  # noqa: BLE001
                    status = getattr(exc, "status", None)
                    if attempt == 1 and status in (502, 503):
                        continue
                    self.counters["erro"] += 1
                    self.last_error = str(exc)
                    self.note(f"Resposta NÃO enviada pelo painel: {self._friendly_error(exc)}")
                    self._guard_logged_out(exc, "ponte-painel")
                    raise
        finally:
            self._send_end()

    def caixinha_comments(self, limit_posts=1, force=False):
        if not self.comments_enabled:
            return {
                "username": "",
                "me": {},
                "posts": [],
                "error": "Comentários desligados (DM-only).",
            }
        limit_posts = max(1, min(int(limit_posts), 5))
        with self._caixinha_comments_lock:
            cache = self._caixinha_comments_cache.get(limit_posts)
            if not force and cache and time.time() - cache["at"] < 60:
                return cache["data"]
        self._caixinha_guard()
        try:
            me = self.tiktok.me()
        except Exception as exc:  # noqa: BLE001
            self._guard_logged_out(exc, "ponte-caixinha")
            raise
        profile = me.get("profile") if isinstance(me, dict) else None
        username = (profile or {}).get("username") or ""
        result = {"username": username, "me": me, "posts": [], "error": ""}
        if not username:
            result["error"] = "não descobri seu usuário do TikTok (sessão pode não estar conectada)"
            return result
        try:
            posts = self.tiktok.user_posts(username, limit=limit_posts)
        except Exception as exc:  # noqa: BLE001
            self._guard_logged_out(exc, "ponte-caixinha")
            result["error"] = self._friendly_error(exc)
            return result
        for post in posts or []:
            if not isinstance(post, dict) or not post.get("id"):
                continue
            post_id = post.get("id")
            try:
                comments = self.tiktok.post_comments(post_id, limit=50)
            except Exception as exc:  # noqa: BLE001
                self._guard_logged_out(exc, "ponte-caixinha")
                result["posts"].append({
                    "id": post_id, "url": post.get("url"), "comments": [],
                    "error": self._friendly_error(exc),
                })
                continue
            result["posts"].append({
                "id": post_id,
                "url": post.get("url"),
                "caption": post.get("description") or post.get("caption") or "",
                "comments": comments if isinstance(comments, list) else [],
                "error": "",
            })
        with self._caixinha_comments_lock:
            self._caixinha_comments_cache[limit_posts] = {"at": time.time(), "data": result}
        return result

    def caixinha_reply_comment(self, post_id, comment_id, text):
        if not self.comments_enabled:
            raise RuntimeError("Comentários desligados (DM-only).")
        if len(text) > COMMENT_MAX_CHARS:
            raise ValueError(
                f"resposta tinha {len(text)} caracteres; o TikTok só aceita até "
                f"{COMMENT_MAX_CHARS} em comentário"
            )
        self._caixinha_guard()
        self._send_begin()
        try:
            self.tiktok.reply_comment(post_id, comment_id, text)
            self.counters["enviada"] += 1
            self.last_send_at = self._now()
            self.note(f"Resposta de comentário enviada pelo painel no TikTok ({comment_id})")
        except Exception as exc:  # noqa: BLE001
            self.counters["erro"] += 1
            self.last_error = str(exc)
            self.note(f"Resposta de comentário NÃO enviada pelo painel: {self._friendly_error(exc)}")
            self._guard_logged_out(exc, "ponte-painel")
            raise
        finally:
            self._send_end()

    # -- comentários (poll de 5 min, desligado por padrão) ----------------

    @property
    def comments_enabled(self):
        return bool(getattr(self.config, "comments_enabled", False))

    def comment_loop(self):
        if not self.comments_enabled:
            self.note("Comentários desligados (DM-only): nenhuma varredura de comentários/vídeos")
            return
        while not self._stop.is_set():
            try:
                self.poll_comments()
            except Exception as exc:  # noqa: BLE001
                self.note(f"Falha no poll de comentários: {exc}")
            self._stop.wait(self.config.comment_poll_seconds)

    def poll_comments(self):
        if not self.comments_enabled:
            return
        if not self.guard.allow_query():
            return
        now = time.monotonic()
        if now < self._scan_pause_until or now < self._scan_backoff_until:
            if not self._scan_pause_logged:
                self._scan_pause_logged = True
                self.guard.log_outbound(
                    "varredura_adiada",
                    espera_s=int(max(self._scan_pause_until,
                                     self._scan_backoff_until) - now))
            return
        seen_posts = set()
        if not self._wait_scan_turn("notificacoes"):
            return
        try:
            notices = self.tiktok.notifications(kind="comment", count=30)
        except Exception as exc:  # noqa: BLE001
            if str(getattr(exc, "code", "") or "") == "rate_limited" or getattr(exc, "status", 0) == 429:
                self._scan_backoff_until = time.monotonic() + self._rate_limit_backoff
                self._scan_pause_logged = False
                self.guard.log_outbound(
                    "rate_limit_backoff", process="ponte-poll",
                    espera_s=self._rate_limit_backoff)
                self._rate_limit_backoff = min(
                    self._rate_limit_backoff * 2,
                    RATE_LIMIT_BACKOFF_MAX_SECONDS)
                self.note("TikTok pediu ritmo menor nos comentarios: varredura pausada")
                return
            if self._guard_logged_out(exc, "ponte-poll", suspect=True):
                self.note("Sessão caiu (logged_out) no poll: consultas paradas")
                return
            self.note(f"Não consegui ler as notificações de comentário: {exc}")
            notices = []
        else:
            if isinstance(notices, list):
                self._rate_limit_backoff = RATE_LIMIT_BACKOFF_START_SECONDS
                self.guard.mark_authenticated_read(process="ponte-poll")
        if isinstance(notices, list):
            for notice in notices:
                if not isinstance(notice, dict):
                    continue
                post_id = notice.get("post_id")
                if post_id:
                    self._deliver_post_comments(post_id, None, seen_posts)
        try:
            username = self._my_username or self._fetch_my_username()
            if username and self._wait_scan_turn("videos"):
                posts = self.tiktok.user_posts(username, limit=5)
                if isinstance(posts, list):
                    for post in posts:
                        if not isinstance(post, dict):
                            continue
                        post_id = post.get("id")
                        if post_id:
                            self._deliver_post_comments(
                                post_id, post.get("url"), seen_posts
                            )
        except Exception as exc:  # noqa: BLE001
            if self._guard_logged_out(exc, "ponte-poll", suspect=True):
                return
            self.note(f"Não consegui varrer os vídeos recentes: {exc}")
        if not self._comments_bootstrapped:
            self._comments_bootstrapped = True
            self.store.set_state("comments_bootstrapped", "1")
            self.note("Primeira varredura de comentários concluída (antigos ignorados)")

    def _fetch_my_username(self):
        if not self.guard.allow_query():
            return None
        try:
            me = self.tiktok.me()
        except Exception as exc:  # noqa: BLE001
            self._guard_logged_out(exc, "ponte-me")
            self.note(f"Não consegui descobrir o usuário do TikTok: {exc}")
            return None
        if isinstance(me, dict) and me:
            self.guard.mark_authenticated_read(process="ponte-me")
        profile = me.get("profile") if isinstance(me, dict) else None
        username = profile.get("username") if isinstance(profile, dict) else None
        if username:
            self._my_username = username
        return username

    def _deliver_post_comments(self, post_id, post_url, seen_posts):
        if not self.comments_enabled:
            return
        post_key = str(post_id)
        if post_key in seen_posts:
            return
        seen_posts.add(post_key)
        if not self.guard.allow_query():
            return
        if not self._wait_scan_turn("comentarios"):
            return
        try:
            comments = self.tiktok.post_comments(post_id, limit=50)
        except Exception as exc:  # noqa: BLE001
            if self._guard_logged_out(exc, "ponte-poll", suspect=True):
                return
            self.note(f"Não consegui ler os comentários do vídeo {post_id}: {exc}")
            return
        if not isinstance(comments, list):
            return
        if post_url is None and self._wait_scan_turn("video"):
            try:
                post = self.tiktok.post(post_id)
                if isinstance(post, dict):
                    post_url = post.get("url")
            except Exception:  # noqa: BLE001
                post_url = None
        for comment in comments:
            self.handle_comment(comment, post_id, post_url)

    def _is_blocked(self, text):
        lowered = text.lower()
        return any(word in lowered for word in self._block_words)

    def handle_comment(self, comment, post_id, post_url):
        if not isinstance(comment, dict):
            return
        comment_id = str(comment.get("id") or "")
        if not comment_id:
            return
        if self.store.was_delivered("comment", comment_id):
            return
        text = (comment.get("text") or "").strip()
        if not text:
            return
        if not self._comments_bootstrapped:
            # Primeira varredura: marca como visto sem criar conversa.
            self.store.mark_delivered("comment", comment_id, None)
            return
        if self._is_blocked(text):
            self.store.mark_delivered("comment", comment_id, None)
            self.note(f"Comentário {comment_id} ignorado (palavra bloqueada)")
            return
        if not self.has_inbox():
            # Sem caixa cadastrada: aguarda, sem marcar como entregue.
            self.note(f"Comentário {comment_id} aguardando: nenhuma caixa cadastrada ainda")
            return
        username = (comment.get("author") or "").strip()
        nickname = (comment.get("author_nickname") or "").strip()
        display_name = f"@{username}" if username else (nickname or "TikTok")
        source_id = f"tiktok-user-{username}" if username else "tiktok-user-desconhecido"
        try:
            self.chatwoot.ensure_contact(
                source_id,
                display_name,
                custom_attributes={
                    "tiktok_username": username,
                    "tiktok_user_id": username,
                },
            )
            display_id = self.store.get_comment_conversation(comment_id)
            if not display_id:
                display_id = self.chatwoot.ensure_conversation(
                    source_id,
                    {
                        "tiktok_tipo": "comentario",
                        "tiktok_post_id": str(post_id),
                        "tiktok_post_url": post_url or "",
                        "tiktok_comment_id": comment_id,
                    },
                )
                if display_id:
                    self.store.save_comment_conversation(comment_id, display_id, post_id)
                    self.store.save_display_map(display_id, source_id)
            if not display_id:
                self.note(f"Não consegui abrir a conversa do comentário {comment_id}")
                return
            content = f"{text}\n\nVídeo: {post_url}" if post_url else text
            created = self.chatwoot.create_message(
                source_id, display_id, content, echo_id=f"tiktok-comment-{comment_id}"
            )
            chatwoot_id = created.get("id") if isinstance(created, dict) else None
            self.store.mark_delivered("comment", comment_id, chatwoot_id)
            self.counters["comentario_recebido"] += 1
            self.last_comment_at = self._now()
            self.note(f"Comentário entregue no Chatwoot ({comment_id})")
        except Exception as exc:  # noqa: BLE001 - tenta de novo no próximo poll
            self.counters["erro"] += 1
            self.last_error = str(exc)
            self.note(f"Falha ao entregar comentário {comment_id}: {exc}")

    # -- resposta saindo (webhook do Chatwoot) -----------------------------

    def handle_outbound(self, payload):
        """Recebe o payload do webhook message_created do Chatwoot.

        Só reage a mensagem de saída, não privada, de conversa TikTok.
        """
        if not isinstance(payload, dict):
            return
        if payload.get("event") != "message_created":
            return
        if payload.get("message_type") != "outgoing":
            return
        if payload.get("private"):
            return
        conversation = payload.get("conversation") or {}
        attrs = conversation.get("custom_attributes") or {}
        tipo = attrs.get("tiktok_tipo")
        if tipo not in ("dm", "comentario"):
            return
        content = (payload.get("content") or "").strip()
        message_id = payload.get("id")
        display_id = conversation.get("id")
        if message_id is not None:
            with self._outbound_lock:
                if message_id in self._outbound_seen:
                    self.guard.log_outbound("webhook_duplicado_ignorado", message_id=message_id)
                    return
                self._outbound_seen.add(message_id)
        self.guard.log_outbound(
            "webhook_recebido", tipo=tipo, message_id=message_id,
            display_id=display_id, chars=len(content),
        )
        if not self.guard.allow_query():
            self._notify_agent(
                display_id,
                "Não consegui enviar no TikTok: o robô está desconectado "
                "(sessão caiu) e as consultas estão paradas até a retomada "
                "manual na página de status.",
            )
            return
        if tipo == "dm":
            self._send_dm(display_id, attrs.get("tiktok_chat_id"), content, payload, message_id)
        else:
            self._reply_comment(
                display_id,
                attrs.get("tiktok_post_id"),
                attrs.get("tiktok_comment_id"),
                content,
                message_id,
            )

    def _send_dm(self, display_id, chat_id, content, payload, message_id):
        if not chat_id:
            self.counters["erro"] += 1
            self.last_error = "conversa sem identificador do TikTok"
            self.guard.log_outbound("envio_falhou", motivo="sem_identificador", message_id=message_id)
            self.note("Resposta NÃO enviada: conversa sem identificador do TikTok")
            self._notify_agent(
                display_id,
                "Não consegui enviar no TikTok: esta conversa não tem o "
                "identificador da pessoa guardado, então não envio no escuro.",
            )
            return
        attachments = payload.get("attachments") or []
        if not content and attachments:
            self._notify_agent(
                display_id,
                "O anexo não foi enviado: a DM do TikTok só aceita texto. "
                "Escreva a mensagem em texto para enviar.",
            )
            return
        if not content:
            return
        client_id = f"chatwoot-{message_id}"
        self._send_begin()
        try:
            self._send_dm_attempts(display_id, chat_id, content, message_id, client_id)
        finally:
            self._send_end()

    def _send_dm_attempts(self, display_id, chat_id, content, message_id, client_id):
        for attempt in (1, 2):
            try:
                self.guard.log_outbound(
                    "envio_tentativa", tentativa=attempt, message_id=message_id,
                    chat_tail=str(chat_id)[-4:],
                )
                result = self.tiktok.send_message(chat_id, content, client_id=client_id)
                # Igual à caixinha local: se o TikSocket devolveu sem erro, a
                # bolha já apareceu na conversa. `pending` só avisa que o
                # TikTok não mostrou o msg-<id> de confirmação no DOM em 12 s
                # (acontece sempre em algumas sessões); não é falha e não
                # pode virar aviso de erro nem retry (duplicaria).
                pending = isinstance(result, dict) and bool(result.get("pending"))
                self.counters["enviada"] += 1
                self.last_send_at = self._now()
                self.guard.log_outbound(
                    "envio_entregue", tentativa=attempt, message_id=message_id,
                    confirmacao="bolha_pendente" if pending else "servidor",
                )
                self.note(
                    f"Resposta enviada no TikTok (chat ...{str(chat_id)[-4:]})"
                    + (" — bolha apareceu; confirmação do servidor pendente"
                       if pending else "")
                )
                return
            except Exception as exc:  # noqa: BLE001
                status = getattr(exc, "status", None)
                # Retry seguro: só erro explícito 502/503 do TikSocket,
                # uma vez, com o MESMO client_id — o TikSocket deduplica
                # por client_id e confere a bolha antes de redigitar.
                # Timeout nunca repete: resultado incerto, pode duplicar.
                if attempt == 1 and status in (502, 503):
                    self.guard.log_outbound(
                        "envio_retry", tentativa=attempt, status=status,
                        message_id=message_id,
                    )
                    continue
                self.counters["erro"] += 1
                self.last_error = str(exc)
                self.guard.log_outbound(
                    "envio_falhou", tentativa=attempt, status=status,
                    codigo=getattr(exc, "code", "") or type(exc).__name__,
                    message_id=message_id,
                )
                self.note(f"Resposta NÃO enviada no TikTok: {self._friendly_error(exc)}")
                self._guard_logged_out(exc, "ponte-envio")
                self._notify_agent(
                    display_id,
                    f"Não consegui enviar no TikTok: {self._friendly_error(exc)}",
                )
                return

    def _reply_comment(self, display_id, post_id, comment_id, content, message_id):
        if not self.comments_enabled:
            self.counters["erro"] += 1
            self.last_error = "comentários desligados (DM-only)"
            self.guard.log_outbound(
                "envio_falhou", motivo="comentarios_desligados",
                message_id=message_id)
            self.note("Resposta de comentário NÃO enviada: comentários desligados (DM-only)")
            self._notify_agent(
                display_id,
                "Não consegui enviar no TikTok: os comentários estão "
                "desligados e a ponte está só em DM.")
            return
        if not post_id or not comment_id:
            self.counters["erro"] += 1
            self.guard.log_outbound("envio_falhou", motivo="sem_identificador_comentario", message_id=message_id)
            self._notify_agent(display_id, "Não consegui responder no TikTok: conversa sem identificador do comentário/vídeo.")
            return
        if len(content) > COMMENT_MAX_CHARS:
            self._notify_agent(
                display_id,
                f"Sua resposta tinha {len(content)} caracteres e não foi enviada: "
                f"o TikTok só aceita até {COMMENT_MAX_CHARS} caracteres na resposta "
                "de comentário. Resuma e envie de novo.",
            )
            return
        if not content:
            return
        self._send_begin()
        try:
            self.tiktok.reply_comment(post_id, comment_id, content)
            self.counters["enviada"] += 1
            self.last_send_at = self._now()
            self.note(f"Resposta de comentário enviada no TikTok ({comment_id})")
        except Exception as exc:  # noqa: BLE001
            self.counters["erro"] += 1
            self.last_error = str(exc)
            self._guard_logged_out(exc, "ponte-envio")
            self._notify_agent(
                display_id,
                f"Não consegui responder o comentário no TikTok: {self._friendly_error(exc)}",
            )
        finally:
            self._send_end()

    def _notify_agent(self, display_id, text):
        """Cria uma mensagem de entrada na conversa para a agente ver."""
        if not display_id:
            self.note(f"Aviso não entregue (sem conversa): {text}")
            return
        source_id = self.store.get_source_by_display(display_id)
        if not source_id:
            self.note(f"Aviso não entregue (sem contato p/ conversa {display_id}): {text}")
            return
        try:
            self.chatwoot.create_message(
                source_id,
                display_id,
                text,
                echo_id=f"ponte-aviso-{uuid.uuid4().hex[:12]}",
            )
        except Exception as exc:  # noqa: BLE001
            self.note(f"Não consegui avisar a agente na conversa {display_id}: {exc}")

    # -- sessão caiu: avisa a equipe dentro do Chatwoot --------------------

    def _disconnect_alert(self):
        if self._disconnect_alert_sent:
            return
        self._disconnect_alert_sent = True
        if not self.has_inbox():
            self.note("Sessão do TikTok caiu, mas não há caixa cadastrada para avisar")
            return
        self.note("Sessão do TikTok caiu — avisando a equipe no Chatwoot")
        try:
            self.chatwoot.ensure_contact(STATUS_SOURCE_ID, "TikTok — status")
            display_id = self.chatwoot.ensure_conversation(
                STATUS_SOURCE_ID, {"tiktok_tipo": "status"}
            )
            if display_id:
                self.chatwoot.create_message(
                    STATUS_SOURCE_ID,
                    display_id,
                    "O robô do TikTok desconectou. Abra a página de status da ponte "
                    "e escaneie o QR de novo com o celular.",
                    echo_id=f"ponte-status-{int(time.time())}",
                )
        except Exception as exc:  # noqa: BLE001
            self.note(f"Não consegui avisar a desconexão no Chatwoot: {exc}")

    # -- página de status ---------------------------------------------------

    def _ghost_free(self, state):
        """QR/prompt guardados, só no estado em que eles fazem sentido.

        Fora de "qr" não se reinjeta QR velho e fora de "verify" não se
        reinjeta prompt velho: era isso que fazia a página mostrar QR
        fantasma depois da verificação (e vice-versa)."""
        return {
            "qr": self.last_qr if state == "qr" else {},
            "prompt": self.last_prompt if state == "verify" else {},
        }

    def login_display(self):
        """Estado atual do login para a página de status.

        Serializado com as ações de login pela mesma trava: enquanto um
        código está sendo enviado (pode levar dezenas de segundos), a
        consulta espera um pouco e, se não liberar, devolve a última
        vista conhecida marcada como ocupada — nunca QR/prompt de outro
        estado."""
        if not self._login_lock.acquire(timeout=3):
            view = dict(self._last_login_view or {})
            view.setdefault("state", self._last_login_state)
            ghosts = self._ghost_free(str(view.get("state") or ""))
            if not view.get("qr"):
                view["qr"] = ghosts["qr"]
            if not view.get("prompt"):
                view["prompt"] = ghosts["prompt"]
            view["busy"] = True
            return view
        try:
            return self._login_display_locked()
        finally:
            self._login_lock.release()

    def _login_display_locked(self):
        try:
            view = self.tiktok.login_state()
        except Exception as exc:  # noqa: BLE001
            ghosts = self._ghost_free(self._last_login_state)
            return {
                "error": str(exc),
                "state": self._last_login_state,
                "qr": ghosts["qr"],
                "prompt": ghosts["prompt"],
            }
        if not isinstance(view, dict):
            ghosts = self._ghost_free(self._last_login_state)
            return {
                "error": "resposta inesperada do TikSocket",
                "state": self._last_login_state,
                "qr": ghosts["qr"],
                "prompt": ghosts["prompt"],
            }
        view = dict(view)
        state = str(view.get("state") or "")
        self._last_login_state = state
        if state == "open":
            self.connection = "aberto"
        elif state == "qr":
            self.connection = "qr"
        elif state == "verify":
            self.connection = "verificacao"
        # Cache só do estado atual: saiu de "qr", o QR guardado morre;
        # saiu de "verify", o prompt guardado morre.
        if state == "qr" and view.get("qr"):
            self.last_qr = view.get("qr")
        if state != "qr":
            self.last_qr = None
        if state == "verify" and view.get("prompt"):
            self.last_prompt = view.get("prompt")
        if state != "verify":
            self.last_prompt = None
        if state == "qr":
            # Segura o mesmo QR por QR_CACHE_SECONDS: cada consulta ao
            # TikSocket pode devolver um QR novo e a página ficaria
            # trocando o código na tela, sem tempo de escanear.
            now = time.time()
            fresh_qr = view.get("qr") or {}
            if self._qr_cache and now - self._qr_cache_at < QR_CACHE_SECONDS:
                view["qr"] = self._qr_cache
                self.last_qr = self._qr_cache
            elif fresh_qr.get("image"):
                self._qr_cache = fresh_qr
                self._qr_cache_at = now
        else:
            self._qr_cache = None
            self._qr_cache_at = 0.0
            # QR fresco fora do estado "qr" é resto da tela anterior:
            # não mostrar (a pessoa escanearia um QR já consumido).
            view["qr"] = {}
        if state in ("open", "aberto"):
            view["prompt"] = {}
        # Reinjeta só o que pertence ao estado atual (a consulta pode
        # vir sem QR/prompt num instante de transição).
        if state == "qr" and not view.get("qr"):
            view["qr"] = self.last_qr or {}
        if state == "verify" and not view.get("prompt"):
            view["prompt"] = self.last_prompt or {}
        view.setdefault("qr", {})
        view.setdefault("prompt", {})
        # Status real da trava junto da vista: "open" não vira Conectado.
        view["guard_status"] = self.guard.status_text()
        view["guard_connected"] = self.guard.is_connected()
        view["guard_stopped"] = not self.guard.allow_query()
        if self._is_logged_out(view.get("status")) or self._is_logged_out(
            view.get("error")
        ):
            self._confirm_logged_out("ponte-login-state")
            view["guard_status"] = self.guard.status_text()
            view["guard_connected"] = False
            view["guard_stopped"] = True
        self._last_login_view = dict(view)
        return view

    def _login_action_lock(self, o_que):
        """Trava das ações de login sem fila: se já há uma em andamento,
        erro visível na hora em vez de enfileirar um segundo toque."""
        if not self._login_lock.acquire(blocking=False):
            raise RuntimeError(
                f"já há uma ação de login em andamento — aguarde terminar "
                f"antes de {o_que}; não clique de novo"
            )

    def tap_email_option(self):
        """Toca na opção "Email" da janela de verificação do TikTok, para
        ele enviar o código por email. Quando o TikTok lista os botões,
        clica o Email pelo número (não erra quando o modal muda de lugar);
        quando não lista — o caso comum nessa janela — toca na posição
        onde o Email aparece (0.50, 0.55, a mesma do painel do Chatwoot)."""
        self._login_action_lock("pedir o código por email outra vez")
        try:
            self.guard.manual_resume()  # retomada manual explícita dela
            self._disconnect_alert_sent = False
            view = self.login_display()
            prompt = view.get("prompt") or {}
            for pos, button in enumerate(prompt.get("buttons") or []):
                # O TikTok escreve "E-mail" (com hífen) e às vezes só o
                # endereço mascarado: "email" puro não casava e caía no
                # toque por coordenada, que errava o botão.
                label = str(button.get("label") or "").strip().lower()
                compact = label.replace("-", "").replace(" ", "")
                if "email" in compact or "@" in label:
                    index = button.get("i")
                    self.tiktok.press(int(index) if index is not None else pos)
                    return
            self.tiktok.tap(0.5, 0.55)
        finally:
            self._login_lock.release()

    def request_new_qr(self):
        """Pede um QR novo ao TikSocket e limpa QR/prompt guardados, para
        a página não mostrar o antigo (nem prompt fantasma) enquanto o
        novo não chega."""
        self._login_action_lock("pedir outro QR")
        try:
            now = time.monotonic()
            if (self._login_flow_started_at
                    and now - self._login_flow_started_at < LOGIN_FLOW_SINGLE_SECONDS
                    and self.guard.allow_query()):
                self.guard.log_outbound(
                    "qr_concorrente_ignorado", process="ponte-login")
                self.note("QR ja em andamento: pedido repetido ignorado para nao derrubar o login")
                return {"state": "qr", "status": "login_em_andamento",
                        "qr": self.last_qr or {}}
            self._login_flow_started_at = now
            self.guard.manual_resume()  # retomada manual; não marca conectado
            self._disconnect_alert_sent = False
            self._qr_cache = None
            self._qr_cache_at = 0.0
            self.last_qr = None
            self.last_prompt = None
            self._last_login_view = None
            self.code_screenshot = None
            self.code_screenshot_at = 0.0
            return self.tiktok.request_qr()
        finally:
            self._login_lock.release()

    def submit_code(self, code):
        """Envia o código de verificação ao TikTok pelo TikSocket.

        Sucesso só com prova completa do robô: código digitado no campo
        (code_typed) E botão de confirmação clicado (clicked). Robô
        velho, que não devolve esses campos, é erro visível pedindo
        atualizar ponte e robô juntos — nunca "enviado" sem clique, que
        era o defeito original (Enter no vazio respondendo sucesso).
        A foto-prova (campo mascarado) é guardada mesmo quando o clique
        falha, para a página mostrar onde parou. O código em si nunca
        vai para log.
        """
        digits = re.sub(r"\D+", "", str(code or ""))
        if not (4 <= len(digits) <= 12):
            raise ValueError("código inválido: confira os dígitos e tente de novo")
        self._login_action_lock("enviar o código outra vez")
        try:
            self.guard.manual_resume()  # retomada manual; não marca conectado
            self._disconnect_alert_sent = False
            try:
                result = self.tiktok.submit_code(digits)
            except Exception as exc:
                self.note(f"Código de verificação NÃO enviado ao TikTok: {exc}")
                raise
            result = result if isinstance(result, dict) else {}
            shot = result.get("code_screenshot") or ""
            if isinstance(shot, str) and shot.startswith("data:image/") and "," in shot:
                try:
                    self.code_screenshot = base64.b64decode(shot.split(",", 1)[1])
                    self.code_screenshot_at = time.time()
                except ValueError:
                    self.code_screenshot = None
                    self.code_screenshot_at = 0.0
            if result.get("code_typed") is not True or result.get("clicked") is not True:
                if "code_typed" not in result or "clicked" not in result:
                    detalhe = (
                        "o robô não confirmou digitação e clique (robô "
                        "desatualizado?) — atualize a ponte e o robô juntos; "
                        "o código NÃO foi confirmado como enviado"
                    )
                elif result.get("code_typed") is not True:
                    detalhe = (
                        "o robô não conseguiu digitar o código na tela do "
                        "TikTok — o código NÃO foi enviado"
                    )
                else:
                    detalhe = str(result.get("error") or "").strip() or (
                        "o botão de confirmação do TikTok não foi clicado — "
                        "o código NÃO foi enviado"
                    )
                self.note(f"Código de verificação NÃO enviado ao TikTok: {detalhe}")
                raise RuntimeError(detalhe)
            outcome = str(result.get("outcome") or "unknown")
            if outcome == "rejected":
                self.note(
                    "Código de verificação clicado no TikTok, mas recusado "
                    "(errado ou expirado) — confira e envie outro"
                )
            elif outcome == "accepted_or_advanced":
                # Registro sem código/token/cookie. Sessão salva é do
                # tiksocket (imagem externa): a ponte registra que não
                # enxerga o arquivo: sessao_salva fica para o tiksocket.
                self.guard.log_login_accepted(process="ponte")
                self._start_session_watch()
                self.note(
                    "Código de verificação digitado e confirmado no TikTok "
                    "(a tela avançou; foto mascarada na página da ponte)"
                )
            else:
                self.note(
                    "Código de verificação digitado e botão clicado no "
                    "TikTok; aguardando a confirmação dele"
                )
            return {
                "state": result.get("state") or "",
                "status": result.get("status") or "",
                "profile": result.get("profile") or {},
                "code_typed": True,
                "clicked": True,
                "clicked_via": str(result.get("clicked_via") or ""),
                "outcome": outcome,
                "has_code_screenshot": bool(self.code_screenshot),
            }
        finally:
            self._login_lock.release()

    # Espera por sessão após login aceito: só observa a trava (sem
    # consultar o TikTok por conta própria) e registra o resultado.
    _session_watch_timeout_s = 120
    _session_watch_interval_s = 2

    def _start_session_watch(self):
        self.guard.log_session_wait_start(
            timeout_s=self._session_watch_timeout_s, process="ponte")
        t = threading.Thread(target=self._watch_session, daemon=True)
        t.start()
        return t

    def _watch_session(self):
        started = time.time()
        while True:
            waited = time.time() - started
            if self.guard.is_connected():
                result = "leitura_autenticada"
            elif not self.guard.allow_query():
                result = "logged_out"
            elif waited >= self._session_watch_timeout_s:
                result = "prazo_esgotado_sem_sessao"
            else:
                time.sleep(self._session_watch_interval_s)
                continue
            self.guard.log_session_wait_result(
                result, waited_s=waited, process="ponte")
            self.note(f"Espera por sessão após login: {result} "
                      f"({int(waited)}s)")
            return result

    def code_screenshot_image(self):
        """Foto-prova do código digitado, se ainda fresca (10 min)."""
        if self.code_screenshot and time.time() - self.code_screenshot_at < 600:
            return self.code_screenshot
        return None
