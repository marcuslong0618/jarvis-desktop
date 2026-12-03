#!/usr/bin/env bash
# Jarvis Desktop V1 — generate a LaunchAgent so the daemon starts at login.
#
#   ./install-launchagent.sh              # 仅生成 plist（默认，不动系统状态）
#   ./install-launchagent.sh --load       # 生成并真正 launchctl load（可回退）
#   ./install-launchagent.sh --unload     # 卸载并删除 plist
#
# 默认只写文件，避免在无人值守环境下悄悄改变用户的登录项。
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
DESKTOP_DIR="$(cd "${SCRIPT_DIR}/.." && pwd)"
JARVIS_HOME="${JARVIS_DESKTOP_HOME:-${HOME}/.jarvis-desktop}"
AGENT_DIR="${HOME}/Library/LaunchAgents"
LABEL="com.jarvisai.desktop"
PLIST="${AGENT_DIR}/${LABEL}.plist"
PYTHON_BIN="${JARVIS_DESKTOP_PYTHON:-python3}"
VENV_PY="${DESKTOP_DIR}/daemon/.venv/bin/python"

say() { printf '\033[1;34m[jarvis]\033[0m %s\n' "$*"; }
warn() { printf '\033[1;33m[jarvis]\033[0m %s\n' "$*" >&2; }

MODE="generate"
while [[ $# -gt 0 ]]; do
  case "$1" in
    --load) MODE="load"; shift ;;
    --unload) MODE="unload"; shift ;;
    --help|-h) sed -n '2,9p' "${BASH_SOURCE[0]}" | sed 's/^# \{0,1\}//'; exit 0 ;;
    *) echo "未知参数: $1" >&2; exit 2 ;;
  esac
done

if [[ "${MODE}" == "unload" ]]; then
  launchctl unload "${PLIST}" 2>/dev/null || true
  rm -f "${PLIST}"
  say "已卸载并删除 ${PLIST}"
  exit 0
fi

mkdir -p "${AGENT_DIR}" "${JARVIS_HOME}"
chmod 700 "${JARVIS_HOME}" 2>/dev/null || true

RUN_PY="${PYTHON_BIN}"
[[ -x "${VENV_PY}" ]] && RUN_PY="${VENV_PY}"

cat > "${PLIST}" <<PLIST_EOF
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>Label</key>
  <string>${LABEL}</string>
  <key>ProgramArguments</key>
  <array>
    <string>${RUN_PY}</string>
    <string>-m</string>
    <string>app</string>
  </array>
  <key>WorkingDirectory</key>
  <string>${DESKTOP_DIR}/daemon</string>
  <key>EnvironmentVariables</key>
  <dict>
    <key>JARVIS_DESKTOP_HOME</key>
    <string>${JARVIS_HOME}</string>
    <key>PYTHONUNBUFFERED</key>
    <string>1</string>
  </dict>
  <key>RunAtLoad</key>
  <true/>
  <key>KeepAlive</key>
  <dict>
    <key>SuccessfulExit</key>
    <false/>
  </dict>
  <key>StandardOutPath</key>
  <string>${JARVIS_HOME}/launchagent.out.log</string>
  <key>StandardErrorPath</key>
  <string>${JARVIS_HOME}/launchagent.err.log</string>
  <key>ProcessType</key>
  <string>Background</string>
  <key>LowPriorityIO</key>
  <true/>
</dict>
</plist>
PLIST_EOF

chmod 644 "${PLIST}"
say "已生成 ${PLIST}"
say "内容中的路径均为本机绝对路径，请勿把该文件提交到任何仓库。"

if [[ "${MODE}" == "load" ]]; then
  launchctl unload "${PLIST}" 2>/dev/null || true
  launchctl load "${PLIST}"
  say "已加载 LaunchAgent：${LABEL}（开机/登录后自动启动）"
else
  say "未加载。需要自动启动时执行：launchctl load \"${PLIST}\""
  say "或重新运行本脚本并加 --load"
fi
