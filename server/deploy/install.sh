#!/usr/bin/env bash
# One-shot installer for an Ubuntu 22.04/24.04 server (any small cloud VM works; 2 GB of memory is comfortable).
# Run from the server folder:   bash deploy/install.sh
set -euo pipefail
cd "$(dirname "$0")/.."
DIR="$(pwd)"
USER_NAME="$(whoami)"

echo "== Swap (small servers have little memory)"
if [ "$(free -m | awk '/Mem:/{print $2}')" -lt 3000 ] && ! swapon --show | grep -q /swapfile; then
  sudo fallocate -l 2G /swapfile && sudo chmod 600 /swapfile && sudo mkswap /swapfile && sudo swapon /swapfile
  echo '/swapfile none swap sw 0 0' | sudo tee -a /etc/fstab
fi

echo "== System packages"
sudo apt-get update -y
sudo apt-get install -y python3 python3-venv python3-pip ffmpeg curl nodejs npm bubblewrap   # bubblewrap: code sandbox; node: for npx-based connectors

echo "== Python environment"
python3 -m venv .venv
.venv/bin/pip install --upgrade pip
.venv/bin/pip install -r requirements.txt

echo "== Browser for the assistant (headless Chromium)"
.venv/bin/python -m playwright install --with-deps chromium

echo "== Config files"
[ -f config.yaml ] || cp config.example.yaml config.yaml
if [ ! -f .env ]; then
  cp .env.example .env
  chmod 600 .env
fi

echo "== Service (starts on boot, restarts if it crashes)"
sudo tee /etc/systemd/system/jarvis.service >/dev/null <<UNIT
[Unit]
Description=Jarvis always-on agent
After=network-online.target
Wants=network-online.target

[Service]
User=$USER_NAME
WorkingDirectory=$DIR
ExecStart=$DIR/.venv/bin/python main.py
Restart=always
RestartSec=5

[Install]
WantedBy=multi-user.target
UNIT
sudo systemctl daemon-reload
sudo systemctl enable jarvis

echo
echo "Installed. Next:"
echo "  1. nano .env          -> paste GROQ_API_KEY, GEMINI_API_KEY and TELEGRAM_BOT_TOKEN"
echo "  2. nano config.yaml   -> your name, time zone and city"
echo "  3. sudo systemctl start jarvis && journalctl -u jarvis -f"
echo "  4. Message your bot, put the id it replies with under telegram.allowed_user_ids, then: sudo systemctl restart jarvis"
