"""Caixinha: tela visual para ler DMs e responder, servida pela própria ponte.

Não é mais um robô nem um cliente do TikSocket: não tem servidor HTTP,
listener SSE nem cliente próprios. A ponte (app/server.py) serve as rotas
/caixinha usando o mesmo TikSocketClient, o mesmo estado/SSE e a mesma
trava de status do robô. Em produção o host caixinha.bigcreditos.com.br
redireciona para /caixinha.

Rotas (montadas em server.py):
- GET  /caixinha                     página (DMs + caixinhas de resposta)
- GET  /caixinha/comentarios         comentários (só com COMMENTS_ENABLED)
- GET  /caixinha/api/eventos         DMs recentes para o pop-up
- POST /caixinha/api/enviar-dm       envia DM (JSON)
- POST /caixinha/enviar-dm           envia DM (formulário)
- POST /caixinha/responder-comentario
"""

import html
import json
import os
import threading
import time
import urllib.parse

COMMENT_MAX_CHARS = 150
COMMENTS_CACHE_SECONDS = 60

_STYLE = """
* { box-sizing: border-box; }
body { margin: 0; font-family: system-ui, -apple-system, Segoe UI, Roboto, sans-serif;
       background: #0b0d12; color: #e7e9ee; }
header { padding: 18px 22px; background: #11151d; border-bottom: 1px solid #232a36;
         display: flex; flex-wrap: wrap; gap: 12px; align-items: center; }
h1 { font-size: 18px; margin: 0 14px 0 0; }
h2 { font-size: 16px; margin: 0 0 10px; }
a { color: #6fb3ff; text-decoration: none; }
a:hover { text-decoration: underline; }
main { max-width: 1150px; margin: 0 auto; padding: 18px; }
.card { background: #11151d; border: 1px solid #232a36; border-radius: 12px; padding: 16px; margin-bottom: 18px; }
.badge { display: inline-block; padding: 4px 10px; border-radius: 999px; font-size: 12px;
         background: #1d2736; color: #b8c4d9; }
.badge.ok { background: #10361f; color: #7de2a0; }
.badge.err { background: #3a1519; color: #ff9ba3; }
.banner { padding: 10px 14px; border-radius: 10px; margin-bottom: 14px; font-size: 14px; }
.banner.ok { background: #10361f; color: #a4f0bd; border: 1px solid #1e5c35; }
.banner.err { background: #3a1519; color: #ffb3b8; border: 1px solid #6b2730; }
.grid { display: grid; grid-template-columns: 280px 1fr; gap: 16px; }
@media (max-width: 760px) { .grid { grid-template-columns: 1fr; } }
.chat { display: block; padding: 10px 12px; border-radius: 9px; color: #e7e9ee; margin-bottom: 6px;
        border: 1px solid transparent; background: #151b25; }
.chat.active { border-color: #3f83d9; background: #172334; }
.chat .unread { float: right; background: #3f83d9; color: #fff; font-size: 11px;
                padding: 1px 7px; border-radius: 999px; }
.msgs { max-height: 420px; overflow-y: auto; padding: 8px; background: #0d1118;
        border: 1px solid #1e2532; border-radius: 10px; margin-bottom: 12px; }
.msg { max-width: 78%; padding: 8px 11px; border-radius: 10px; margin: 7px 0; font-size: 14px;
       white-space: pre-wrap; word-break: break-word; }
.msg.me { margin-left: auto; background: #1d4f91; }
.msg.them { margin-right: auto; background: #1d2532; }
.msg .who { display: block; font-size: 11px; opacity: .65; margin-bottom: 2px; }
textarea, input[type=text] { width: 100%; background: #0d1118; color: #e7e9ee; border: 1px solid #2b3546;
                  border-radius: 9px; padding: 10px 12px; font: inherit; }
textarea { min-height: 64px; resize: vertical; }
button { background: #2f6fd0; color: #fff; border: 0; border-radius: 9px; padding: 10px 16px;
         font: inherit; font-weight: 600; cursor: pointer; margin-top: 8px; }
button:hover { background: #3f83e6; }
.muted { color: #8b97ab; font-size: 13px; }
.comment { border: 1px solid #1e2532; border-radius: 10px; padding: 12px; margin-bottom: 10px; background: #0d1118; }
.comment .author { font-weight: 600; margin-bottom: 4px; }
.comment .text { margin-bottom: 8px; white-space: pre-wrap; word-break: break-word; }
.post { margin-bottom: 16px; }
.post .link { font-size: 13px; margin-bottom: 8px; display: block; }
.counter { font-size: 12px; color: #8b97ab; margin-top: 4px; }
button:disabled { opacity: .55; cursor: default; }
.popup-inbox { position: fixed; right: 12px; bottom: 12px; z-index: 9999;
               display: flex; flex-direction: column; gap: 10px;
               width: min(380px, calc(100vw - 24px));
               max-height: calc(100dvh - 24px); overflow-y: auto; }
.popup { background: #11151d; border: 1px solid #3f83d9; border-radius: 12px; padding: 12px;
         box-shadow: 0 8px 30px rgba(0, 0, 0, .55); }
.popup-head { display: flex; justify-content: space-between; gap: 8px; align-items: center;
              margin-bottom: 6px; }
.popup-close { margin: 0; padding: 2px 9px; background: #232a36; font-size: 16px; line-height: 1.2; }
.popup-msg { background: #0d1118; border-radius: 9px; padding: 9px 11px; margin-bottom: 8px;
             white-space: pre-wrap; word-break: break-word; font-size: 14px;
             max-height: 160px; overflow-y: auto; }
.popup textarea { min-height: 54px; }
.popup-status { font-size: 12px; margin-top: 6px; min-height: 16px; color: #8b97ab; }
.popup-status.ok { color: #7de2a0; }
.popup-status.err { color: #ff9ba3; }
@media (max-width: 480px) {
  .popup-inbox { right: 8px; bottom: 8px; width: calc(100vw - 16px); }
}
"""


