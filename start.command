#!/bin/bash
# macOS: double-click this file to open the local P*KIT D4 feeder panel.
cd "$(dirname "$0")" || exit 1

if ! command -v python3 >/dev/null 2>&1; then
  echo ""
  echo "没有找到 Python 3。"
  echo "请先安装 Python 3.9 或更新版本：https://www.python.org/downloads/"
  echo "安装完成后，重新双击本文件。"
  echo ""
  read -r -p "按回车键关闭..." _
  exit 1
fi

python3 -B app.py "$@"
status=$?
if [ "$status" -ne 0 ]; then
  echo ""
  echo "面板启动失败（代码 $status）。请把上面的提示截图反馈。"
  read -r -p "按回车键关闭..." _
fi
exit "$status"
