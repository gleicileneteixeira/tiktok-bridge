"""Adaptador ReLttk -> formato TikSocket que a ponte atual já entende.

Só DM neste teste: comentários/visto/solicitações respondem vazio ou
501 visível, nunca fingem. Sem navegador.
"""
import asyncio
import json
import os
import re
import time
import urllib.parse

from aiohttp import ClientSession, web

RELTTK = os.environ.get("RELTTK_URL", "http://relttk:3102").rstrip("/")
RELTTK_TOKEN = os.environ.get("RELTTK_API_TOKEN", "")
ADAPTER_TOKEN = os.environ.get("TIKSOCKET_TOKEN", "")
# Log compartilhado do serviço relttk (volume relttk-qr): é de onde o
# painel tira o link do QR atual, sem expor token nem abrir Portainer.
QR_LOG = os.environ.get("RELTTK_QR_LOG", "/qr/relttk.log")
# Espera do QR novo após o clique (a ponte desiste aos 30s).
QR_WAIT_SECONDS = int(os.environ.get("RELTTK_QR_WAIT_SECONDS", "20"))
_QR_LINK = re.compile(r"open this link on your phone(?: with the account [^:]*)?:\s*(https://\S+)")


def qr_link_from_log(text, since=0):
    """Último link de QR do log; `since` ignora links pedidos antes."""
    found = None
    for line in (text or "").splitlines():
        m = _QR_LINK.search(line)
        if m:
            found = m.group(1).strip()
    return found


def qr_image_data_uri(url):
    import segno
    return segno.make(url, error="m").svg_data_uri(scale=8, border=2)


def map_message(m, chat=None):
    chat = chat or {}
    return {
        "id": str(m.get("server_id") or m.get("msg_id") or ""),
        "server_id": str(m.get("server_id") or ""),
        "chat_id": str(m.get("conv_id") or chat.get("id") or ""),
        "text": m.get("text") or "",
        "kind": m.get("kind") or "text",
        "from_me": bool(m.get("own")),
        "at": int(m.get("time") or 0) or None,
        "author": chat.get("username") or "",
        "author_nickname": chat.get("name") or "",
        "image": m.get("image_url") or None,
    }


def map_chat(c):
    users = c.get("users") or c.get("members") or []
    peer = next((u for u in users if isinstance(u, dict)), {})
    return {
        "id": str(c.get("conv_id") or c.get("id") or ""),
        "name": c.get("name") or c.get("nickname") or peer.get("nickname") or "",
        "username": (c.get("username") or peer.get("username") or "").lstrip("@"),
        "avatar": c.get("avatar") or c.get("avatar_url") or peer.get("avatar") or "",
        "unread": bool(c.get("unread")),
        "preview": c.get("preview") or c.get("last_message") or "",
        "peer_id": str(c.get("peer_id") or peer.get("uid") or peer.get("id") or ""),
    }

def _verify_error_pt(error):
    text = str(error or "").strip()
    low = text.lower()
    if any(m in low for m in ("maximum number of attempts", "rate limit",
                              "too many", "frequently", "frequency",
                              "accessing too often", "try again later")):
        return ("O TikTok barrou por limite de frequência/excesso de "
                "tentativas: você está acessando com muita frequência. "
                "Espere um tempo sem tocar de novo — tocar repetido "
                "renova o limite. Depois peça um QR novo uma vez só.")
    if "wrong" in low or "incorrect" in low or "invalid" in low:
        return "O TikTok recusou o código (errado ou expirado). Confira e envie outro."
    return text


