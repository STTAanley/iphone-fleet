@echo off
cd /d "%~dp0"
uv run iphone-fleet %*
pause
