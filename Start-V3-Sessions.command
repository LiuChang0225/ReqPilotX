#!/bin/bash
set -eu
cd "$(dirname "$0")"
if [ -f v3/scripts/dispatch_program_sessions.py ]; then cd v3; fi
exec python3 -B scripts/dispatch_program_sessions.py "$@"
