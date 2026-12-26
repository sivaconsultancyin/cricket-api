#!/data/data/com.termux/files/usr/bin/bash
set -euo pipefail
pkg update -y
pkg upgrade -y
pkg install -y python git postgresql clang libffi openssl
python -m pip install --upgrade pip
cd "$HOME"
if [ ! -d cricket-api ]; then
  git clone https://github.com/sivaconsultancyin/cricket-api.git
fi
cd "$HOME/cricket-api"
python -m pip install -r requirements.txt
if [ ! -d "$PREFIX/var/lib/postgresql" ]; then
  initdb "$PREFIX/var/lib/postgresql"
fi
mkdir -p "$HOME/.config/cricket-api"
if [ ! -f "$HOME/.config/cricket-api/.env" ]; then
  cp .termux/.env.example "$HOME/.config/cricket-api/.env"
  echo "Edit $HOME/.config/cricket-api/.env and set BIGDADDY_WEBHOOK_URL and BIGDADDY_WEBHOOK_SECRET."
fi
echo "Install complete. Edit the .env file, then run: bash .termux/run.sh"
