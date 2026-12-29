# Um clique no icone "TikTok Motor" da area de trabalho:
# - se o painel ja responde, so abre (rapido, sem recriar nada);
# - se estiver desligado, confere o Docker Desktop, liga o robo
#   preservando .env, volumes e sessao, espera o painel responder
#   e abre a tela de login (usuario/senha).
# Erro aparece nesta janela, em linguagem simples. Nada e apagado.
$dir = Split-Path -Parent $MyInvocation.MyCommand.Path
Set-Location $dir
$painel = 'http://localhost:8080/'
$saude = 'http://127.0.0.1:8080/health'

function Painel-Respondendo {
  try {
    $resposta = Invoke-WebRequest -Uri $saude -TimeoutSec 2 -UseBasicParsing
    return ($resposta.StatusCode -eq 200)
  } catch {
    return $false
  }
}

function Abrir-Painel {
  Write-Host "Abrindo o painel. Entre com seu usuario e senha."
  Start-Process $painel
}

Write-Host "============================================"
Write-Host " TikTok Motor"
Write-Host "============================================"

# Ja ligado? So abre, sem mexer em nada.
if (Painel-Respondendo) {
  Write-Host "O robo ja esta ligado."
  Abrir-Painel
  exit 0
}

# Configuracao precisa existir e estar preenchida.
if (-not (Test-Path (Join-Path $dir '.env'))) {
  Write-Host ""
  Write-Host "Ainda nao instalou. Clique primeiro em 1-INSTALAR.bat"
  Write-Host "na pasta do robo, cole os valores pedidos e depois"
  Write-Host "clique no icone TikTok Motor de novo."
  exit 1
}
if (Select-String -Path (Join-Path $dir '.env') -Pattern 'COLE_AQUI' -Quiet) {
  Write-Host ""
  Write-Host "Ainda falta colar valores no arquivo .env."
  Write-Host "Abra o .env no Bloco de Notas, cole os 3 valores"
  Write-Host "onde esta COLE_AQUI, salve e clique no icone de novo."
  exit 1
}

# Docker instalado?
if (-not (Get-Command docker -ErrorAction SilentlyContinue)) {
  Write-Host ""
  Write-Host "O Docker Desktop ainda nao esta instalado."
  Write-Host "Vou abrir a pagina dele. Instale, abra o Docker,"
  Write-Host "espere ele ficar verdinho e clique no icone de novo."
  Start-Process 'https://www.docker.com/products/docker-desktop/'
  exit 1
}

# Docker acordado? Se estiver fechado, tenta abrir e espera.
docker info > $null 2>&1
if ($LASTEXITCODE -ne 0) {
  $dockerExe = Join-Path $env:ProgramFiles 'Docker\Docker\Docker Desktop.exe'
  if (Test-Path $dockerExe) {
    Write-Host "O Docker Desktop estava fechado. Abrindo ele..."
    Start-Process $dockerExe
  } else {
    Write-Host "Abra o Docker Desktop e espere ele ficar verdinho."
  }
  $esperaDocker = 0
  $limiteDocker = 120
  while ($esperaDocker -lt $limiteDocker) {
    Start-Sleep -Seconds 3
    $esperaDocker += 3
    docker info > $null 2>&1
    if ($LASTEXITCODE -eq 0) { break }
    Write-Host "Esperando o Docker acordar... ($esperaDocker de $limiteDocker segundos)"
  }
  docker info > $null 2>&1
  if ($LASTEXITCODE -ne 0) {
    Write-Host ""
    Write-Host "O Docker nao acordou a tempo."
    Write-Host "Abra o Docker Desktop, espere ficar verdinho e"
    Write-Host "clique no icone TikTok Motor de novo."
    Write-Host "Se continuar assim, tire um print desta janela e me mande."
    exit 1
  }
}

# Liga o robo. "up -d" preserva .env, volumes e sessao; se ja
# estiver de pe, nao recria nada a toa. A primeira vez demora,
# porque baixa as pecas.
Write-Host "Ligando o robo... a primeira vez demora alguns minutos."
docker compose up -d
if ($LASTEXITCODE -ne 0) {
  Write-Host ""
  Write-Host "Deu erro ligando o robo (a mensagem esta logo acima)."
  Write-Host "Tire um print desta janela e me mande."
  exit 1
}

# Espera o painel responder de verdade antes de abrir a pagina.
$esperaPainel = 0
$limitePainel = 180
while (-not (Painel-Respondendo)) {
  if ($esperaPainel -ge $limitePainel) {
    Write-Host ""
    Write-Host "O robo ligou, mas o painel nao respondeu em $limitePainel segundos."
    Write-Host "Estado das pecas:"
    docker compose ps
    Write-Host "Tire um print desta janela e me mande."
    exit 1
  }
  Start-Sleep -Seconds 2
  $esperaPainel += 2
  if (($esperaPainel % 20) -eq 0) {
    Write-Host "Esperando o painel acordar... ($esperaPainel de $limitePainel segundos)"
  }
}

Write-Host "Robo ligado."
Abrir-Painel
exit 0
