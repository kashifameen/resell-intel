#!/usr/bin/env bash
# Zero-touch auto-updater for both RackNerd VPS (docker compose + health rollback)
# and Proxmox LXC 104 (conditional pip upgrade + systemd restart).
set -euo pipefail

ROLE="${1:-vps}"
REPO_DIR="${2:-/opt/resell-intel}"
BRANCH="${BRANCH:-main}"

log() {
  echo "$(date -u '+%Y-%m-%dT%H:%M:%SZ') [auto-update:${ROLE}] $*"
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
  printf '{"git_sha":"%s","updated_at":"%s"}\n' "${NEW_SHA:0:10}" "$(date -u '+%Y-%m-%d %H:%M UTC')" > "${REPO_DIR}/vps-app/data/version.json"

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
  printf '{"git_sha":"%s","updated_at":"%s (rollback)"}\n' "${LOCAL_SHA:0:10}" "$(date -u '+%Y-%m-%d %H:%M UTC')" > "${REPO_DIR}/vps-app/data/version.json"
  cd "${REPO_DIR}/vps-app"
  export APP_GIT_SHA="${LOCAL_SHA:0:10}"
  docker compose up -d --build
  log "Rollback to ${LOCAL_SHA:0:8} complete."
  exit 1

elif [[ "${ROLE}" == "lxc" ]]; then
  if git diff --name-only "${LOCAL_SHA}" "${NEW_SHA}" | grep -q "^lxc-forwarder/requirements.txt$"; then
    log "requirements.txt changed; upgrading virtualenv dependencies..."
    /opt/discord-forwarder/.venv/bin/pip install --upgrade -r "${REPO_DIR}/lxc-forwarder/requirements.txt" -q
  fi

  cp "${REPO_DIR}/lxc-forwarder/forwarder.py" /opt/discord-forwarder/forwarder.py
  cp "${REPO_DIR}/lxc-forwarder/requirements.txt" /opt/discord-forwarder/requirements.txt
  chown -R forwarder:forwarder /opt/discord-forwarder
  systemctl restart discord-forwarder
  log "Proxmox LXC forwarder updated to ${NEW_SHA:0:8} and restarted cleanly."
else
  log "Unknown role: ${ROLE}"
  exit 1
fi
