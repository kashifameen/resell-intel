#!/usr/bin/env bash
# Puts a backup back, in one command:
#
#   ./restore.sh                     the newest backup, from this server or the offsite place
#   ./restore.sh resell-intel-20261224T031000Z.backup     that one (./restore.sh --list shows them)
#   ./restore.sh --check [name]      only opens a backup and reads all of it; changes nothing
#
# The backup is opened and checked while the app still runs. Then the app is stopped, the data is swapped, and the app is
# started again. What was there before is moved to data/before-restore-<time>, never deleted. If anything fails, the app
# starts again with the data it had.
set -euo pipefail
cd "$(dirname "$(readlink -f "$0")")"

APP=vps-app
UPDATER=resell-intel-updater
say() { echo "[restore] $*"; }
in_app() { docker compose run --rm --no-deps -T "$APP" python -m app.backup "$@"; }

case "${1:-}" in
  --list) in_app list; exit ;;
  --check) in_app check "${2:-latest}"; exit ;;
  -h|--help) sed -n '2,11p' "$0" | sed 's/^# \{0,1\}//'; exit ;;
  -*) echo "Unknown option $1. See ./restore.sh --help" >&2; exit 2 ;;
esac

# a new server: the app writes as user 1000
if [[ ! -d data ]]; then
  mkdir -p data
  [[ "$(id -u)" != 0 ]] || chown 1000:1000 data
fi

WHICH="${1:-latest}"
if [[ "$WHICH" == */* || -f "$WHICH" ]]; then
  # a file from somewhere else: the app only sees its own data folder
  [[ -f "$WHICH" ]] || { echo "There is no file $WHICH" >&2; exit 1; }
  NAME="$(basename "$WHICH" | tr -cd 'A-Za-z0-9._-')"
  say "Copying $NAME into the app's backups ..."
  docker compose run --rm --no-deps -T "$APP" sh -c 'umask 077; mkdir -p data/backups && cat > "data/backups/$1"' sh "$NAME" < "$WHICH"
  WHICH="data/backups/$NAME"
fi

say "Checking the backup ..."
if ! in_app check "$WHICH"; then
  [[ "$WHICH" != data/backups/* ]] || docker compose run --rm --no-deps -T "$APP" rm -f "$WHICH"
  say "Nothing was changed."
  exit 1
fi

# the updater would start the app in the middle of it
PAUSED=()
RESTORED=0
if command -v systemctl >/dev/null; then
  for unit in "$UPDATER.timer" "$UPDATER.path"; do
    if systemctl is-active --quiet "$unit" 2>/dev/null; then systemctl stop "$unit" && PAUSED+=("$unit"); fi
  done
fi
finish() {
  local code=$?
  trap - EXIT
  say "Starting the app ..."
  docker compose up -d --no-build "$APP" || code=1
  for unit in ${PAUSED[@]+"${PAUSED[@]}"}; do systemctl start "$unit" || code=1; done
  for _ in $(seq 1 45); do
    if docker compose exec -T "$APP" curl -fsS http://127.0.0.1:8000/health >/dev/null 2>&1; then
      if [[ "$RESTORED" == 1 ]]; then say "Done: the app is running with the restored data."
      else say "The restore did NOT happen. The app is running with the data it had."; fi
      exit "$code"
    fi
    sleep 2
  done
  say "The app did not come up. See: docker compose logs --tail 50 $APP"
  exit 1
}
trap finish EXIT
for i in $(seq 1 60); do  # an update that is under way right now is let finish
  [[ "$(systemctl show -p ActiveState --value "$UPDATER.service" 2>/dev/null || true)" == activating ]] || break
  [[ "$i" != 1 ]] || say "Waiting for the updater to finish ..."
  sleep 5
done

say "Stopping the app ..."
docker compose stop "$APP"
in_app restore "$WHICH" --yes
RESTORED=1
