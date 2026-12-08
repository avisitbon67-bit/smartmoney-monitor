#!/usr/bin/env sh
# Starts the bot + panel, reachable from your phone on the same Wi-Fi. Leave this window open.
cd "$(dirname "$0")"
[ -f monitor.toml ] || python3 -m quantbot.monitor init
python3 -m quantbot.monitor serve --phone