def _esc(value):
    return html.escape(str(value if value is not None else ""))


def _status_url():
    return os.environ.get("BRIDGE_STATUS_URL", "https://tiktok-ponte.bigcreditos.com.br/")


def _friendly_error(service, exc):
    friendly = getattr(service, "_friendly_error", None)
    if callable(friendly):
        return friendly(exc)
    return str(exc)[:300] or "erro desconhecido"


class EventInbox:
    """Guarda as DMs que chegam pelo listener único da ponte para o pop-up."""

    def __init__(self):
        self._lock = threading.Lock()
        self._seq = 0
        self._items = []
        self._seen = set()

    def publish(self, chat, message):
        if not isinstance(message, dict) or message.get("from_me"):
            return
        msg_id = str(message.get("id") or message.get("server_id") or "")
        chat_id = str((chat or {}).get("id") or message.get("chat_id") or "")
        if not msg_id or not chat_id:
            return
        kind = message.get("kind") or "text"
        text = message.get("text") or ""
        if not text:
            text = "[imagem]" if kind == "image" else f"[{kind}]"
        item = {
            "id": msg_id,
            "chat_id": chat_id,
            "chat_name": (chat or {}).get("name") or chat_id,
            "text": text,
        }
        with self._lock:
            if msg_id in self._seen:
                return
            self._seen.add(msg_id)
            if len(self._seen) > 500:
                self._seen = set(list(self._seen)[-300:])
            self._seq += 1
            item["seq"] = self._seq
            self._items.append(item)
            if len(self._items) > 100:
                self._items = self._items[-100:]

    def current_seq(self):
        with self._lock:
            return self._seq

    def since(self, since):
        with self._lock:
            if since is None:
                return self._seq, []
            return self._seq, [item for item in self._items if item["seq"] > since]


