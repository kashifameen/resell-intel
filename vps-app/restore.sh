#!/usr/bin/env bash
# Puts a backup back, in one command:
#
#   ./restore.sh                     the newest backup, from this server or the offsite place
#   ./restore.sh resell-intel-20261224T031000Z.backup     that one (./restore.sh --list shows them)
#   ./restore.sh /media/usb/some.backup     a file from anywhere else
#   ./restore.sh --check [name or file]     only opens a backup and reads all of it; changes nothing
#
# The backup is opened and checked while the app still runs, and is never changed or removed. Then the app is stopped, the
# data is swapped, and the app is started again. What was there before is kept in data/before-restore-<time>. If anything
# fails, the app starts again with the data it had.
set -euo pipefail
CALLED_FROM="$PWD"
cd "$(dirname "$(readlink -f "$0")")"

APP=vps-app
UPDATER=resell-intel-updater
say() { echo "[restore] $*"; }
in_app() { docker compose run --rm --no-deps -T "$APP" python -m app.backup "$@"; }

TODO=restore
case "${1:-}" in
  --list|--check) TODO="${1#--}"; shift ;;
  -h|--help) sed -n '2,11p' restore.sh | sed 's/^# \{0,1\}//'; exit ;;
  -*) echo "Unknown option $1. See ./restore.sh --help" >&2; exit 2 ;;
esac

# a new server: the app writes as user 1000
if [[ ! -d data ]]; then
  mkdir -p data
  [[ "$(id -u)" != 0 ]] || chown 1000:1000 data
fi

if [[ "$TODO" == list ]]; then in_app list; exit; fi

WHICH="${1:-latest}"
FROM_ELSEWHERE=""
if [[ "$WHICH" == */* || ( "$WHICH" != latest && -f "$CALLED_FROM/$WHICH" ) ]]; then
  [[ "$WHICH" == /* ]] || WHICH="$CALLED_FROM/$WHICH"
  REAL="$(readlink -m "$WHICH")"
  if [[ "$(dirname "$REAL")" -ef data/backups ]]; then
    WHICH="data/backups/$(basename "$REAL")"  # one of the app's own, as the app sees it
  elif [[ -f "$REAL" ]]; then
    FROM_ELSEWHERE="$REAL"
  else
    echo "There is no file $WHICH" >&2
    exit 1
  fi
fi

# A file from elsewhere is out of the app's sight. It is handed over through stdin and unpacked in a folder that goes away
# with the container: nothing here ever writes into data/backups, where a good backup of the same name may be.
with_backup() {
  local todo="$1"
  shift
  if [[ -z "$FROM_ELSEWHERE" ]]; then
    in_app "$todo" "$WHICH" "$@"
  else
    docker compose run --rm --no-deps -T "$APP" sh -c \
      'file="$(mktemp -d)/$1" && cat > "$file" && todo="$2" && shift 2 && exec python -m app.backup "$todo" "$file" "$@"' \
      sh "$(basename "$FROM_ELSEWHERE")" "$todo" "$@" < "$FROM_ELSEWHERE"
  fi
}

if [[ "$TODO" == check ]]; then with_backup check; exit; fi

say "Checking the backup ..."
if ! with_backup check; then
  say "Nothing was changed."
  exit 1
fi

# the restored database is another file under the same name, so this tells which one is there, however the restore ended
database() { ls -i data/resell_intel.db 2>/dev/null || true; }

# the updater would start the app in the middle of it
PAUSED=()
RESTORED=0
BEFORE="$(database)"
if command -v systemctl >/dev/null; then
  for unit in "$UPDATER.timer" "$UPDATER.path"; do
    if systemctl is-active --quiet "$unit" 2>/dev/null; then systemctl stop "$unit" && PAUSED+=("$unit"); fi
  done
fi
finish() {
  local code=$? ended="The restore did NOT happen. The app is running with the data it had."
  trap - EXIT
  if [[ "$RESTORED" == 1 ]]; then ended="Done: the app is running with the restored data."
  elif [[ "$(database)" != "$BEFORE" ]]; then ended="The app is running with the restored data, but the restore was cut off near its end. Run the same command again to finish it."; fi
  say "Starting the app ..." || exec > /dev/null 2>&1  # the SSH connection was lost: go on without a screen
  docker compose up -d --no-build "$APP" || code=1
  for unit in ${PAUSED[@]+"${PAUSED[@]}"}; do systemctl start "$unit" || code=1; done
  for _ in $(seq 1 45); do
    if docker compose exec -T "$APP" curl -fsS http://127.0.0.1:8000/health >/dev/null 2>&1; then
      say "$ended"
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
with_backup restore --yes
RESTORED=1
