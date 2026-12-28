@echo off
chcp 65001 >nul
cd /d %~dp0
rem Abre o painel; entra com usuario/senha (padrao admin/adminadmin).
start http://localhost:8080/