def _popup_parts(service, base):
    since = service.dm_inbox.current_seq()
    base_js = json.dumps(base)
    markup = [
        "<div id='popup-inbox' class='popup-inbox'></div>",
        "<script>",
        "(function(){",
        f"var since={since};",
        f"var base={base_js};",
        "function beep(){try{var C=window.AudioContext||window.webkitAudioContext;",
        "var c=new C(),o=c.createOscillator(),g=c.createGain();o.connect(g);g.connect(c.destination);",
        "o.frequency.value=880;g.gain.value=0.05;o.start();",
        "setTimeout(function(){o.stop();c.close();},180);}catch(e){}}",
        "function showPopup(ev){",
        "var inbox=document.getElementById('popup-inbox');if(!inbox)return;",
        "var card=document.createElement('div');card.className='popup';",
        "var head=document.createElement('div');head.className='popup-head';",
        "var title=document.createElement('strong');",
        "title.textContent='Nova DM de '+(ev.chat_name||ev.chat_id);",
        "var close=document.createElement('button');close.type='button';close.className='popup-close';",
        "close.textContent='\\u00d7';close.onclick=function(){card.remove();};",
        "head.appendChild(title);head.appendChild(close);",
        "var msg=document.createElement('div');msg.className='popup-msg';msg.textContent=ev.text||'';",
        "var ta=document.createElement('textarea');ta.placeholder='Responder (s\\u00f3 texto)...';",
        "var send=document.createElement('button');send.type='button';send.textContent='Responder';",
        "var status=document.createElement('div');status.className='popup-status';",
        "send.onclick=function(){var text=ta.value.trim();if(!text){ta.focus();return;}",
        "send.disabled=true;status.className='popup-status';status.textContent='Enviando...';",
        "fetch(base+'/api/enviar-dm',{method:'POST',headers:{'Content-Type':'application/json'},",
        "body:JSON.stringify({chat_id:ev.chat_id,text:text})})",
        ".then(function(r){return r.json();}).then(function(data){",
        "if(data&&data.ok){status.className='popup-status ok';status.textContent='Resposta enviada \\u2713';",
        "ta.disabled=true;send.disabled=true;setTimeout(function(){card.remove();},2000);}",
        "else{status.className='popup-status err';",
        "status.textContent=(data&&data.erro)||'falhou ao enviar';send.disabled=false;}})",
        ".catch(function(){status.className='popup-status err';",
        "status.textContent='sem conex\\u00e3o com a caixinha';send.disabled=false;});};",
        "card.appendChild(head);card.appendChild(msg);card.appendChild(ta);",
        "card.appendChild(send);card.appendChild(status);inbox.appendChild(card);",
        "if(window.Notification&&Notification.permission==='granted'){try{",
        "var n=new Notification('Nova DM de '+(ev.chat_name||ev.chat_id),{body:ev.text||''});",
        "n.onclick=function(){window.focus();n.close();};}catch(e){}}",
        "beep();",
        "}",
        "function poll(){fetch(base+'/api/eventos?since='+encodeURIComponent(since),{cache:'no-store'})",
        ".then(function(r){return r.json();}).then(function(data){",
        "if(data&&typeof data.seq==='number'){var eventos=data.eventos||[];since=data.seq;",
        "eventos.forEach(showPopup);}}).catch(function(){})",
        ".then(function(){setTimeout(poll,3000);});}",
        "setTimeout(poll,1000);",
        "var btn=document.getElementById('btn-notif');",
        "if(btn){if(!window.Notification){btn.style.display='none';}",
        "else if(Notification.permission==='granted'){btn.style.display='none';}",
        "else if(Notification.permission==='denied'){btn.textContent='Aviso do Windows bloqueado';}",
        "btn.addEventListener('click',function(e){e.preventDefault();",
        "Notification.requestPermission().then(function(p){",
        "if(p==='granted'){btn.style.display='none';}",
        "else{btn.textContent='Aviso do Windows bloqueado';}});});}",
        "})();",
        "</script>",
    ]
    return markup


