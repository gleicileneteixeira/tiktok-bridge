"""Caixinha: página simples para ler DMs/comentários e responder
direto pelo TikSocket, sem Chatwoot.

Roda sozinha no docker-compose.local.yml e também em produção como um
serviço separado no Portainer. Protegida por usuário/senha do painel
(padrão admin/adminadmin, trocável na stack/.env): sem login, cai em
/entrar. Token não vai em URL.

Rotas:
- GET  /                    página (DMs + comentários + caixinhas de resposta)
- POST /enviar-dm           envia texto para uma conversa (DM)
- POST /responder-comentario responde um comentário (até 150 caracteres)
"""

import hashlib
import hmac
import html
import json
import os
import re
import threading
import time
import urllib.parse
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from . import panel_auth
from .tiksocket_client import TikSocketClient, TikSocketError

COMMENT_MAX_CHARS = 150
COMMENTS_CACHE_SECONDS = 900
COMMENTS_REFRESH_OPTION = True

_STYLE = """
/* ===== Painel profissional do motor TikTok — mesmo desenho em TODAS
   as abas (Principal, DMs, Configurações e Comentários). ===== */
:root { color-scheme: dark;
  --bg:#070912; --card:#101625; --card2:#0c1120; --line:#26324d;
  --text:#f2f5fb; --muted:#a7b4cc; --blue:#2f7df6; --violet:#8b5cf6;
  --pink:#fe2c55; --cyan:#25f4ee; --ok:#34d399; --err:#fb7185;
  --grad:linear-gradient(120deg,var(--blue),var(--violet) 55%,var(--pink)); }
* { box-sizing:border-box; }
body { margin:0; font-family:system-ui,-apple-system,"Segoe UI",Roboto,sans-serif;
  color:var(--text); line-height:1.5; min-height:100vh;
  background:
    radial-gradient(720px 380px at 8% -8%, rgba(47,125,246,.34), transparent 60%),
    radial-gradient(680px 360px at 96% -6%, rgba(254,44,85,.26), transparent 60%),
    radial-gradient(560px 420px at 50% 115%, rgba(139,92,246,.22), transparent 60%),
    var(--bg); background-attachment:fixed; }
header { position:sticky; top:0; z-index:50; padding:14px 22px;
  background:rgba(9,12,24,.82); backdrop-filter:blur(14px);
  border-bottom:1px solid var(--line);
  display:flex; flex-wrap:wrap; gap:12px; align-items:center; }
.brand { display:flex; gap:12px; align-items:center; margin-right:auto; }
.brand-mark { width:44px; height:44px; flex:0 0 44px; border-radius:13px;
  display:flex; align-items:center; justify-content:center;
  color:#fff; background:#000; border:1px solid #2b2b33;
  box-shadow:0 6px 22px rgba(0,0,0,.5); }
.tiktok-logo { width:27px; height:27px; display:block; flex:0 0 auto; }
h1 { font-size:19px; margin:0; letter-spacing:-.01em; }
.brand-sub { margin:1px 0 0; font-size:12.5px; color:var(--muted); }
h2 { font-size:17px; margin:0; letter-spacing:-.01em; }
h3 { font-size:15px; }
a { color:#7db4ff; text-decoration:none; }
a:hover { text-decoration:underline; }
main { max-width:1150px; margin:0 auto; padding:20px 18px 44px; }
main.narrow { max-width:820px; }
.card { position:relative; background:linear-gradient(165deg,#131b30,var(--card) 55%,var(--card2));
  border:1px solid var(--line); border-radius:18px; padding:20px; margin-bottom:18px;
  box-shadow:0 14px 38px rgba(0,0,0,.42); }
.card::before { content:""; position:absolute; inset:0 0 auto; height:3px;
  border-radius:18px 18px 0 0; background:var(--grad); opacity:.85;
  pointer-events:none; }
.card-head { display:flex; flex-wrap:wrap; gap:10px; align-items:flex-start;
  justify-content:space-between; margin-bottom:14px; }
.card-sub { margin:3px 0 0; font-size:13px; color:var(--muted); }
.badge { display:inline-flex; align-items:center; gap:7px; padding:7px 13px;
  border-radius:999px; font-size:13px; font-weight:600; min-height:36px;
  background:#182238; color:#c3d2ec; border:1px solid var(--line); }
a.badge:hover { text-decoration:none; border-color:var(--blue); color:#fff; }
.badge::before { content:""; width:8px; height:8px; border-radius:50%;
  background:#8b97ab; flex:0 0 8px; }
.badge.ok { background:rgba(52,211,153,.13); color:#7de2a0; border-color:rgba(52,211,153,.45); }
.badge.ok::before { background:var(--ok); box-shadow:0 0 10px var(--ok); }
.badge.err { background:rgba(251,113,133,.12); color:#ffb3b8; border-color:rgba(251,113,133,.45); }
.badge.err::before { background:var(--err); box-shadow:0 0 10px var(--err); }
/* Abas: mesma barra nas quatro telas, ativa em degradê. */
.tabs { display:flex; flex-wrap:wrap; gap:8px; margin:0 0 18px; padding:6px;
  background:rgba(13,18,34,.78); border:1px solid var(--line); border-radius:16px; }
.tab { flex:1 1 150px; text-align:center; padding:12px 14px; border-radius:11px;
  color:#c3d2ec; font-weight:650; font-size:14.5px; border:1px solid transparent; }
.tab:hover { text-decoration:none; color:#fff; background:#182238; }
.tab.active { background:var(--grad); color:#fff;
  box-shadow:0 8px 24px rgba(139,92,246,.42); }
.banner { padding:12px 15px; border-radius:12px; margin-bottom:14px; font-size:14px; }
.banner.ok { background:rgba(52,211,153,.12); color:#a4f0bd; border:1px solid rgba(52,211,153,.5); }
.banner.err { background:rgba(251,113,133,.12); color:#ffb3b8; border:1px solid rgba(251,113,133,.5); }
.grid { display:grid; grid-template-columns:minmax(0,300px) minmax(0,1fr);
  gap:18px; align-items:start; }
.grid > * { min-width:0; }
@media (max-width:760px) { .grid { grid-template-columns:minmax(0,1fr); } }
/* Lista de DMs: a linha inteira e clicavel e nada fica por cima dela.
   Filhos do link nao recebem o clique (quem recebe e o proprio link),
   a lista rola por dentro e fica acima da coluna de mensagens. */
.chat-list { position:relative; z-index:2;
  max-height:min(580px,calc(100dvh - 32px));
  overflow-y:auto; overscroll-behavior:contain;
  padding:2px 4px 2px 2px; }
.msgs-col { position:relative; z-index:1; min-width:0; }
.chat { position:relative; z-index:1; display:flex; align-items:center;
  gap:11px; width:100%; min-height:58px; padding:11px 12px;
  border-radius:13px; color:var(--text); margin-bottom:8px; font-weight:600;
  border:1px solid var(--line); background:rgba(19,27,48,.72);
  cursor:pointer; touch-action:manipulation;
  -webkit-tap-highlight-color:rgba(139,92,246,.35); }
.chat > * { pointer-events:none; }
.chat:hover { text-decoration:none; border-color:var(--blue); }
.chat:focus-visible { outline:3px solid var(--cyan); outline-offset:2px; }
.chat.active { border-color:var(--violet);
  background:linear-gradient(120deg,rgba(47,125,246,.24),rgba(254,44,85,.16)); }
.avatar { width:38px; height:38px; flex:0 0 38px; border-radius:50%;
  display:flex; align-items:center; justify-content:center; font-weight:800;
  color:#fff; background:var(--grad); text-transform:uppercase; }
.chat .chat-name { overflow-wrap:anywhere; }
.chat .unread { margin-left:auto; background:var(--pink); color:#fff;
  font-size:11.5px; font-weight:800; padding:2px 8px; border-radius:999px;
  box-shadow:0 0 12px rgba(254,44,85,.55); }
.msgs { max-height:min(460px,calc(100dvh - 32px));
  overflow-y:auto; overscroll-behavior:contain; padding:14px;
  background:rgba(7,10,20,.66); border:1px solid var(--line);
  border-radius:14px; margin-bottom:12px; }
.msg { max-width:78%; width:fit-content; padding:10px 13px; border-radius:15px;
  margin:8px 0; font-size:14.5px; white-space:pre-wrap; word-break:break-word;
  box-shadow:0 5px 16px rgba(0,0,0,.3); }
.msg.me { margin-left:auto; color:#fff; border-bottom-right-radius:5px;
  background:linear-gradient(130deg,var(--blue),var(--violet)); }
.msg.them { margin-right:auto; background:#1c2740; border:1px solid var(--line);
  border-bottom-left-radius:5px; }
.msg .who { display:block; font-size:11px; font-weight:700; letter-spacing:.04em;
  text-transform:uppercase; opacity:.72; margin-bottom:3px; }
.msg-time { display:block; text-align:right; font-size:11px; opacity:.72;
  margin-top:3px; }
textarea, input[type=text], input[type=password], input:not([type]) { width:100%;
  background:rgba(7,10,20,.8); color:var(--text); border:1px solid #33436a;
  border-radius:12px; padding:11px 13px; font:inherit; }
textarea { min-height:64px; resize:vertical; }
textarea:focus, input:focus, select:focus { outline:2px solid var(--blue);
  outline-offset:1px; border-color:var(--blue); }
button { background:var(--grad); color:#fff; border:0; border-radius:12px;
  padding:11px 18px; min-height:44px; font:inherit; font-weight:700;
  cursor:pointer; margin-top:8px; box-shadow:0 8px 22px rgba(139,92,246,.35); }
button:hover { filter:brightness(1.1); }
button:disabled { opacity:.55; cursor:default; box-shadow:none; }
.send-row { display:flex; flex-wrap:wrap; gap:10px; align-items:center; }
.robot-form { margin:0; }
button.robot-toggle { margin:0; min-height:40px; padding:9px 16px;
  border-radius:999px; }
button.robot-toggle.off { background:linear-gradient(120deg,#059669,#34d399);
  box-shadow:0 8px 22px rgba(52,211,153,.35); }
button.robot-toggle.on { background:#2a1626; color:#ffb3b8;
  border:1px solid rgba(251,113,133,.55); box-shadow:none; }
button.update-toggle { margin:0; min-height:40px; padding:9px 16px;
  border-radius:999px; background:#101c33; color:#bcd6ff;
  border:1px solid rgba(47,125,246,.6); box-shadow:none; }
.muted { color:var(--muted); font-size:13.5px; }
.empty { text-align:center; padding:26px 16px; color:var(--muted);
  border:1px dashed #33436a; border-radius:14px; background:rgba(7,10,20,.45); }
.empty .empty-icon { display:flex; width:48px; height:48px; margin:0 auto 10px;
  border-radius:50%; align-items:center; justify-content:center;
  color:#fff; background:#000; border:1px solid #2b2b33; }
.empty .empty-icon .tiktok-logo { width:29px; height:29px; }
.empty p { margin:0; }
.comment { border:1px solid var(--line); border-radius:15px; padding:15px;
  margin-bottom:12px; background:rgba(9,13,26,.72); }
.comment .author { display:flex; align-items:center; gap:10px;
  font-weight:700; margin-bottom:8px; }
.comment .text { margin-bottom:10px; white-space:pre-wrap; word-break:break-word;
  font-size:15px; }
.post { margin-bottom:20px; }
.post .link { font-size:13.5px; margin-bottom:10px; display:block; overflow-wrap:anywhere; }
.counter { font-size:12.5px; color:var(--muted); margin-top:5px; }
/* Principal: números em cartões, eventos em linha do tempo. */
.stats { display:grid; grid-template-columns:repeat(auto-fit,minmax(190px,1fr));
  gap:12px; }
.stat { display:block; padding:16px; border-radius:15px; color:var(--text);
  font-weight:700; font-size:15px; border:1px solid var(--line);
  background:linear-gradient(150deg,rgba(47,125,246,.16),rgba(254,44,85,.09)); }
a.stat:hover { text-decoration:none; border-color:var(--violet); color:#fff; }
.status-line { font-size:16.5px; margin:0 0 8px; }
.status-line.ok strong { color:#7de2a0; }
.status-line.err strong { color:#ffb3b8; }
.chips { display:flex; flex-wrap:wrap; gap:8px; margin:0 0 14px; }
.chip { padding:8px 15px; border-radius:999px; border:1px solid var(--line);
  background:#182238; color:#c3d2ec; font-weight:650; font-size:13.5px; }
.chip:hover { text-decoration:none; color:#fff; }
.chip.active { background:var(--grad); color:#fff; border-color:transparent; }
.log-wrap { max-height:min(540px,calc(100dvh - 32px));
  overflow-y:auto; overscroll-behavior:contain; padding:4px 14px;
  background:rgba(7,10,20,.66); border:1px solid var(--line);
  border-radius:14px; }
.log { list-style:none; padding:0; margin:0; font-size:13.5px; }
.log li { position:relative; padding:9px 0 9px 20px; color:#d6deee;
  border-top:1px solid rgba(38,50,77,.7); overflow-wrap:anywhere; }
.log li:first-child { border-top:0; }
.log li::before { content:""; position:absolute; left:2px; top:16px;
  width:8px; height:8px; border-radius:50%; background:var(--grad); }
.msg-row { padding:13px 15px; border:1px solid var(--line); border-radius:13px;
  margin-bottom:10px; background:rgba(9,13,26,.72); }
.msg-row em { color:var(--muted); font-style:normal; font-size:13px; }
a.refresh, .btn-link { display:inline-flex; align-items:center; min-height:44px;
  padding:10px 17px; background:#182238; border:1px solid var(--line);
  border-radius:12px; color:#fff; text-decoration:none; font-weight:650; }
a.refresh:hover, .btn-link:hover { text-decoration:none; border-color:var(--blue); }
.btn-primary { background:var(--grad); border-color:transparent;
  box-shadow:0 8px 22px rgba(139,92,246,.35); }
/* QR sempre inteiro na tela: no máximo 280px, encolhe pela largura
   e pela altura da janela (celular e computador), centralizado. */
img.qr { width:min(280px,calc(100vw - 76px),calc(100dvh - 340px));
  min-width:180px; height:auto; aspect-ratio:1; object-fit:contain;
  display:block; background:#fff; padding:10px;
  border-radius:18px; margin:12px auto; box-shadow:0 12px 34px rgba(0,0,0,.45); }
img.qr + form { text-align:center; }
img.captcha { width:100%; max-width:480px; display:block; border-radius:16px;
  margin:12px 0; border:1px solid var(--line); }
.code-echo { font-family:ui-monospace,monospace; font-size:1.25rem;
  font-weight:700; letter-spacing:.05em; margin:.25em 0; color:#fff; }
.code-status { font-weight:700; padding:.6em .8em; border-radius:10px; display:none; }
.code-status.verificando { display:block; background:rgba(245,158,11,.14);
  color:#fde68a; border:1px solid rgba(245,158,11,.55); }
.code-status.ok { display:block; background:rgba(52,211,153,.13);
  color:#86efac; border:1px solid rgba(52,211,153,.55); }
.code-status.erro { display:block; background:rgba(251,113,133,.13);
  color:#fca5a5; border:1px solid rgba(251,113,133,.55); }
button:disabled, input:disabled { opacity:.6; cursor:wait; }
.puzzle-stage { position:relative; width:100%; max-width:480px; min-height:180px;
  background:#111827; border:2px solid var(--line); border-radius:16px;
  overflow:hidden; touch-action: none; }
.puzzle-stage img { display:block; width:100%; height:auto; user-select:none;
  -webkit-user-drag:none; cursor:crosshair; }
.puzzle-line { position:absolute; inset:0; width:100%; height:100%; pointer-events:none; }
.puzzle-line line { stroke:#ec4899; stroke-width:1.2; stroke-dasharray:3 2; }
.puzzle-marker { position:absolute; width:30px; height:30px; margin:-15px 0 0 -15px;
  border-radius:50%; color:#fff; font-weight:800; line-height:30px;
  text-align:center; pointer-events:none; border:2px solid #fff;
  box-shadow:0 1px 6px rgba(0,0,0,.55); }
.puzzle-start { background:#2563eb; } .puzzle-end { background:#db2777; }
.puzzle-position { font-weight:700; font-size:1.05rem; color:#fff; }
/* Pop-up de DM nova: mesmo desenho do painel. */
.popup-inbox { position:fixed; right:12px; bottom:12px; z-index:9999;
  pointer-events:none;
  display:flex; flex-direction:column; gap:10px;
  width:min(380px,calc(100vw - 24px));
  max-height:calc(100dvh - 24px); overflow-y:auto;
  overscroll-behavior:contain; }
.popup { pointer-events:auto;
  background:linear-gradient(165deg,#16203a,#0d1326);
  border:1px solid var(--violet); border-radius:16px; padding:15px;
  box-shadow:0 16px 44px rgba(0,0,0,.6), 0 0 0 1px rgba(37,244,238,.18); }
.popup-head { display:flex; justify-content:space-between; gap:8px;
  align-items:center; margin-bottom:8px; }
.popup-close { margin:0; padding:2px 10px; min-height:32px; background:#232f4d;
  box-shadow:none; font-size:16px; line-height:1.2; }
.popup-msg { background:rgba(7,10,20,.75); border:1px solid var(--line);
  border-radius:11px; padding:10px 12px; margin-bottom:9px;
  white-space:pre-wrap; word-break:break-word; font-size:14px;
  max-height:160px; overflow-y:auto; overscroll-behavior:contain; }
.popup textarea { min-height:54px; }
.popup-status { font-size:12.5px; margin-top:7px; min-height:16px; color:var(--muted); }
.popup-status.ok { color:#7de2a0; } .popup-status.err { color:#ff9ba3; }
@media (max-width:480px) {
  header { padding:12px 14px; } main { padding:16px 12px 36px; }
  .card { padding:16px; } .tab { flex-basis:calc(50% - 4px); }
  .popup-inbox { right:8px; bottom:8px; width:calc(100vw - 16px); } }
/* Painel de fluxos (Configurações). */
.flow { display:flex; flex-wrap:wrap; gap:8px; align-items:stretch;
  margin:12px 0 18px; }
.flow-step { flex:1 1 150px; background:linear-gradient(160deg,#182540,#101828);
  border:1px solid #2e4066; border-radius:15px; padding:13px;
  box-shadow:0 6px 18px rgba(0,0,0,.35); }
.flow-step .n { display:inline-flex; width:25px; height:25px; border-radius:50%;
  background:var(--grad); color:#fff; font-weight:800; font-size:13px;
  align-items:center; justify-content:center; margin-bottom:8px; }
.flow-step b { display:block; font-size:14px; margin-bottom:4px; }
.flow-step span { display:block; font-size:12.5px; color:#a9b7cc; line-height:1.45; }
.flow-arrow { align-self:center; color:#7d93bd; font-size:20px; font-weight:700; }
.flow-step.off { opacity:.55; }
.flow-step .pill { display:inline-block; margin-top:8px; padding:2px 9px;
  border-radius:999px; font-size:11.5px; font-weight:700;
  background:rgba(52,211,153,.14); color:#7de2a0; }
.flow-step .pill.off { background:#2a2f3a; color:#a9b7cc; }
form h3 { margin:26px 0 10px; padding-top:18px; border-top:1px solid var(--line);
  font-size:15.5px; color:#dbe7ff; }
form label { display:block; margin:10px 0; font-size:14px; line-height:1.5; }
form select, form input[type=number] { background:rgba(7,10,20,.8);
  color:var(--text); border:1px solid #33436a; border-radius:11px;
  padding:10px 12px; font:inherit; max-width:100%; }
form select { width:100%; margin-top:6px; }
form input[type=number] { width:110px; margin-left:6px; }
form input[type=checkbox], form input[type=radio] { width:18px; height:18px;
  accent-color:var(--violet); vertical-align:-3px; margin-right:7px; }
form textarea, form input[type=text] { margin-top:6px; }
.save-bar { position:sticky; bottom:0; padding:12px 0 4px;
  background:linear-gradient(transparent,rgba(9,12,24,.94) 32%);
  margin-top:22px; }
.save-bar button { width:100%; padding:15px; font-size:16px; border-radius:13px; }
@media (max-width:640px) { .flow-arrow { display:none; }
  .flow-step { flex-basis:100%; } }
/* GitHub + documentação: dentro do bonequinho de usuário. */
a.icon-link { display:inline-flex; align-items:center; gap:8px; min-height:40px;
  padding:8px 13px; border-radius:999px; background:#182238; color:#c3d2ec;
  border:1px solid var(--line); font-size:13px; font-weight:650; }
a.icon-link:hover { text-decoration:none; border-color:var(--blue); color:#fff; }
a.icon-link svg { width:19px; height:19px; flex:0 0 19px; fill:currentColor; }
.user-links { display:grid; gap:8px; margin:0 0 14px; }
.user-links a.icon-link { width:100%; justify-content:flex-start;
  border-radius:12px; padding:10px 13px; }
/* Bonequinho de usuário no topo: senha/trocar/sair moram aqui,
   não na aba Configurações. <details> nativo, sem JavaScript. */
.user-menu { position:relative; margin-left:auto; }
.user-menu > summary { list-style:none; cursor:pointer; display:inline-flex;
  align-items:center; gap:8px; min-height:40px; padding:8px 13px;
  border-radius:999px; background:#182238; color:#c3d2ec;
  border:1px solid var(--line); font-size:13px; font-weight:650;
  user-select:none; }
.user-menu > summary::-webkit-details-marker { display:none; }
.user-menu > summary:hover, .user-menu[open] > summary {
  border-color:var(--blue); color:#fff; }
.user-menu > summary:focus-visible { outline:3px solid var(--cyan);
  outline-offset:2px; }
.user-menu > summary svg { width:19px; height:19px; flex:0 0 19px;
  fill:currentColor; }
/* Menu nunca passa da tela: altura máxima descontando o topo fixo
   (header + botão Usuário) e rolagem própria com barra visível.
   Sem isso, em tela menor o fim do menu (trocar senha/Sair) ficava
   fora da tela e só dava para alcançar diminuindo o zoom. A roda/
   toque dentro do menu rola só o menu (overscroll contido), sem
   rolar a página atrás. */
.user-panel { position:absolute; right:0; top:calc(100% + 8px); z-index:120;
  width:min(340px,calc(100vw - 24px)); padding:16px; border-radius:16px;
  max-height:calc(100vh - 96px);
  max-height:max(160px,calc(100dvh - 96px));
  overflow-y:auto; overscroll-behavior:contain;
  -webkit-overflow-scrolling:touch; touch-action:pan-y;
  scrollbar-gutter:stable; scroll-padding-bottom:16px;
  background:linear-gradient(165deg,#16203a,#0d1326);
  border:1px solid var(--violet);
  box-shadow:0 16px 44px rgba(0,0,0,.6), 0 0 0 1px rgba(37,244,238,.18); }
/* Barra de rolagem visível no tema, no menu e nas outras caixas
   que já rolavam por dentro (DMs, mensagens, eventos, pop-up). */
.user-panel, .chat-list, .msgs, .log-wrap, .popup-inbox, .popup-msg {
  scrollbar-width:thin; scrollbar-color:var(--violet) rgba(7,10,20,.65); }
.user-panel::-webkit-scrollbar, .chat-list::-webkit-scrollbar,
.msgs::-webkit-scrollbar, .log-wrap::-webkit-scrollbar,
.popup-inbox::-webkit-scrollbar, .popup-msg::-webkit-scrollbar {
  width:10px; }
.user-panel::-webkit-scrollbar-track, .chat-list::-webkit-scrollbar-track,
.msgs::-webkit-scrollbar-track, .log-wrap::-webkit-scrollbar-track,
.popup-inbox::-webkit-scrollbar-track,
.popup-msg::-webkit-scrollbar-track {
  background:rgba(7,10,20,.65); border-radius:999px; }
.user-panel::-webkit-scrollbar-thumb, .chat-list::-webkit-scrollbar-thumb,
.msgs::-webkit-scrollbar-thumb, .log-wrap::-webkit-scrollbar-thumb,
.popup-inbox::-webkit-scrollbar-thumb,
.popup-msg::-webkit-scrollbar-thumb {
  background:linear-gradient(180deg,var(--blue),var(--violet),var(--pink));
  border-radius:999px; border:2px solid #0d1326; }
/* Tela estreita: o topo quebra em duas linhas e fica mais alto,
   então o menu desconta mais altura e usa quase toda a largura,
   sem cortar campo nem botão. */
@media (max-width:900px) {
  .user-panel { width:min(340px,calc(100vw - 20px));
    max-height:calc(100vh - 168px);
    max-height:max(160px,calc(100dvh - 168px)); } }
.user-panel h3 { margin:0 0 6px; font-size:15.5px; color:#dbe7ff; }
.user-panel p { margin:0 0 10px; color:var(--muted); font-size:13px; }
.user-panel label { display:block; margin:10px 0; font-size:14px; }
.user-panel input { margin-top:6px; }
.user-panel button { width:100%; }
.user-panel .logout-btn { background:#2a1626; color:#ffb3b8;
  border:1px solid rgba(251,113,133,.55); box-shadow:none; }
.version-box { margin:0 0 14px; padding:12px; border-radius:12px;
  background:rgba(47,125,246,.1); border:1px solid rgba(47,125,246,.4); }
.version-box .version-line { margin:0 0 4px; color:var(--text);
  font-size:14.5px; }
.version-box .version-line strong { color:#9fd8ff; }
.version-box p { margin:0 0 10px; }
.version-box button.update-toggle { width:100%; }
/* Ajuda clicável (?) ao lado dos campos difíceis. */
.help { display:inline-block; vertical-align:middle; margin-left:7px; }
.help > summary { list-style:none; cursor:pointer; width:24px; height:24px;
  border-radius:50%; display:inline-flex; align-items:center; justify-content:center;
  background:#1d2a47; color:#9fd8ff; border:1px solid #35507f;
  font-size:13px; font-weight:800; user-select:none; }
.help > summary::-webkit-details-marker { display:none; }
.help > summary:hover, .help[open] > summary { background:var(--grad); color:#fff; }
.help > summary:focus-visible { outline:3px solid var(--cyan); outline-offset:2px; }
.help-box { display:block; margin:8px 0 4px; padding:11px 13px; max-width:720px;
  background:rgba(37,244,238,.07); border:1px solid rgba(37,244,238,.35);
  border-radius:12px; color:#d9e6f7; font-size:13.5px; line-height:1.55;
  font-weight:400; }
.help-box code { background:rgba(7,10,20,.85); border:1px solid #33436a;
  border-radius:6px; padding:1px 6px; font-size:12.5px; color:#a5f3fc;
  overflow-wrap:anywhere; }
.example-note { font-size:12.5px; color:#9fd8ff; margin-top:5px; }
/* Multi-contas: cada conta seu cartão separado. */
.accounts { display:grid; grid-template-columns:repeat(auto-fit,minmax(230px,1fr));
  gap:12px; margin:10px 0 14px; }
.account-card { border:1px solid var(--line); border-radius:15px; padding:14px;
  background:rgba(9,13,26,.72); }
.account-card.current { border-color:var(--violet);
  background:linear-gradient(150deg,rgba(47,125,246,.18),rgba(254,44,85,.10)); }
.account-card b { display:block; font-size:15px; overflow-wrap:anywhere; }
.account-card span { display:block; color:var(--muted); font-size:12.5px;
  margin-top:3px; overflow-wrap:anywhere; }
.account-card .pill { display:inline-block; margin-top:9px; padding:2px 9px;
  border-radius:999px; font-size:11.5px; font-weight:700;
  background:rgba(52,211,153,.14); color:#7de2a0; }
.account-card .pill.off { background:#2a2f3a; color:#a9b7cc; }
.accounts-bar { display:flex; flex-wrap:wrap; gap:8px; align-items:center;
  margin:0 0 12px; color:var(--muted); font-size:13px; }
.account-chip { padding:7px 13px; border-radius:999px; border:1px solid var(--line);
  color:#dbe7ff; text-decoration:none; font-weight:700; background:rgba(9,13,26,.72); }
.account-chip.selected { background:var(--grad); color:#fff; border-color:transparent; }
.account-chip.off { color:var(--muted); font-weight:600; }
/* Página de documentação do robô. */
.doc h2 { margin:4px 0 8px; } .doc h3 { margin:20px 0 6px; color:#dbe7ff; }
.doc p, .doc li { color:#d6deee; font-size:14.5px; }
.doc code { background:rgba(7,10,20,.85); border:1px solid #33436a;
  border-radius:6px; padding:1px 6px; font-size:12.5px; color:#a5f3fc;
  overflow-wrap:anywhere; }
.doc .toc { display:flex; flex-wrap:wrap; gap:8px; margin:12px 0 4px; }
"""

