#!/usr/bin/env bash
# Initializes Git, creates the private GitHub repository kashifameen/resell-intel,
# pushes main, and provisions read-only SSH deploy keys on both VPS and Proxmox LXC 104.
set -euo pipefail

REPO_NAME="${1:-resell-intel}"
VPS_HOST="${VPS_HOST:-vps}"
PVE_HOST="${PVE_HOST:-pve}"
LXC_ID="${LXC_ID:-104}"
ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"

cd "${ROOT_DIR}"

if [[ ! -d .git ]]; then
  git init -b main
fi

git config user.name "${GIT_AUTHOR_NAME:-Kashif Ameen}"
git config user.email "${GIT_AUTHOR_EMAIL:-kashif@kashjelly.vip}"

git add -A
if ! git diff --cached --quiet; then
  git commit -m "feat: Resell Intel UK v2 (FCM Android APK, trading-terminal UI, auto-updaters)"
fi

if ! gh repo view "${REPO_NAME}" >/dev/null 2>&1; then
  gh repo create "${REPO_NAME}" --private --source=. --remote=origin --push
else
  GH_USER="$(gh api user -q .login)"
  git remote set-url origin "https://github.com/${GH_USER}/${REPO_NAME}.git" 2>/dev/null || \
    git remote add origin "https://github.com/${GH_USER}/${REPO_NAME}.git"
  git push -u origin main
fi

GH_USER="$(gh api user -q .login)"
FULL_REPO="${GH_USER}/${REPO_NAME}"
SSH_URL="git@github.com:${FULL_REPO}.git"

echo "=== Configuring read-only deploy key on VPS (${VPS_HOST}) ==="
VPS_PUB="$(ssh "${VPS_HOST}" 'mkdir -p ~/.ssh && chmod 700 ~/.ssh && [ -f ~/.ssh/resell_intel_deploy ] || ssh-keygen -t ed25519 -N "" -f ~/.ssh/resell_intel_deploy -C "vps-resell-intel-ro" >/dev/null; cat ~/.ssh/resell_intel_deploy.pub')"
if ! gh repo deploy-key list -R "${FULL_REPO}" | grep -q "vps-resell-intel-ro"; then
  printf '%s\n' "${VPS_PUB}" | gh repo deploy-key add - -R "${FULL_REPO}" --title "vps-resell-intel-ro"
fi
ssh "${VPS_HOST}" "grep -q 'github-resell-intel' ~/.ssh/config 2>/dev/null || printf '\nHost github-resell-intel\n    HostName github.com\n    User git\n    IdentityFile ~/.ssh/resell_intel_deploy\n    StrictHostKeyChecking accept-new\n' >> ~/.ssh/config"

echo "=== Configuring read-only deploy key on Proxmox LXC ${LXC_ID} (${PVE_HOST}) ==="
LXC_PUB="$(ssh "${PVE_HOST}" "pct exec ${LXC_ID} -- bash -lc 'mkdir -p /root/.ssh && chmod 700 /root/.ssh && [ -f /root/.ssh/resell_intel_deploy ] || ssh-keygen -t ed25519 -N \"\" -f /root/.ssh/resell_intel_deploy -C \"lxc-resell-intel-ro\" >/dev/null; cat /root/.ssh/resell_intel_deploy.pub'")"
if ! gh repo deploy-key list -R "${FULL_REPO}" | grep -q "lxc-resell-intel-ro"; then
  printf '%s\n' "${LXC_PUB}" | gh repo deploy-key add - -R "${FULL_REPO}" --title "lxc-resell-intel-ro"
fi
ssh "${PVE_HOST}" "pct exec ${LXC_ID} -- bash -lc \"grep -q 'github-resell-intel' /root/.ssh/config 2>/dev/null || printf '\nHost github-resell-intel\n    HostName github.com\n    User git\n    IdentityFile /root/.ssh/resell_intel_deploy\n    StrictHostKeyChecking accept-new\n' >> /root/.ssh/config\""

echo "Private repo ${FULL_REPO} and read-only deploy keys configured (${SSH_URL})."
