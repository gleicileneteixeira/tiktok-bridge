"""Cliente da API REST do TikSocket (só stdlib).

Formas exatas conferidas no código do TikSocket 0.2.0 (server/app.py):
- listas vêm embrulhadas: {"chats": [...]}, {"messages": [...]},
  {"notifications": [...]}, {"comments": [...]}, {"posts": [...]}
- eventos SSE: cada linha é `data: {"account": ..., "event": ..., "data": ...}`
- login: GET /login devolve {"state", "status", "profile", "qr": {"url",
  "image": "data:image/png;base64,..."}, "prompt": {...}}
- erro: {"error": "codigo", "message": "..."} com o status HTTP.
"""

import json
import socket
import urllib.error
import urllib.parse
import urllib.request

# Teto do envio do código, maior que a soma dos tetos internos do robô
# no pior caminho: esperar o campo aparecer (~10 s) + digitar/conferir
# (~15 s) + foto-prova mascarada (~3 s) + esperar o botão habilitar
# (~5 s) + clique (~5 s) + aguardar o desfecho na tela (~4 s) + espera
# de mudança de estado no servidor do robô (~6 s) ≈ 48 s. 90 s dá
# margem de rede sem cortar um envio que ainda está acontecendo —
# cortar no meio faria a pessoa clicar de novo e disputar a tela.
SUBMIT_CODE_TIMEOUT_SECONDS = 90
# Prazo do envio alinhado com o TikSocket (patch 0005): fila do envio
# no maximo 25 s (depois falha explicita 502 antes de digitar, retry
# seguro com o mesmo client_id) + abrir conversa/editor/Enter ~20 s +
# confirmacao da bolha ate 12 s por tentativa interna. 35 s cortava um
# envio ainda na fila (2026-12-24: fila 52,6 s, ponte desistiu aos 35 s
# e o robo enviou depois, resultado incerto). 90 s cobre o pior caminho
# com margem sem deixar a agente esperando sem fim.
SEND_TIMEOUT_SECONDS = 90
# Leitura de comentários/vídeos disputa a mesma tela do robô com DM
# e envio (prioridade do envio no patch 0005): 30 s estourava na fila
# e a aba zerava. A leitura agora roda em segundo plano, então pode
# esperar com margem sem travar a página.
COMMENT_READ_TIMEOUT_SECONDS = 60


class TikSocketError(Exception):
    def __init__(self, status, code, message):
        self.status = status
        self.code = code or ""
        self.message = message or ""
        super().__init__(f"TikSocket {status} {self.code}: {self.message}")


def parse_sse_lines(lines):
    """Lê linhas de um stream SSE e devolve (evento, dados).

    O TikSocket manda cada quadro como:
        data: {"account": "conta", "event": "messages.upsert", "data": {...}}
    Linhas que começam com ":" são comentários (connected/ping) e são
    ignoradas. Quadros sem "event" no JSON viram ("message", dados).
    """
    data_lines = []
    for raw in lines:
        line = raw.decode("utf-8", "replace") if isinstance(raw, bytes) else raw
        line = line.strip()
        if not line:
            if data_lines:
                payload = "\n".join(data_lines)
                data_lines = []
                try:
                    envelope = json.loads(payload)
                except ValueError:
                    yield "message", {"_raw": payload}
                    continue
                if isinstance(envelope, dict) and "event" in envelope:
                    yield envelope.get("event") or "message", envelope.get("data") or {}
                else:
                    yield "message", envelope
            continue
        if line.startswith(":"):
            continue
        if line.startswith("data:"):
            data_lines.append(line[5:].strip())
        # linhas "event:" não existem no TikSocket; se um dia aparecerem,
        # o envelope JSON já carrega o nome do evento.