def verify_prompt(verify):
    """Prompt no formato que o painel da ponte já sabe mostrar:
    título, linhas, botões (Email/SMS) e campo de código."""
    verify = verify or {}
    waiting = verify.get("waiting") or ""
    method = verify.get("method") or {}
    sent_to = verify.get("sent_to") or method.get("info") or ""
    lines = []
    if waiting == "choice":
        lines.append("Escolha como quer confirmar: toque em Enviar código "
                     "por email ou num botão abaixo.")
    elif waiting == "sending":
        lines.append("Enviando o código de verificação...")
    elif waiting == "resend" and verify.get("rate_limited"):
        lines.append("O TikTok barrou por limite de frequência. Espere "
                     "um tempo sem tocar de novo; depois peça um QR novo "
                     "uma vez só. Nenhum código é reenviado sozinho.")
    elif waiting == "resend":
        lines.append("O código não foi enviado. Toque em Enviar código "
                     "por email para tentar de novo.")
    elif waiting == "code":
        lines.append("Código enviado" + (f" para {sent_to}" if sent_to else "") +
                     ". Digite o código recebido e toque em Enviar código.")
    elif waiting == "failed":
        lines.append("A verificação não concluiu. Peça um QR novo para tentar de novo.")
    error = _verify_error_pt(verify.get("error"))
    if error:
        lines.append(error)
    buttons = []
    for b in verify.get("buttons") or []:
        label = b.get("label") or ""
        if b.get("type") == "email":
            label = "Email " + (b.get("info") or "")
        elif b.get("type") == "sms":
            label = "SMS " + (b.get("info") or "")
        buttons.append({"i": b.get("i", len(buttons)), "label": label.strip()})
    return {"title": "Verificação do TikTok", "lines": lines,
            "buttons": buttons, "needs_code": True,
            "waiting": waiting, "error": error,
            "rate_limited": bool(verify.get("rate_limited"))}


