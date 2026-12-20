#!/bin/zsh
# 双击启动: 本地服务模式 —— 用 Safari 打开页面, 刷新数据后直接写回 ETF动量轮动回测Pro.html
# (Safari / Firefox 不支持 Chrome 的 File System Access API, 改由本机 127.0.0.1 的小服务落盘)
cd "$(dirname "$0")" || exit 1
if ! command -v python3 >/dev/null 2>&1; then
  echo "未找到 python3。请先安装 Xcode 命令行工具: xcode-select --install"
  echo "或改用 Chrome / Edge 直接打开 ETF动量轮动回测Pro.html(支持直接写回文件)。"
  read -k 1 "?按任意键关闭…"
  exit 1
fi
exec python3 serve.py --open safari
