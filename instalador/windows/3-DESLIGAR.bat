@echo off
chcp 65001 >nul
cd /d %~dp0
echo Desligando o robo. Nada e apagado, a sessao fica guardada.
docker compose down
pause