def render_page(service, params, base="/caixinha"):
    selected_chat = (params.get("chat") or [""])[0]
    aviso = (params.get("aviso") or [""])[0]
    erro = (params.get("erro") or [""])[0]

    # Estado da sessão: mesma fonte da página de status (trava real).
    login = {}
    login_error = ""
    try:
        login = service.login_display()
    except Exception as exc:  # noqa: BLE001
        login_error = _friendly_error(service, exc)
    state = ""
    profile = ""
    if isinstance(login, dict):
        if login.get("error") and not login_error:
            login_error = str(login["error"])
        state = login.get("state") or login.get("status") or ""
        p = login.get("profile")
        if isinstance(p, dict):
            profile = p.get("username") or ""

    # DMs: mesmo cliente TikSocket e mesma trava da ponte.
    chats = []
    chats_error = ""
    try:
        chats = service.caixinha_chats()
    except Exception as exc:  # noqa: BLE001
        chats_error = _friendly_error(service, exc)
    if not selected_chat and chats:
        for c in chats:
            if isinstance(c, dict) and c.get("unread"):
                selected_chat = str(c.get("id"))
                break
        if not selected_chat:
            selected_chat = str(chats[0].get("id", "")) if isinstance(chats[0], dict) else ""

    messages = []
    messages_error = ""
    if selected_chat:
        try:
            messages = service.caixinha_messages(selected_chat)
        except Exception as exc:  # noqa: BLE001
            messages_error = _friendly_error(service, exc)

    guard_connected = service.guard.is_connected()
    guard_text = service.status_text()
    if guard_connected:
        badge_text = guard_text + (f" (@{profile})" if profile else "")
    elif state in ("open", "aberto", ""):
        badge_text = guard_text
    else:
        badge_text = state
    badge_class = "ok" if guard_connected else "err"

    parts = []
    parts.append("<!doctype html><html lang='pt-BR'><head><meta charset='utf-8'>")
    parts.append("<meta name='viewport' content='width=device-width, initial-scale=1'>")
    parts.append("<title>Caixinha — TikTok</title>")
    parts.append(f"<style>{_STYLE}</style></head><body>")
    parts.append("<header><h1>Caixinha — TikTok</h1>")
    parts.append(f"<span class='badge {badge_class}'>{_esc(badge_text)}</span>")
    parts.append(f"<a class='badge' href='{_esc(base)}'>Atualizar</a>")
    parts.append("<a class='badge' href='#' id='btn-notif'>Ativar avisos</a>")
    parts.append(
        f"<a class='badge' href='{_esc(_status_url())}' target='_blank' rel='noopener'>"
        "Login / QR</a>"
    )
    parts.append("</header><main>")
    if aviso:
        parts.append(f"<div class='banner ok'>{_esc(aviso)}</div>")
    if erro or login_error:
        parts.append(f"<div class='banner err'>{_esc(erro or login_error)}</div>")

    # Seção DMs
    parts.append("<div class='card'><h2>Mensagens diretas (DMs)</h2>")
    if chats_error:
        parts.append(f"<div class='banner err'>Não consegui listar as conversas: {_esc(chats_error)}</div>")
    parts.append("<div class='grid'><div>")
    if not chats:
        parts.append("<p class='muted'>Nenhuma conversa de DM encontrada.</p>")
    for chat in chats:
        if not isinstance(chat, dict):
            continue
        chat_id = str(chat.get("id") or "")
        name = chat.get("name") or chat_id
        active = " active" if chat_id == selected_chat else ""
        unread = f"<span class='unread'>{_esc(chat.get('unread'))}</span>" if chat.get("unread") else ""
        q = urllib.parse.urlencode({"chat": chat_id})
        parts.append(f"<a class='chat{active}' href='{_esc(base)}?{q}'>{_esc(name)}{unread}</a>")
    parts.append("</div><div>")
    if selected_chat:
        parts.append("<div class='msgs'>")
        if messages_error:
            parts.append(f"<div class='banner err'>{_esc(messages_error)}</div>")
        elif not messages:
            parts.append("<p class='muted'>Nenhuma mensagem nessa conversa.</p>")
        for msg in messages:
            if not isinstance(msg, dict):
                continue
            from_me = bool(msg.get("from_me"))
            kind = msg.get("kind") or "text"
            text = msg.get("text") or ""
            if not text:
                text = "[imagem]" if kind == "image" else f"[{kind}]"
            who = "Você" if from_me else "Contato"
            css = "me" if from_me else "them"
            parts.append(f"<div class='msg {css}'><span class='who'>{who}</span>{_esc(text)}</div>")
        parts.append("</div>")
        parts.append(
            f"<form method='post' action='{_esc(base)}/enviar-dm'>"
            f"<input type='hidden' name='chat_id' value='{_esc(selected_chat)}'>"
            f"<textarea name='text' placeholder='Escreva a resposta para esta DM (só texto)...' required></textarea>"
            f"<button type='submit'>Enviar DM</button></form>"
        )
        parts.append("<p class='muted'>DM só aceita texto. Quem nunca falou com a conta só recebe 1 mensagem até aceitar.</p>")
    else:
        parts.append("<p class='muted'>Selecione uma conversa ao lado.</p>")
    parts.append("</div></div></div>")

    # Seção comentários (página separada: a busca dos comentários é lenta)
    parts.append("<div class='card'><h2>Comentários recentes</h2>")
    if service.comments_enabled:
        parts.append(
            "<p class='muted'>A leitura dos comentários vídeo por vídeo é lenta "
            "(pode levar até ~1 min). Abra a página de comentários quando for responder.</p>"
        )
        parts.append(
            f"<p><a class='chat' style='display:inline-block;background:#2f6fd0;color:#fff;' "
            f"href='{_esc(base)}/comentarios'>Abrir comentários para responder</a></p>"
        )
    else:
        parts.append("<p class='muted'>Comentários desligados (DM-only).</p>")
    parts.append("</div>")
    parts.append("</main>")
    parts.extend(_popup_parts(service, base))
    parts.append("</body></html>")
    return "".join(parts)


