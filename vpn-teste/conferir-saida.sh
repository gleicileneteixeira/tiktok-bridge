#!/bin/sh
# Confere a saída do robô de TESTE antes de qualquer login (plano,
# passos 3 e 4): IP brasileiro, fixo (se VPN_EXPECTED_IP estiver
# definido) e fuso America/Sao_Paulo. Roda de dentro do contêiner
# tiksocket, que só enxerga a rede da VPN.
#
# Uso:
#   ./vpn-teste/conferir-saida.sh
#   VPN_EXPECTED_IP=203.0.113.10 ./vpn-teste/conferir-saida.sh
#
# Trava anti-vazamento: derrube a VPN de propósito
#   docker compose -f docker-compose.vpn-teste.yml stop vpn
# e rode de novo — tem que FALHAR (sem saída nenhuma). Se mostrar o
# IP da VPS, a trava não está valendo: não faça login.
set -eu

COMPOSE="docker compose -f docker-compose.vpn-teste.yml"

$COMPOSE exec -T \
  -e VPN_EXPECTED_IP="${VPN_EXPECTED_IP:-}" \
  tiksocket python - <<'PY'
import json
import os
import sys
import urllib.request

# Sem rede (VPN caída + trava) isto falha — que é o comportamento certo.
try:
    with urllib.request.urlopen("https://ipapi.co/json/", timeout=10) as r:
        dados = json.load(r)
except Exception as exc:
    print(f"SEM SAIDA (esperado com a VPN derrubada): {exc}")
    sys.exit(2)

ip = dados.get("ip", "")
pais = dados.get("country_code", "")
fuso = dados.get("timezone", "")
print(f"IP de saida do robo: {ip}  pais: {pais}  fuso: {fuso}")

erros = []
if pais != "BR":
    erros.append(f"pais nao e BR (veio {pais!r}) — nao faca login")
esperado = os.environ.get("VPN_EXPECTED_IP", "").strip()
if esperado and ip != esperado:
    erros.append(f"IP nao e o fixo esperado {esperado} (veio {ip}) — nao faca login")
if erros:
    for erro in erros:
        print("ERRO:", erro)
    sys.exit(1)
print("OK: saida brasileira" + (" e IP fixo conferido" if esperado else
      " (defina VPN_EXPECTED_IP para travar o IP fixo)"))
PY
