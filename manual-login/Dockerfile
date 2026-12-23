# Login manual isolado: Xvfb + Chromium headed + x11vnc + noVNC.
# Mesma base Playwright do TikSocket, para a sessão salva ser compatível.
FROM mcr.microsoft.com/playwright/python:v1.49.0-noble

RUN apt-get update \
    && apt-get install -y --no-install-recommends \
        xvfb x11vnc novnc websockify openbox \
    && rm -rf /var/lib/apt/lists/* \
    && pip install --no-cache-dir cryptography playwright==1.49.0 \
    && playwright install chromium

WORKDIR /app
COPY app.py entrypoint.sh /app/
RUN chmod +x /app/entrypoint.sh

ENV DISPLAY=:99 \
    MANUAL_LOGIN_HOST=0.0.0.0 \
    MANUAL_LOGIN_PORT=8080

# Só o gateway. VNC 5900 e websockify 6081 ficam em 127.0.0.1 e
# NÃO são expostos/publicados.
EXPOSE 8080

HEALTHCHECK --interval=15s --timeout=4s --start-period=20s --retries=3 \
  CMD python3 -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8080/health', timeout=3)"

ENTRYPOINT ["/app/entrypoint.sh"]
