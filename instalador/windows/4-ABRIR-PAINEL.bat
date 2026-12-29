@echo off
chcp 65001 >nul
title TikTok Motor
cd /d %~dp0
rem E o que o icone "TikTok Motor" da area de trabalho chama:
rem se o robo estiver desligado, liga; depois abre o painel
rem para entrar com usuario/senha. Erro fica visivel nesta janela.
powershell -NoProfile -ExecutionPolicy Bypass -File abrir-tiktok-motor.ps1
if errorlevel 1 pause