# Mesmo desenho para a aba Principal (server.py): um painel só.
PANEL_STYLE = _STYLE


def _esc(value):
    return html.escape(str(value if value is not None else ""))


def _msg_stamp(msg):
    for key in ("at", "created_at", "timestamp", "time", "ts", "sent_at"):
        value = msg.get(key) if isinstance(msg, dict) else None
        try:
            stamp = float(value)
        except (TypeError, ValueError):
            continue
        if stamp > 1e12:
            stamp /= 1000.0
        if stamp > 0:
            return stamp
    return None


def _sort_messages(messages):
    """Ordem cronológica original estável; sem horário herda o bloco."""
    if not isinstance(messages, list):
        return messages
    stamps, last = [], None
    for msg in messages:
        stamp = _msg_stamp(msg)
        if stamp is not None:
            last = stamp
        stamps.append(last)
    nxt = None
    for index in range(len(messages) - 1, -1, -1):
        if stamps[index] is None:
            stamps[index] = nxt
        else:
            nxt = stamps[index]
    if all(s is None for s in stamps):
        return messages
    return [m for _, m in sorted(
        enumerate(messages), key=lambda p: (stamps[p[0]] or 0, p[0]))]


def _msg_time_html(msg):
    stamp = _msg_stamp(msg)
    if not stamp:
        return ""
    when = time.localtime(stamp)
    today = time.localtime()
    label = time.strftime("%H:%M", when)
    if (when.tm_year, when.tm_yday) != (today.tm_year, today.tm_yday):
        label = time.strftime("%d/%m ", when) + label
    return f"<span class='msg-time'>{label}</span>"


# Simbolo real do TikTok: a nota oficial com as copias ciano
# (#25F4EE) e vermelha (#FE2C55) deslocadas atras da branca, sobre
# preto como no aplicativo. Nada de nota musical generica.
_TIKTOK_PATH = (
    "M19.59 6.69a4.83 4.83 0 0 1-3.77-4.25V2h-3.45v13.67a2.89 2.89 "
    "0 0 1-5.2 1.74 2.89 2.89 0 0 1 2.31-4.64 2.93 2.93 0 0 1 .88.13"
    "V9.4a6.84 6.84 0 0 0-1-.05A6.33 6.33 0 0 0 5 20.1a6.34 6.34 0 "
    "0 0 10.86-4.43v-7a8.16 8.16 0 0 0 4.77 1.52v-3.4a4.85 4.85 0 0 "
    "1-1-.1z"
)


def _tiktok_icon_html():
    return (
        "<svg class='tiktok-logo' viewBox='0 0 24 24' "
        "aria-hidden='true' focusable='false'>"
        f"<path transform='translate(-.8,.8)' fill='#25F4EE' "
        f"d='{_TIKTOK_PATH}'/>"
        f"<path transform='translate(.8,-.8)' fill='#FE2C55' "
        f"d='{_TIKTOK_PATH}'/>"
        f"<path fill='#fff' d='{_TIKTOK_PATH}'/></svg>"
    )


FAVICON_LINK = (
    "<link rel='icon' href=\"data:image/svg+xml,"
    "%3Csvg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 24 24'%3E"
    "%3Crect width='24' height='24' rx='5' fill='%23000'/%3E"
    "%3Cpath transform='translate(1.2,1.2) scale(.9)' fill='%2325F4EE' "
    "d='M19.59 6.69a4.83 4.83 0 0 1-3.77-4.25V2h-3.45v13.67a2.89 2.89 "
    "0 0 1-5.2 1.74 2.89 2.89 0 0 1 2.31-4.64 2.93 2.93 0 0 1 .88.13"
    "V9.4a6.84 6.84 0 0 0-1-.05A6.33 6.33 0 0 0 5 20.1a6.34 6.34 0 "
    "0 0 10.86-4.43v-7a8.16 8.16 0 0 0 4.77 1.52v-3.4a4.85 4.85 0 0 "
    "1-1-.1z'/%3E"
    "%3Cpath transform='translate(2.6,2.6) scale(.9)' fill='%23FE2C55' "
    "d='M19.59 6.69a4.83 4.83 0 0 1-3.77-4.25V2h-3.45v13.67a2.89 2.89 "
    "0 0 1-5.2 1.74 2.89 2.89 0 0 1 2.31-4.64 2.93 2.93 0 0 1 .88.13"
    "V9.4a6.84 6.84 0 0 0-1-.05A6.33 6.33 0 0 0 5 20.1a6.34 6.34 0 "
    "0 0 10.86-4.43v-7a8.16 8.16 0 0 0 4.77 1.52v-3.4a4.85 4.85 0 0 "
    "1-1-.1z'/%3E"
    "%3Cpath transform='translate(1.9,1.9) scale(.9)' fill='%23fff' "
    "d='M19.59 6.69a4.83 4.83 0 0 1-3.77-4.25V2h-3.45v13.67a2.89 2.89 "
    "0 0 1-5.2 1.74 2.89 2.89 0 0 1 2.31-4.64 2.93 2.93 0 0 1 .88.13"
    "V9.4a6.84 6.84 0 0 0-1-.05A6.33 6.33 0 0 0 5 20.1a6.34 6.34 0 "
    "0 0 10.86-4.43v-7a8.16 8.16 0 0 0 4.77 1.52v-3.4a4.85 4.85 0 0 "
    "1-1-.1z'/%3E%3C/svg%3E\">"
)


def _brand_html(title, subtitle):
    return (
        "<div class='brand'><span class='brand-mark' "
        "role='img' aria-label='TikTok'>"
        + _tiktok_icon_html() + "</span><div>"
        f"<h1>{_esc(title)}</h1>"
        f"<p class='brand-sub'>{_esc(subtitle)}</p>"
        "</div></div>"
    )


GITHUB_REPO_URL = "https://github.com/gleicileneteixeira/tiktok-bridge"

_GITHUB_PATH = (
    "M12 .297c-6.63 0-12 5.373-12 12 0 5.303 3.438 9.8 8.205 11.385.6.113.82-.258.82-.577 0-.285-.01-1.04-.015-2.04-3.338.724-4.042-1.61-4.042-1.61C4.422 18.07 3.633 17.7 3.633 17.7c-1.087-.744.084-.729.084-.729 1.205.084 1.838 1.236 1.838 1.236 1.07 1.835 2.809 1.305 3.495.998.108-.776.417-1.305.76-1.605-2.665-.3-5.466-1.332-5.466-5.93 0-1.31.465-2.38 1.235-3.22-.135-.303-.54-1.523.105-3.176 0 0 1.005-.322 3.3 1.23.96-.267 1.98-.399 3-.405 1.02.006 2.04.138 3 .405 2.28-1.552 3.285-1.23 3.285-1.23.645 1.653.24 2.873.12 3.176.765.84 1.23 1.91 1.23 3.22 0 4.61-2.805 5.625-5.475 5.92.42.36.81 1.096.81 2.22 0 1.606-.015 2.896-.015 3.286 0 .315.21.69.825.57C20.565 22.092 24 17.592 24 12.297c0-6.627-5.373-12-12-12z"
)


def _github_link_html():
    """GitHub dentro do bonequinho: abre o repositório do robô."""
    return (
        f"<a class='icon-link' href='{GITHUB_REPO_URL}' target='_blank' "
        "rel='noopener noreferrer' title='Abrir o repositório do robô "
        "no GitHub' aria-label='GitHub: repositório do robô'>"
        "<svg viewBox='0 0 24 24' aria-hidden='true' focusable='false'>"
        f"<path d='{_GITHUB_PATH}'/></svg>GitHub</a>"
    )


def _docs_link_html():
    """Documentação dentro do bonequinho de usuário."""
    return (
        "<a class='icon-link' href='/caixinha/documentacao' "
        "title='Documentação do robô' aria-label='Documentação do robô'>"
        "<svg viewBox='0 0 24 24' aria-hidden='true' focusable='false'>"
        "<path d='M18 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 "
        "2-2V4a2 2 0 0 0-2-2zM9 4h2v6l-1-.75L9 10z'/></svg>"
        "Documentação</a>"
    )


def current_version(env=None):
    """Versão que está rodando, carimbada na imagem na montagem.

    O workflow grava BRIDGE_VERSION=sha-<commit> dentro da imagem
    (Dockerfile), então o painel sabe em qual versão está sem
    perguntar para fora. Instalação antiga, sem o carimbo, cai para
    a tag sha-... se ela estiver no ambiente; sem nada, devolve
    None e a tela diz honestamente que não sabe — nunca inventa.
    """
    env = os.environ if env is None else env
    raw = str(env.get("BRIDGE_VERSION") or "").strip()
    if not raw or raw == "dev":
        tag = str(env.get("IMAGE_TAG") or "").strip()
        raw = tag if tag.startswith("sha-") else ""
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,63}", raw or ""):
        return None
    match = re.fullmatch(r"sha-([0-9a-fA-F]{7,40})", raw)
    if match:  # mesmo formato curto das tags sha-<sha> publicadas
        return "sha-" + match.group(1)[:7].lower()
    return raw


def _version_block_html(voltar):
    """Versão atual dentro do bonequinho + Atualizar logo abaixo.

    Assim dá para conferir em qual versão está e, se quiser, já
    atualizar dali mesmo: se já estiver na mais nova, o botão avisa
    no banner; se houver nova, instala e a versão aqui muda.
    """
    version = current_version()
    if version:
        line = ("<p class='version-line'>Versão atual: "
                f"<strong>{_esc(version)}</strong></p>"
                "<p>Para saber se já está na mais nova, toque em "
                "Atualizar versão aqui embaixo: se já estiver, ele "
                "avisa; se houver versão nova, ele instala e o "
                "número acima muda.</p>")
    else:
        line = ("<p class='version-line'>Versão atual: "
                "<strong>não identificada nesta instalação</strong></p>"
                "<p>Esta instalação é anterior ao carimbo de versão. "
                "Toque em Atualizar versão aqui embaixo; depois da "
                "atualização, o número da versão passa a aparecer "
                "aqui.</p>")
    return ("<div class='version-box'>" + line
            + _update_button_html(voltar) + "</div>")


def _user_menu_html(voltar="/", allow_change=True):
    """Bonequinho de usuário no topo: Git, atualização, docs e senha.

    Dentro do menu ficam GitHub, versão atual com o botão Atualizar
    versão logo abaixo dela e Documentação — nada disso espalhado no
    topo da página.

    É aqui que a senha mora (configurações do usuário), não na aba
    Configurações. Clica abre, clica de novo fecha (<details> nativo,
    sem JavaScript). Trocar vale na hora pelo mesmo POST de antes;
    ``voltar`` traz de volta para a tela onde a pessoa estava.
    Na Caixinha avulsa antiga não há onde guardar a troca (serviço
    separado, sem o banquinho): lá o menu só sai e explica.
    """
    if allow_change:
        change = (
            "<p>É com esse usuário e senha que você entra no painel, "
            "sem link com token. Trocou aqui, já vale na hora e os "
            "outros aparelhos pedem login de novo.</p>"
            "<form method='post' action='/caixinha/senha-painel'>"
            f"<input type='hidden' name='voltar' value='{_esc(voltar)}'>"
            "<label>Usuário "
            "<input type='text' name='novo_usuario' "
            "placeholder='admin' autocomplete='username'></label>"
            "<label>Senha atual "
            "<input type='password' name='senha_atual' required "
            "autocomplete='current-password'></label>"
            "<label>Nova senha "
            "<input type='password' name='nova_senha' required "
            "minlength='8' autocomplete='new-password'></label>"
            "<label>Confirmar nova senha "
            "<input type='password' name='confirmar_senha' required "
            "minlength='8' autocomplete='new-password'></label>"
            "<button type='submit'>Trocar senha do painel</button>"
            "</form>")
    else:
        change = (
            "<p>Nesta Caixinha avulsa a senha é a da stack/.env. "
            "Para trocar na tela, use o bonequinho no painel "
            "unificado do robô.</p>")
    return (
        "<details class='user-menu'>"
        "<summary title='Usuário do painel: GitHub, versão atual, "
        "atualizar, documentação, trocar senha ou sair' "
        "aria-label='Usuário do painel: GitHub, versão atual, "
        "atualizar, documentação, trocar senha ou sair'>"
        "<svg viewBox='0 0 24 24' aria-hidden='true' focusable='false'>"
        "<path d='M12 12a5 5 0 1 0-5-5 5 5 0 0 0 5 5zm0 2c-3.31 0-10 "
        "1.67-10 5v3h20v-3c0-3.33-6.69-5-10-5z'/></svg>"
        "Usuário</summary>"
        "<div class='user-panel'><h3>Usuário do painel</h3>"
        "<nav class='user-links' aria-label='GitHub do robô'>"
        + _github_link_html()
        + "</nav>"
        + _version_block_html(voltar)
        + "<nav class='user-links' aria-label='Documentação do robô'>"
        + _docs_link_html()
        + "</nav>"
        + change
        + "<form method='post' action='/sair' style='margin-top:8px'>"
          "<button class='logout-btn' type='submit'>"
          "Sair do painel</button></form>"
          "</div></details>")


