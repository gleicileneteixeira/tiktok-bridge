# ReLttk fixado num commit; atualizar é trocar o commit e remontar.
FROM python:3.12-slim
ARG RELTTK_REPO=https://github.com/Linkmail16/ReLttk-TikTok-Client-Bot.git
ARG RELTTK_COMMIT=b824ef51bbfde4043ad9ead2b71836523091f90a
RUN apt-get update && apt-get install -y --no-install-recommends git ca-certificates \
 && rm -rf /var/lib/apt/lists/* \
 && git clone "$RELTTK_REPO" /app/relttk \
 && cd /app/relttk && git checkout "$RELTTK_COMMIT" \
 && pip install --no-cache-dir -r requirements.txt \
 && useradd -m relttk && mkdir -p /app/relttk/session /data \
 && chown -R relttk:relttk /app /data
COPY adapter.py /app/adapter.py
USER relttk
WORKDIR /app/relttk
# Sem sessão salva, o QR/link aparece nos logs. NÃO ler QR com o robô
# local ligado na mesma conta.
CMD ["python", "main.py", "--api", "3102", "--api-host", "0.0.0.0"]
