#!/usr/bin/env bash
set -euo pipefail

echo "==> Installing Python dependencies..."
pip install -r requirements.txt

echo "==> Using pre-built frontend in frontend/dist/..."
test -f frontend/dist/index.html
test -d frontend/dist/assets
echo "==> Build finished successfully."
