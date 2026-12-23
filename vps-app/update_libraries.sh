#!/usr/bin/env bash
# Writes requirements.lock anew: the newest version of everything in requirements.txt, each with its fingerprints.
# It needs Docker, so that the versions fit the app's own Python. Run the tests afterwards, then commit the file.
set -euo pipefail
cd "$(dirname "$(readlink -f "$0")")"
docker run --rm -i ${LOCK_DOCKER_ARGS:-} python:3.12-slim sh -ec '
  cat > /tmp/requirements.txt
  pip install -q --root-user-action=ignore pip-tools >&2
  cd /tmp && pip-compile -q --generate-hashes --strip-extras --no-emit-index-url --no-header -o out.lock requirements.txt >&2
  echo "# Made by update_libraries.sh from requirements.txt. Do not edit by hand."
  cat out.lock
' < requirements.txt > requirements.lock.new
mv requirements.lock.new requirements.lock
grep -c "==" requirements.lock | sed 's/$/ libraries, each at a fixed version/'
