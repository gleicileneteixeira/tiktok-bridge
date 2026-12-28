# Gera as chaves localmente. Nada sai do computador, nenhum segredo
# vem pronto de fora: tudo nasce aqui, na hora da instalacao.
$rng = [System.Security.Cryptography.RandomNumberGenerator]::Create()
function Hex([int]$n) {
  $b = New-Object byte[] $n; $rng.GetBytes($b)
  return -join ($b | ForEach-Object { $_.ToString('x2') })
}
function Fernet {
  $b = New-Object byte[] 32; $rng.GetBytes($b)
  return [Convert]::ToBase64String($b).Replace('+','-').Replace('/','_')
}
$lines = @(
  "# Configuracao do robo TikTok - gerada pelo autoinstalador."
  "# NUNCA mande este arquivo para ninguem nem suba para o Git."
  "IMAGE_TAG=fix-status-conexao-real"
  "CHATWOOT_URL=https://atender.bigcreditos.com.br"
  "CHATWOOT_INBOX_IDENTIFIER=COLE_AQUI"
  "CHATWOOT_WEBHOOK_SECRET=COLE_AQUI"
  "CLOUDFLARE_TUNNEL_TOKEN=COLE_AQUI"
  "TIKSOCKET_TOKEN=$(Hex 32)"
  "TIKSOCKET_KEY=$(Fernet)"
  "BRIDGE_STATUS_TOKEN=$(Hex 32)"
  "BRIDGE_MASTER_KEY=$(Hex 32)"
  "BRIDGE_PANEL_USER=admin"
  "BRIDGE_PANEL_PASSWORD=adminadmin"
  "BRIDGE_MAX_ACCOUNTS=3"
  "AUTO_MESSAGE_ENABLED="
)
Set-Content -Path .env -Value $lines -Encoding ascii
Write-Host "Configuracao criada."
