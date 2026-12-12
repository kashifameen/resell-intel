#!/usr/bin/env bash
# Provisions a lightweight Ubuntu 24.04 LXC on Proxmox VE (pve) for the
# strictly read-only Discord monitor forwarder and installs its systemd unit.
set -euo pipefail

LXC_ID="${1:-103}"
LXC_HOSTNAME="${2:-discord-forwarder}"
SRC_DIR="${3:-/tmp/lxc-forwarder}"
STORAGE="${STORAGE:-local-lvm}"
TEMPLATE_STORAGE="${TEMPLATE_STORAGE:-local}"

echo "=== Provisioning Proxmox LXC ${LXC_ID} (${LXC_HOSTNAME}) ==="

if ! pct status "${LXC_ID}" >/dev/null 2>&1; then
  TEMPLATE="$(pveam list "${TEMPLATE_STORAGE}" | awk '/ubuntu-24\.04-standard/ {print $1; exit}')"
  if [[ -z "${TEMPLATE}" ]]; then
    echo "Downloading Ubuntu 24.04 LXC template..."
    pveam update
    LATEST="$(pveam available --section system | awk '/ubuntu-24\.04-standard/ {print $2; exit}')"
    pveam download "${TEMPLATE_STORAGE}" "${LATEST}"
    TEMPLATE="${TEMPLATE_STORAGE}:vztmpl/${LATEST}"
  fi

  pct create "${LXC_ID}" "${TEMPLATE}" \
    --hostname "${LXC_HOSTNAME}" \
    --cores 1 \
    --memory 512 \
    --swap 256 \
    --rootfs "${STORAGE}:4" \
    --net0 name=eth0,bridge=vmbr0,ip=dhcp \
    --unprivileged 1 \
    --onboot 1 \
    --start 1
  sleep 5
else
  echo "LXC ${LXC_ID} already exists; ensuring it is running..."
  pct start "${LXC_ID}" || true
fi

echo "Installing Python 3.12 venv & dependencies inside LXC ${LXC_ID}..."
pct exec "${LXC_ID}" -- bash -lc "
  set -euo pipefail
  apt-get update -qq
  DEBIAN_FRONTEND=noninteractive apt-get install -y -qq python3 python3-venv python3-pip ca-certificates
  id -u forwarder >/dev/null 2>&1 || useradd --system --home /opt/discord-forwarder --shell /usr/sbin/nologin forwarder
  mkdir -p /opt/discord-forwarder
"

pct push "${LXC_ID}" "${SRC_DIR}/forwarder.py" /opt/discord-forwarder/forwarder.py
pct push "${LXC_ID}" "${SRC_DIR}/requirements.txt" /opt/discord-forwarder/requirements.txt
pct push "${LXC_ID}" "${SRC_DIR}/.env.example" /opt/discord-forwarder/.env.example
pct push "${LXC_ID}" "${SRC_DIR}/discord-forwarder.service" /etc/systemd/system/discord-forwarder.service

if [[ -f "${SRC_DIR}/.env" ]]; then
  pct push "${LXC_ID}" "${SRC_DIR}/.env" /opt/discord-forwarder/.env --perms 0600
fi

pct exec "${LXC_ID}" -- bash -lc "
  set -euo pipefail
  python3 -m venv /opt/discord-forwarder/.venv
  /opt/discord-forwarder/.venv/bin/pip install --upgrade pip -q
  /opt/discord-forwarder/.venv/bin/pip install -r /opt/discord-forwarder/requirements.txt -q
  chown -R forwarder:forwarder /opt/discord-forwarder
  systemctl daemon-reload
  if [[ -f /opt/discord-forwarder/.env ]]; then
    chmod 600 /opt/discord-forwarder/.env
    systemctl enable --now discord-forwarder
    systemctl restart discord-forwarder
    systemctl --no-pager status discord-forwarder || true
  else
    echo 'NOTE: /opt/discord-forwarder/.env not yet present. Push .env via configure_all.py and run: systemctl enable --now discord-forwarder'
  fi
"

echo "=== Proxmox LXC ${LXC_ID} provisioning complete ==="
