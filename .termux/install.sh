#!/data/data/com.termux/files/usr/bin/bash
set -euo pipefail
pkg update -y
pkg upgrade -y
pkg install -y python git postgresql libxml2 libxslt clang make pkg-config
python -m pip install --upgrade pip
cd "$HOME"
if [ ! -d cricket-api ]; then
  git clone https://github.com/sivaconsultancyin/cricket-api.git
fi
cd "$HOME/cricket-api"
python -m pip install -r requirements.txt
if [ ! -d "$PREFIX/var/lib/postgresql" ]; then
  initdb --auth-local=trust --auth-host=trust "$PREFIX/var/lib/postgresql"
fi
started_postgres=0
if ! pg_ctl -D "$PREFIX/var/lib/postgresql" status >/dev/null 2>&1; then
  mkdir -p "$PREFIX/var/log"
  pg_ctl -D "$PREFIX/var/lib/postgresql" -l "$PREFIX/var/log/cricket-postgres.log" start
  started_postgres=1
fi
# Create the application database only when it is absent; surface real failures.
if ! psql -d postgres -v ON_ERROR_STOP=1 -tAc "SELECT 1 FROM pg_database WHERE datname='cricket_api'" | grep -q 1; then
  createdb cricket_api
fi
# Do not stop a PostgreSQL server that was already running before installation.
if [ "$started_postgres" -eq 1 ]; then
  pg_ctl -D "$PREFIX/var/lib/postgresql" stop
fi
mkdir -p "$HOME/.config/cricket-api"
if [ ! -f "$HOME/.config/cricket-api/.env" ]; then
  cp .termux/.env.example "$HOME/.config/cricket-api/.env"
  echo "Edit $HOME/.config/cricket-api/.env and set BIGDADDY_SCORE_PUSH_URL and BIGDADDY_SCORE_PUSH_SECRET after the BigDaddy receiver is ready."
fi
echo "Install complete. Run: bash .termux/run.sh"