class TikSocketClient:
    def __init__(self, base_url, token, account):
        self.base_url = base_url.rstrip("/")
        self.token = token
        self.account = account

    def _headers(self):
        return {"Authorization": f"Bearer {self.token}", "Accept": "application/json"}

    def _request(self, method, path, payload=None, timeout=30, raw=False):
        url = self.base_url + path
        data = None
        headers = dict(self._headers())
        if payload is not None:
            data = json.dumps(payload).encode("utf-8")
            headers["Content-Type"] = "application/json"
        req = urllib.request.Request(url, data=data, method=method, headers=headers)
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                body = resp.read()
                if raw:
                    return body
                return json.loads(body) if body else {}
        except urllib.error.HTTPError as exc:
            body = exc.read().decode("utf-8", "replace")
            code = ""
            message = body
            try:
                parsed = json.loads(body)
                code = parsed.get("error", "")
                message = parsed.get("message", body)
            except ValueError:
                pass
            raise TikSocketError(exc.code, code, message) from exc

    def _account_path(self, suffix):
        name = urllib.parse.quote(self.account, safe="")
        return f"/api/accounts/{name}{suffix}"

    def health(self):
        return self._request("GET", "/health")

    def login_state(self):
        return self._request("GET", self._account_path("/login"))

    def request_qr(self):
        return self._request("POST", self._account_path("/login/qr"), {})

    def delete_session(self):
        # Só a sessão salva do robô; adapter espera o QR novo cair.
        return self._request(
            "POST", self._account_path("/login/delete-session"), {},
            timeout=40)

    def submit_code(self, code):
        # Timeout maior: o robô espera o campo aparecer, digita dígito a
        # dígito, confere o valor, fotografa a tela (mascarada), espera
        # o botão habilitar, clica e aguarda o desfecho. Se mesmo assim
        # estourar, o envio pode ter acontecido do lado do robô: a
        # mensagem manda NÃO clicar de novo e conferir o estado.
        try:
            return self._request(
                "POST",
                self._account_path("/login/code"),
                {"code": code},
                timeout=SUBMIT_CODE_TIMEOUT_SECONDS,
            )
        except (TimeoutError, socket.timeout) as exc:
            raise TikSocketError(
                0,
                "timeout",
                "o robô demorou demais para confirmar o envio do código "
                "— ele pode ter sido enviado. NÃO clique de novo: aguarde "
                "um minuto e atualize a página para ver o estado",
            ) from exc
        except urllib.error.URLError as exc:
            reason = getattr(exc, "reason", None)
            if isinstance(reason, (TimeoutError, socket.timeout)) or (
                "timed out" in str(reason).lower()
            ):
                raise TikSocketError(
                    0,
                    "timeout",
                    "o robô demorou demais para confirmar o envio do "
                    "código — ele pode ter sido enviado. NÃO clique de "
                    "novo: aguarde um minuto e atualize a página para "
                    "ver o estado",
                ) from exc
            raise

    def tap(self, x, y, x2=None, y2=None):
        payload = {"x": x, "y": y}
        if x2 is not None:
            payload["x2"] = x2
            payload["y2"] = y2
        return self._request("POST", self._account_path("/login/tap"), payload)

    def press(self, index):
        # Clica um botão do TikTok pelo número (0, 1, 2...) que o próprio
        # TikSocket detecta na tela — sem coordenadas, não erra o alvo
        # quando o modal muda de lugar.
        return self._request("POST", self._account_path("/login/press"), {"index": int(index)})

    def puzzle_screenshot(self):
        return self._request("GET", self._account_path("/login/screenshot"), raw=True)

    def reload_session(self):
        """Recarrega no TikSocket a sessao salva externamente (login manual).

        O robo para o listener, descarta contextos em cache, faz leitura
        autenticada e so reinicia o listener se a prova passar.
        """
        return self._request("POST", self._account_path("/session/reload"), {}, timeout=90)

    def pause_session(self):
        """Fecha listener/páginas escondidas sem logout nem apagar sessão."""
        return self._request(
            "POST", self._account_path("/session/pause"), {}, timeout=30)

    def me(self):
        # Prova viva: /me sem live=1 so devolve o perfil salvo em disco,
        # sem falar com o TikTok (dava "sessao viva" falsa apos logged_out).
        return self._request(
            "GET", self._account_path("/me?live=1"),
            timeout=COMMENT_READ_TIMEOUT_SECONDS)

    def chats(self):
        data = self._request("GET", self._account_path("/chats"))
        return data.get("chats", []) if isinstance(data, dict) else []

    def message_requests(self):
        """Solicitações de mensagem paradas (GET /requests).

        Endpoint real do TikSocket fixado: devolve {"requests": [...]}
        com id/nome/prévia/não-lida de cada solicitação.
        """
        data = self._request("GET", self._account_path("/requests"))
        return data.get("requests", []) if isinstance(data, dict) else []

    def accept_request(self, chat_id):
        """Aceita UMA solicitação de mensagem (POST /requests/{chat}).

        Só solicitação de mensagem — nunca login/segurança. O
        TikSocket abre a solicitação, clica Aceitar/Accept e confere
        que o botão sumiu; falha volta como erro visível.
        """
        path = self._account_path(
            f"/requests/{urllib.parse.quote(str(chat_id), safe='')}")
        return self._request("POST", path, {}, timeout=SEND_TIMEOUT_SECONDS)

    def messages(self, chat_id):
        path = self._account_path(f"/chats/{urllib.parse.quote(str(chat_id), safe='')}/messages")
        data = self._request("GET", path)
        return data.get("messages", []) if isinstance(data, dict) else []

    def send_message(self, chat_id, text, client_id):
        path = self._account_path(f"/chats/{urllib.parse.quote(str(chat_id), safe='')}/messages")
        try:
            return self._request(
                "POST", path, {"text": text, "client_id": str(client_id)[:64]},
                timeout=SEND_TIMEOUT_SECONDS,
            )
        except (TimeoutError, socket.timeout, urllib.error.URLError) as exc:
            reason = getattr(exc, "reason", exc)
            if isinstance(reason, (TimeoutError, socket.timeout)) or "timed out" in str(reason).lower():
                # Unknown outcome: never auto-retry a timeout, the
                # message may already be in the chat.
                raise TikSocketError(0, "timeout", "envio demorou demais e o resultado é incerto") from exc
            raise

    def start_chat(self, username, text, client_id):
        """Abre conversa pelo @ (perfil) e envia a primeira DM.

        Endpoint real do TikSocket: POST /api/accounts/{name}/chats
        com {"username", "text", "client_id"} ("Start a chat or send
        a message request"). Mesmo client_id nunca envia duas vezes
        e a bolha é conferida igual ao envio em conversa existente.
        Timeout = resultado incerto: nunca repetir às cegas.
        """
        username = str(username or "").strip().lstrip("@")
        if not username:
            raise TikSocketError(400, "bad_input", "give a TikTok username")
        try:
            return self._request(
                "POST", self._account_path("/chats"),
                {"username": username, "text": text,
                 "client_id": str(client_id)[:64]},
                timeout=SEND_TIMEOUT_SECONDS,
            )
        except (TimeoutError, socket.timeout, urllib.error.URLError) as exc:
            reason = getattr(exc, "reason", exc)
            if isinstance(reason, (TimeoutError, socket.timeout)) or "timed out" in str(reason).lower():
                raise TikSocketError(
                    0, "timeout",
                    "envio do DM demorou demais e o resultado é incerto",
                ) from exc
            raise

    def notifications(self, kind="comment", count=30):
        query = urllib.parse.urlencode({"count": count, "kind": kind})
        data = self._request(
            "GET", self._account_path(f"/notifications?{query}"),
            timeout=COMMENT_READ_TIMEOUT_SECONDS)
        return data.get("notifications", []) if isinstance(data, dict) else []

    def studio_comments(self, limit=20):
        """Comentários da página TikTok Studio, sem abrir vídeos.

        GET /studio/comments (patch 0012): uma página só
        (tiktokstudio/comment), no máximo 20 por rodada, aba fechada
        ao terminar. Id só vem se a página devolver o id real.
        """
        limit = max(1, min(int(limit or 20), 20))
        query = urllib.parse.urlencode({"limit": limit})
        data = self._request(
            "GET", self._account_path(f"/studio/comments?{query}"),
            timeout=COMMENT_READ_TIMEOUT_SECONDS)
        return data.get("comments", []) if isinstance(data, dict) else []

    def user_posts(self, username, limit=5):
        path = self._account_path(
            f"/users/{urllib.parse.quote(str(username), safe='')}/posts?limit={limit}"
        )
        data = self._request(
            "GET", path, timeout=COMMENT_READ_TIMEOUT_SECONDS)
        return data.get("posts", []) if isinstance(data, dict) else []

    def post(self, post_ref):
        query = urllib.parse.urlencode({"post": post_ref})
        return self._request("GET", self._account_path(f"/post?{query}"))

    def post_comments(self, post_ref, limit=50):
        query = urllib.parse.urlencode({"post": post_ref, "limit": limit})
        data = self._request(
            "GET", self._account_path(f"/post/comments?{query}"),
            timeout=COMMENT_READ_TIMEOUT_SECONDS)
        return data.get("comments", []) if isinstance(data, dict) else []

    def reply_comment(self, post_ref, comment_id, text):
        return self._request(
            "POST",
            self._account_path("/post/reply"),
            {"post": post_ref, "comment_id": str(comment_id), "text": text},
            timeout=SEND_TIMEOUT_SECONDS,
        )

    def like_comment(self, post_ref, comment_id):
        """Curte um comentário (ação real do TikSocket).

        POST /api/accounts/{name}/post/like-comment com
        {"post", "comment_id"} — mesma família de reply/delete.
        """
        return self._request(
            "POST",
            self._account_path("/post/like-comment"),
            {"post": post_ref, "comment_id": str(comment_id)},
            timeout=SEND_TIMEOUT_SECONDS,
        )

    def download(self, url, timeout=30):
        """Baixa bytes de uma URL (imagem recebida na DM)."""
        req = urllib.request.Request(
            url,
            headers={"User-Agent": "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36"},
        )
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return resp.read()

    def events(self):
        """Gera (evento, dados) do stream SSE. Primeiro item é sempre
        ("_connected", {}) quando a conexão abre."""
        query = urllib.parse.urlencode({"account": self.account, "token": self.token})
        url = f"{self.base_url}/api/events?{query}"
        req = urllib.request.Request(url, headers={"Accept": "text/event-stream"})
        with urllib.request.urlopen(req, timeout=65) as resp:
            yield "_connected", {}
            yield from parse_sse_lines(resp)
