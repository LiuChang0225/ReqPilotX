#!/bin/bash
set -euo pipefail
cd "$(dirname "$0")"
umask 077
# Finder-launched terminals need not have loaded Homebrew or uv's shell init.
export PATH="$PATH:/opt/homebrew/bin:/usr/local/bin:$HOME/.local/bin"
for runtime in python3.13 python3.12 python3.11 python3; do
  if "$runtime" -c 'import sys; sys.exit(not (3,11) <= sys.version_info[:2] <= (3,13))' 2>/dev/null; then
    exec "$runtime" scripts/start_program.py --bootstrap "$@"
  fi
done
if command -v uv >/dev/null 2>&1; then
  exec uv run --no-project --python 3.13 scripts/start_program.py --bootstrap "$@"
fi
echo "请先安装 Python 3.11–3.13 或 uv，再重新启动。" >&2
exit 1
