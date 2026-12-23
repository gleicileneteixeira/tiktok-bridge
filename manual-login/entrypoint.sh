#!/bin/sh
# Sobe a tela virtual e os serviços internos do login manual.
# x11vnc e websockify escutam SOMENTE em 127.0.0.1: quem fala com a
# internet é o gateway Python (8080), atrás de token/expiração.
set -eu

: "${MANUAL_LOGIN_ACCOUNT:?defina MANUAL_LOGIN_ACCOUNT (conta nova)}"
: "${MANUAL_LOGIN_TOKEN:?defina MANUAL_LOGIN_TOKEN com 32+ caracteres}"
: "${TIKSOCKET_KEY:?defina TIKSOCKET_KEY (mesma chave Fernet do TikSocket)}"

export DISPLAY="${DISPLAY:-:99}"

Xvfb "$DISPLAY" -screen 0 1280x860x24 -nolisten tcp &
XVFB_PID=$!

# Espera a tela virtual responder antes de abrir o resto.
python3 - <<'PY'
import os, time
display = os.environ.get("DISPLAY", ":99").lstrip(":")
path = f"/tmp/.X11-unix/X{display}"
for _ in range(50):
    if os.path.exists(path):
        break
    time.sleep(0.2)
PY

openbox >/dev/null 2>&1 &

# -localhost: nunca aceita conexão de fora do contêiner.
# -noshared: um espectador por vez. Sem senha porque a porta não sai
# do contêiner; a autenticação é do gateway, antes do proxy.
x11vnc -display "$DISPLAY" -localhost -rfbport 5900 -noshared \
  -forever -quiet -noxdamage >/dev/null 2>&1 &

websockify --web /usr/share/novnc 127.0.0.1:6081 127.0.0.1:5900 \
  >/dev/null 2>&1 &

cleanup() {
  kill "$XVFB_PID" 2>/dev/null || true
}
trap cleanup INT TERM EXIT

exec python3 /app/app.py
