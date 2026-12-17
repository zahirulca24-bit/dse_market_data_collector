#!/usr/bin/env bash
set -euo pipefail

echo "==> Installing Python dependencies..."
pip install -r requirements.txt

echo "==> Building current frontend source (public read-only dashboard)..."
export COREPACK_HOME="${COREPACK_HOME:-$HOME/.cache/corepack}"
mkdir -p "$COREPACK_HOME"
pnpm_cmd=(corepack pnpm@10.32.1)
"${pnpm_cmd[@]}" --version
"${pnpm_cmd[@]}" install --frozen-lockfile
"${pnpm_cmd[@]}" --filter @workspace/dse-market-dashboard run build

test -f artifacts/dse-market-dashboard/dist/public/index.html
test -d artifacts/dse-market-dashboard/dist/public/assets
rm -rf frontend/dist
mkdir -p frontend/dist
cp -R artifacts/dse-market-dashboard/dist/public/. frontend/dist/
test -f frontend/dist/index.html
echo "==> Build finished successfully."
