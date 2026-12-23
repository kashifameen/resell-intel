#!/usr/bin/env bash
# Zero-touch auto-updater for both RackNerd VPS (docker compose + health rollback)
# and Proxmox LXC 104 (the Discord forwarder: installed and restarted only when its own files changed).
set -euo pipefail

ROLE="${1:-vps}"
REPO_DIR="${2:-/opt/resell-intel}"
BRANCH="${BRANCH:-main}"

log() {
  echo "$(date -u '+%Y-%m-%dT%H:%M:%SZ') [auto-update:${ROLE}] $*"
}

# The forwarder's own account owns its folder, its Python and its libraries, so root runs none of them and writes nothing
# there itself: whoever got into the forwarder would otherwise be root at the next update.
as_forwarder() {
  if [[ "$(id -u)" == 0 ]] && id forwarder >/dev/null 2>&1; then runuser -u forwarder -- "$@"; else "$@"; fi
}

put_file() {  # from (read as root), to (written as the forwarder, whole or not at all)
  as_forwarder sh -c 'rm -rf "$1.new" && cat > "$1.new" && mv -fT "$1.new" "$1"' sh "$2" < "$1"
}

# The app can write to data/ itself, so root puts a finished file in place and never writes through what is there (a link).
write_version() {
  local fresh
  fresh="$(mktemp)"
  printf '{"git_sha":"%s","updated_at":"%s"}\n' "$1" "$2" > "${fresh}"
  chmod 644 "${fresh}"
  mv -fT "${fresh}" "${REPO_DIR}/vps-app/data/version.json"
}

# The home machine. The installed files are compared with the repo's, so a push that only changes the app leaves the
# forwarder running. The installed requirements.txt is the mark of a finished update: it is taken away first and put back
# last, so an update that was cut short anywhere is finished five minutes later.
sync_forwarder() {
  local src="${REPO_DIR}/lxc-forwarder" installed="${FORWARDER_DIR:-/opt/discord-forwarder}"
  local python="${installed}/.venv/bin/python"

  if ! cmp -s "${src}/requirements.txt" "${installed}/requirements.txt"; then
    log "requirements.txt changed, or the last update was not finished; upgrading virtualenv dependencies..."
    chown -R forwarder:forwarder "${installed}"
    as_forwarder rm -f "${installed}/requirements.txt"
    put_file "${src}/requirements.txt" "${installed}/requirements.wanted"
    if ! (cd "${installed}" && as_forwarder "${installed}/.venv/bin/pip" install --upgrade -r "${installed}/requirements.wanted" -q); then
      log "ERROR: the dependencies could not be installed; the running forwarder is left alone. Trying again next time."
      return 1
    fi
  elif cmp -s "${src}/forwarder.py" "${installed}/forwarder.py"; then
    log "The forwarder has not changed; it is left running."
    return 0
  fi

  as_forwarder mkdir -p "${installed}/.next"
  put_file "${src}/forwarder.py" "${installed}/.next/forwarder.py"
  if ! (cd "${installed}/.next" && as_forwarder "${python}" -B -c "import forwarder"); then
    log "ERROR: the new forwarder.py does not load; the running one is left alone."
    return 1
  fi

  as_forwarder rm -f "${installed}/requirements.txt"
  put_file "${src}/forwarder.py" "${installed}/forwarder.py"
  systemctl restart discord-forwarder
  put_file "${src}/requirements.txt" "${installed}/requirements.txt"
  log "Discord forwarder updated to $(git -C "${REPO_DIR}" rev-parse --short=8 HEAD) and restarted cleanly."
}

cd "${REPO_DIR}"

# Clear trigger file if invoked via systemd .path unit
TRIGGER_FILE="${REPO_DIR}/vps-app/data/.update-requested"
if [[ "${ROLE}" == "vps" && -f "${TRIGGER_FILE}" ]]; then
  rm -f "${TRIGGER_FILE}"
fi

git fetch origin "${BRANCH}" --quiet

LOCAL_SHA="$(git rev-parse HEAD)"
REMOTE_SHA="$(git rev-parse "origin/${BRANCH}")"

if [[ "${LOCAL_SHA}" == "${REMOTE_SHA}" ]]; then
  log "Already up to date (${LOCAL_SHA:0:8})."
  if [[ "${ROLE}" == "lxc" ]]; then sync_forwarder; fi
  exit 0
fi

log "New commits detected: ${LOCAL_SHA:0:8} -> ${REMOTE_SHA:0:8}. Updating..."

if ! git pull --ff-only origin "${BRANCH}"; then
  log "ERROR: git pull --ff-only failed; aborting without modifying running services."
  exit 1
fi

NEW_SHA="$(git rev-parse HEAD)"

if [[ "${ROLE}" == "vps" ]]; then
  mkdir -p "${REPO_DIR}/vps-app/data"
  write_version "${NEW_SHA:0:10}" "$(date -u '+%Y-%m-%d %H:%M UTC')"

  cd "${REPO_DIR}/vps-app"
  export APP_GIT_SHA="${NEW_SHA:0:10}"

  if docker compose up -d --build; then
    # Verify /health for up to 30 seconds
    HEALTHY=0
    for _ in $(seq 1 15); do
      if docker exec resell-intel-app curl -fsS http://127.0.0.1:8000/health >/dev/null 2>&1; then
        HEALTHY=1
        break
      fi
      sleep 2
    done

    if [[ "${HEALTHY}" -eq 1 ]]; then
      log "VPS update succeeded (${NEW_SHA:0:8}) and /health verified OK."
      exit 0
    fi
  fi

  log "ERROR: Healthcheck failed after update to ${NEW_SHA:0:8}! Rolling back to ${LOCAL_SHA:0:8}..."
  cd "${REPO_DIR}"
  git reset --hard "${LOCAL_SHA}"
  write_version "${LOCAL_SHA:0:10}" "$(date -u '+%Y-%m-%d %H:%M UTC') (rollback)"
  cd "${REPO_DIR}/vps-app"
  export APP_GIT_SHA="${LOCAL_SHA:0:10}"
  docker compose up -d --build
  log "Rollback to ${LOCAL_SHA:0:8} complete."
  exit 1

elif [[ "${ROLE}" == "lxc" ]]; then
  sync_forwarder
else
  log "Unknown role: ${ROLE}"
  exit 1
fi
