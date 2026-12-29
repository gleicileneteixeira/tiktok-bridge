@echo off
chcp 65001 >nul
cd /d %~dp0
echo ============================================
echo  TikTok Motor no seu computador - instalar
echo ============================================
docker --version >nul 2>&1
if errorlevel 1 (
  echo.
  echo O Docker Desktop ainda nao esta instalado.
  echo Vou abrir a pagina dele. Instale, abra o Docker,
  echo espere ele ficar verdinho e clique neste arquivo de novo.
  start https://www.docker.com/products/docker-desktop/
  pause
  exit /b 1
)
powershell -NoProfile -ExecutionPolicy Bypass -File criar-atalho.ps1
set /p AUTO="Quer que o robo ligue sozinho ao ligar o computador? (S/N) "
if /I "%AUTO%"=="S" powershell -NoProfile -ExecutionPolicy Bypass -File ligar-automatico.ps1 -Acao ligar
if exist .env (
  echo Ja existe configuracao (.env). Nao vou apagar nada.
  echo Para ligar, clique no icone TikTok Motor da area de trabalho.
  pause
  exit /b 0
)
echo Criando as chaves do robo aqui no seu computador...
powershell -NoProfile -ExecutionPolicy Bypass -File gerar-env.ps1
if errorlevel 1 (
  echo Deu erro criando a configuracao. Tire um print e me mande.
  pause
  exit /b 1
)
echo.
echo Pronto. Agora abra o arquivo .env no Bloco de Notas
echo e cole os 3 valores onde esta COLE_AQUI:
echo identificador da caixa, segredo da caixa e token do tunel.
echo Salve e depois clique no icone TikTok Motor da area de trabalho.
pause