class Adapter:
    def __init__(self):
        self.session = None
        self.subscribers = set()
        self.chats_cache = {}
        self.qr_ignore_before = 0.0
        self._qr_seen = {}

    def _qr_log_size(self):
        try:
            return os.path.getsize(QR_LOG)
        except OSError:
            return 0

    def current_qr_link(self, since_offset=None):
        try:
            with open(QR_LOG, encoding="utf-8", errors="ignore") as f:
                if since_offset is not None:
                    # Só link escrito DEPOIS do clique conta como QR
                    # novo — mesmo se a URL repetir a anterior.
                    f.seek(0, os.SEEK_END)
                    if f.tell() < since_offset:
                        since_offset = 0  # log truncado/rotacionado
                    f.seek(since_offset)
                    text = f.read()
                else:
                    text = f.read()[-200_000:]
        except OSError:
            return None
        link = qr_link_from_log(text)
        if not link:
            return None
        now = time.time()
        self._qr_seen.setdefault(link, now)
        if self._qr_seen[link] < self.qr_ignore_before:
            return None
        return link

    async def relttk(self, method, path, payload=None):
        headers = {"Authorization": f"Bearer {RELTTK_TOKEN}"}
        async with self.session.request(
                method, RELTTK + path, json=payload, headers=headers,
                timeout=30) as resp:
            data = await resp.json(content_type=None)
            if resp.status >= 400:
                raise web.HTTPBadGateway(text=json.dumps(
                    {"error": "relttk", "message": str(data)[:300]}),
                    content_type="application/json")
            return data

    async def status(self):
        try:
            data = await self.relttk("GET", "/api/sessions")
            sessions = data.get("sessions") or []
            return sessions[0] if sessions else {}
        except Exception:
            return {}

    async def health(self, request):
        return web.json_response({"ok": True, "adapter": "relttk"})

    async def login_state(self):
        try:
            return await self.relttk("GET", "/api/login/state")
        except Exception:
            return {}

    async def login(self, request):
        state = await self.login_state()
        verify = state.get("verify") or {}
        if verify:
            prompt = verify_prompt(verify)
            return web.json_response({
                "state": "verify", "status": "verificacao",
                "profile": None, "qr": {}, "prompt": prompt,
                "message": " ".join(prompt["lines"])})
        s = await self.status()
        if s.get("connected"):
            return web.json_response({
                "state": "connected", "status": "connected",
                "profile": {"username": s.get("session") or "",
                            "id": s.get("user_id") or ""}, "qr": None})
        link = self.current_qr_link()
        if link:
            try:
                image = qr_image_data_uri(link)
            except Exception as exc:
                return web.json_response({
                    "state": "qr", "status": "aguardando_leitura",
                    "profile": None, "qr": {"url": link},
                    "message": f"Não consegui desenhar o QR agora: {exc}"})
            return web.json_response({
                "state": "qr", "status": "aguardando_leitura",
                "profile": None,
                "qr": {"url": link, "image": image},
                "message": "Aguardando leitura — escaneie o QR com o celular, com o robô local desligado"})
        return web.json_response({
            "state": "logged_out", "status": "logged_out", "profile": None,
            "qr": {},
            "message": "Aguardando QR novo do ReLttk — ele aparece aqui sozinho em alguns segundos"})

    async def qr(self, request):
        return await self._new_qr(
            "/api/login/qr",
            "QR novo gerado — escaneie com o celular, "
            "com o robô local desligado",
            "pedir um QR novo")

    async def delete_session(self, request):
        # Excluir sessão (só session/*.json do robô) e gerar QR novo:
        # destrava verificação/sessão presa sem tocar conversas/ATTO.
        return await self._new_qr(
            "/api/login/delete-session",
            "Sessão excluída e QR novo gerado — escaneie com o celular, "
            "com o robô local desligado",
            "excluir a sessão e gerar um QR novo")

    async def _new_qr(self, path, ok_message, what):
        # Manda o ReLttk reiniciar o login QR de verdade e espera o
        # link novo cair no log compartilhado. Antes só ignorava o
        # link atual esperando expirar — com sessão caída/verificação
        # presa nenhum QR novo nascia e o botão não fazia nada.
        old = self.current_qr_link()
        offset = self._qr_log_size()
        self.qr_ignore_before = time.time()
        try:
            await self.relttk("POST", path, {})
        except Exception:
            return web.json_response({
                "error": "qr_nao_gerado",
                "message": f"Não consegui {what} agora. Confira se o "
                           "robô está ligado, espere o TikTok liberar "
                           "o limite de tentativas e toque em Pedir QR de novo."},
                status=502)
        deadline = time.time() + QR_WAIT_SECONDS
        while time.time() < deadline:
            link = self.current_qr_link(since_offset=offset)
            if link:
                try:
                    image = qr_image_data_uri(link)
                except Exception:
                    image = None
                return web.json_response({
                    "state": "qr", "status": "aguardando_leitura",
                    "profile": None,
                    "qr": {"url": link, **({"image": image} if image else {})},
                    "message": ok_message})
            await asyncio.sleep(0.5)
        return web.json_response({
            "error": "qr_nao_gerado",
            "message": "Pedi um QR novo, mas ele não apareceu em "
                       f"{QR_WAIT_SECONDS} segundos — o TikTok pode "
                       "ainda estar no limite de tentativas. Espere um "
                       "pouco e toque em Pedir novo QR de novo; se "
                       "continuar, reinicie o serviço relttk no Portainer."},
            status=502)

    async def _verify_action(self, path, payload, erro):
        try:
            await self.relttk("POST", path, payload)
        except Exception as exc:
            # Motivo visível, nunca clique silencioso: conflito do
            # robô (sem verificação aguardando) vira erro em português.
            detalhe = getattr(exc, "text", "") or str(exc)
            if "no email verification" in detalhe or "no verification" in detalhe:
                msg = ("O robô não está aguardando verificação agora, então "
                       "o código não foi pedido. Gere um QR novo, leia e, "
                       "quando a verificação aparecer, toque de novo.")
            elif "not offered" in detalhe:
                msg = "O TikTok não ofereceu verificação por email nesta tela."
            else:
                msg = erro
            return web.json_response(
                {"error": "verificacao", "message": msg}, status=502)
        return None

    async def submit_code(self, request):
        # Mesmo contrato do TikSocket que a ponte espera. O código vai
        # direto ao ReLttk: nunca volta na resposta nem em log/erro.
        try:
            body = await request.json()
        except Exception:
            body = {}
        digits = re.sub(r"\D+", "", str((body or {}).get("code") or ""))
        if not 4 <= len(digits) <= 12:
            return web.json_response(
                {"error": "codigo_invalido",
                 "message": "código inválido: confira os dígitos e tente de novo"},
                status=400)
        falha = await self._verify_action(
            "/api/login/code", {"code": digits},
            "o robô não está aguardando código agora — confira o estado "
            "na tela e tente de novo; o código NÃO foi enviado")
        if falha is not None:
            return falha
        return web.json_response({
            "state": "verify", "status": "verificacao", "profile": {},
            "code_typed": True, "clicked": True,
            "clicked_via": "relttk", "outcome": "unknown"})

    async def press(self, request):
        try:
            body = await request.json()
            index = int((body or {}).get("index"))
        except Exception:
            return web.json_response(
                {"error": "indice_invalido", "message": "botão inválido"},
                status=400)
        falha = await self._verify_action(
            "/api/login/press", {"index": index},
            "esse botão da verificação não está aguardando agora")
        if falha is not None:
            return falha
        return web.json_response({"ok": True, "state": "verify"})

    async def tap(self, request):
        # A ponte toca por coordenada quando não lista botões; no
        # ReLttk isso é o botão "Enviar código por email".
        falha = await self._verify_action(
            "/api/login/email", {},
            "o envio de código por email não está aguardando agora")
        if falha is not None:
            return falha
        return web.json_response({"ok": True, "state": "verify"})

    async def me(self, request):
        s = await self.status()
        if not s.get("connected"):
            return web.json_response(
                {"error": "logged_out", "message": "ReLttk não conectado"},
                status=401)
        return web.json_response({"username": s.get("session") or "",
                                  "id": s.get("user_id") or ""})

    async def _session_call(self, method, path, payload=None):
        """Sem sessão no ReLttk = logged_out para a ponte parar.

        Antes voltava 502 'no session is running' e a ponte, sem
        reconhecer como queda, consultava de novo a cada poucos
        segundos para sempre (martelo que renova o limite).
        """
        try:
            return await self.relttk(method, path, payload)
        except Exception as exc:
            detalhe = (getattr(exc, "text", "") or str(exc)).lower()
            if "no session" in detalhe or "not connected" in detalhe:
                raise web.HTTPUnauthorized(
                    text=json.dumps({
                        "error": "logged_out",
                        "message": "sem sessão no robô: consultas paradas "
                                   "até pedir um QR novo no painel"}),
                    content_type="application/json") from exc
            raise

    async def chats(self, request):
        data = await self._session_call(
            "GET", "/api/conversations?type=private")
        chats = [map_chat(c) for c in data.get("conversations") or []]
        self.chats_cache = {c["id"]: c for c in chats if c["id"]}
        return web.json_response({"chats": chats})

    async def messages(self, request):
        chat_id = request.match_info["chat_id"]
        q = urllib.parse.urlencode({"conv_id": chat_id, "count": 50})
        data = await self._session_call("GET", f"/api/messages/history?{q}")
        chat = self.chats_cache.get(chat_id, {})
        msgs = [map_message(m, chat) for m in data.get("messages") or []]
        return web.json_response({"messages": list(reversed(msgs))})

    async def send(self, request):
        body = await request.json()
        data = await self._session_call("POST", "/api/messages/send", {
            "conv_id": request.match_info["chat_id"],
            "text": body.get("text") or ""})
        return web.json_response({"ok": True, **(data if isinstance(data, dict) else {})})

    async def start_chat(self, request):
        body = await request.json()
        username = str(body.get("username") or "").lstrip("@")
        opened = await self._session_call(
            "POST", "/api/conversations/open", {"username": username})
        conv_id = opened.get("conv_id") or opened.get("id") or ""
        if not conv_id:
            return web.json_response(
                {"error": "sem_conversa", "message": "não abriu conversa com esse @"}, status=502)
        data = await self.relttk("POST", "/api/messages/send", {
            "conv_id": conv_id, "text": body.get("text") or ""})
        return web.json_response({"ok": True, "chat_id": conv_id,
                                  **(data if isinstance(data, dict) else {})})

    async def empty(self, request):
        key = {"requests": "requests", "notifications": "notifications",
               "studio": "comments", "posts": "posts"}.get(
                   request.match_info.get("kind"), "items")
        return web.json_response({key: []})

    async def not_supported(self, request):
        return web.json_response(
            {"error": "nao_suportado_no_teste_relttk",
             "message": "ação fora do teste DM do ReLttk"}, status=501)

    async def events(self, request):
        resp = web.StreamResponse(headers={
            "Content-Type": "text/event-stream", "Cache-Control": "no-cache"})
        await resp.prepare(request)
        queue = asyncio.Queue(maxsize=200)
        self.subscribers.add(queue)
        try:
            await resp.write(b": connected\n\n")
            while True:
                payload = await queue.get()
                await resp.write(f"data: {json.dumps(payload)}\n\n".encode())
        finally:
            self.subscribers.discard(queue)
        return resp

    async def pump_events(self):
        import websockets
        backoff = 5
        while True:
            try:
                url = RELTTK.replace("http", "ws", 1) + \
                    f"/api/events?token={urllib.parse.quote(RELTTK_TOKEN)}&events=message,read,status"
                async with websockets.connect(url) as ws:
                    async for raw in ws:
                        event = json.loads(raw)
                        if event.get("event") != "message":
                            continue
                        msg = event.get("data") or {}
                        chat = self.chats_cache.get(str(msg.get("conv_id")), {})
                        payload = {"account": "default",
                                   "event": "messages.upsert",
                                   "data": {"chat": chat or {"id": str(msg.get("conv_id") or "")},
                                            "messages": [map_message(msg, chat)]}}
                        backoff = 5
                        for q in list(self.subscribers):
                            if not q.full():
                                q.put_nowait(payload)
            except Exception:
                # Backoff finito: sem sessão/limite não martela a
                # cada 5s para sempre; teto de 5 min.
                await asyncio.sleep(backoff)
                backoff = min(backoff * 2, 300)


