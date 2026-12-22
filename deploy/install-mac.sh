#!/bin/bash
# 讓 TableJudger 在 Mac 登入後自動啟動、當掉自動重開（launchd LaunchAgent）。
#   安裝或更新：bash deploy/install-mac.sh
#   移除：      bash deploy/install-mac.sh --remove
set -euo pipefail

LABEL=com.tablejudger.server
PLIST="$HOME/Library/LaunchAgents/$LABEL.plist"
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
LOG="$HOME/Library/Logs/tablejudger.log"

launchctl bootout "gui/$(id -u)/$LABEL" 2>/dev/null || true
if [ "${1:-}" = "--remove" ]; then
  rm -f "$PLIST"
  echo "已移除自動啟動。"
  exit 0
fi

UV="$(command -v uv)" || { echo "找不到 uv，請先安裝：https://docs.astral.sh/uv/"; exit 1; }
grep -q '^TJ_PUBLIC=1' "$ROOT/.env" 2>/dev/null || { echo ".env 沒有 TJ_PUBLIC=1，先停下來：沒開公開模式就對外，任何人都能改資料、花你的錢。"; exit 1; }
chmod 600 "$ROOT/.env"

mkdir -p "$(dirname "$PLIST")" "$(dirname "$LOG")"
cat > "$PLIST" <<XML
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0"><dict>
  <key>Label</key><string>$LABEL</string>
  <key>ProgramArguments</key><array>
    <string>$UV</string><string>run</string><string>--frozen</string><string>main.py</string>
  </array>
  <key>WorkingDirectory</key><string>$ROOT</string>
  <key>RunAtLoad</key><true/>
  <key>KeepAlive</key><true/>
  <key>ThrottleInterval</key><integer>15</integer>
  <key>StandardOutPath</key><string>$LOG</string>
  <key>StandardErrorPath</key><string>$LOG</string>
</dict></plist>
XML
plutil -lint "$PLIST" >/dev/null
launchctl bootstrap "gui/$(id -u)" "$PLIST"
echo "已啟動。紀錄檔：$LOG"
echo "確認：curl -s http://127.0.0.1:8000/api/access"
