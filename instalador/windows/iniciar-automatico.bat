@echo off
chcp 65001 >nul
cd /d %~dp0
rem Espera o Docker Desktop acordar (ate 5 minutos) e liga o robo.
set /a tentativas=0
:espera
docker info >nul 2>&1
if not errorlevel 1 goto liga
set /a tentativas+=1
if %tentativas% GEQ 60 exit /b 1
timeout /t 5 /nobreak >nul
goto espera
:liga
findstr /C:"COLE_AQUI" .env >nul
if not errorlevel 1 exit /b 1
docker compose up -d
