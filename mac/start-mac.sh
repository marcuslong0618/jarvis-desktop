#!/usr/bin/env bash
# Jarvis Desktop V1 — one-command start for macOS.
#
#   ./start-mac.sh                 # 检查环境 → 建 venv → 建前端 → 后台启动 → 打开控制台
#   ./start-mac.sh --foreground    # 前台运行（LaunchAgent 使用）
#   ./start-mac.sh --rebuild       # 强制重新构建前端
#   ./start-mac.sh --port 17890    # 指定端口
#   ./start-mac.sh --no-open       # 不自动打开浏览器
#
# 所有运行产物都放在 ~/.jarvis-desktop（权限 0600/0700），不进入仓库、不上传 Git。
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
DESKTOP_DIR="$(cd "${SCRIPT_DIR}/.." && pwd)"
DAEMON_DIR="${DESKTOP_DIR}/daemon"
WEB_DIR="${DESKTOP_DIR}/web"
JARVIS_HOME="${JARVIS_DESKTOP_HOME:-${HOME}/.jarvis-desktop}"
PYTHON_BIN="${JARVIS_DESKTOP_PYTHON:-python3}"
PORT="${JARVIS_DESKTOP_PORT:-7890}"
HOST="127.0.0.1"

FOREGROUND=0
OPEN_BROWSER=1
REBUILD=0

while [[ $# -gt 0 ]]; do
  case "$1" in
    --foreground) FOREGROUND=1; shift ;;
    --no-open) OPEN_BROWSER=0; shift ;;
    --rebuild) REBUILD=1; shift ;;
    --port) PORT="${2:?--port 需要参数}"; shift 2 ;;
    --help|-h)
      sed -n '2,12p' "${BASH_SOURCE[0]}" | sed 's/^# \{0,1\}//'
      exit 0 ;;
    *) echo "未知参数: $1" >&2; exit 2 ;;
  esac
done

say() { printf '\033[1;34m[jarvis]\033[0m %s\n' "$*"; }
warn() { printf '\033[1;33m[jarvis]\033[0m %s\n' "$*" >&2; }
die() { printf '\033[1;31m[jarvis]\033[0m %s\n' "$*" >&2; exit 1; }

mkdir -p "${JARVIS_HOME}"
chmod 700 "${JARVIS_HOME}" 2>/dev/null || true

# ----------------------------------------------------------------- python check
command -v "${PYTHON_BIN}" >/dev/null 2>&1 || die "未找到 python3。请先安装 Xcode Command Line Tools 或 Homebrew python。"
"${PYTHON_BIN}" - <<'PY' || die "需要 Python 3.9 或更高版本"
import sys
raise SystemExit(0 if sys.version_info >= (3, 9) else 1)
PY
say "Python: $("${PYTHON_BIN}" -V 2>&1)"

# ------------------------------------------------------------------- venv setup
VENV_PY="${DAEMON_DIR}/.venv/bin/python"
if [[ ! -x "${VENV_PY}" ]]; then
  say "创建 Python 虚拟环境 desktop/daemon/.venv …"
  "${PYTHON_BIN}" -m venv "${DAEMON_DIR}/.venv"
fi
if ! "${VENV_PY}" -c "import fastapi, uvicorn" >/dev/null 2>&1; then
  say "安装守护进程依赖 …"
  "${VENV_PY}" -m pip install --upgrade pip >/dev/null
  "${VENV_PY}" -m pip install -r "${DAEMON_DIR}/requirements.txt"
fi
if ! "${VENV_PY}" -c "import cryptography" >/dev/null 2>&1; then
  warn "cryptography 缺失：API Key 将退化为 plain:v0 标记存储，建议补装 requirements.txt"
fi

# ------------------------------------------------------------------- web build
if [[ ! -f "${WEB_DIR}/dist/index.html" || "${REBUILD}" -eq 1 ]]; then
  if command -v npm >/dev/null 2>&1; then
    say "构建控制台前端（首次约 20-60 秒）…"
    ( cd "${WEB_DIR}" && { [[ -d node_modules ]] || npm install --no-audit --no-fund; } && npm run build >/dev/null )
    say "前端构建完成：desktop/web/dist"
  else
    warn "未安装 npm，跳过前端构建。API 仍可用，但浏览器控制台需要先构建 dist。"
  fi
else
  say "复用已构建的前端产物 desktop/web/dist"
fi

# ---------------------------------------------------------------- already running
PID_FILE="${JARVIS_HOME}/daemon.pid"
if [[ -f "${PID_FILE}" ]]; then
  EXISTING_PID="$(cat "${PID_FILE}" 2>/dev/null || true)"
  if [[ -n "${EXISTING_PID}" ]] && kill -0 "${EXISTING_PID}" 2>/dev/null; then
    URL="http://${HOST}:${PORT}"
    say "守护进程已在运行（pid ${EXISTING_PID}）：${URL}"
    if [[ "${OPEN_BROWSER}" -eq 1 ]]; then open "${URL}" 2>/dev/null || true; fi
    exit 0
  fi
  rm -f "${PID_FILE}"
fi

export JARVIS_DESKTOP_HOME="${JARVIS_HOME}"
export JARVIS_DESKTOP_PORT="${PORT}"
export JARVIS_DESKTOP_LOG_LEVEL="${JARVIS_DESKTOP_LOG_LEVEL:-info}"

wait_for_health() {
  local url="http://${HOST}:${PORT}/api/v1/health"
  local i
  for i in $(seq 1 40); do
    # The very first /health call warms adapter discovery, so allow a few seconds.
    if curl -fsS --max-time 4 "${url}" >/dev/null 2>&1; then return 0; fi
    sleep 0.25
  done
  return 1
}

# --------------------------------------------------------------------- run modes
if [[ "${FOREGROUND}" -eq 1 ]]; then
  say "前台启动守护进程：http://${HOST}:${PORT}"
  cd "${DAEMON_DIR}"
  exec "${VENV_PY}" -m app
fi

say "后台启动守护进程 …"
# Capture the daemon's own PID: backgrounding `cd … && …` would record the
# subshell's PID instead, and stop-mac.sh would then kill the wrong process.
cd "${DAEMON_DIR}"
nohup "${VENV_PY}" -m app >>"${JARVIS_HOME}/daemon.log" 2>&1 &
DAEMON_PID=$!
cd - >/dev/null
printf '%s\n' "${DAEMON_PID}" >"${PID_FILE}"
chmod 600 "${PID_FILE}" 2>/dev/null || true

if ! wait_for_health; then
  warn "守护进程未在 15 秒内就绪，最近日志："
  tail -n 20 "${JARVIS_HOME}/daemon.log" 2>/dev/null || true
  die "启动失败。可尝试：JARVIS_DESKTOP_LOG_LEVEL=debug ./start-mac.sh --foreground"
fi

URL="http://${HOST}:${PORT}"
say "守护进程已就绪：${URL}"
if [[ -f "${JARVIS_HOME}/token" ]]; then
  say "控制台令牌（也保存在 ~/.jarvis-desktop/token）："
  printf '    %s\n' "$(cat "${JARVIS_HOME}/token")"
fi
say "健康检查：curl -s ${URL}/api/v1/health"
if [[ "${OPEN_BROWSER}" -eq 1 ]]; then
  open "${URL}" 2>/dev/null || say "请在浏览器打开 ${URL}"
fi
