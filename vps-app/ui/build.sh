#!/bin/sh
# Rebuilds app/static/app.css from the classes the templates use. Run it after using a class for the first time;
# tests/test_static_ui.py says when it was forgotten. Needs Node.js; nothing here runs on the server.
set -eu
cd "$(dirname "$0")"
[ -d node_modules ] || npm ci --ignore-scripts --no-audit --no-fund
npm run --silent build
cd ..
python3 -c "import sys; sys.path.insert(0, 'ui'); import stamp; stamp.write()"
