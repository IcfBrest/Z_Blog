#!/usr/bin/env bash
# 兼容原入口。调度和手工调用均使用同一套校验与告警。
set -euo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")/../.."
if command -v python3 >/dev/null && python3 -c 'import sys; sys.exit(sys.version_info < (3,12))' 2>/dev/null; then
  exec python3 -B deploy/backup/backup.py "$@"
fi
exec python -B deploy/backup/backup.py "$@"
