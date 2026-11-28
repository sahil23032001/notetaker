#!/bin/bash
# Double-click once to install.
cd "$(dirname "$0")"
python3 -m venv .venv || { echo "Install Python 3 first: https://www.python.org/downloads/"; read; exit 1; }
./.venv/bin/pip install --upgrade pip
./.venv/bin/pip install -r requirements.txt
echo ""
echo "Done. Now open config.env, paste your API key(s), then double-click start.command"
read -p "Press Enter to close"
