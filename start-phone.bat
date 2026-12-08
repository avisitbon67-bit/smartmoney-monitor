@echo off
REM Starts the bot + panel, reachable from your phone on the same Wi-Fi. Leave this window open.
cd /d "%~dp0"
if not exist monitor.toml python -m quantbot.monitor init
python -m quantbot.monitor serve --phone
pause
