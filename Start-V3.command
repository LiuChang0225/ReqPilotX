#!/bin/bash
set -euo pipefail
cd "$(dirname "$0")"
umask 077
if [ ! -x .v3-env/bin/python ]; then
  if command -v uv >/dev/null 2>&1; then
    uv venv --seed --python 3.13 .v3-env
  else
    runtime=""
    for py in python3.13 python3.12 python3.11 python3; do
      if "$py" -c 'import sys;sys.exit(not ((3,11)<=sys.version_info[:2]<=(3,13)))' 2>/dev/null; then runtime=$py; break; fi
    done
    if [ -z "$runtime" ]; then echo "请先安装 Python 3.11–3.13 或 uv，再重新启动。"; exit 1; fi
    "$runtime" -m venv .v3-env
  fi
fi
if [ ! -e .v3-env/ready ] || [ apps/server/requirements-program.txt -nt .v3-env/ready ] || [ packages/engine/pyproject.toml -nt .v3-env/ready ]; then
  echo "正在准备本地运行环境和离线 OCR，首次启动需要联网。"
  .v3-env/bin/python -m pip install --disable-pip-version-check -r apps/server/requirements-program.txt ./packages/engine
  touch .v3-env/ready
fi
exec .v3-env/bin/python scripts/start_program.py "$@"
