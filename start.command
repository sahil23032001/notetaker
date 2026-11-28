#!/bin/bash
# Double-click to run Notetaker (look for 🎙 in the menu bar).
cd "$(dirname "$0")"
nohup ./.venv/bin/python notetaker.py > notetaker.log 2>&1 &
echo "Notetaker started – look for 🎙 in your menu bar. You can close this window."
sleep 2