def _top_links_html(voltar="/", allow_change=True):
    """Topo limpo: só o bonequinho; Git/atualização/docs ficam nele."""
    return _user_menu_html(voltar, allow_change=allow_change)


def _help_html(title, body_html):
    """(?) clicável: abre explicação simples com exemplo de uso.

    <details> nativo: clica abre, clica de novo fecha, sem JavaScript
    e sem enviar o formulário.
    """
    return (
        f"<details class='help'><summary title='Ajuda: {_esc(title)}' "
        f"aria-label='Ajuda: {_esc(title)}'>?</summary>"
        f"<span class='help-box'><strong>{_esc(title)}.</strong> "
        f"{body_html}</span></details>"
    )


def _avatar_html(name):
    initial = str(name or "?").strip().lstrip("@")[:1] or "?"
    return f"<span class='avatar' aria-hidden='true'>{_esc(initial)}</span>"


def _card_head(title, subtitle=""):
    sub = f"<p class='card-sub'>{_esc(subtitle)}</p>" if subtitle else ""
    return f"<div class='card-head'><div><h2>{_esc(title)}</h2>{sub}</div></div>"


def _robot_button_html(enabled, voltar):
    # Desligar não apaga sessão: só para escuta/envios até ligar de novo.
    label = "⏻ Desligar robô" if enabled else "⏻ Ligar robô"
    css = "robot-toggle on" if enabled else "robot-toggle off"
    return (
        "<form class='robot-form' method='post' action='/robo'>"
        f"<input type='hidden' name='enabled' value='{0 if enabled else 1}'>"
        f"<input type='hidden' name='voltar' value='{_esc(voltar)}'>"
        f"<button class='{css}' type='submit' "
        "title='Desligar não apaga a sessão: só para a escuta e os envios "
        f"até ligar de novo'>{label}</button></form>"
    )


def _light_mode_html(settings, voltar):
    heavy = bool((settings or {}).get("heavy_reads_enabled"))
    label = ("⏸ Pausar leituras pesadas" if heavy
             else "▶ Ligar leituras pesadas")
    state = ("ligadas e espaçadas" if heavy else "pausadas em fundo")
    return (
        "<div class='banner ok'><strong>Modo leve</strong> para não "
        "esquentar o computador: DM é prioridade; comentários, visto "
        f"e solicitações estão <strong>{state}</strong>. Limite do "
        "robô após recriar uma vez: <strong>0,75 CPU / 1,5 GB</strong>. "
        "<form class='robot-form' method='post' "
        "action='/leituras-pesadas' style='display:inline'>"
        f"<input type='hidden' name='enabled' value='{0 if heavy else 1}'>"
        f"<input type='hidden' name='voltar' value='{_esc(voltar)}'>"
        f"<button type='submit'>{label}</button></form></div>")


def _update_button_html(voltar, status=None):
    """Botão Atualizar versão: busca imagem nova e atualiza local.

    Preserva .env, volumes e sessão (só troca a imagem dos
    contêineres). Enquanto atualiza, o botão desabilita e o estado
    aparece no banner (_update_banner_html) — falha nunca é só
    botão girando.
    """
    from . import updater as _updater
    if status is None:
        status = _updater.update_status()
    running = (status or {}).get("phase") in _updater.RUNNING_PHASES
    label = "Atualizando…" if running else "⬆ Atualizar versão"
    disabled = " disabled" if running else ""
    confirm = (
        "return confirm('Atualizar para a versão nova? O robô "
        "reinicia rapidinho; sessão, .env e dados ficam como estão.')"
    )
    return (
        "<form class='robot-form' method='post' action='/atualizar' "
        f"onsubmit=\"{confirm}\">"
        f"<input type='hidden' name='voltar' value='{_esc(voltar)}'>"
        f"<button class='update-toggle' type='submit'{disabled} "
        "title='Busca a imagem nova no repositório e atualiza nesta "
        "máquina, preservando sessão, .env e dados'>"
        f"{label}</button></form>"
    )


def _update_banner_html(status=None):
    """Estado da atualização na tela: andamento, pronto ou erro."""
    from . import updater as _updater
    if status is None:
        status = _updater.update_status()
    phase = (status or {}).get("phase") or "idle"
    message = (status or {}).get("message") or ""
    if phase in _updater.RUNNING_PHASES:
        return (f"<div class='banner ok'>⬆ Atualizando versão: "
                f"{_esc(message)} Não desligue o computador; a tela "
                "se atualiza sozinha.</div>")
    if phase == "error" and message:
        return (f"<div class='banner err'>Atualização falhou: "
                f"{_esc(message)}</div>")
    if phase in ("done", "uptodate") and message:
        return f"<div class='banner ok'>⬆ {_esc(message)}</div>"
    return ""


def _empty_html(text):
    return ("<div class='empty'><span class='empty-icon' "
            "aria-hidden='true'>" + _tiktok_icon_html()
            + f"</span><p>{_esc(text)}</p></div>")


def _client():
    return TikSocketClient(
        os.environ.get("TIKSOCKET_URL", "http://tiksocket:8787"),
        os.environ.get("TIKSOCKET_TOKEN", ""),
        os.environ.get("TIKTOK_ACCOUNT", "default"),
    )


def _auth_token():
    return os.environ.get("CAIXINHA_TOKEN") or os.environ.get("BRIDGE_STATUS_TOKEN", "")


# Autorização compartilhada entre os painéis (caixinha.<domínio>,
# tiktok-casa.<domínio>, tiktok-ponte.<domínio>): o botão Login/QR da
# Caixinha avulsa sai para outro subdomínio, e cookie host-only (sem
# Domain) NÃO atravessa subdomínio — era o "Não autorizado" ao clicar
# no QR mesmo já logada no outro painel. Por isso: cookie com
# Domain=.<domínio> nos subdomínios de bigcreditos.com.br (ou
# BRIDGE_COOKIE_DOMAIN), os dois nomes de cookie gravados na troca do
# login e aceitos pelos dois painéis. Vale quando os serviços usam o
# MESMO token e a MESMA senha do painel; diferente continua sem entrar.
AUTH_COOKIES = (
    ("ponte_status", b"ponte-status-v1"),
    ("caixinha_auth", b"caixinha-status-v1"),
)


COOKIE_MAX_AGE = 28800  # 8h, igual ao Max-Age do Set-Cookie


def _cookie_value(secret, label=b"caixinha-status-v1", expires=None):
    """Valor assinado com validade: copiar o cookie não vale para sempre."""
    expires = int(time.time()) + COOKIE_MAX_AGE if expires is None \
        else int(expires)
    sig = hmac.new(str(secret).encode("utf-8"),
                   label + b":" + str(expires).encode("ascii"),
                   hashlib.sha256).hexdigest()
    return f"{expires}.{sig}"


def auth_cookie_ok(cookie_header, secret, now=None):
    """Aceita qualquer cookie dos painéis, dentro da validade e íntegro.

    ``secret`` é panel_auth.cookie_secret(token): trocar a senha ou o
    token na stack/.env derruba os cookies antigos.
    """
    if not secret:
        return False
    now = time.time() if now is None else now
    labels = dict(AUTH_COOKIES)
    for part in (cookie_header or "").split(";"):
        name, _, value = part.strip().partition("=")
        if name not in labels:
            continue
        exp_raw, dot, _sig = value.partition(".")
        if not dot or not exp_raw.isdigit():
            continue
        expires = int(exp_raw)
        if expires <= now or expires > now + COOKIE_MAX_AGE + 300:
            continue
        if hmac.compare_digest(
                value, _cookie_value(secret, labels[name], expires)):
            return True
    return False


def _cookie_attrs(host="", forwarded_proto="", max_age=None):
    host = (host or "").strip().lower().split(":")[0].strip("[]")
    domain = os.environ.get("BRIDGE_COOKIE_DOMAIN", "").strip().lower()
    domain = domain.lstrip(".")
    if not domain and (host == "bigcreditos.com.br"
                       or host.endswith(".bigcreditos.com.br")):
        domain = "bigcreditos.com.br"
    attrs = "; Path=/; HttpOnly; SameSite=Strict"
    attrs += f"; Max-Age={COOKIE_MAX_AGE if max_age is None else max_age}"
    if domain and (host == domain or host.endswith("." + domain)):
        attrs += f"; Domain=.{domain}"
    if (forwarded_proto or "").strip().lower() == "https" or domain:
        attrs += "; Secure"
    return attrs


def auth_cookie_headers(secret, host="", forwarded_proto=""):
    """Set-Cookie (os dois nomes) depois do login usuário/senha.

    Path=/ para valer em /, /caixinha e /login/qr; Domain compartilhado
    entre subdomínios para o QR em outro subdomínio não pedir o link
    privado de novo; Secure só em HTTPS (túnel/proxy) para não quebrar
    o uso local em http://localhost.
    """
    attrs = _cookie_attrs(host, forwarded_proto)
    return [f"{name}={_cookie_value(secret, label)}{attrs}"
            for name, label in AUTH_COOKIES]


def clear_cookie_headers(host="", forwarded_proto=""):
    """Set-Cookie vencido dos dois nomes (sair do painel)."""
    attrs = _cookie_attrs(host, forwarded_proto, max_age=0)
    return [f"{name}=expirado{attrs}" for name, _label in AUTH_COOKIES]


def _status_url():
    return os.environ.get("BRIDGE_STATUS_URL", "https://tiktok-ponte.bigcreditos.com.br/")


def _friendly_error(exc):
    code = str(getattr(exc, "code", "") or "")
    messages = {
        "request_pending": "a pessoa ainda não aceitou sua mensagem (só dá para mandar 1 mensagem até ela aceitar)",
        "rate_limited": "o TikTok pediu para esperar um pouco (limite de ritmo)",
        "logged_out": "a sessão caiu — escaneie o QR de novo na página de status",
        "captcha": "o TikTok pediu verificação — veja a página de status",
        "not_delivered": "o TikTok recusou a mensagem",
        "not_found": "não achei essa conversa/comentário no TikTok (pode ter sido apagado)",
        "changed": "o TikTok mudou a página e o robô quebrou — é preciso atualizar o TikSocket",
        "timeout": "o TikTok demorou demais para responder",
    }
    if code in messages:
        return messages[code]
    text = str(exc)
    lowered = text.lower()
    if isinstance(exc, TimeoutError) or "timed out" in lowered \
            or "timeout" in lowered:
        return messages["timeout"]
    if any(marker in lowered for marker in (
            "connection refused", "errno 111", "urlopen error",
            "connection reset", "errno 104", "network is unreachable",
            "name or service not known", "temporary failure in name")):
        return ("o robô parece desligado ou ainda ligando; "
                "confira se o Docker está ligado e tente de novo")
    if any(marker in lowered for marker in (
            "urlopen", "errno", "traceback")):
        return "não consegui falar com o robô agora; tente de novo"
    return text[:300] or "erro desconhecido"


class LocalUI:
    def __init__(self, client=None):
        self._client = client
        self._lock = threading.Lock()
        self._comments_caches = {}
        self._chats_cache = {"at": 0.0, "data": None}
        self._messages_cache = {}

    # -- leitura com cache curto -------------------------------------------

    def chats(self, force=False):
        with self._lock:
            cache = self._chats_cache
            if not force and cache["data"] is not None and time.time() - cache["at"] < 5:
                return cache["data"]
        data = (self._client or _client()).chats()
        with self._lock:
            self._chats_cache = {"at": time.time(), "data": data}
        return data

    def messages(self, chat_id, force=True):
        key = str(chat_id)
        with self._lock:
            cache = self._messages_cache.get(key)
            if not force and cache and time.time() - cache["at"] < 5:
                return cache["data"]
        data = _sort_messages((self._client or _client()).messages(chat_id))
        with self._lock:
            self._messages_cache[key] = {"at": time.time(), "data": data[-100:]}
            while len(self._messages_cache) > 20:
                self._messages_cache.pop(next(iter(self._messages_cache)))
        return data

    @staticmethod
    def _first_text(data, *keys):
        if not isinstance(data, dict):
            return ""
        for key in keys:
            value = data.get(key)
            if value not in (None, ""):
                return str(value)
        return ""

    def comments(self, limit_posts=30, force=False):
        """TikTok Studio primeiro; notificações só de reserva."""
        limit_posts = 0
        with self._lock:
            cache = self._comments_caches.get(limit_posts)
            if not force and cache is not None and time.time() - cache["at"] < COMMENTS_CACHE_SECONDS:
                return cache["data"]
        client = self._client or _client()
        notices = []
        try:
            studio = client.studio_comments(limit=20)
        except Exception:  # noqa: BLE001 - reserva abaixo
            studio = []
        if isinstance(studio, list) and studio:
            for row in studio[:20]:
                if not isinstance(row, dict):
                    continue
                notices.append({
                    "post_id": self._first_text(
                        row, "post_id", "aweme_id", "video_id"),
                    "text": self._first_text(row, "text", "content"),
                    "author": self._first_text(
                        row, "author", "username", "unique_id"),
                    "comment_id": self._first_text(
                        row, "id", "comment_id", "cid"),
                    "created": row.get("created") or row.get("create_time"),
                    "post_url": self._first_text(row, "post_url"),
                    "caption": self._first_text(row, "caption"),
                })
        else:
            try:
                notices = client.notifications(kind="comment", count=20)
            except Exception as exc:  # noqa: BLE001
                return self._comments_stale_or_error(limit_posts, exc)
        grouped = {}
        for notice in (notices or [])[:20]:
            if not isinstance(notice, dict):
                continue
            post_id = self._first_text(
                notice, "post_id", "aweme_id", "video_id", "item_id")
            text = self._first_text(notice, "text", "content")
            users = notice.get("users") or []
            author = str(users[0] or "").lstrip("@") if users else self._first_text(
                notice, "author", "username", "unique_id").lstrip("@")
            if not text or not author:
                continue
            comment_id = self._first_text(notice, "comment_id", "cid")
            if not comment_id:
                notice_id = self._first_text(notice, "id", "nid_str", "nid")
                if notice_id:
                    comment_id = f"notice:{notice_id}"
                else:
                    import hashlib
                    digest = hashlib.sha1(
                        f"{author.lower()}|{text}|{post_id}".encode()
                    ).hexdigest()[:20]
                    comment_id = f"studio-sem-id:{digest}"
            post = grouped.setdefault(post_id or comment_id, {
                "id": post_id,
                "url": self._first_text(notice, "post_url"),
                "caption": self._first_text(notice, "caption"),
                "comments": [], "error": ""})
            if len(post["comments"]) < 20:
                post["comments"].append({
                    "id": comment_id, "author": author,
                    "text": text,
                    "created": notice.get("created") or notice.get("create_time"),
                })
        result = {"username": "", "me": {},
                  "posts": list(grouped.values())[:20], "error": ""}
        with self._lock:
            self._comments_caches = {limit_posts: {
                "at": time.time(), "data": result}}
        return result

    def _comments_stale_or_error(self, limit_posts, exc):
        message = exc if isinstance(exc, str) else _friendly_error(exc)
        with self._lock:
            cache = self._comments_caches.get(limit_posts)
            stale = dict(cache["data"]) if cache else None
        if stale is not None:
            stale["error"] = (
                f"{message}. Mostrando os últimos comentários já "
                "lidos; tento de novo na próxima atualização.")
            return stale
        return {"username": "", "me": {}, "posts": [],
                "error": message}


UI = LocalUI()


class EventInbox:
    """Guarda as DMs que chegam pelo SSE do TikSocket para o pop-up da página."""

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


EVENT_INBOX = EventInbox()


def _event_listener():
    """Escuta o SSE do TikSocket e alimenta os pop-ups da caixinha."""
    backoff = 3
    while True:
        try:
            for event, payload in _client().events():
                backoff = 3
                if event != "messages.upsert":
                    continue
                chat = (payload or {}).get("chat") or {}
                for message in (payload or {}).get("messages") or []:
                    EVENT_INBOX.publish(chat, message)
        except Exception as exc:  # noqa: BLE001
            print(f"Caixinha: eventos do TikSocket caíram ({exc}); tentando de novo em {backoff}s",
                  flush=True)
        time.sleep(backoff)
        backoff = min(backoff * 2, 30)


