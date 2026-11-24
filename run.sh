#!/bin/bash
set -e

# aniDL is installed into the image at build time (see Dockerfile).
if [ ! -x ./aniDL ]; then
  echo "==> aniDL not found in $(pwd). Rebuild the Docker image." >&2
  exit 1
fi

echo "==> aniDL $(./aniDL --version 2>/dev/null || echo 'version unknown')"
echo "==> Starting bot..."
exec python bot.py
