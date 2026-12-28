#!/usr/bin/env bash
# Autoinstalador do robô TikTok (Linux): máquina de casa ou servidor.
#
# Uso:
#   ./instalar.sh --modo maquina
#   ./instalar.sh --modo servidor --dominio tiktok-ponte.seudominio.com.br
#   ./instalar.sh --modo maquina --pasta /caminho --sem-subir
#
# Sem segredo neste arquivo: as chaves são geradas na hora e gravadas
# só no .env da pasta de destino (permissão 600). Se já houver .env,
# ele é preservado — reinstalar por cima não apaga configuração,
# sessão nem volumes.
set -euo pipefail

MODO=""
PASTA="${HOME}/robo-tiktok"
DOMINIO=""
CHATWOOT_URL="https://atender.bigcreditos.com.br"
SEM_SUBIR=0
AQUI="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

uso() {
  echo "Uso: $0 --modo maquina|servidor [--dominio host] [--pasta caminho]"
  echo "         [--chatwoot-url https://...] [--sem-subir]"
}

while [ $# -gt 0 ]; do
  case "$1" in
    --modo) MODO="${2:-}"; shift 2 ;;
    --pasta) PASTA="${2:-}"; shift 2 ;;
    --dominio) DOMINIO="${2:-}"; shift 2 ;;
    --chatwoot-url) CHATWOOT_URL="${2:-}"; shift 2 ;;
    --sem-subir) SEM_SUBIR=1; shift ;;
    -h|--ajuda) uso; exit 0 ;;
    *) echo "Opção desconhecida: $1" >&2; uso >&2; exit 2 ;;
  esac
done

if [ "$MODO" != "maquina" ] && [ "$MODO" != "servidor" ]; then
  echo "Falta dizer o modo: --modo maquina ou --modo servidor." >&2
  uso >&2
  exit 2
fi
if [ "$MODO" = "servidor" ] && [ -z "$DOMINIO" ] && [ "$SEM_SUBIR" -eq 0 ]; then
  echo "No modo servidor falta o domínio: --dominio tiktok-ponte.seudominio.com.br" >&2
  echo "(o DNS dele precisa apontar para este servidor, para o HTTPS sair)" >&2
  exit 2
fi

echo "============================================"
echo " Robô TikTok — instalar ($MODO)"
echo " Pasta de destino: $PASTA"
echo "============================================"

if [ "$SEM_SUBIR" -eq 0 ]; then
  if ! command -v docker >/dev/null 2>&1; then
    echo "O Docker ainda não está instalado nesta máquina." >&2
    echo "Instale o Docker (com o plugin Compose) e rode de novo." >&2
    echo "Nada foi alterado." >&2
    exit 1
  fi
  if ! docker compose version >/dev/null 2>&1; then
    echo "Falta o plugin Docker Compose (docker compose)." >&2
    echo "Instale ele e rode de novo. Nada foi alterado." >&2
    exit 1
  fi
fi

mkdir -p "$PASTA"
if [ "$MODO" = "maquina" ]; then
  cp "$AQUI/docker-compose.maquina.yml" "$PASTA/docker-compose.yml"
else
  cp "$AQUI/docker-compose.servidor.yml" "$PASTA/docker-compose.yml"
  cp "$AQUI/Caddyfile" "$PASTA/Caddyfile"
fi

hex32() {
  if command -v openssl >/dev/null 2>&1; then
    openssl rand -hex 32
  else
    python3 -c "import secrets; print(secrets.token_hex(32))"
  fi
}
fernet() {
  # Chave Fernet: 32 bytes em base64 url-safe (44 caracteres, termina =).
  python3 -c "import os,base64; print(base64.urlsafe_b64encode(os.urandom(32)).decode())"
}

if [ -f "$PASTA/.env" ]; then
  echo "Já existe configuração (.env). Não vou apagar nada."
else
  echo "Criando as chaves do robô aqui nesta máquina..."
  umask 077
  {
    echo "# Configuração do robô TikTok — gerada pelo autoinstalador."
    echo "# NUNCA mande este arquivo para ninguém nem suba para o Git."
    echo "IMAGE_TAG=fix-status-conexao-real"
    echo "CHATWOOT_URL=$CHATWOOT_URL"
    echo "CHATWOOT_INBOX_IDENTIFIER=COLE_AQUI"
    echo "CHATWOOT_WEBHOOK_SECRET=COLE_AQUI"
    if [ "$MODO" = "maquina" ]; then
      echo "CLOUDFLARE_TUNNEL_TOKEN=COLE_AQUI"
    else
      echo "BRIDGE_HOSTNAME=${DOMINIO:-COLE_AQUI}"
    fi
    echo "TIKSOCKET_TOKEN=$(hex32)"
    echo "TIKSOCKET_KEY=$(fernet)"
    echo "BRIDGE_STATUS_TOKEN=$(hex32)"
    echo "BRIDGE_MASTER_KEY=$(hex32)"
    echo "BRIDGE_PANEL_USER=admin"
    echo "BRIDGE_PANEL_PASSWORD=adminadmin"
    echo "BRIDGE_MAX_ACCOUNTS=3"
    echo "AUTO_MESSAGE_ENABLED="
  } > "$PASTA/.env"
  chmod 600 "$PASTA/.env"
  echo "Configuração criada em $PASTA/.env"
fi

if grep -q "COLE_AQUI" "$PASTA/.env"; then
  echo
  echo "Falta colar os valores marcados COLE_AQUI no arquivo:"
  echo "  $PASTA/.env"
  echo "São o identificador e o segredo da caixa TikTok Lite do ATTO"
  if [ "$MODO" = "maquina" ]; then
    echo "e o token do túnel Cloudflare (rota http://ponte:8080)."
  else
    echo "e, se ainda não pôs, o domínio do servidor."
  fi
  echo "Depois rode este instalador de novo para ligar."
  echo "ANTES de ligar: desligue o robô antigo da mesma conta —"
  echo "um robô só logado por conta, dois derrubam um ao outro."
  exit 0
fi

if [ "$SEM_SUBIR" -eq 1 ]; then
  echo "Preparado em $PASTA (não subi nada: --sem-subir)."
  exit 0
fi

echo "Ligando o robô... a primeira vez demora, ele baixa as peças."
(cd "$PASTA" && docker compose up -d)
echo
if [ "$MODO" = "maquina" ]; then
  echo "Robô ligado. Painel: http://localhost:8080"
  echo "Entre com usuário admin e senha adminadmin (troque em"
  echo "Configurações > Acesso ao painel)."
else
  echo "Robô ligado. Painel: https://$DOMINIO"
  echo "Entre com usuário admin e senha adminadmin (troque em"
  echo "Configurações > Acesso ao painel)."
  echo "Webhook da caixa no ATTO: https://$DOMINIO/webhook/chatwoot"
fi
echo "Toque em Pedir QR e leia com o TikTok do celular."
echo "Prova de verdade: DM nova de outra conta caindo no ATTO com"
echo "nome e @, e a sua resposta chegando na pessoa."
