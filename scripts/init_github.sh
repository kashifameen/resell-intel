#!/usr/bin/env bash
# Puts this checkout on GitHub on a branch of its own, and gives the VPS and Proxmox LXC 104 read-only SSH deploy keys.
#
# It never pushes to main: the VPS installs whatever main holds within minutes. What this script pushes gets there through a pull
# request that the owner merges, and at the end it says how to open one. BRANCH=my-branch picks the name.
set -euo pipefail

REPO_NAME="${1:-resell-intel}"
VPS_HOST="${VPS_HOST:-vps}"
PVE_HOST="${PVE_HOST:-pve}"
LXC_ID="${LXC_ID:-104}"
ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"

cd "${ROOT_DIR}"

if [[ ! -d .git ]]; then
  git init
fi

CURRENT="$(git symbolic-ref --quiet --short HEAD || true)"  # empty when no branch is checked out
case "${BRANCH:-${CURRENT}}" in
  ""|main|master) BRANCH="setup/$(date -u +%Y%m%d-%H%M%S)" ;;
  *) BRANCH="${BRANCH:-${CURRENT}}" ;;
esac
if [[ "${BRANCH}" != "${CURRENT}" ]]; then
  git switch -c "${BRANCH}"
fi

# Commits carry the name and address your own git is set to, unless these two say otherwise
if [[ -n "${GIT_AUTHOR_NAME:-}" ]]; then git config user.name "${GIT_AUTHOR_NAME}"; fi
if [[ -n "${GIT_AUTHOR_EMAIL:-}" ]]; then git config user.email "${GIT_AUTHOR_EMAIL}"; fi

git add -A
if ! git diff --cached --quiet; then
  git commit -m "chore: set up Resell Intel UK"
fi

GH_USER="$(gh api user -q .login)"
FULL_REPO="${GH_USER}/${REPO_NAME}"
NEW_REPO=""
if ! gh repo view "${FULL_REPO}" >/dev/null 2>&1; then
  gh repo create "${FULL_REPO}" --private
  NEW_REPO=1
fi
git remote set-url origin "https://github.com/${FULL_REPO}.git" 2>/dev/null || \
  git remote add origin "https://github.com/${FULL_REPO}.git"
git push -u origin "HEAD:refs/heads/${BRANCH}"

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

echo "Repo ${FULL_REPO} and read-only deploy keys configured (${SSH_URL})."
echo
echo "Pushed to the branch ${BRANCH}. main was not touched."
if [[ -n "${NEW_REPO}" ]]; then
  echo "The repository is new and has no main yet: make one from this branch on github.com (Branches > New branch, name it main) and"
  echo "set it as the default under Settings > General. Later changes then go through pull requests."
else
  echo "To have it installed, open a pull request and merge it yourself:"
  echo "  gh pr create --base main --head ${BRANCH}"
  echo "  or https://github.com/${FULL_REPO}/compare/main...${BRANCH}?expand=1"
fi