@web.middleware
async def auth(request, handler):
    if request.path != "/health" and ADAPTER_TOKEN:
        given = request.headers.get("Authorization", "").removeprefix("Bearer ")
        given = given or request.query.get("token", "")
        if given != ADAPTER_TOKEN:
            return web.json_response({"error": "unauthorized"}, status=401)
    return await handler(request)


async def main():
    adapter = Adapter()
    adapter.session = ClientSession()
    app = web.Application(middlewares=[auth])
    app.router.add_get("/health", adapter.health)
    app.router.add_get("/api/events", adapter.events)
    base = "/api/accounts/{account}"
    app.router.add_get(base + "/login", adapter.login)
    app.router.add_post(base + "/login/qr", adapter.qr)
    app.router.add_post(base + "/login/delete-session", adapter.delete_session)
    app.router.add_post(base + "/login/code", adapter.submit_code)
    app.router.add_post(base + "/login/press", adapter.press)
    app.router.add_post(base + "/login/tap", adapter.tap)
    app.router.add_post(base + "/login/email", adapter.tap)
    app.router.add_get(base + "/me", adapter.me)
    app.router.add_get(base + "/chats", adapter.chats)
    app.router.add_post(base + "/chats", adapter.start_chat)
    app.router.add_get(base + "/chats/{chat_id}/messages", adapter.messages)
    app.router.add_post(base + "/chats/{chat_id}/messages", adapter.send)
    app.router.add_get(base + "/requests", adapter.empty)
    app.router.add_get(base + "/notifications", adapter.empty)
    app.router.add_get(base + "/studio/comments", adapter.empty)
    app.router.add_route("*", base + "/{tail:.*}", adapter.not_supported)
    asyncio.create_task(adapter.pump_events())
    runner = web.AppRunner(app)
    await runner.setup()
    await web.TCPSite(runner, "0.0.0.0", 8787).start()
    await asyncio.Event().wait()


if __name__ == "__main__":
    asyncio.run(main())
