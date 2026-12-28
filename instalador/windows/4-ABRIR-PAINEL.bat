@echo off
chcp 65001 >nul
cd /d %~dp0
for /f "tokens=1,* delims==" %%a in (.env) do if "%%a"=="BRIDGE_STATUS_TOKEN" set TOKEN=%%b
start http://localhost:8080/?token=%TOKEN%
