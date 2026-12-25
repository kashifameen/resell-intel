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
JOB="resell-intel-backup-$$"  # the container that opens the backup, by name, so that it can be waited for
in_job() { docker compose run --rm --no-deps -T --name "$JOB" "$APP" "$@"; }
in_app() { in_job python -m app.backup "$@"; }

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
    in_job sh -c \
      'file="$(mktemp -d)/$1" && cat > "$file" && todo="$2" && shift 2 && exec python -m app.backup "$todo" "$file" "$@"' \
      sh "$(basename "$FROM_ELSEWHERE")" "$todo" "$@" < "$FROM_ELSEWHERE"
  fi
}

if [[ "$TODO" == check ]]; then with_backup check; exit; fi

# Ctrl-C ends it here and now, until the data is being swapped. Without this line bash forgets a Ctrl-C that comes just as
# docker is done, and goes on to put the backup back after all.
trap 'trap "" INT TERM HUP; exit 130' INT  # and a second one must not cut off starting the app again
say "Checking the backup ..."
if ! with_backup check; then
  say "Nothing was changed."
  exit 1
fi

# the restored database is another file under the same name, so this tells which one is there, however the restore ended
database() { ls -i data/resell_intel.db 2>/dev/null || true; }

PAUSED=()  # the updater's timers
STOPPED=0
RESTORED=0
BEFORE="$(database)"
apart() { setsid --wait "$@"; }  # out of reach of another Ctrl-C: docker listens to it even where this script does not
# Docker goes on with what it was doing when this script was cut off. An "up" in the middle of that would find the app still
# running a second before it stops, or start it on files that are being swapped. So both are let finish first.
settle() {
  apart docker compose stop "$APP" || true
  if [[ "$(apart docker inspect -f '{{.State.Running}}' "$JOB" 2>/dev/null || true)" == true ]]; then
    [[ "$(apart timeout 900 docker wait "$JOB" 2>/dev/null || true)" != 0 ]] || RESTORED=1
  fi
  apart docker rm -f "$JOB" || true
} >/dev/null 2>&1
finish() {
  local code=$? ended="The restore did NOT happen. The app is running with the data it had."
  trap '' INT TERM HUP
  trap - EXIT
  [[ "$STOPPED" == 0 ]] || settle
  if [[ "$RESTORED" == 1 ]]; then ended="Done: the app is running with the restored data."
  elif [[ "$(database)" != "$BEFORE" ]]; then ended="The app is running with the restored data, but the restore was cut off near its end. Run the same command again to finish it."; fi
  say "Starting the app ..." || exec > /dev/null 2>&1  # the SSH connection was lost: go on without a screen
  apart docker compose up -d --no-build "$APP" || code=1
  for unit in ${PAUSED[@]+"${PAUSED[@]}"}; do apart systemctl start "$unit" || code=1; done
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
# the updater would start the app in the middle of it
if command -v systemctl >/dev/null; then
  for unit in "$UPDATER.timer" "$UPDATER.path"; do
    if systemctl is-active --quiet "$unit" 2>/dev/null; then systemctl stop "$unit" && PAUSED+=("$unit"); fi
  done
fi
for i in $(seq 1 60); do  # an update that is under way right now is let finish
  [[ "$(systemctl show -p ActiveState --value "$UPDATER.service" 2>/dev/null || true)" == activating ]] || break
  [[ "$i" != 1 ]] || say "Waiting for the updater to finish ..."
  sleep 5
done

say "Stopping the app ..."
STOPPED=1
docker compose stop "$APP"
trap - INT
with_backup restore --yes
RESTORED=1