def _popup_parts(base_path="", enter_to_send=True, since=None):
    if since is None:
        since = EVENT_INBOX.current_seq()
    markup = [
        "<div id='popup-inbox' class='popup-inbox'></div>",
        "<script>",
        "(function(){",
        f"var since={since};",
        "function beep(){try{var C=window.AudioContext||window.webkitAudioContext;",
        "var c=new C(),o=c.createOscillator(),g=c.createGain();o.connect(g);g.connect(c.destination);",
        "o.frequency.value=880;g.gain.value=0.05;o.start();",
        "setTimeout(function(){o.stop();c.close();},180);}catch(e){}}",
        "var ENTER_TO_SEND=" + ("true" if enter_to_send else "false") + ";",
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
        "var ta=document.createElement('textarea');ta.placeholder='Responder (só texto)...';",
        "var send=document.createElement('button');send.type='button';send.textContent='Responder';",
        "var status=document.createElement('div');status.className='popup-status';",
        "var clientId='caixinha-'+Date.now()+'-'+Math.random().toString(16).slice(2);",
        "ta.addEventListener('keydown',function(e){if(e.key==='Enter'&&!e.shiftKey&&ENTER_TO_SEND){e.preventDefault();send.click();}});",
        "send.onclick=function(){var text=ta.value.trim();if(!text||send.disabled){ta.focus();return;}",
        "send.disabled=true;status.className='popup-status';status.textContent='Enviando...';",
        "fetch('" + base_path + "/api/enviar-dm',{method:'POST',headers:{'Content-Type':'application/json'},",
        "body:JSON.stringify({chat_id:ev.chat_id,text:text,client_id:clientId})})",
        ".then(function(r){return r.json();}).then(function(data){",
        "if(data&&data.ok){status.className='popup-status ok';status.textContent='Resposta enviada \\u2713';",
        "ta.disabled=true;send.disabled=true;setTimeout(function(){card.remove();},2000);}",
        "else{status.className='popup-status err';",
        "status.textContent=(data&&data.erro)||'falhou ao enviar';send.disabled=false;}})",
        ".catch(function(){status.className='popup-status err';",
        "status.textContent='sem conexão com a caixinha';send.disabled=false;});};",
        "card.appendChild(head);card.appendChild(msg);card.appendChild(ta);",
        "card.appendChild(send);card.appendChild(status);inbox.appendChild(card);",
        "if(window.Notification&&Notification.permission==='granted'){try{",
        "var n=new Notification('Nova DM de '+(ev.chat_name||ev.chat_id),{body:ev.text||''});",
        "n.onclick=function(){window.focus();n.close();};}catch(e){}}",
        "beep();",
        "}",
        "function poll(){fetch('/api/eventos?since='+encodeURIComponent(since),{cache:'no-store'})",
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


def _render_page(params):
    selected_chat = (params.get("chat") or [""])[0]
    aviso = (params.get("aviso") or [""])[0]
    erro = (params.get("erro") or [""])[0]
    client = _client()

    # Estado da sessão
    login = {}
    login_error = ""
    try:
        login = client.login_state()
    except Exception as exc:  # noqa: BLE001
        login_error = _friendly_error(exc)
    state = ""
    profile = ""
    if isinstance(login, dict):
        state = login.get("state") or login.get("status") or ""
        p = login.get("profile")
        if isinstance(p, dict):
            profile = p.get("username") or ""

    # DMs
    chats = []
    chats_error = ""
    try:
        chats = UI.chats(force=not selected_chat)
    except Exception as exc:  # noqa: BLE001
        chats_error = _friendly_error(exc)
    if not selected_chat and chats:
        for c in chats:
            if isinstance(c, dict) and c.get("unread"):
                selected_chat = str(c.get("id"))
                break
        if not selected_chat:
            selected_chat = str(chats[0].get("id", ""))

    messages = []
    messages_error = ""
    if selected_chat:
        try:
            messages = UI.messages(selected_chat)
        except Exception as exc:  # noqa: BLE001
            messages_error = _friendly_error(exc)

    parts = []
    parts.append("<!doctype html><html lang='pt-BR'><head><meta charset='utf-8'>")
    parts.append("<meta name='viewport' content='width=device-width, initial-scale=1'>")
    parts.append("<title>Caixinha — TikTok</title>" + FAVICON_LINK)
    parts.append(f"<style>{_STYLE}</style></head><body>")
    parts.append("<header>" + _brand_html(
        "Caixinha — TikTok", "Motor TikTok · mensagens diretas"))
    connected = state == "open" and bool(profile)
    badge_class = "ok" if connected else "err"
    badge_text = "Conectado" if connected else (state or "desconhecido")
    if profile:
        badge_text += f" (@{profile})"
    parts.append(f"<span class='badge {badge_class}'>{_esc(badge_text)}</span>")
    parts.append("<a class='badge' href='/'>Atualizar</a>")
    parts.append("<a class='badge' href='#' id='btn-notif'>Ativar avisos</a>")
    parts.append(
        f"<a class='badge' href='{_esc(_status_url())}' target='_blank' rel='noopener'>"
        "Login / QR</a>"
    )
    parts.append(_top_links_html("/", allow_change=False))
    parts.append("</header><main>")
    if aviso:
        parts.append(f"<div class='banner ok'>{_esc(aviso)}</div>")
    if erro or login_error:
        parts.append(f"<div class='banner err'>{_esc(erro or login_error)}</div>")

    # Seção DMs
    parts.append("<div class='card'>" + _card_head(
        "Mensagens diretas (DMs)",
        "Escolha uma conversa e responda por aqui ou pelo ATTO."))
    if chats_error:
        parts.append(f"<div class='banner err'>Não consegui listar as conversas: {_esc(chats_error)}</div>")
    parts.append("<div class='grid'><div class='chat-list'>")
    if not chats:
        parts.append(_empty_html("Nenhuma conversa de DM encontrada."))
    for chat in chats:
        if not isinstance(chat, dict):
            continue
        chat_id = str(chat.get("id") or "")
        name = chat.get("name") or chat_id
        active = " active" if chat_id == selected_chat else ""
        unread = f"<span class='unread'>{_esc(chat.get('unread'))}</span>" if chat.get("unread") else ""
        q = urllib.parse.urlencode({"chat": chat_id})
        current = " aria-current='true'" if active else ""
        parts.append(
            f"<a class='chat{active}'{current} href='/?{q}'>"
            f"{_avatar_html(name)}"
            f"<span class='chat-name'>{_esc(name)}</span>{unread}</a>")
    parts.append("</div><div class='msgs-col'>")
    if selected_chat:
        parts.append(f"<div class='msgs'>")
        if messages_error:
            parts.append(f"<div class='banner err'>{_esc(messages_error)}</div>")
        elif not messages:
            parts.append(_empty_html("Nenhuma mensagem nessa conversa."))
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
            parts.append(f"<div class='msg {css}'><span class='who'>{who}</span>{_esc(text)}{_msg_time_html(msg)}</div>")
        parts.append("</div>")
        parts.append(
            f"<form method='post' action='/enviar-dm'>"
            f"<input type='hidden' name='chat_id' value='{_esc(selected_chat)}'>"
            f"<textarea name='text' placeholder='Escreva a resposta para esta DM (só texto)...' required></textarea>"
            f"<button type='submit'>Enviar DM</button></form>"
        )
        parts.append("<p class='muted'>DM só aceita texto. Quem nunca falou com a conta só recebe 1 mensagem até aceitar.</p>")
    else:
        parts.append("<p class='muted'>Selecione uma conversa ao lado.</p>")
    parts.append("</div></div></div>")

    # Seção comentários (página separada: a busca dos comentários é lenta)
    parts.append("<div class='card'>" + _card_head(
        "Comentários recentes", "Responder comentários dos seus vídeos."))
    parts.append(
        "<p class='muted'>Fico de olho na página de comentários do TikTok Studio, "
        "sem varrer vídeos. Abra a página de comentários quando for responder.</p>"
    )
    parts.append("<p><a class='btn-link btn-primary' "
                 "href='/comentarios'>Abrir comentários para responder</a></p>")
    parts.append("</div>")
    parts.append("</main>")
    parts.extend(_popup_parts())
    parts.append(
        "<script>"
        "function checkReload(){"
        "var a=document.activeElement;"
        "var editing=a&&(a.tagName==='TEXTAREA'||a.tagName==='INPUT');"
        "var hasText=false;"
        "document.querySelectorAll('textarea,input[type=text]').forEach(function(el){if(el.value.trim())hasText=true;});"
        "if(!editing&&!hasText&&!document.querySelector('.popup')&&!document.querySelector('.user-menu[open]')){location.reload();}else{setTimeout(checkReload,15000);}"
        "}"
        "setTimeout(checkReload,15000);"
        "</script>"
    )
    parts.append("</body></html>")
    return "".join(parts)


def _comments_url(base, **query):
    query = {k: v for k, v in query.items() if v not in (None, "")}
    if not query:
        return base
    sep = "&" if "?" in base else "?"
    return base + sep + urllib.parse.urlencode(query)


def _comments_list_html(comments_data, limit_posts=3,
                        base="/comentarios",
                        action="/responder-comentario", conta=None):
    """Lista de comentários recentes (aba e página avulsa).

    A mesma lista nos dois lugares: quem abre a aba Comentários vê
    os comentários ali, sem depender de outro botão/página.
    """
    parts = []
    if comments_data and comments_data.get("error"):
        parts.append(
            f"<div class='banner err'>{_esc(comments_data['error'])}</div>")
    links = []
    if limit_posts < 3:
        links.append(
            f"<a href='{_esc(_comments_url(base, posts=3, conta=conta))}'>"
            "Carregar 3 vídeos</a>")
    if limit_posts < 5:
        links.append(
            f"<a href='{_esc(_comments_url(base, posts=5, force=1, conta=conta))}'>"
            "Carregar 5 vídeos</a>")
    parts.append(
        "<p class='muted'>Mostrando os comentários dos "
        + str(limit_posts) + " vídeo(s) mais recente(s)."
        + (" " + " · ".join(links) if links else "")
        + "</p>")
    posts = (comments_data or {}).get("posts") or []
    if not posts:
        parts.append(_empty_html(
            "Nenhum vídeo recente encontrado para mostrar comentários."))
        return "".join(parts)
    form_action = _comments_url(action, conta=conta)
    for post in posts:
        if not isinstance(post, dict):
            continue
        pid = LocalUI._first_text(post, "id", "post_id", "aweme_id",
                                  "video_id")
        url = LocalUI._first_text(post, "url", "share_url", "web_url")
        caption = LocalUI._first_text(
            post, "caption", "description", "desc", "title")
        parts.append("<div class='post'>")
        if url:
            label = caption or url
            parts.append(
                f"<a class='link' href='{_esc(url)}' target='_blank' "
                f"rel='noopener'>Vídeo: {_esc(label)}</a>")
        else:
            parts.append(
                f"<div class='link muted'>Vídeo: {_esc(caption or pid)}</div>")
        if post.get("error"):
            parts.append(
                f"<div class='banner err'>{_esc(post['error'])}</div>")
        comments = post.get("comments") or []
        if isinstance(comments, dict):
            comments = comments.get("comments") or comments.get("items") or []
        shown = 0
        for comment in comments[:30]:
            if not isinstance(comment, dict):
                continue
            cid = LocalUI._first_text(
                comment, "id", "comment_id", "cid")
            text = LocalUI._first_text(
                comment, "text", "content", "comment")
            if not cid or not text:
                continue
            username = LocalUI._first_text(
                comment, "author", "username", "unique_id").lstrip("@")
            nickname = LocalUI._first_text(
                comment, "author_nickname", "nickname", "name")
            author = nickname or (f"@{username}" if username else "TikTok")
            if nickname and username:
                author = f"{nickname} (@{username})"
            shown += 1
            parts.append("<div class='comment'>")
            parts.append(
                f"<div class='author'>{_avatar_html(author)}"
                f"<span>{_esc(author)}</span></div>")
            parts.append(f"<div class='text'>{_esc(text)}</div>")
            parts.append(
                f"<form method='post' action='{_esc(form_action)}' "
                f"onsubmit=\"return (this.text.value.trim().length > 0 && this.text.value.length <= {COMMENT_MAX_CHARS});\">"
                f"<input type='hidden' name='post_id' value='{_esc(pid)}'>"
                f"<input type='hidden' name='comment_id' value='{_esc(cid)}'>"
                f"<input type='hidden' name='posts' value='{_esc(limit_posts)}'>"
                f"<textarea name='text' maxlength='{COMMENT_MAX_CHARS}' "
                f"placeholder='Responder comentário (máx. {COMMENT_MAX_CHARS} caracteres)...' required></textarea>"
                f"<div class='counter'>máximo {COMMENT_MAX_CHARS} caracteres</div>"
                "<button type='submit'>Responder comentário</button></form>")
            parts.append("</div>")
        if not shown and not post.get("error"):
            parts.append("<p class='muted'>Sem comentários nesse vídeo.</p>")
        parts.append("</div>")
    return "".join(parts)


_COMMENT_FILTERS = (
    ("todos", "Todos"), ("novos", "Novos"),
    ("aguardando", "Aguardando resposta"), ("gatilho", "Com gatilho"),
    ("respondidos", "Já respondidos"), ("antigos", "Antigos ignorados"),
    ("sem_gatilho", "Sem gatilho/ignorados"),
)
_COMMENT_STATE_LABELS = {
    "novo": "Novo", "aguardando": "Aguardando resposta",
    "respondido": "Já respondido", "antigo": "Antigo ignorado",
    "ignorado": "Ignorado", "sem_gatilho": "Sem gatilho",
    "falha": "Falha ao responder",
}


def _comment_time_label(record):
    stamp = record.get("comment_at") or record.get("first_seen_at")
    if not stamp:
        return ""
    when = time.localtime(stamp)
    today = time.localtime()
    label = time.strftime("%H:%M", when)
    if (when.tm_year, when.tm_yday) != (today.tm_year, today.tm_yday):
        label = time.strftime("%d/%m/%Y ", when) + label
    prefix = "" if record.get("comment_at") else "visto "
    return f"<span class='msg-time'>{prefix}{label}</span>"


_COMMENT_ATTO_OPTIONS = (
    ("nao_enviar", "Não enviar para o ATTO"),
    ("todos", "Todos os comentários"),
    ("palavra_chave", "Só com palavra-chave"),
    ("aguardando", "Só aguardando resposta"),
)
_COMMENT_ATTO_LABELS = dict(_COMMENT_ATTO_OPTIONS)


def _comment_atto_filter_html(current):
    """Radios do filtro ATTO; None = nada marcado na primeira vez."""
    return "".join(
        "<label><input type='radio' name='comment_atto_filter' "
        f"value='{value}'"
        + (" checked" if current == value else "")
        + f"> {label}</label><br>"
        for value, label in _COMMENT_ATTO_OPTIONS)


def _comment_inbox_html(data, filtro="todos", base="/caixinha?aba=comentarios",
                        action="/caixinha/responder-comentario",
                        conta=None, limit_posts=3,
                        auto_action="/caixinha/comentarios-automacao"):
    """Aba Comentários sempre viva: filtros, backlog e estados."""
    counts = data.get("counts") or {}
    records = data.get("records") or []
    period = data.get("period_days")
    parts = []
    period_options = (
        (1, "Últimas 24 horas"), (7, "Últimos 7 dias"),
        (30, "Últimos 30 dias"), (0, "Só daqui para frente"))
    period_label = {
        0: "só daqui para frente", 1: "últimas 24 horas",
        7: "últimos 7 dias", 30: "últimos 30 dias",
    }.get(period, "período ainda não escolhido")
    auto_url = _comments_url(auto_action, conta=conta)
    flux_url = _comments_url(
        "/caixinha", aba="fluxo", conta=conta)
    radios = "".join(
        "<label><input type='radio' "
        "name='comment_auto_period_days' "
        f"value='{value}'"
        + (" checked" if period == value else "")
        + f"> {label}</label><br>"
        for value, label in period_options)
    if data.get("auto_enabled"):
        parts.append(
            "<div class='banner ok'><strong>Automação ligada</strong> — responde sozinho quem tiver gatilho e estiver sem "
            f"resposta nossa ({period_label}), em rodadas de até 10. "
            "Aparecer no ATTO é a escolha separada logo abaixo."
            f"<form method='post' action='{_esc(auto_url)}'>"
            "<input type='hidden' name='comment_auto_enabled' "
            "value='1'>"
            "<p><strong>Trocar o período:</strong></p>"
            + radios
            + "<button type='submit'>Salvar período</button></form>"
            f"<form method='post' action='{_esc(auto_url)}'>"
            "<input type='hidden' name='comment_auto_enabled' "
            "value='0'>"
            "<button type='submit'>Desligar respostas automáticas"
            "</button></form>"
            f"<p><a href='{_esc(flux_url)}'>Editar palavras-chave e "
            "respostas em Fluxo/Automação</a></p></div>")
    else:
        parts.append(
            "<div class='banner'><strong>Automação desligada — só mostrando, sem responder</strong>. "
            "Os comentários continuam chegando aqui para você ver e "
            "responder na mão se quiser."
            f"<form method='post' action='{_esc(auto_url)}'>"
            "<input type='hidden' name='comment_auto_enabled' "
            "value='1'>"
            "<p><strong>Ligar respostas automáticas</strong><br>"
            "De qual tempo pegar os comentários ao ligar? Marque uma "
            "opção: sem marcar, não liga, para não responder "
            "comentário antigo sem querer.</p>"
            + radios
            + "<button type='submit'>Ligar respostas automáticas"
              "</button></form>"
            f"<p><a href='{_esc(flux_url)}'>Editar palavras-chave e "
            "respostas em Fluxo/Automação</a></p></div>")
    _atto_filter = data.get("atto_filter")
    _atto_url = _comments_url(
        "/caixinha/comentarios-atto", conta=conta)
    parts.append(
        "<div class='banner'><strong>Comentários no ATTO</strong> — "
        + ("ainda não escolhido: por enquanto nenhum comentário vai "
           "para o ATTO. Marque uma opção e salve."
           if _atto_filter is None else
           f"agora: <strong>{_esc(_COMMENT_ATTO_LABELS.get(_atto_filter, _atto_filter))}</strong>.")
        + "<br>Quem for para o ATTO cai em conversa separada da DM, "
          "identificada como <strong>💬 Comentário no TikTok</strong>. "
          "Antigo demais e já respondido não despeja histórico; "
          "backlog só dentro do período escolhido. Responder por lá "
          "volta como resposta ao comentário."
        + f"<form method='post' action='{_esc(_atto_url)}'>"
        + _comment_atto_filter_html(_atto_filter)
        + "<button type='submit'>Salvar comentários no ATTO</button>"
          "</form></div>")
    read_status = data.get("read_status") or {}
    progress = read_status.get("progress") or {}
    def _when(stamp):
        if not stamp:
            return ""
        when = time.localtime(stamp)
        today = time.localtime()
        label = time.strftime("%H:%M", when)
        if (when.tm_year, when.tm_yday) != (today.tm_year, today.tm_yday):
            label = time.strftime("%d/%m/%Y ", when) + label
        return label
    videos_total = read_status.get("videos_total") or 0
    videos_done = read_status.get("videos_done") or 0
    comments_found = read_status.get("comments_found") or 0
    notifications_found = read_status.get("notifications_found") or 0
    aguardando = counts.get("aguardando", 0)
    if read_status.get("resource_paused"):
        resume_action = _comments_url(
            "/caixinha/comentarios-retomar", conta=conta)
        parts.append(
            "<div class='banner err'><strong>Leitura de comentários "
            "pausada por proteção do computador</strong> — "
            + _esc(read_status.get("resource_pause_reason") or
                   "para não consumir a memória")
            + ". As DMs continuam normais. "
            + f"<form method='post' action='{_esc(resume_action)}'>"
            + "<button type='submit'>Retomar leitura de comentários"
              "</button></form></div>")
    if read_status.get("reading"):
        parts.append(
            "<div class='banner'><strong>Lendo comentários agora</strong> "
            f"({progress.get('phase') or 'em segundo plano'}): "
            "nenhum vídeo varrido, "
            f"{comments_found} comentário(s) achados até agora, "
            f"{read_status.get('studio_found') or 0} no TikTok Studio, "
            f"{notifications_found} notificação(ões) de reserva, "
            f"{aguardando} aguardando resposta. Os já registrados "
            "aparecem aqui embaixo enquanto isso; esta página se "
            "atualiza sozinha.</div>"
            "<script>setTimeout(function(){"
            "var editing=document.querySelector('textarea:focus,input:focus');"
            "var hasText=false;"
            "document.querySelectorAll('textarea').forEach(function(el){"
            "if(el.value.trim())hasText=true;});"
            "if(!editing&&!hasText)location.reload();},10000);</script>")
    elif progress.get("finished_at"):
        parts.append(
            "<div class='banner'><strong>Última leitura: "
            f"{_when(progress.get('finished_at'))}</strong> — "
            "nenhum vídeo varrido, "
            f"{comments_found} comentário(s) achados, "
            f"{read_status.get('studio_found') or 0} no TikTok Studio, "
            f"{notifications_found} notificação(ões) de reserva, "
            f"{aguardando} aguardando resposta."
            + (f" {progress.get('videos_failed')} vídeo(s) falharam."
               if progress.get("videos_failed") else "")
            + " Toque <strong>Atualizar comentários agora</strong> "
              "para ler de novo na hora.</div>")
    else:
        parts.append(
            "<div class='banner'>Ainda não li os comentários nesta "
            "instalação. Toque <strong>Atualizar comentários "
            "agora</strong> para começar: olho a página de comentários do TikTok Studio, "
            "sem varrer vídeos.</div>")
    for video_error in read_status.get("video_errors") or []:
        parts.append(
            f"<div class='banner err'>{_esc(video_error)}</div>")
    if read_status.get("error"):
        retry_url = _comments_url(
            base, force=1, posts=limit_posts, filtro=filtro,
            conta=conta)
        retry_in = read_status.get("retry_in_seconds") or 0
        auto_retry = (
            f" Tento de novo sozinho em {retry_in} segundos."
            if retry_in else " Tento de novo sozinho.")
        parts.append(
            "<div class='banner err'>Não consegui terminar de ler "
            f"os comentários agora: {_esc(read_status['error'])}."
            + auto_retry
            + " Os comentários já registrados continuam aqui, sem "
              "zerar os filtros. "
            + f"<a href='{_esc(retry_url)}'>Tentar de novo agora</a>"
            + "</div>")
    backlog = data.get("backlog_count") or 0
    if backlog:
        backlog_action = _comments_url(
            "/caixinha/responder-aguardando-comentarios", conta=conta)
        dismiss_action = _comments_url(
            "/caixinha/comentarios-so-daqui-pra-frente", conta=conta)
        parts.append(
            "<div class='banner err'><strong>"
            f"{backlog} comentário(s) aguardando resposta</strong> "
            "com gatilho e sem resposta nossa no período escolhido. "
            "Nada responde sozinho sem você mandar: escolha responder "
            "agora em rodada ou deixar só daqui para frente."
            f"<form method='post' action='{_esc(backlog_action)}'>"
            "<label>Responder agora até "
            "<select name='limit'>"
            "<option value='5'>5</option>"
            "<option value='10' selected>10</option>"
            "<option value='20'>20</option></select> "
            "aguardando nesta rodada</label> "
            "<button type='submit'>Responder aguardando agora</button>"
            "</form>"
            f"<form method='post' action='{_esc(dismiss_action)}'>"
            "<button type='submit'>Deixar só daqui para frente "
            "(não responder os aguardando)</button></form></div>")
    parts.append("<nav class='chips' aria-label='Filtros de comentários'>")
    for key, label in _COMMENT_FILTERS:
        css = "chip active" if key == filtro else "chip"
        href = _comments_url(base, filtro=key, posts=limit_posts,
                             conta=conta)
        parts.append(
            f"<a class='{css}' href='{_esc(href)}'>{label} "
            f"({counts.get(key, 0)})</a>")
    parts.append("</nav>")
    if not records:
        parts.append(_empty_html(
            "Nenhum comentário neste filtro ainda. A leitura continua "
            "viva: quando chegar comentário, ele aparece aqui."))
        return "".join(parts)
    form_action = _comments_url(action, conta=conta)
    for record in records:
        author = record.get("nickname") or (
            f"@{record['author']}" if record.get("author") else "TikTok")
        if record.get("nickname") and record.get("author"):
            author = f"{record['nickname']} (@{record['author']})"
        state = record.get("state") or "novo"
        parts.append("<div class='comment'>")
        parts.append(
            f"<div class='author'>{_avatar_html(author)}"
            f"<span>{_esc(author)}</span>"
            f"<span class='pill'>{_esc(_COMMENT_STATE_LABELS.get(state, state))}</span>"
            f"{_comment_time_label(record)}</div>")
        if record.get("caption") or record.get("post_url"):
            label = record.get("caption") or record.get("post_url")
            if record.get("post_url"):
                parts.append(
                    f"<a class='link' href='{_esc(record['post_url'])}' "
                    f"target='_blank' rel='noopener'>Vídeo: "
                    f"{_esc(label)}</a>")
            else:
                parts.append(
                    f"<div class='link muted'>Vídeo: {_esc(label)}</div>")
        parts.append(f"<div class='text'>{_esc(record.get('text'))}</div>")
        meta = []
        if record.get("keyword"):
            meta.append(f"gatilho: {record['keyword']}")
        if record.get("reason"):
            meta.append(record["reason"])
        if record.get("error"):
            meta.append(f"erro: {record['error']}")
        if meta:
            parts.append(
                f"<p class='muted'>{_esc(' · '.join(meta))}</p>")
        can_reply = bool(
            record.get("post_id")
            and not str(record.get("comment_id") or "").startswith(
                ("notice:", "studio-sem-id:")))
        if state != "respondido" and not can_reply:
            parts.append(
                "<p class='muted'>Sem o id real do comentário/vídeo "
                "para responder por aqui; ele fica aguardando "
                "visível, sem fingir resposta.</p>")
        suggestion = (data.get("ai_suggestions") or {}).get(
            record.get("comment_id")) or ""
        if suggestion and state != "respondido":
            parts.append(
                "<div class='banner ok'><strong>Sugestão da IA</strong> "
                "— confira, edite se quiser e só envie se gostar. "
                "Nada foi enviado sozinho.</div>")
        if record.get("liked") == 1:
            parts.append("<p class='muted'>❤️ Já curtido</p>")
        elif can_reply:
            like_action = _comments_url(
                "/caixinha/curtir-comentario", conta=conta)
            parts.append(
                f"<form method='post' action='{_esc(like_action)}'>"
                f"<input type='hidden' name='post_id' "
                f"value='{_esc(record.get('post_id'))}'>"
                f"<input type='hidden' name='comment_id' "
                f"value='{_esc(record.get('comment_id'))}'>"
                f"<input type='hidden' name='filtro' value='{_esc(filtro)}'>"
                "<button type='submit'>❤️ Curtir comentário</button>"
                "</form>")
        if state != "respondido" and can_reply:
            ai_action = _comments_url(
                "/caixinha/comentarios-ia", conta=conta)
            parts.append(
                f"<form method='post' action='{_esc(form_action)}' "
                f"onsubmit=\"return (this.text.value.trim().length > 0 && this.text.value.length <= {COMMENT_MAX_CHARS});\">"
                f"<input type='hidden' name='post_id' value='{_esc(record.get('post_id'))}'>"
                f"<input type='hidden' name='comment_id' value='{_esc(record.get('comment_id'))}'>"
                f"<input type='hidden' name='posts' value='{_esc(limit_posts)}'>"
                f"<input type='hidden' name='filtro' value='{_esc(filtro)}'>"
                f"<input type='hidden' name='author' value='{_esc(record.get('author'))}'>"
                f"<input type='hidden' name='nickname' value='{_esc(record.get('nickname'))}'>"
                f"<input type='hidden' name='comment_text' value='{_esc(record.get('text'))}'>"
                f"<input type='hidden' name='caption' value='{_esc(record.get('caption'))}'>"
                f"<input type='hidden' name='post_url' value='{_esc(record.get('post_url'))}'>"
                f"<textarea name='text' maxlength='{COMMENT_MAX_CHARS}' "
                f"placeholder='Responder comentário (máx. {COMMENT_MAX_CHARS} caracteres)...'>"
                f"{_esc(suggestion)}</textarea>"
                f"<div class='counter'>máximo {COMMENT_MAX_CHARS} caracteres</div>"
                "<label>Mensagem para chamar no DM (confira antes; "
                "só envia quando você tocar no botão)"
                "<textarea name='dm_text' maxlength='1000' "
                "placeholder='Oi! Vi seu comentário e te chamei "
                "aqui para te explicar melhor.'>"
                f"{_esc(data.get('dm_default_text') or '')}</textarea></label>"
                "<button type='submit'>Responder comentário</button> "
                f"<button type='submit' formaction='{_esc(ai_action)}' "
                "formnovalidate>✨ Responder com IA</button> "
                "<button type='submit' formaction='"
                + _esc(_comments_url(
                    "/caixinha/chamar-dm-comentario", conta=conta))
                + "' formnovalidate>💬 Chamar no DM</button> "
                "<button type='submit' formaction='"
                + _esc(_comments_url(
                    "/caixinha/responder-chamar-curtir", conta=conta))
                + "' formnovalidate>Responder + chamar no DM + "
                "curtir</button>"
                "<p class='muted'>Responder com IA: caixa vazia, ela "
                "sugere pelo comentário; caixa com texto seu, ela "
                "melhora sua ideia. Você confere/edita e só depois "
                "envia.</p></form>")
        parts.append("</div>")
    return "".join(parts)


def _render_comments_page(params, ui=None, service=None):
    try:
        limit_posts = int((params.get("posts") or ["3"])[0])
    except ValueError:
        limit_posts = 3
    limit_posts = 0
    force = (params.get("force") or [""])[0] == "1"
    aviso = (params.get("aviso") or [""])[0]
    erro = (params.get("erro") or [""])[0]
    conta = (params.get("conta") or [None])[0]
    filtro = (params.get("filtro") or ["todos"])[0]
    if filtro not in dict(_COMMENT_FILTERS):
        filtro = "todos"
    comments_data = None
    comments_error = ""
    if service is not None:
        # Não espera o TikTok: mostra o banquinho e lê em fundo.
        if service.robot_enabled():
            service.request_comment_refresh(
                limit_posts=limit_posts, force=force)
    else:
        try:
            comments_data = (ui or UI).comments(
                limit_posts=limit_posts, force=force)
        except Exception as exc:  # noqa: BLE001
            comments_error = _friendly_error(exc)

    parts = []
    parts.append("<!doctype html><html lang='pt-BR'><head><meta charset='utf-8'>")
    parts.append("<meta name='viewport' content='width=device-width, initial-scale=1'>")
    parts.append("<title>Comentários — Caixinha</title>" + FAVICON_LINK)
    parts.append(f"<style>{_STYLE}</style></head><body>")
    parts.append("<header>" + _brand_html(
        "Comentários recentes", "Motor TikTok · comentários dos vídeos"))
    parts.append("<a class='badge' href='/'>← Voltar para DMs</a>")
    parts.append(
        "<a class='badge' href='"
        + _esc(_comments_url("/comentarios", force=1,
                             posts=limit_posts, conta=conta))
        + "'>Atualizar agora</a>")
    parts.append("<a class='badge' href='#' id='btn-notif'>Ativar avisos</a>")
    parts.append(_top_links_html("/comentarios", allow_change=False))
    parts.append("</header><main>")
    if aviso:
        parts.append(f"<div class='banner ok'>{_esc(aviso)}</div>")
    if erro:
        parts.append(f"<div class='banner err'>{_esc(erro)}</div>")
    if comments_error:
        parts.append(f"<div class='banner err'>{_esc(comments_error)}</div>")
    if service is not None:
        parts.append(_light_mode_html(
            service.caixinha_settings(), "/comentarios"))
    parts.append("<div class='card'>")
    if service is not None:
        parts.append(_comment_inbox_html(
            service.comment_panel_data(filtro), filtro=filtro,
            base="/comentarios", action="/responder-comentario",
            conta=conta, limit_posts=limit_posts))
    else:
        parts.append(_comments_list_html(
            comments_data, limit_posts=limit_posts, conta=conta))
    parts.append("</div></main>")
    parts.extend(_popup_parts())
    parts.append("</body></html>")
    return "".join(parts)

def _conta_suffix(settings):
    """?conta=id só quando há mais de uma conta; com uma só, os
    links ficam exatamente como sempre foram."""
    account_id = (settings or {}).get("account_id")
    accounts = (settings or {}).get("accounts") or []
    if account_id and len(accounts) > 1:
        return f"?conta={account_id}"
    return ""


def _account_selector_html(accounts, selected_id, aba="dms"):
    """Seletor multi-contas: cada conta seu painel separado.

    Conta ativa/atual é clicável e abre o painel dela (?conta=id);
    preparada aparece só como cartão, sem painel (sem login).
    """
    if not accounts or len(accounts) < 2:
        return ""
    parts = ["<nav class='accounts-bar' aria-label='Contas do TikTok'>"
             "<span>Conta:</span>"]
    for acc in accounts:
        label = acc.get("name") or "Conta"
        if acc.get("username"):
            label += f" (@{acc['username']})"
        active = acc.get("is_default") or acc.get("status") == "active"
        if not active:
            parts.append(
                f"<span class='account-chip off' title='Preparada e "
                f"desligada'>{_esc(label)} · preparada</span>")
            continue
        css = "account-chip selected" if acc.get("id") == selected_id \
            else "account-chip"
        href = (f"/?conta={acc['id']}" if aba == "principal"
                else f"/caixinha?aba={aba}&conta={acc['id']}")
        parts.append(f"<a class='{css}' href='{href}'>{_esc(label)}</a>")
    parts.append("</nav>")
    return "".join(parts)


def _tabs_html(active, conta=None):
    suffix = f"&conta={conta}" if conta else ""
    tabs = [
        ("principal", "1 · Principal",
         f"/?conta={conta}" if conta else "/"),
        ("dms", "2 · DMs", f"/caixinha?aba=dms{suffix}"),
        ("comentarios", "3 · Comentários",
         f"/caixinha?aba=comentarios{suffix}"),
        ("fluxo", "4 · Fluxo/Automação",
         f"/caixinha?aba=fluxo{suffix}"),
        ("configuracoes", "5 · Configurações",
         f"/caixinha?aba=configuracoes{suffix}"),
    ]
    parts = ["<nav class='tabs' aria-label='Abas do painel'>"]
    for key, label, href in tabs:
        css = "tab active" if key == active else "tab"
        current = " aria-current='page'" if key == active else ""
        parts.append(f"<a class='{css}'{current} href='{href}'>{label}</a>")
    parts.append("</nav>")
    return "".join(parts)


def _chat_click_script():
    # Clique na conversa: marca a escolhida na hora (sem impedir a
    # navegacao) e rola a lista ate a conversa aberta, para a pessoa
    # ver onde esta e conseguir clicar na de baixo sem sorte.
    return (
        "<script>(function(){"
        "var list=document.querySelector('.chat-list');"
        "if(!list)return;"
        "list.addEventListener('click',function(e){"
        "var a=e.target.closest?e.target.closest('a.chat'):null;"
        "if(!a||!list.contains(a))return;"
        "list.querySelectorAll('a.chat.active').forEach(function(x){"
        "x.classList.remove('active');x.removeAttribute('aria-current');});"
        "a.classList.add('active');a.setAttribute('aria-current','true');"
        "});"
        "var active=list.querySelector('a.chat.active');"
        "if(active&&active.scrollIntoView){"
        "active.scrollIntoView({block:'nearest'});}"
        "})();</script>"
    )


def _enter_script(enter_to_send):
    return (
        "<script>var ENTER_TO_SEND="
        + ("true" if enter_to_send else "false")
        + ";document.querySelectorAll('.send-form').forEach(function(form){"
        "var ta=form.querySelector('.send-text'),"
        "btn=form.querySelector('button[type=submit]');"
        "if(ta){ta.addEventListener('keydown',function(e){"
        "if(e.key==='Enter'&&!e.shiftKey&&ENTER_TO_SEND){"
        "e.preventDefault();form.requestSubmit();}});}"
        "form.addEventListener('submit',function(){"
        "if(btn){btn.disabled=true;btn.textContent='Enviando...';}});"
        "});</script>"
    )



def render_documentation_page(service=None, aviso="", erro=""):
    """Página própria de documentação do robô (mesmo desenho do painel)."""
    robot_enabled = True
    account = ""
    if service is not None:
        try:
            robot_enabled = bool(service.robot_enabled())
        except Exception:  # noqa: BLE001
            robot_enabled = True
        try:
            settings = service.caixinha_settings()
            account = settings.get("tiktok_username") or ""
        except Exception:  # noqa: BLE001
            account = ""
    sections = [
        ("o-que-e", "O que o robô faz",
         "<p>Ele liga o TikTok ao ATTO CRM: a DM que chega no TikTok "
         "cai na caixa do ATTO com nome, foto e @ da pessoa, cada pessoa "
         "na sua conversa. Você responde pelo ATTO (ou pela aba DMs "
         "daqui) e a resposta chega na mesma pessoa no TikTok.</p>"
         "<p>Comentários automáticos você liga em "
         "<strong>Fluxo/Automação</strong>: ele responde direto no "
         "TikTok. Aparecer no ATTO é escolha separada no painel: "
         "não enviar, todos, só com palavra-chave ou só aguardando "
         "resposta, em conversa separada identificada como comentário.</p>"),
        ("abas", "As abas do painel",
         "<ul><li><strong>1 · Principal:</strong> conexão, números "
         "clicáveis (recebidas/enviadas, respondidas/não respondidas) e "
         "últimos eventos com filtro de 10/100/1000.</li>"
         "<li><strong>2 · DMs:</strong> conversas e resposta direta.</li>"
         "<li><strong>3 · Comentários:</strong> sempre viva para leitura, "
         "mesmo com a automática desligada (desligada só não responde "
         "sozinho), com filtros Todos/Novos/Aguardando resposta/Com "
         "gatilho/Já respondidos/Antigos ignorados/Sem gatilho.</li>"
         "<li><strong>4 · Fluxo/Automação:</strong> fluxos e automáticas, "
         "com exemplos já preenchidos e <strong>?</strong> de ajuda em "
         "cada campo difícil.</li>"
         "<li><strong>5 · Configurações:</strong> contas do TikTok "
         "(multi-contas).</li></ul>"
         "<p>A <strong>senha do painel</strong> não fica em "
         "Configurações: ela mora no <strong>bonequinho de usuário "
         "no topo</strong> — clique nele para trocar a senha ou sair. "
         "Lá dentro também ficam o <strong>GitHub</strong>, a "
         "<strong>versão atual</strong> do robô com o botão "
         "<strong>⬆ Atualizar versão</strong> logo abaixo dela e a "
         "<strong>Documentação</strong>: se já estiver na mais nova, "
         "ele avisa.</p>"),
        ("ligar-desligar", "Botão desligar/ligar o robô",
         "<p>O botão no topo para a escuta, a varredura, a automática e "
         "os envios, <strong>sem apagar a sessão</strong>. Ligar de novo "
         "retoma com a mesma sessão e sincroniza o que chegou enquanto "
         "estava desligado. Use antes de ligar o robô em outro lugar: "
         "<strong>um robô só logado por conta</strong>, senão um derruba "
         "o outro.</p>"),
        ("sem-aba", "Funciona com a aba fechada",
         "<p>Sim: no modo leve, um vigia de fundo confere as DMs a "
         "cada 5 minutos, sem depender de aba aberta. Mensagem que "
         "chega pelo aviso instantâneo entra na hora. O computador precisa "
         "estar ligado: desligou o computador, o robô pausa até ligar "
         "de novo.</p>"),
        ("automatica", "Mensagem automática (fluxos)",
         "<p>Em Fluxo/Automação, os campos já vêm com <strong>exemplos "
         "editáveis</strong>: é só ajustar o texto e ligar. Exemplo "
         "preenchido não envia nada enquanto estiver desligado, e só "
         "passa a valer quando você salvar.</p>"
         "<ul><li><strong>Só na primeira mensagem</strong> ou "
         "<strong>a cada mensagem recebida</strong>, você escolhe.</li>"
         "<li>Espera o prazo (padrão 5 minutos) sem resposta humana; "
         "se você responder antes, cancela.</li>"
         "<li>Sorteia uma versão por envio, uma por linha, até 150 "
         "caracteres.</li>"
         "<li><strong>Gatilhos:</strong> todas, palavra contém/igual/"
         "começa/termina e regex (exemplo "
         "<code>(?i)(oi|olá|menu)</code>).</li>"
         "<li><strong>Não entendi:</strong> resposta quando a palavra "
         "não casa; apague o campo se não quiser.</li>"
         "<li><strong>Palavra de saída</strong> (exemplo "
         "<code>#sair</code>), ignorar @/IDs, expirar sessão, juntar "
         "mensagens curtas e atraso de digitação ficam em Tempo e "
         "comportamento.</li></ul>"),
        ("comentarios", "Comentários automáticos",
         "<p>Por palavras-chave (exemplo: <code>kit, preço, valor, "
         "quero</code>): comentou uma delas, ele responde direto no "
         "TikTok. No ATTO só conforme o filtro que você escolher, "
         "em conversa separada da DM. "
         "<code>{usuario}</code> vira o @ da pessoa. Ligar e salvar em "
         "Fluxo/Automação <strong>liga a varredura na hora</strong>; a "
         "primeira leitura só marca os comentários antigos como vistos "
         "(não responde comentário velho) e, com as leituras pesadas "
         "ligadas no painel, confere a página de comentários do "
         "TikTok Studio no máximo 1 vez por hora, sem varrer vídeos. "
         "No modo leve padrão essa leitura em fundo fica pausada; "
         "o botão Atualizar comentários faz uma leitura só.</p>"
         "<p>Você escolhe o jeito: <strong>responder no comentário</strong> "
         "ou <strong>enviar no DM e avisar no comentário</strong>. No "
         "segundo, ele abre o DM da pessoa pelo @, envia sua mensagem "
         "(pode colar seu link nela) e <strong>só depois do DM "
         "confirmado</strong> posta o aviso no comentário; se o DM "
         "falhar, ele não diz que enviou — registra a falha e segue o "
         "plano B que você escolheu. Com a opção ligada, ele também "
         "curte o comentário da pessoa e a própria resposta.</p>"
         "<p><strong>Aviso honesto:</strong> DM de quem ainda não é "
         "seu contato pode cair em <strong>solicitações</strong> ou "
         "ser bloqueado pela privacidade da pessoa, e link pode ser "
         "filtrado pelo TikTok. Por isso o aviso no comentário também "
         "chama para o WhatsApp.</p>"),
        ("solicitacoes", "Solicitações de mensagem",
         "<p>Quem nunca falou com a conta cai em <strong>Solicitações "
         "de mensagem</strong> no TikTok, e a DM não aparece no ATTO "
         "enquanto não aceitar. Em <strong>Fluxo/Automação</strong>, "
         "com a opção ligada (ela já nasce ligada), o robô aceita "
         "todas — inclusive as já paradas — em rodadas pequenas, "
         "registra nos eventos e sincroniza para a mensagem cair no "
         "ATTO com nome da pessoa, sem duplicar as já entregues.</p>"
         "<p>Só solicitação de <strong>mensagem</strong>: login, "
         "código e segurança ele nunca aceita. "
         "<strong>Aviso:</strong> aceitar todas também deixa spam "
         "entrar; desmarque a opção se preferir aceitar na mão.</p>"),
        ("visto", "Visto (tique) no ATTO",
         "<p>Quando você responde pelo ATTO e a mensagem entrega no "
         "TikTok, ela fica <strong>aguardando visto</strong>. Assim "
         "que a pessoa <strong>responder na conversa</strong>, o robô "
         "marca o <strong>visto</strong> nas suas mensagens anteriores "
         "daquela conversa — ela respondeu, então viu.</p>"
         "<p>Se a pessoa só ler e não responder, o robô confere o "
         "<strong>\"Visto\" escrito</strong> que o próprio TikTok "
         "mostra na conversa e marca o tique do mesmo jeito, numa "
         "vigia leve só nas conversas aguardando visto. Se ela "
         "desligou o status de leitura (Read status), o indicador "
         "não aparece — a falta do visto não prova que ela não leu, "
         "e o robô não inventa visto sem prova. O aguardando expira "
         "em cerca de 7 dias, sem apagar conversa nem mensagem.</p>"),
        ("repetidas", "Mensagem antiga não volta como nova",
         "<p>Cada mensagem tem um ID guardado para sempre num banquinho "
         "interno do robô (sem precisar de outro banco). Se o TikTok "
         "mostrar a conversa antiga de novo, o robô reconhece o ID e "
         "não injeta como nova. Não apague a pasta/volume do robô: é lá "
         "que os IDs moram.</p>"
         "<p>Além do ID, vale a <strong>fronteira por conversa</strong>: "
         "o robô guarda a data/hora da última mensagem conhecida e só "
         "entrega como nova a próxima <strong>depois</strong> dela. "
         "Mensagem anterior — mesmo de mês passado aparecendo hoje, ou "
         "de solicitação antiga aceita — fica registrada como "
         "histórico, com aviso nos eventos, sem entrar no ATTO "
         "carimbada como se fosse de hoje e sem disparar automática. "
         "Sem horário confiável, aparecer agora também não vira "
         "mensagem nova. Na aba DMs, cada bolha mostra a hora "
         "original do TikTok.</p>"),
        ("multi-contas", "Multi-contas no mesmo robô",
         "<p>Não precisa instalar robô novo por conta: em "
         "Configurações, <strong>Adicionar conta</strong> com nome, @, "
         "identificador e segredo da caixa dela no ATTO. Ela nasce "
         "ativa, com sessão, caixa, configurações, automáticas, IDs e "
         "conversas separados, e o seletor no topo troca de painel. "
         "O QR dela você lê na Principal dela. Sem identificador e "
         "segredo, a conta nasce só preparada e desligada.</p>"
         "<p>Uma conta caída não derruba as outras, e um robô logado "
         "por conta continua valendo. Até 3 contas vai bem; mais pesa, "
         "porque cada uma abre um navegador escondido, então o painel "
         "limita a 3 (liberável no código com "
         "<code>BRIDGE_MAX_ACCOUNTS</code>).</p>"),
        ("problemas", "Se algo der errado",
         "<ul><li><strong>Mensagem chega mas marca erro:</strong> não "
         "clique tentar de novo sem conferir, pode duplicar.</li>"
         "<li><strong>Sessão caiu / conta em risco:</strong> pare de "
         "ler QR em sequência e avise; login repetido piora.</li>"
         "<li><strong>Robô no servidor caindo:</strong> o servidor fica "
         "em outra região (Bavária) e o TikTok estranha; por isso o robô "
         "que vale é o do seu computador, e a VPN brasileira só do robô "
         "é o caminho para o servidor.</li>"
         "<li><strong>Eventos:</strong> na Principal, filtre últimos "
         "10/100/1000 para ver o que aconteceu.</li></ul>"),
        ("codigo", "Código",
         f"<p>O código do robô mora no GitHub: <a href='{GITHUB_REPO_URL}' "
         "target='_blank' rel='noopener noreferrer'>"
         "gleicileneteixeira/tiktok-bridge</a>. O GitHub dentro do "
         "bonequinho de usuário abre o repositório.</p>"),
    ]
    toc = "".join(
        f"<a class='chip' href='#{anchor}'>{title}</a>"
        for anchor, title, _ in sections)
    body = "".join(
        f"<section class='card doc' id='{anchor}'><h2>{title}</h2>{html}"
        "</section>" for anchor, title, html in sections)
    badge = "Robô ligado" if robot_enabled else "Robô desligado"
    if account:
        badge += f" (@{_esc(account)})"
    return (
        "<!doctype html><html lang='pt-BR'><head><meta charset='utf-8'>"
        "<meta name='viewport' content='width=device-width, initial-scale=1'>"
        "<title>Documentação do robô — Motor TikTok</title>" + FAVICON_LINK
        + f"<style>{_STYLE}</style></head><body>"
        "<header>" + _brand_html(
            "Documentação do robô", "Motor TikTok · como funciona")
        + f"<span class='badge {'ok' if robot_enabled else 'err'}'>"
        + _esc(badge) + "</span>"
        + _top_links_html("/caixinha/documentacao")
        + "</header><main>"
        + _tabs_html("")
        + (f"<div class='banner ok'>{_esc(aviso)}</div>" if aviso else "")
        + (f"<div class='banner err'>{_esc(erro)}</div>" if erro else "")
        + "<section class='card doc'><h2>Guia rápido</h2>"
        "<p>Tudo do robô explicado em linguagem simples, na mesma tela "
        "do painel. Toque num assunto para ir direto.</p>"
        f"<div class='toc'>{toc}</div></section>"
        + body
        + "</main></body></html>"
    )


def render_caixinha_page(params, service=None, ui=None):
    """Abas novas com visual Caixinha, servidas pela própria ponte.

    Só adiciona: a primeira aba é a Principal do jeito antigo (status
    em /), e as abas 2/3/4 são DMs, Configurações e Comentários com a
    cara da Caixinha. Nada do painel antigo foi removido.
    """
    base_path = "/caixinha"
    if service:
        settings = service.caixinha_settings()
    else:
        from .config import (DEFAULT_AUTO_MESSAGE_TEXTS,
                             DEFAULT_AUTO_UNKNOWN_TEXTS,
                             DEFAULT_COMMENT_AUTO_KEYWORDS,
                             DEFAULT_COMMENT_AUTO_TEXTS,
                             DEFAULT_COMMENT_DM_NOTICE_TEXTS,
                             DEFAULT_COMMENT_DM_TEXTS)
        settings = {
        "enter_to_send": True, "auto_message_enabled": False,
        "auto_message_text": "", "auto_message_delay_minutes": 5,
        "auto_message_cooldown_minutes": 60, "comments_enabled": False,
        "auto_message_mode": "cada_mensagem",
        "auto_message_pending_count": 0,
        "comment_auto_enabled": False, "comment_auto_keywords_text": "",
        "comment_auto_text": "", "auto_trigger_type": "todas",
        "comment_ai_provider": "openrouter", "comment_ai_model": "",
        "comment_ai_base_url": "", "comment_ai_key_configured": False,
        "comment_macro_enabled": False, "comment_macro_reply": True,
        "comment_macro_dm": True, "comment_macro_like": True,
        "comment_macro_limit": 5, "comment_macro_pause_seconds": 30,
        "comment_action_source": "robo",
        "auto_trigger_keywords_text": "", "auto_trigger_regex": "",
        "comment_trigger_type": "contem", "comment_trigger_regex": "",
        "auto_expire_minutes": 0, "auto_debounce_seconds": 0,
        "auto_typing_delay_ms": 0, "auto_unknown_text": "",
        "auto_finish_keywords_text": "",
        "auto_listening_from_me": False, "auto_stop_bot_from_me": True,
        "auto_keep_open": True, "auto_ignore_list_text": "",
        "auto_message_display_text": "\n".join(DEFAULT_AUTO_MESSAGE_TEXTS),
        "comment_auto_keywords_display_text": "\n".join(
            DEFAULT_COMMENT_AUTO_KEYWORDS),
        "comment_auto_display_text": "\n".join(DEFAULT_COMMENT_AUTO_TEXTS),
        "comment_auto_mode": "comentario", "comment_dm_text": "",
        "comment_dm_notice_text": "", "comment_dm_fallback": "nenhum",
        "comment_like_enabled": True,
        "comment_auto_period_days": None, "comment_atto_filter": None,
        "accept_message_requests": True,
        "comment_dm_display_text": "\n".join(DEFAULT_COMMENT_DM_TEXTS),
        "comment_dm_notice_display_text": "\n".join(
            DEFAULT_COMMENT_DM_NOTICE_TEXTS),
        "auto_unknown_display_text": "\n".join(DEFAULT_AUTO_UNKNOWN_TEXTS),
        }
    enter_to_send = bool(settings.get("enter_to_send", True))
    comments_enabled = bool(settings.get("comments_enabled"))
    robot_enabled = bool(settings.get("robot_enabled", True))
    aba = (params.get("aba") or ["dms"])[0]
    if aba not in ("dms", "fluxo", "configuracoes", "comentarios"):
        aba = "dms"
    aviso = (params.get("aviso") or [""])[0]
    erro = (params.get("erro") or [""])[0]
    client = service.tiktok if service else _client()
    ui = ui or (LocalUI(client) if service else UI)

    login, login_error = {}, ""
    if robot_enabled:
        try:
            login = client.login_state()
        except Exception as exc:  # noqa: BLE001
            login_error = _friendly_error(exc)
    state = profile = ""
    if isinstance(login, dict):
        state = login.get("state") or login.get("status") or ""
        p = login.get("profile")
        if isinstance(p, dict):
            profile = p.get("username") or ""

    parts = [
        "<!doctype html><html lang='pt-BR'><head><meta charset='utf-8'>",
        "<meta name='viewport' content='width=device-width, initial-scale=1'>",
        "<title>Caixinha — TikTok</title>" + FAVICON_LINK,
        f"<style>{_STYLE}</style></head><body>",
        "<header>" + _brand_html(
            "Caixinha — TikTok", "Motor TikTok · painel do robô"),
    ]
    connected = robot_enabled and state == "open" and bool(profile)
    if not robot_enabled:
        badge_text = "Robô desligado — sessão guardada"
    else:
        badge_text = "Conectado" if connected else (state or "desconhecido")
        if profile:
            badge_text += f" (@{profile})"
    parts.append(
        f"<span class='badge {'ok' if connected else 'err'}'>"
        f"{_esc(badge_text)}</span>"
    )
    _conta = (settings.get("account_id")
              if len(settings.get("accounts") or []) > 1 else None)
    _conta_qs = f"&conta={_conta}" if _conta else ""
    parts.append(_robot_button_html(
        robot_enabled, f"/caixinha?aba={aba}{_conta_qs}"))
    parts.append(
        f"<a class='badge' href='/caixinha?aba={aba}{_conta_qs}'>"
        "Atualizar</a>")
    parts.append("<a class='badge' href='#' id='btn-notif'>Ativar avisos</a>")
    parts.append(_top_links_html(f"/caixinha?aba={aba}{_conta_qs}"))
    parts.append("</header><main>")
    parts.append(_account_selector_html(
        settings.get("accounts") or [], _conta, aba))
    parts.append(_tabs_html(aba, _conta))
    if not robot_enabled:
        parts.append(
            "<div class='banner err'>Robô desligado no painel: escuta, "
            "varredura, automática e envios parados. A sessão continua "
            "guardada — toque em <strong>Ligar robô</strong> para voltar "
            "sem apagar nada.</div>")
    if aviso:
        parts.append(f"<div class='banner ok'>{_esc(aviso)}</div>")
    if erro or login_error:
        parts.append(f"<div class='banner err'>{_esc(erro or login_error)}</div>")
    parts.append(_update_banner_html())
    parts.append(_light_mode_html(
        settings, f"/caixinha?aba={aba}{_conta_qs}"))

    if aba in ("fluxo", "configuracoes"):
        auto_text = _esc(settings.get("auto_message_display_text")
                         or settings.get("auto_message_text") or "")
        _example_note = (
            "<div class='example-note'>Exemplo já preenchido para você "
            "editar: só passa a valer quando salvar, e nada envia "
            "enquanto a automática estiver desligada.</div>")
        if aba == "fluxo":
            parts.append("<div class='card'>" + _card_head(
                "Fluxo/Automação",
                "Fluxos, gatilhos e mensagens automáticas do robô."))
        else:
            parts.append("<div class='card'>" + _card_head(
                "Configurações",
                "Contas do TikTok. A senha do painel fica no "
                "bonequinho de usuário no topo, e o fluxo/automação "
                "tem aba própria."))
        if aba == "fluxo":
            _trig_labels = {
                "todas": "qualquer mensagem", "contem": "palavra contida",
                "igual": "palavra igual", "comeca": "começa com a palavra",
                "termina": "termina com a palavra", "regex": "regex"}
            _dm_on = bool(settings.get("auto_message_enabled"))
            _cm_on = bool(settings.get("comment_auto_enabled"))
            def _step(n, title, desc, on, pill):
                return (
                    f"<div class='flow-step{'' if on else ' off'}'>"
                    f"<span class='n'>{n}</span><b>{title}</b>"
                    f"<span>{desc}</span>"
                    f"<span class='pill{'' if on else ' off'}'>{pill}</span></div>")
            parts.append(
                "<div class='flow'>"
                + _step(1, "Mensagem chega",
                        "DM nova no TikTok cai no ATTO com nome e @.", True,
                        "sempre")
                + "<div class='flow-arrow'>→</div>"
                + _step(2, "Gatilho do DM",
                        "Aciona com: " + _esc(_trig_labels.get(
                            settings.get("auto_trigger_type") or "todas",
                            "qualquer mensagem")) + ".", _dm_on,
                        "ligado" if _dm_on else "desligado")
                + "<div class='flow-arrow'>→</div>"
                + _step(3, "Espera",
                        f"{_esc(settings.get('auto_message_delay_minutes', 5))} min "
                        "sem resposta humana; se você responder antes, cancela.",
                        _dm_on, "aguardando "
                        f"{settings.get('auto_message_pending_count', 0)}")
                + "<div class='flow-arrow'>→</div>"
                + _step(4, "Resposta automática",
                        "Sorteia uma versão chamando para o WhatsApp.", _dm_on,
                        "só na primeira" if settings.get(
                            "auto_message_mode") == "primeira"
                        else "a cada mensagem")
                + "<div class='flow-arrow'>→</div>"
                + _step(5, "Comentários",
                        "Responde direto no TikTok; no ATTO só conforme o filtro escolhido.",
                        _cm_on,
                        "ligado" if _cm_on else "desligado")
                + "</div>")
        if aba == "configuracoes":
            # Multi-contas: cada conta separada; nova entra preparada e
            # desligada, sem login/worker e sem mexer na atual.
            parts.append("<h3>Contas do TikTok (multi-contas)"
                         + _help_html(
                             "Multi-contas",
                             "Cada conta tem sessão, caixa do ATTO, "
                             "configurações, automáticas, IDs e conversas "
                             "separados, no mesmo robô e no mesmo painel "
                             "(seletor de conta no topo). Com o "
                             "identificador e o segredo da caixa dela, ela "
                             "nasce ativa e você lê o QR dela na Principal "
                             "dela. Sem os dois, nasce só preparada e "
                             "desligada. Até 3 contas vai bem; mais pesa, "
                             "porque cada uma abre um navegador escondido. "
                             "O limite é 3 no painel (liberável no código "
                             "com BRIDGE_MAX_ACCOUNTS).")
                         + "</h3>")
            _accounts = settings.get("accounts") or []
            if _accounts:
                _cards = ""
                for _acc in _accounts:
                    _current = bool(_acc.get("is_default"))
                    _selected = _acc.get("id") == settings.get("account_id")
                    _label = _acc.get("name") or "Conta"
                    if _acc.get("username"):
                        _label += f" (@{_acc['username']})"
                    if _current:
                        _status = "conta atual, atendendo agora"
                        _pill = "atual"
                    elif _acc.get("status") == "active":
                        _status = ("ativa, com sessão e caixa próprias"
                                   + (" — você está no painel dela"
                                      if _selected else ""))
                        _pill = "ativa"
                    else:
                        _status = "preparada e desligada, sem login"
                        _pill = "preparada"
                    _cards += (
                        f"<div class='account-card{' current' if _selected else ''}'>"
                        f"<b>{_esc(_label)}</b>"
                        f"<span>sessão separada: {_esc(_acc.get('session_name') or '')}</span>"
                        f"<span>{_status}</span>"
                        f"<span class='pill{'' if _pill in ('atual', 'ativa') else ' off'}'>{_pill}</span>"
                        + (f"<span><a href='/caixinha?aba=configuracoes"
                           f"&conta={_acc['id']}'>Abrir painel dela</a> · "
                           f"<a href='/?conta={_acc['id']}'>QR/login dela</a>"
                           "</span>"
                           if _pill in ("atual", "ativa") and not _selected
                           else "")
                        + "</div>")
                parts.append(f"<div class='accounts'>{_cards}</div>")
            _max_accounts = int(settings.get("max_accounts") or 0)
            _at_limit = bool(_max_accounts) and len(_accounts) >= _max_accounts
            if _at_limit:
                parts.append(
                    "<div class='banner err'>Limite de "
                    f"{_max_accounts} contas no painel atingido: até "
                    f"{_max_accounts} vai bem, mais pesa (cada conta abre "
                    "um navegador escondido). Para liberar mais, "
                    "BRIDGE_MAX_ACCOUNTS no .env.</div>")
            else:
                parts.append(
                    "<div class='counter'>Até 3 contas vai bem; mais pesa "
                    "(cada conta abre um navegador escondido).</div>")
            parts.append(
                f"<form method='post' action='{base_path}/contas'>"
                "<label>Nome da conta nova "
                "<input type='text' name='account_name' "
                "placeholder='Exemplo: Loja 2'></label> "
                "<label>@ do TikTok (opcional) "
                "<input type='text' name='account_username' "
                "placeholder='@exemplo'></label>"
                "<label>Identificador da caixa dela no ATTO "
                "<input type='text' name='account_inbox_identifier' "
                "placeholder='cole o identificador da caixa dela' "
                "autocomplete='off'></label>"
                "<label>Segredo do webhook dela "
                "<input type='password' name='account_webhook_secret' "
                "placeholder='cole o segredo do webhook da caixa dela' "
                "autocomplete='off'></label>"
                "<button type='submit'"
                + (" disabled" if _at_limit else "")
                + ">Adicionar conta</button>"
                "<div class='counter'>com identificador+segredo ela nasce "
                "ativa, com sessão e caixa próprias, e você lê o QR dela "
                "na Principal dela; sem os dois, nasce só preparada e "
                "desligada. A conta atual não é mexida.</div></form>")
        if aba == "fluxo":
            parts.append(
                f"<form method='post' action='{base_path}/configuracoes"
                f"{_conta_suffix(settings)}'>")
            parts.append(
                "<label><input type='checkbox' name='enter_to_send' value='1'"
                + (" checked" if enter_to_send else "")
                + "> Enviar com Enter (Shift+Enter quebra linha)</label><br><br>"
            )
            parts.append("<h3>Solicitações de mensagem" + _help_html(
                "Solicitações de mensagem",
                "Quem nunca falou com a conta cai em <strong>Solicitações "
                "de mensagem</strong> no TikTok e a DM não aparece no ATTO "
                "enquanto não aceitar. Ligado, o robô aceita todas — "
                "inclusive as já paradas — em rodadas pequenas, e depois "
                "sincroniza para a mensagem cair no ATTO sem duplicar. "
                "Só solicitação de mensagem; login e segurança ele nunca "
                "aceita. <strong>Aviso:</strong> aceitar todas também "
                "deixa spam entrar; desmarque se preferir aceitar na mão.")
                + "</h3>")
            parts.append(
                "<label><input type='checkbox' "
                "name='accept_message_requests' value='1'"
                + (" checked" if settings.get(
                    "accept_message_requests", True) else "")
                + "> Aceitar automaticamente todas as solicitações de "
                "mensagem (inclusive as já paradas) para a DM cair no "
                "ATTO</label>"
                "<div class='banner err'>Aviso: aceitar todas também "
                "deixa <strong>spam</strong> entrar no ATTO. Desmarque "
                "para voltar a aceitar na mão no TikTok.</div>")
            if settings.get("requests_unavailable"):
                parts.append(
                    "<div class='banner err'><strong>Solicitações "
                    "indisponíveis agora:</strong> "
                    + _esc(settings["requests_unavailable"])
                    + "</div>")
            parts.append("<h3>Automática no DM" + _help_html(
                "Automática no DM",
                "Se a pessoa mandar DM e ninguém responder dentro do prazo, "
                "o robô sorteia uma das versões abaixo e envia. Exemplo: "
                "prazo de <code>5</code> minutos = ela espera 5 minutos; se "
                "você responder antes, cancela. Desligada, nada envia.")
                + "</h3>")
            parts.append(
                "<label><input type='checkbox' name='auto_message_enabled' value='1'"
                + (" checked" if settings.get("auto_message_enabled") else "")
                + "> Mensagem automática se ninguém responder dentro do prazo "
                "(inclui quem já está aguardando; cancela se responder antes)</label>"
            )
            mode = settings.get("auto_message_mode") or "cada_mensagem"
            parts.append(
                "<div>Quando enviar:<br>"
                "<label><input type='radio' name='auto_message_mode' "
                "value='primeira'" + (" checked" if mode == "primeira" else "")
                + "> Só na primeira mensagem da conversa</label><br>"
                "<label><input type='radio' name='auto_message_mode' "
                "value='cada_mensagem'"
                + (" checked" if mode != "primeira" else "")
                + "> A cada mensagem recebida (novo episódio sem resposta; "
                "várias seguidas viram uma só)</label>"
                + _help_html(
                    "Só na primeira ou a cada mensagem",
                    "<code>Só na primeira</code>: uma automática por conversa, "
                    "nunca mais. <code>A cada mensagem</code>: cada vez que a "
                    "pessoa escrever de novo e ficar sem resposta, agenda de "
                    "novo (respeitando o tempo de não repetir). Exemplo: ela "
                    "escreveu hoje e amanhã de novo = duas automáticas.")
                + "</div>"
            )
            if settings.get("auto_message_enabled"):
                parts.append(
                    "<div class='counter'>Automática ligada · aguardando "
                    f"agora: {settings.get('auto_message_pending_count', 0)} "
                    "conversa(s)</div>")
            delay = settings.get("auto_message_delay_minutes", 5)
            cooldown = settings.get("auto_message_cooldown_minutes", 60)
            parts.append(
                "<label>Esperar (minutos) <input type='number' min='1' max='1440' "
                f"name='auto_message_delay_minutes' value='{_esc(delay)}'></label> "
                "<label>Não repetir na mesma conversa por (minutos) "
                "<input type='number' min='0' max='10080' "
                f"name='auto_message_cooldown_minutes' value='{_esc(cooldown)}'></label>"
                + _help_html(
                    "Esperar e não repetir",
                    "<code>Esperar</code> é o prazo sem resposta humana antes "
                    "de enviar (exemplo: <code>5</code>). <code>Não repetir</code> "
                    "é o descanso na mesma conversa depois de uma automática "
                    "(exemplo: <code>60</code> = no máximo uma por hora; "
                    "<code>0</code> = pode repetir a cada novo episódio).")
            )
            parts.append(
                "<textarea name='auto_message_text' rows='8' "
                "placeholder='Uma versão por linha (só texto, até "
                f"{COMMENT_MAX_CHARS} caracteres cada)...'>{auto_text}</textarea>"
            )
            parts.append(
                f"<div class='counter'>uma versão por linha · sorteia uma a cada envio · "
                f"máximo {COMMENT_MAX_CHARS} caracteres por versão · só texto</div>"
                + (_example_note if not settings.get("auto_message_text")
                   else "")
            )
            parts.append("<h3>Automática nos comentários (palavras-chave)"
                         + _help_html(
                             "Automática nos comentários",
                             "Ligar e salvar aqui liga a varredura: comentário "
                             "com uma das palavras-chave recebe resposta direto "
                             "no TikTok. Aparecer no ATTO é a escolha separada "
                             "logo abaixo. Exemplo: "
                             "palavras <code>kit, quero</code> = quem comentar "
                             "<code>quero</code> ou <code>kit</code> recebe a "
                             "resposta. Uma automática por pessoa em cada vídeo. "
                             "A aba Comentários mostra chegando mesmo "
                             "desligada; ao ligar, escolha o período.")
                         + "</h3>")
            if settings.get("comment_auto_enabled"):
                parts.append(
                    "<div class='banner ok'>Automática de comentários "
                    "ligada: responde direto no TikTok. Confere a página de comentários do TikTok Studio a cada 15 minutos, sem varrer vídeos; notificações só de reserva.</div>")
            parts.append(
                "<label><input type='checkbox' name='comment_auto_enabled' "
                "value='1'"
                + (" checked" if settings.get("comment_auto_enabled") else "")
                + "> Responder comentário que tiver uma das palavras-chave "
                "(uma automática por pessoa em cada vídeo)</label>"
            )
            _period = settings.get("comment_auto_period_days")
            _period_options = (
                (1, "Últimas 24 horas"),
                (7, "Últimos 7 dias"),
                (30, "Últimos 30 dias"),
                (0, "Só daqui para frente"),
            )
            parts.append(
                "<div><strong>De qual tempo pegar os comentários ao "
                "ligar?</strong> Marque uma opção: sem marcar, a "
                "automática não liga, para não responder comentário "
                "antigo sem querer. Dentro do período, quem tem "
                "gatilho e está sem resposta nossa responde em rodadas "
                "de até 10; fora do período fica antigo ignorado e já "
                "respondido nunca repete.<br>"
                + "".join(
                    "<label><input type='radio' "
                    "name='comment_auto_period_days' "
                    f"value='{value}'"
                    + (" checked" if _period == value else "")
                    + f"> {label}</label><br>"
                    for value, label in _period_options)
                + _help_html(
                    "Período dos comentários",
                    "Exemplo: <code>Últimos 30 dias</code> = ao ligar, "
                    "ele procura comentário com gatilho e sem resposta "
                    "nossa dos últimos 30 dias e responde em rodadas. "
                    "<code>Só daqui para frente</code> = ignora o que "
                    "já estava aguardando e só responde comentário "
                    "novo. A última escolha fica lembrada.")
                + "</div>")
            parts.append(
                "<div><strong>Comentários no ATTO</strong> — escolha "
                "separada da resposta automática. Sem marcar na primeira "
                "vez, nenhum comentário vai para o ATTO. Quem for cai em "
                "conversa separada da DM, identificada como "
                "<strong>💬 Comentário no TikTok</strong>; antigo demais "
                "e já respondido não despeja histórico, e backlog só "
                "dentro do período acima.<br>"
                + _comment_atto_filter_html(
                    settings.get("comment_atto_filter"))
                + _help_html(
                    "Comentários no ATTO",
                    "<code>Não enviar</code> = comentário só aqui no "
                    "painel. <code>Todos</code> = todo comentário novo "
                    "elegível. <code>Só com palavra-chave</code> = só quem "
                    "casar com as palavras abaixo. <code>Só aguardando "
                    "resposta</code> = só quem está esperando resposta "
                    "nossa. Responder na conversa de comentário do ATTO "
                    "volta como resposta ao comentário no TikTok.")
                + "</div>")
            _ai_provider = settings.get("comment_ai_provider") or "openrouter"
            parts.append(
                "<div><strong>Responder com IA</strong> — só sugere: "
                "na aba Comentários, caixa vazia gera sugestão pelo "
                "comentário; caixa com texto seu, melhora sua ideia. "
                "Você vê, edita e só envia se gostar; nunca envia "
                "sozinho.<br>"
                "<label>Provedor<select name='comment_ai_provider'>"
                + "".join(
                    f"<option value='{value}'"
                    + (" selected" if _ai_provider == value else "")
                    + f">{label}</option>"
                    for value, label in (
                        ("openrouter", "OpenRouter"),
                        ("groq", "Groq"),
                        ("openai", "OpenAI"),
                        ("compativel", "Outro compatível")))
                + "</select></label>"
                "<label>Modelo<input name='comment_ai_model' "
                f"value='{_esc(settings.get('comment_ai_model') or '')}' "
                "placeholder='nome do modelo do provedor'></label>"
                "<label>Endereço próprio (só provedor compatível)"
                "<input name='comment_ai_base_url' "
                f"value='{_esc(settings.get('comment_ai_base_url') or '')}' "
                "placeholder='https://.../v1'></label>"
                "<label>Chave da IA<input type='password' "
                "name='comment_ai_api_key' value='' autocomplete='off' "
                "placeholder='"
                + ("chave já salva — deixe em branco para manter"
                   if settings.get("comment_ai_key_configured")
                   else "cole a chave aqui")
                + "'></label>"
                + ("<label><input type='checkbox' "
                   "name='comment_ai_remove_key' value='1'> "
                   "Remover chave salva</label>"
                   if settings.get("comment_ai_key_configured") else "")
                + _help_html(
                    "Responder com IA",
                    "A chave fica guardada no robô e nunca aparece "
                    "na tela nem no registro. Sem chave ou sem modelo, "
                    "o botão avisa o que falta. A sugestão respeita "
                    "150 caracteres e não promete aprovação.")
                + "</div>")
            parts.append(
                "<label>Palavras-chave (uma por linha ou separadas por "
                "vírgula)<textarea name='comment_auto_keywords' rows='4' "
                "placeholder='kit&#10;preço&#10;valor&#10;quero'>"
                f"{_esc(settings.get('comment_auto_keywords_display_text') or settings.get('comment_auto_keywords_text') or '')}"
                "</textarea></label>"
                + _help_html(
                    "Palavras-chave dos comentários",
                    "Uma por linha ou separadas por vírgula. Não diferencia "
                    "maiúscula nem acento: <code>preço</code> casa "
                    "<code>PRECO</code>. Exemplo: <code>kit</code> numa linha, "
                    "<code>valor</code> na outra.")
                + (_example_note
                   if not settings.get("comment_auto_keywords_text") else "")
            )
            parts.append(
                "<label>Resposta no comentário (uma versão por linha, até "
                f"{COMMENT_MAX_CHARS} caracteres; {{usuario}} vira o @ da pessoa)"
                "<textarea name='comment_auto_text' rows='4' "
                "placeholder='Oi! Me chama no WhatsApp 31 99177-7947 que te "
                "explico melhor.'>"
                f"{_esc(settings.get('comment_auto_display_text') or settings.get('comment_auto_text') or '')}"
                "</textarea></label>"
                + _help_html(
                    "Resposta no comentário",
                    "Uma versão por linha; sorteia uma a cada resposta. "
                    "<code>{usuario}</code> vira o @ da pessoa. Exemplo: "
                    "<code>Oi, {usuario}! Me chama no WhatsApp...</code> sai "
                    "como <code>Oi, @maria! Me chama no WhatsApp...</code>")
                + (_example_note if not settings.get("comment_auto_text")
                   else "")
            )
            _cm_mode = settings.get("comment_auto_mode") or "comentario"
            _cm_fallback = settings.get("comment_dm_fallback") or "nenhum"
            parts.append(
                "<div>Quando a palavra-chave casar:<br>"
                "<label><input type='radio' name='comment_auto_mode' "
                "value='comentario'"
                + (" checked" if _cm_mode != "dm" else "")
                + "> Responder no comentário</label><br>"
                "<label><input type='radio' name='comment_auto_mode' "
                "value='dm'"
                + (" checked" if _cm_mode == "dm" else "")
                + "> Enviar no DM e avisar no comentário</label>"
                + _help_html(
                    "Responder no comentário ou enviar no DM",
                    "<code>Responder no comentário</code> é o jeito atual: "
                    "a resposta acima vai no comentário. "
                    "<code>Enviar no DM</code>: ele abre o DM da pessoa "
                    "pelo @ dela, envia a mensagem do DM abaixo (cole seu "
                    "link nela se quiser) e <strong>só depois do DM "
                    "confirmado</strong> posta o aviso no comentário. Se "
                    "o DM falhar, ele não diz que enviou: registra a "
                    "falha e segue o plano B escolhido. Nada aparece "
                    "no ATTO.")
                + "</div>"
                "<div class='banner err'>Aviso: DM de quem ainda não é "
                "seu contato pode cair em <strong>solicitações</strong> "
                "ou ser bloqueado pela privacidade da pessoa, e link "
                "pode ser filtrado pelo TikTok. Por isso o aviso no "
                "comentário também chama para o WhatsApp.</div>")
            parts.append(
                "<label>Mensagem que vai no DM da pessoa (uma versão "
                "por linha, até 1000 caracteres; {nome} vira o nome e "
                "{usuario} o @; cole seu link aqui se quiser)"
                "<textarea name='comment_dm_text' rows='4' "
                "placeholder='Oi! Vi seu comentário e te chamei aqui "
                "para te explicar melhor.'>"
                f"{_esc(settings.get('comment_dm_display_text') or settings.get('comment_dm_text') or '')}"
                "</textarea></label>"
                + _help_html(
                    "Mensagem do DM (comentário vira DM)",
                    "É a mensagem que a pessoa recebe no DM dela. Uma "
                    "versão por linha; sorteia uma a cada envio. Exemplo: "
                    "<code>Oi, {nome}! Vi seu comentário...</code> sai "
                    "com o nome dela. Pode colar seu link no texto.")
                + (_example_note if not settings.get("comment_dm_text")
                   else ""))
            parts.append(
                "<label>Aviso no comentário depois do DM (uma versão "
                f"por linha, até {COMMENT_MAX_CHARS} caracteres; "
                "{usuario} vira o @ da pessoa)"
                "<textarea name='comment_dm_notice_text' rows='3' "
                "placeholder='Te enviei no DM. Qualquer coisa, me "
                "chama no WhatsApp 31 99177-7947.'>"
                f"{_esc(settings.get('comment_dm_notice_display_text') or settings.get('comment_dm_notice_text') or '')}"
                "</textarea></label>"
                + _help_html(
                    "Aviso no comentário",
                    "Só é postado <strong>depois</strong> que o DM é "
                    "confirmado. Se o DM falhar ou for bloqueado, este "
                    "aviso não sai, para não dizer que enviou sem ter "
                    "enviado.")
                + (_example_note
                   if not settings.get("comment_dm_notice_text") else ""))
            parts.append(
                "<div>Se o DM falhar ou for bloqueado:<br>"
                "<label><input type='radio' name='comment_dm_fallback' "
                "value='nenhum'"
                + (" checked" if _cm_fallback != "comentario_whatsapp"
                   else "")
                + "> Não responder o comentário (só registrar a falha "
                "nos eventos)</label><br>"
                "<label><input type='radio' name='comment_dm_fallback' "
                "value='comentario_whatsapp'"
                + (" checked" if _cm_fallback == "comentario_whatsapp"
                   else "")
                + "> Responder no comentário chamando para o WhatsApp "
                "(usa a “Resposta no comentário” acima)</label>"
                + _help_html(
                    "Plano B se o DM falhar",
                    "DM pode cair em solicitações, ser bloqueado pela "
                    "privacidade da pessoa ou o link ser filtrado. "
                    "<code>Não responder</code> é o padrão seguro: só "
                    "fica o registro da falha. <code>Responder no "
                    "comentário</code> usa o texto da resposta acima "
                    "chamando para o WhatsApp.")
                + "</div>")
            parts.append(
                "<label><input type='checkbox' "
                "name='comment_like_enabled' value='1'"
                + (" checked" if settings.get("comment_like_enabled", True)
                   else "")
                + "> No envio para o DM, curtir o comentário da pessoa "
                "e a minha própria resposta (engajamento)</label>"
                + _help_html(
                    "Curtir comentário e resposta",
                    "Vale só no jeito <code>Enviar no DM</code>: curte "
                    "o comentário de quem pediu e depois a resposta do "
                    "robô. Se uma curtida falhar, fica registrada nos "
                    "eventos e não trava o DM nem o aviso. Desmarque "
                    "para não curtir nada."))
            parts.append(
                "<div><strong>Macro: responder + chamar no DM + "
                "curtir</strong> — nasce desligada e só liga por "
                "escolha sua. Usa as palavras-chave, o período e os "
                "textos acima: tenta chamar no DM pedindo WhatsApp; "
                "se o perfil bloquear/não aceitar, responde no "
                "comentário mesmo pedindo WhatsApp; nos dois casos "
                "curte. Sem repetir pessoa/comentário e com falha "
                "visível nos eventos.<br>"
                "<label><input type='checkbox' "
                "name='comment_macro_enabled' value='1'"
                + (" checked" if settings.get("comment_macro_enabled")
                   else "")
                + "> Ligar a macro</label><br>"
                "<label><input type='checkbox' "
                "name='comment_macro_reply' value='1'"
                + (" checked" if settings.get("comment_macro_reply", True)
                   else "")
                + "> Responder o comentário</label><br>"
                "<label><input type='checkbox' "
                "name='comment_macro_dm' value='1'"
                + (" checked" if settings.get("comment_macro_dm", True)
                   else "")
                + "> Chamar no DM</label><br>"
                "<label><input type='checkbox' "
                "name='comment_macro_like' value='1'"
                + (" checked" if settings.get("comment_macro_like", True)
                   else "")
                + "> Curtir o comentário</label><br>"
                "<label>Fonte das ações de comentário"
                "<select name='comment_action_source'>"
                "<option value='robo'"
                + (" selected" if settings.get(
                    "comment_action_source") != "api_official" else "")
                + ">Robô local (funcionando hoje)</option>"
                "<option value='api_official'"
                + (" selected" if settings.get(
                    "comment_action_source") == "api_official" else "")
                + ">API oficial (ainda conectando — falha visível "
                "até conectar)</option></select></label>"
                "<label>Limite por rodada<input type='number' "
                "name='comment_macro_limit' min='1' max='20' "
                f"value='{_esc(settings.get('comment_macro_limit') or 5)}'>"
                "</label>"
                "<label>Pausa entre um e outro (segundos)"
                "<input type='number' "
                "name='comment_macro_pause_seconds' min='0' max='3600' "
                f"value='{_esc(settings.get('comment_macro_pause_seconds') if settings.get('comment_macro_pause_seconds') is not None else 30)}'>"
                "</label>"
                + _help_html(
                    "Macro dos comentários",
                    "Exemplo: comentário com <code>quero</code> "
                    "dentro do período: ele curte, tenta o DM com o "
                    "texto do DM; se bloquear, responde no comentário "
                    "com o texto de resposta. Até o limite da rodada. "
                    "Desligada, nada disso acontece sozinho; cada "
                    "ação separada continua na aba Comentários.")
                + "</div>")
            def _trigger_select(name, current):
                options = (
                    ("todas", "Todas — qualquer mensagem aciona"),
                    ("contem", "Palavra-chave contém — em qualquer lugar da frase"),
                    ("igual", "Palavra-chave igual — mensagem exatamente igual"),
                    ("comeca", "Palavra-chave começa com"),
                    ("termina", "Palavra-chave termina com"),
                    ("regex", "Regex — expressão regular (ex.: (?i)(oi|olá|menu))"),
                )
                html = f"<select name='{name}'>"
                for value, label in options:
                    html += (f"<option value='{value}'"
                             + (" selected" if current == value else "")
                             + f">{label}</option>")
                return html + "</select>"
            parts.append("<h3>Gatilho do DM" + _help_html(
                "Gatilho do DM",
                "É a regra que decide se a mensagem da pessoa aciona a "
                "automática. <code>Todas</code> = qualquer mensagem. "
                "<code>Contém</code> = a palavra em qualquer lugar "
                "(<code>quero um orçamento</code> casa <code>orçamento</code>). "
                "<code>Igual</code> = mensagem exatamente igual à palavra. "
                "<code>Começa/termina com</code> = a frase começa ou termina "
                "com a palavra. <code>Regex</code> = regra avançada, veja o "
                "? do campo Regex.")
                + "</h3>")
            parts.append(
                "<label>Acionar a automática do DM quando: "
                + _trigger_select(
                    "auto_trigger_type",
                    settings.get("auto_trigger_type") or "todas")
                + "</label>")
            parts.append(
                "<label>Palavras-chave do DM (uma por linha ou separadas "
                "por vírgula)<textarea name='auto_trigger_keywords' rows='3' "
                "placeholder='kit&#10;preço&#10;quero orçamento'>"
                f"{_esc(settings.get('auto_trigger_keywords_text') or '')}"
                "</textarea></label>"
                + _help_html(
                    "Palavras-chave do DM",
                    "Usadas quando o gatilho não é <code>Todas</code> nem "
                    "<code>Regex</code>. Uma por linha ou separadas por "
                    "vírgula, sem diferenciar maiúscula/acento. Exemplo: "
                    "<code>kit</code>, <code>preço</code>, "
                    "<code>quero orçamento</code>.")
                )
            parts.append(
                "<label>Regex do DM (só se o gatilho for Regex)"
                "<input type='text' name='auto_trigger_regex' "
                f"value='{_esc(settings.get('auto_trigger_regex') or '')}' "
                "placeholder='(?i)(oi|olá|menu)'></label>"
                + _help_html(
                    "Regex do DM",
                    "Só vale se o gatilho for <code>Regex</code>. É uma regra "
                    "que combina várias palavras: <code>(?i)(oi|olá|menu)</code> "
                    "aciona se a mensagem tiver <code>oi</code>, <code>olá</code> "
                    "ou <code>menu</code>, maiúscula ou minúscula. Outro "
                    "exemplo: <code>(?i)(kit|preço|valor)</code>. Se a regex "
                    "estiver errada, salvar mostra o erro e não salva.")
                )
            parts.append("<h3>Gatilho dos comentários" + _help_html(
                "Gatilho dos comentários",
                "Mesma ideia do gatilho do DM, mas para comentários e usando "
                "as palavras-chave dos comentários acima. Exemplo: "
                "<code>Contém</code> + <code>kit</code> responde quem comentar "
                "<code>quero o kit</code>.")
                + "</h3>")
            parts.append(
                "<label>Acionar a automática dos comentários quando: "
                + _trigger_select(
                    "comment_trigger_type",
                    settings.get("comment_trigger_type") or "contem")
                + "</label><div class='counter'>as palavras-chave dos "
                "comentários são as do campo acima; a resposta vai direto "
                "no TikTok; no ATTO só conforme o filtro acima</div>")
            parts.append(
                "<label>Regex dos comentários (só se o gatilho for Regex)"
                "<input type='text' name='comment_trigger_regex' "
                f"value='{_esc(settings.get('comment_trigger_regex') or '')}' "
                "placeholder='(?i)(kit|preço|valor)'></label>"
                + _help_html(
                    "Regex dos comentários",
                    "Só vale se o gatilho dos comentários for <code>Regex</code>. "
                    "Exemplo: <code>(?i)(kit|preço|valor|quero)</code> aciona "
                    "se o comentário tiver qualquer uma dessas palavras.")
                )
            parts.append("<h3>Tempo e comportamento (DM e comentários)"
                         + _help_html(
                             "Tempo e comportamento",
                             "Ajustes finos da automática. Se não souber, deixe "
                             "como está: os padrões já funcionam. Toque no ? de "
                             "cada campo para ver exemplo.")
                         + "</h3>")
            parts.append(
                "<label>Expirar a sessão após (minutos sem atividade; "
                "0 = nunca) <input type='number' min='0' max='10080' "
                "name='auto_expire_minutes' "
                f"value='{_esc(settings.get('auto_expire_minutes', 0))}'></label> "
                "<label>Esperar para juntar mensagens curtas (segundos) "
                "<input type='number' min='0' max='3600' "
                "name='auto_debounce_seconds' "
                f"value='{_esc(settings.get('auto_debounce_seconds', 0))}'></label> "
                "<label>Atraso simulando digitação (milissegundos) "
                "<input type='number' min='0' max='10000' "
                "name='auto_typing_delay_ms' "
                f"value='{_esc(settings.get('auto_typing_delay_ms', 0))}'></label>"
                + _help_html(
                    "Expirar, juntar mensagens e digitação",
                    "<code>Expirar a sessão</code>: minutos sem atividade para "
                    "o robô esquecer a conversa e recomeçar do zero "
                    "(<code>0</code> = nunca; exemplo <code>1440</code> = 24h). "
                    "<code>Juntar mensagens curtas</code>: segundos esperando "
                    "a pessoa terminar de digitar para responder uma vez só "
                    "(exemplo <code>10</code>). <code>Atraso de digitação</code>: "
                    "milissegundos fingindo digitar antes de enviar "
                    "(exemplo <code>1500</code> = 1,5 segundo).")
                )
            parts.append(
                "<label>Mensagem quando não entender (gatilho de palavra/"
                "regex não casou; uma versão por linha, vazio = não responde)"
                "<textarea name='auto_unknown_text' rows='3' "
                "placeholder='Não entendi. Me chama no WhatsApp 31 99177-7947.'>"
                f"{_esc(settings.get('auto_unknown_display_text') or settings.get('auto_unknown_text') or '')}"
                "</textarea></label>"
                + _help_html(
                    "Mensagem quando não entender",
                    "Só entra com gatilho de palavra ou regex: se a mensagem "
                    "não casar com nenhuma palavra, o robô responde isto em "
                    "vez de ficar calado. Exemplo: gatilho <code>menu</code> e "
                    "a pessoa escreve <code>blablabla</code> = recebe o "
                    "<code>não entendi</code>. Apague o campo e salve se não "
                    "quiser responder nada nesses casos.")
                + (_example_note if not settings.get("auto_unknown_text")
                   else "")
                )
            parts.append(
                "<label>Palavra de saída (pausa o robô na conversa; uma por "
                "linha)<textarea name='auto_finish_keywords' rows='2' "
                "placeholder='#sair&#10;#parar&#10;atendente'>"
                f"{_esc(settings.get('auto_finish_keywords_text') or '')}"
                "</textarea></label>"
                + _help_html(
                    "Palavra de saída",
                    "Se a pessoa escrever uma dessas palavras, o robô pausa "
                    "naquela conversa até a sessão expirar. Exemplo: "
                    "<code>#sair</code>, <code>#parar</code> ou "
                    "<code>atendente</code> = ela pediu humano, robô para.")
                )
            for field, label in (
                    ("auto_listening_from_me",
                     "Escutar também as minhas mensagens (elas podem acionar/pausar o robô)"),
                    ("auto_stop_bot_from_me",
                     "Parar o robô quando eu responder (cancela a automática pendente)"),
                    ("auto_keep_open",
                     "Manter a conversa aberta após a automática (desligado encerra a sessão do robô até expirar)")):
                _helps = {
                    "auto_listening_from_me": _help_html(
                        "Escutar as minhas mensagens",
                        "Ligado: o que você mesma escrever (celular ou ATTO) "
                        "também pode acionar ou pausar o robô. Exemplo: você "
                        "escreve <code>#parar</code> na conversa e o robô pausa "
                        "ali. Desligado: só mensagem da pessoa conta."),
                    "auto_stop_bot_from_me": _help_html(
                        "Parar o robô quando eu responder",
                        "Ligado (recomendado): você respondeu, a automática "
                        "pendente é cancelada. Exemplo: automática ia sair em "
                        "5 minutos, você respondeu em 2 = ela não sai."),
                    "auto_keep_open": _help_html(
                        "Manter a conversa aberta",
                        "Ligado: depois da automática, o robô continua podendo "
                        "responder de novo. Desligado: encerra a sessão do robô "
                        "naquela conversa até expirar, como um fluxo que chegou "
                        "ao fim."),
                }
                parts.append(
                    f"<label><input type='checkbox' name='{field}' value='1'"
                    + (" checked" if settings.get(field) else "")
                    + f"> {label}</label>" + _helps[field] + "<br>")
            parts.append(
                "<label>Ignorar estes IDs ou @ (um por linha; o robô não "
                "responde)<textarea name='auto_ignore_list' rows='3' "
                "placeholder='@exemplo&#10;123456789'>"
                f"{_esc(settings.get('auto_ignore_list_text') or '')}"
                "</textarea></label>"
                + _help_html(
                    "Ignorar IDs ou @",
                    "Um por linha: o robô nunca responde automática para "
                    "essas pessoas/conversas. Exemplo: <code>@concorrente</code> "
                    "ou o ID da conversa. Você continua atendendo manual "
                    "normalmente.")
                )
            parts.append("<div class='save-bar'><button type='submit'>"
                         "Salvar fluxo/automação</button></div>")
            parts.append("</form>")
        parts.append("</div>")
    elif aba == "comentarios":
        parts.append("<div class='card'>" + _card_head(
            "Comentários",
            "Comentários da página do TikTok Studio, com filtros e backlog. "
            "No ATTO só conforme a sua escolha abaixo."))
        try:
            _limit_posts = int((params.get("posts") or ["3"])[0])
        except ValueError:
            _limit_posts = 3
        _limit_posts = 0
        _force = (params.get("force") or [""])[0] == "1"
        _filtro = (params.get("filtro") or ["todos"])[0]
        if _filtro not in dict(_COMMENT_FILTERS):
            _filtro = "todos"
        _comments_data, _comments_error = None, ""
        if robot_enabled and service is not None:
            # Conta escolhida, leitura em segundo plano: a aba abre
            # na hora com o banquinho, sem esperar timeout do TikTok.
            service.request_comment_refresh(
                limit_posts=_limit_posts, force=_force)
        elif robot_enabled:
            try:
                _comments_data = ui.comments(
                    limit_posts=_limit_posts, force=_force)
            except Exception as exc:  # noqa: BLE001 - falha visível
                _comments_error = _friendly_error(exc)
        else:
            _comments_error = (
                "Robô desligado no painel: mostrando os comentários "
                "já registrados; ligue o robô para ler os novos.")
        parts.append(
            "<p class='muted'>Fico de olho na página de comentários do TikTok Studio (tiktokstudio/comment), "
            "sem varrer vídeos; notificações só de reserva. "
            ""
            "Registrados com estado "
            "para não responder repetido nem pegar antigo. Abrindo "
            "em <strong>Todos</strong> para você ver tudo que "
            "chegou; use os filtros para separar.</p>"
            "<p><a class='btn-link btn-primary' href='"
            + _esc(_comments_url(
                "/caixinha", aba="comentarios", force=1,
                filtro=_filtro, conta=_conta))
            + "'>Atualizar comentários agora</a></p>")
        if _comments_error:
            parts.append(
                f"<div class='banner err'>{_esc(_comments_error)}</div>")
        if service is None and _comments_data and _comments_data.get("error"):
            parts.append(
                "<div class='banner err'>Não consegui ler os "
                f"comentários agora: {_esc(_comments_data['error'])}"
                "</div>")
        if service is not None:
            parts.append(_comment_inbox_html(
                service.comment_panel_data(_filtro), filtro=_filtro,
                base="/caixinha?aba=comentarios",
                action=f"{base_path}/responder-comentario",
                conta=_conta, limit_posts=_limit_posts))
        else:
            parts.append(_comments_list_html(
                _comments_data, limit_posts=_limit_posts,
                base="/caixinha?aba=comentarios",
                action=f"{base_path}/responder-comentario",
                conta=_conta))
        parts.append("</div>")
    else:
        selected_chat = (params.get("chat") or [""])[0]
        chats, chats_error = [], ""
        if robot_enabled:
            try:
                chats = ui.chats(force=not selected_chat)
            except Exception as exc:  # noqa: BLE001
                chats_error = _friendly_error(exc)
        if not selected_chat and chats:
            for c in chats:
                if isinstance(c, dict) and c.get("unread"):
                    selected_chat = str(c.get("id"))
                    break
            if not selected_chat:
                selected_chat = str(chats[0].get("id", ""))
        messages, messages_error = [], ""
        if selected_chat and robot_enabled:
            try:
                messages = ui.messages(selected_chat)
            except Exception as exc:  # noqa: BLE001
                messages_error = _friendly_error(exc)
        parts.append("<div class='card'>" + _card_head(
        "Mensagens diretas (DMs)",
        "Escolha uma conversa e responda por aqui ou pelo ATTO."))
        if chats_error:
            parts.append(
                "<div class='banner err'>Não consegui listar as "
                f"conversas: {_esc(chats_error)}</div>"
            )
        parts.append("<div class='grid'><div class='chat-list'>")
        if not chats:
            parts.append(_empty_html(
                "Robô desligado — ligue o robô para ver as conversas."
                if not robot_enabled else
                "Nenhuma conversa de DM encontrada."))
        for chat in chats:
            if not isinstance(chat, dict):
                continue
            chat_id = str(chat.get("id") or "")
            name = chat.get("name") or chat_id
            active = " active" if chat_id == selected_chat else ""
            unread = (
                f"<span class='unread'>{_esc(chat.get('unread'))}</span>"
                if chat.get("unread") else ""
            )
            _q = {"aba": "dms", "chat": chat_id}
            if _conta_suffix(settings):
                _q["conta"] = settings.get("account_id")
            q = urllib.parse.urlencode(_q)
            current = " aria-current='true'" if active else ""
            parts.append(
                f"<a class='chat{active}'{current} "
                f"href='{base_path}?{q}'>"
                f"{_avatar_html(name)}"
                f"<span class='chat-name'>{_esc(name)}</span>{unread}</a>"
            )
        parts.append("</div><div class='msgs-col'>")
        if selected_chat:
            parts.append("<div class='msgs'>")
            if messages_error:
                parts.append(f"<div class='banner err'>{_esc(messages_error)}</div>")
            elif not messages:
                parts.append(_empty_html(
                    "Nenhuma mensagem nessa conversa."))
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
                parts.append(
                    f"<div class='msg {css}'><span class='who'>{who}</span>"
                    f"{_esc(text)}{_msg_time_html(msg)}</div>"
                )
            parts.append("</div>")
            parts.append(
                f"<form class='send-form' method='post' "
                f"action='{base_path}/enviar-dm"
                f"{_conta_suffix(settings)}'>"
                f"<input type='hidden' name='chat_id' "
                f"value='{_esc(selected_chat)}'>"
                f"<input type='hidden' name='client_id' "
                f"value='caixinha-{uuid.uuid4().hex[:16]}'>"
                "<textarea class='send-text' name='text' "
                "placeholder='Escreva a resposta para esta DM "
                "(só texto)...' required></textarea>"
                "<div class='send-row'><button type='submit'>Enviar</button>"
                "<span class='muted'> "
                + ("Enter envia · Shift+Enter quebra linha"
                   if enter_to_send else
                   "Enter quebra linha · envie pelo botão")
                + "</span></div></form>"
            )
            parts.append(
                "<p class='muted'>DM só aceita texto. Quem nunca falou "
                "com a conta só recebe 1 mensagem até aceitar.</p>"
            )
        else:
            parts.append("<p class='muted'>Selecione uma conversa ao lado.</p>")
        parts.append("</div></div></div>")

    parts.append("</main>")
    seq = service.caixinha_events(None)[0] if service else None
    parts.extend(_popup_parts(base_path, enter_to_send, seq))
    parts.append(_chat_click_script())
    parts.append(_enter_script(enter_to_send))
    parts.append("</body></html>")
    return "".join(parts)


def render_comments_page(params, service=None, ui=None):
    """Página de comentários do painel unificado.

    Usa o ui/serviço da conta escolhida — antes ignorava os dois e
    lia pelo cliente global da Caixinha avulsa (outra sessão/conta),
    e os comentários não apareciam no painel.
    """
    if ui is None and service is not None:
        ui = LocalUI(service.tiktok)
    page = _render_comments_page(params, ui=ui, service=service)
    page = page.replace("href='/'", "href='/caixinha?aba=comentarios'")
    page = page.replace("href='/comentarios", "href='/caixinha/comentarios")
    page = page.replace("action='/responder-comentario",
                        "action='/caixinha/responder-comentario")
    page = page.replace("action='/caixinha/comentarios-automacao",
                        "action='/caixinha/comentarios-automacao")
    page = page.replace("fetch('/api/enviar-dm'",
                        "fetch('/caixinha/api/enviar-dm'")
    page = page.replace("fetch('/api/eventos",
                        "fetch('/caixinha/api/eventos")
    return page


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *args):  # noqa: D102
        pass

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

    def _redirect(self, location):
        self.send_response(303)
        self.send_header("Location", location)
        self.send_header("Content-Length", "0")
        self.end_headers()

    def _read_form(self):
        length = int(self.headers.get("Content-Length") or 0)
        raw = self.rfile.read(length) if length else b""
        return urllib.parse.parse_qs(raw.decode("utf-8", "replace"))

    def _send_json(self, status, payload):
        self._send(
            status,
            json.dumps(payload, ensure_ascii=False),
            "application/json; charset=utf-8",
            {"Cache-Control": "no-store"},
        )

    def _cookie_ok(self):
        token = _auth_token()
        if not token:
            return True
        auth = self.headers.get("Authorization", "").removeprefix("Bearer ").strip()
        if auth and hmac.compare_digest(auth, token):
            return True
        # Cookie do login usuário/senha (aceita também o da ponte):
        # quem entrou num painel não entra de novo no outro subdomínio.
        return auth_cookie_ok(self.headers.get("Cookie", ""),
                              panel_auth.cookie_secret(token))

    def _redirect_login(self, next_path):
        location = "/entrar?" + urllib.parse.urlencode(
            {"next": panel_auth.safe_next(next_path)})
        self._redirect(location)

    def _handle_login_page(self):
        params = urllib.parse.parse_qs(
            urllib.parse.urlparse(self.path).query)
        next_path = panel_auth.safe_next((params.get("next") or ["/"])[0])
        if self._cookie_ok():
            self._redirect(next_path)
            return
        self._send(200, panel_auth.render_login_page(
            next_path, error=panel_auth.password_config_error()))

    def _handle_login_submit(self):
        form = self._read_form()
        next_path = panel_auth.safe_next((form.get("next") or ["/"])[0])
        user = (form.get("usuario") or [""])[0]
        password = (form.get("senha") or [""])[0]
        key = panel_auth.client_key(self.headers, self.client_address[0])
        wait = panel_auth.LIMITER.retry_after(key)
        if wait:
            self._send(429, panel_auth.render_login_page(
                next_path, user=user,
                error=f"Muitas tentativas erradas. Espere {wait} "
                      "segundos e tente de novo."))
            return
        config_error = panel_auth.password_config_error()
        if config_error:
            self._send(500, panel_auth.render_login_page(
                next_path, user=user, error=config_error))
            return
        if not panel_auth.check_credentials(user, password):
            panel_auth.LIMITER.record_failure(key)
            self._send(401, panel_auth.render_login_page(
                next_path, user=user,
                error="Usuário ou senha não conferem. Confira e "
                      "tente de novo."))
            return
        panel_auth.LIMITER.record_success(key)
        self.send_response(303)
        self.send_header("Location", next_path)
        for cookie in auth_cookie_headers(
                panel_auth.cookie_secret(_auth_token()),
                self.headers.get("Host", ""),
                self.headers.get("X-Forwarded-Proto", "")):
            self.send_header("Set-Cookie", cookie)
        self.send_header("Content-Length", "0")
        self.end_headers()

    def _handle_logout(self):
        self.send_response(303)
        self.send_header("Location", "/entrar")
        for cookie in clear_cookie_headers(
                self.headers.get("Host", ""),
                self.headers.get("X-Forwarded-Proto", "")):
            self.send_header("Set-Cookie", cookie)
        self.send_header("Content-Length", "0")
        self.end_headers()

    def do_GET(self):  # noqa: N802
        parsed = urllib.parse.urlparse(self.path)
        if parsed.path == "/health":
            self._send(200, json.dumps({"status": "ok"}), "application/json")
            return
        if parsed.path == "/entrar":
            self._handle_login_page()
            return
        if parsed.path in ("/", "/comentarios"):
            params = urllib.parse.parse_qs(parsed.query)
            if not self._cookie_ok():
                # Sem login (ou link antigo com token): tela de entrar,
                # token da URL é ignorado e some no redirect.
                self._redirect_login(self.path)
                return
            try:
                page = _render_page(params) if parsed.path == "/" else _render_comments_page(params)
                self._send(200, page)
            except Exception as exc:  # noqa: BLE001
                self._send(500, f"<h1>Erro</h1><pre>{_esc(exc)}</pre>")
            return
        if parsed.path == "/api/eventos":
            if not self._cookie_ok():
                self._send_json(401, {"error": "unauthorized"})
                return
            params = urllib.parse.parse_qs(parsed.query)
            since_raw = (params.get("since") or [""])[0]
            try:
                since = int(since_raw) if since_raw != "" else None
            except ValueError:
                since = None
            seq, eventos = EVENT_INBOX.since(since)
            self._send_json(200, {"seq": seq, "eventos": eventos})
            return
        self._send(404, "not found", "text/plain; charset=utf-8")

    def do_POST(self):  # noqa: N802
        parsed = urllib.parse.urlparse(self.path)
        if parsed.path == "/entrar":
            self._handle_login_submit()
            return
        if parsed.path == "/sair":
            self._handle_logout()
            return
        if not self._cookie_ok():
            if parsed.path.startswith("/api/"):
                self._send_json(401, {"ok": False, "erro": "não autorizado"})
            else:
                self._send(401, "<h1>Não autorizado</h1><p>Entre no painel com usuário e senha.</p>")
            return
        if parsed.path == "/api/enviar-dm":
            length = int(self.headers.get("Content-Length") or 0)
            raw = self.rfile.read(length) if length else b""
            try:
                body = json.loads(raw.decode("utf-8", "replace") or "{}")
            except ValueError:
                body = {}
            chat_id = str((body or {}).get("chat_id") or "").strip()
            text = str((body or {}).get("text") or "").strip()
            if not chat_id or not text:
                self._send_json(400, {"ok": False, "erro": "faltou a conversa ou o texto"})
                return
            try:
                _client().send_message(chat_id, text, client_id=f"local-{uuid.uuid4().hex[:16]}")
                self._send_json(200, {"ok": True})
            except Exception as exc:  # noqa: BLE001
                self._send_json(200, {"ok": False, "erro": _friendly_error(exc)})
            return
        form = self._read_form()
        if parsed.path == "/atualizar":
            from . import updater as _updater
            voltar = (form.get("voltar") or ["/"])[0]
            if voltar != "/" and not voltar.startswith("/caixinha"):
                voltar = "/"
            try:
                _updater.start_update()
                query = {"aviso": "Atualização iniciada: buscando a "
                                  "versão nova no repositório…"}
            except _updater.UpdateError as exc:
                query = {"erro": f"Não consegui atualizar: {exc}"}
            sep = "&" if "?" in voltar else "?"
            self._redirect(voltar + sep + urllib.parse.urlencode(query))
            return
        if parsed.path == "/enviar-dm":
            chat_id = (form.get("chat_id") or [""])[0].strip()
            text = (form.get("text") or [""])[0].strip()
            query = {"chat": chat_id} if chat_id else {}
            if not chat_id or not text:
                query["erro"] = "selecione uma conversa e escreva o texto"
                self._redirect("/?" + urllib.parse.urlencode(query))
                return
            try:
                _client().send_message(chat_id, text, client_id=f"local-{uuid.uuid4().hex[:16]}")
                query["aviso"] = "DM enviada"
            except Exception as exc:  # noqa: BLE001
                query["erro"] = f"Não consegui enviar a DM: {_friendly_error(exc)}"
            self._redirect("/?" + urllib.parse.urlencode(query))
            return
        if parsed.path == "/responder-comentario":
            post_id = (form.get("post_id") or [""])[0].strip()
            comment_id = (form.get("comment_id") or [""])[0].strip()
            text = (form.get("text") or [""])[0].strip()
            posts_limit = (form.get("posts") or ["1"])[0].strip()
            query = {"posts": posts_limit}
            if not post_id or not comment_id or not text:
                query["erro"] = "dados do comentário ou texto faltando"
                self._redirect("/comentarios?" + urllib.parse.urlencode(query))
                return
            if len(text) > COMMENT_MAX_CHARS:
                query["erro"] = (
                    f"resposta tinha {len(text)} caracteres; o TikTok só aceita até "
                    f"{COMMENT_MAX_CHARS} em comentário"
                )
                self._redirect("/comentarios?" + urllib.parse.urlencode(query))
                return
            try:
                _client().reply_comment(post_id, comment_id, text)
                query["aviso"] = "Resposta de comentário enviada"
            except Exception as exc:  # noqa: BLE001
                query["erro"] = f"Não consegui responder o comentário: {_friendly_error(exc)}"
            self._redirect("/comentarios?" + urllib.parse.urlencode(query))
            return
        self._send(404, "not found", "text/plain; charset=utf-8")


def main():
    host = os.environ.get("CAIXINHA_HOST", "0.0.0.0")
    port = int(os.environ.get("CAIXINHA_PORT", "8081"))
    threading.Thread(target=_event_listener, name="eventos-tiktok", daemon=True).start()
    server = ThreadingHTTPServer((host, port), Handler)
    server.daemon_threads = True
    print(f"Caixinha ouvindo em {host}:{port}", flush=True)
    server.serve_forever()


if __name__ == "__main__":
    main()
