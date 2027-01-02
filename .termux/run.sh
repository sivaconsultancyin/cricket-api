#!/data/data/com.termux/files/usr/bin/bash
set -euo pipefail
cd "$HOME/cricket-api"
if [ -f "$HOME/.config/cricket-api/.env" ]; then
  set -a
  . "$HOME/.config/cricket-api/.env"
  set +a
fi
# Also support a project-local .env for existing Termux setups.
# Load it second so its explicit values override older config-file values.
if [ -f "$HOME/cricket-api/.env" ]; then
  set -a
  . "$HOME/cricket-api/.env"
  set +a
fi
mkdir -p "$PREFIX/var/log"
if ! pg_ctl -D "$PREFIX/var/lib/postgresql" status >/dev/null 2>&1; then
  pg_ctl -D "$PREFIX/var/lib/postgresql" -l "$PREFIX/var/log/cricket-postgres.log" start
fi
export CRICKET_STORAGE_REQUIRED=1
# Local PostgreSQL remains authoritative; direct BigDaddy HTTPS POST is optional.
export CRICKET_LOCAL_ONLY=1
export CRICKET_BACKGROUND_WORKER=1
exec gunicorn -c gunicorn.conf.py wsgi:app --bind 0.0.0.0:${PORT:-5000}
