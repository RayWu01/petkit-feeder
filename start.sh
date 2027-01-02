#!/bin/bash
# Linux: run this file to open the local P*KIT D4 feeder panel.
cd "$(dirname "$0")" || exit 1
if ! command -v python3 >/dev/null 2>&1; then
  echo "没有找到 Python 3，请先安装 Python 3.9 或更新版本。" >&2
  exit 1
fi
exec python3 -B app.py "$@"