def render_comments_page(service, params, base="/caixinha"):
    try:
        limit_posts = int((params.get("posts") or ["1"])[0])
    except ValueError:
        limit_posts = 1
    force = (params.get("force") or [""])[0] == "1"
    aviso = (params.get("aviso") or [""])[0]
    erro = (params.get("erro") or [""])[0]
    comments_data = None
    comments_error = ""
    try:
        comments_data = service.caixinha_comments(limit_posts=limit_posts, force=force)
    except Exception as exc:  # noqa: BLE001
        comments_error = _friendly_error(service, exc)

    parts = []
    parts.append("<!doctype html><html lang='pt-BR'><head><meta charset='utf-8'>")
    parts.append("<meta name='viewport' content='width=device-width, initial-scale=1'>")
    parts.append("<title>Comentários — Caixinha</title>")
    parts.append(f"<style>{_STYLE}</style></head><body>")
    parts.append("<header><h1>Comentários recentes</h1>")
    parts.append(f"<a class='badge' href='{_esc(base)}'>← Voltar para DMs</a>")
    parts.append(
        f"<a class='badge' href='{_esc(base)}/comentarios?force=1&posts={limit_posts}'>Atualizar agora</a>"
    )
    parts.append("<a class='badge' href='#' id='btn-notif'>Ativar avisos</a>")
    parts.append("</header><main>")
    if aviso:
        parts.append(f"<div class='banner ok'>{_esc(aviso)}</div>")
    if erro:
        parts.append(f"<div class='banner err'>{_esc(erro)}</div>")
    if comments_error:
        parts.append(f"<div class='banner err'>{_esc(comments_error)}</div>")
    if comments_data and comments_data.get("error"):
        parts.append(f"<div class='banner err'>{_esc(comments_data['error'])}</div>")
    parts.append("<div class='card'>")
    parts.append(
        "<p class='muted'>Mostrando os "
        + str(limit_posts)
        + " vídeo(s) mais recente(s). "
        + (f"<a href='{_esc(base)}/comentarios?posts=3'>Carregar 3 vídeos</a> · "
           if limit_posts < 3 else "")
        + (f"<a href='{_esc(base)}/comentarios?posts=5&force=1'>Carregar 5 vídeos</a>"
           if limit_posts < 5 else "")
        + "</p>"
    )
    if comments_data:
        posts = comments_data.get("posts") or []
        if not posts:
            parts.append("<p class='muted'>Nenhum vídeo recente encontrado para mostrar comentários.</p>")
        for post in posts:
            pid = post.get("id")
            url = post.get("url") or ""
            parts.append("<div class='post'>")
            if url:
                parts.append(f"<a class='link' href='{_esc(url)}' target='_blank' rel='noopener'>Vídeo: {_esc(url)}</a>")
            else:
                parts.append(f"<div class='link muted'>Vídeo: {_esc(pid)}</div>")
            if post.get("error"):
                parts.append(f"<div class='banner err'>{_esc(post['error'])}</div>")
            comments = post.get("comments") or []
            if not comments:
                parts.append("<p class='muted'>Sem comentários nesse vídeo.</p>")
            for comment in comments[:30]:
                if not isinstance(comment, dict):
                    continue
                cid = str(comment.get("id") or "")
                if not cid:
                    continue
                author = comment.get("author_nickname") or (
                    f"@{comment.get('author')}" if comment.get("author") else "TikTok"
                )
                text = comment.get("text") or ""
                parts.append("<div class='comment'>")
                parts.append(f"<div class='author'>{_esc(author)}</div>")
                parts.append(f"<div class='text'>{_esc(text)}</div>")
                parts.append(
                    f"<form method='post' action='{_esc(base)}/responder-comentario' "
                    f"onsubmit=\"return (this.text.value.trim().length > 0 && this.text.value.length <= {COMMENT_MAX_CHARS});\">"
                    f"<input type='hidden' name='post_id' value='{_esc(pid)}'>"
                    f"<input type='hidden' name='comment_id' value='{_esc(cid)}'>"
                    f"<input type='hidden' name='posts' value='{_esc(limit_posts)}'>"
                    f"<textarea name='text' maxlength='{COMMENT_MAX_CHARS}' "
                    f"placeholder='Responder comentário (máx. {COMMENT_MAX_CHARS} caracteres)...' required></textarea>"
                    f"<div class='counter'>máximo {COMMENT_MAX_CHARS} caracteres</div>"
                    f"<button type='submit'>Responder comentário</button></form>"
                )
                parts.append("</div>")
            parts.append("</div>")
    parts.append("</div></main>")
    parts.extend(_popup_parts(service, base))
    parts.append("</body></html>")
    return "".join(parts)
