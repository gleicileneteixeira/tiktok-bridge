@echo off
chcp 65001 >nul
cd /d %~dp0
if not exist .env (
  echo Ainda nao instalou. Clique primeiro em 1-INSTALAR.bat
  pause
  exit /b 1
)
findstr /C:"COLE_AQUI" .env >nul
if not errorlevel 1 (
  echo Ainda falta colar valores no arquivo .env.
  echo Abra o .env no Bloco de Notas, cole os 3 valores e salve.
  pause
  exit /b 1
)
echo Antes de ligar: o robo antigo da mesma conta esta desligado?
echo Um robo so logado por conta. Dois derrubam um ao outro.
pause
echo Ligando o robo... a primeira vez demora, ele baixa as pecas.
docker compose up -d
if errorlevel 1 (
  echo Deu erro ligando. Tire um print e me mande.
  pause
  exit /b 1
)
echo.
echo Robo ligado. Agora clique no icone TikTok Motor da area
echo de trabalho para abrir o painel e ler o QR.
pause
