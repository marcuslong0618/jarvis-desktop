# Jarvis Desktop

**macOS 优先、跨平台友好的 AI 桌面一体化后台与控制台**：一个本地 Python 守护进程 + 同源托管的 React 控制台，把「本机 AI CLI 派单」「JME 长期记忆」「CC Switch 成本画像」「Provider/模型目录」收进同一个 `127.0.0.1` 端口，用一枚本地令牌保护。

它不是又一个聊天客户端，而是填补多台设备、多个 CLI、多份账单之间的缝隙：手机想指挥桌面干活、Linux 中枢想汇总成本、想知道今天花了多少、想管 API Key 又不想让 Key 离开本机 —— 这些在 V1 里都有端点，不是 TODO。

版本 `1.0.0` · Apache-2.0 · 单进程 FastAPI，默认监听回环（Windows 启动脚本为手机扫码显式开局域网），无外部数据库依赖。

## 为什么值得用

1. **不交出 Key**：`api_key` 以 Fernet 密文落在 `~/.jarvis-desktop/models.json`，接口只回 `has_api_key` 与脱敏尾号；导出给手机/Linux 的目录里没有任何密钥字段。
2. **不接管你的 CLI**：`opencode` / `dsh` / `codex` / `claude` 都是本机已装的可执行文件，守护进程只构造 argv、起进程、转发输出、按进程组收尸。没装的显示 `missing`。
3. **并发靠约束不靠自觉**：一个工作区一把写锁，第二个任务直接 `409 workspace_busy`；子进程打印再多伪造帧也释放不了锁。
4. **危险动作在启动前被拦住**：命中高危模式的任务停在 `awaiting_approval`，此时进程尚未创建；审批凭据是一次性 `approval_id`。
5. **只读别人的账本**：CC Switch 的 SQLite 用 `file:...?mode=ro` 打开，金额全程 `Decimal`，从不 SELECT 存 Key 的那一列。

## 核心特性

- **多 CLI 适配器探测**：`opencode run` / `dsh headless` / `codex exec` / `claude -p` / 白名单式 `generic_cli`；返回真实路径、版本、`ready|missing|disabled|error`，缓存 30 秒并在启动时后台预热，避免首屏等 `--version`。
- **工作区单写锁**：锁键是工作区 `realpath` + `normcase`，冲突返回 409 并附持有者 `run_id`。
- **SSE 实时日志与断线续传**：按 `id:` 递增推送，支持 `Last-Event-ID` 头或 `last_event_id` 参数续传；缓冲 2000 条，滚出窗口先发 `gap`；空闲每 10 秒发 `heartbeat`（不入缓冲、不算状态变更）。
- **高危操作审批门禁**：`rm -rf`、`git push --force`、`git reset --hard`、`DROP TABLE`、`TRUNCATE TABLE`、`curl | sh`、`sudo`、`chmod 777`、`history -c`、`shutdown/reboot` 命中即挂起；也可 `require_approval: true` 手动要求。
- **整棵进程树取消**：子进程 `start_new_session=True` 独立成组，取消走 `killpg(SIGTERM)` → 等待 → `killpg(SIGKILL)`；`POST /cancel` 最多等 5 秒让 worker 真实回收，返回终态而非竞态中的 `running`。
- **CC Switch 只读成本看板与预算红线**：近 N 天花费、请求数、Token、按日趋势、按 App/Provider/模型分组；预算比 ≥80% 告警 `warn`，≥100% 告警 `exceeded`。
- **JME 记忆代理与降级**：读写全走 JME 真实路由；不可达时读取返回 200 + `{connected:false, reason, target_url}`，页面渲染降级态而不是 500。
- **Provider/模型 CRUD 与密钥脱敏**：完整增删改、`cascade` 级联保护、`api_key_env` 环境变量间接引用（Key 可完全不落盘）、计价元数据（每百万 token 输入/输出/缓存读价格、上下文窗口、推理档位）。

## 架构

```mermaid
flowchart LR
    Client["浏览器控制台 / 手机 / Linux 中枢<br/>Bearer token · JSON + SSE"]
    subgraph Daemon["守护进程 127.0.0.1:7890 (FastAPI)"]
        API["/api/v1 路由层<br/>bearer 鉴权 · 统一错误信封"]
        BR["BridgeEngine<br/>写锁 · 审批 · killpg · SSE"]
        JM["JmeProxy<br/>httpx · 降级容错"]
        CC["CC Switch 只读查询<br/>Decimal 金额"]
        MR["ModelRegistry<br/>Fernet 密钥库"]
        AU["AuditLog"]
        API --> BR
        API --> JM
        API --> CC
        API --> MR
        BR --> AU
        JM --> AU
    end
    CLI["本机 CLI<br/>opencode / dsh / codex / claude / 自定义"]
    JME["JME 记忆服务 :8000"]
    DB[("cc-switch.db<br/>usage_daily_rollups · proxy_request_logs")]
    HOME[("~/.jarvis-desktop<br/>config · models · secret.key · token · audit")]
    Client --> Daemon
    BR -->|"Popen + 进程组"| CLI
    JM -->|"X-API-Token"| JME
    CC -->|"file:...?mode=ro"| DB
    MR <--> HOME
    AU --> HOME
```

**一次派单的数据流**：

1. 客户端带 `Authorization: Bearer <token>` 调 `POST /api/v1/bridge/runs`，路由层用常量时间比较校验令牌。
2. `BridgeEngine` 校验工作区在白名单、路径无 `..` 无符号链接、agent 已安装、argv 能构造 —— 失败在这里就返回 4xx，而不是异步的 `run_start_failed`；通过后命中高危模式则原地挂起并发 `approval_required`，否则拿写锁、起线程、起进程。
3. worker 只做三件事：把 stdout/stderr 拆行清洗成事件、等超时定时器、在 `finally` 里用 `Popen.wait()` 的返回码产出**唯一一个** `exit` 事件。
4. 客户端用 `fetch` 读 `text/event-stream`（不用 `EventSource`，令牌留在请求头），断线后带 `Last-Event-ID` 从缓冲区补齐；终态落定后释放写锁、追加 `bridge.run.finish` 审计、页面切到 git 变更摘要。

## 目录结构

```text
JarvisDesktop/
├── daemon/                          Python 守护进程（FastAPI，无 ORM、无外部 DB）
│   ├── app/
│   │   ├── main.py / __main__.py    应用工厂与 `python -m app` 入口：路由、错误信封、托管前端
│   │   ├── config.py                DesktopConfig + ConfigStore：home、原子写、0700/0600
│   │   ├── security.py              bearer 解析、常量时间比较、脱敏、Fernet 密钥库
│   │   ├── container.py             DesktopApp：进程级容器（引擎 / 记忆 / 模型 / 审计）
│   │   ├── deps.py / errors.py      鉴权依赖工厂（health 之外全局生效）·统一错误形状
│   │   ├── audit.py                 追加式 JSONL 审计（8MB 轮转，只记指纹）
│   │   ├── sysinfo.py               平台标识与软件探测（win32 / darwin 分支）
│   │   ├── api/
│   │   │   ├── __init__.py          /api/v1 装配：health 免鉴权，其余全挂依赖
│   │   │   ├── system.py            /health · /settings
│   │   │   ├── bridge.py            apps · workspaces · runs · events(SSE) · approve · cancel
│   │   │   ├── pairing.py           网络地址候选 · 生成二维码 · 查询状态 · claim
│   │   │   ├── memory.py            /memory/status · items CRUD（代理 JME）
│   │   │   └── cost.py / models.py  成本汇总与同步 / Provider·模型 CRUD·导出
│   │   ├── services/
│   │   │   ├── bridge_engine.py     状态机、写锁、审批、SSE 订阅、超时、收尾
│   │   │   ├── pairing.py           一次性配对码：TTL、单次核销、全局锁定、脱敏审计、SVG 二维码
│   │   │   ├── netinfo.py           手机可达地址枚举与分类（局域网 / Tailscale / 其他）
│   │   │   ├── jme_proxy.py         JME HTTP 客户端：路由映射、降级、错误翻译
│   │   │   ├── cc_switch.py         只读 SQLite、Decimal、预算判定、同步载荷
│   │   │   ├── model_registry.py    Provider/模型 CRUD、加密、无密钥导出
│   │   │   └── runtime.py           工作区路径加固（绝对路径 / 无 .. / 无符号链接）
│   │   └── adapters/
│   │       ├── base.py              discover / build_command / start / stream / cancel
│   │       ├── process.py           popen_kwargs / terminate_tree / pid_alive（跨平台进程组）
│   │       ├── registry.py          注册表 + 30 秒探测缓存
│   │       ├── opencode.py / dsh.py opencode run · dsh headless
│   │       ├── codex.py / claude_code.py   codex exec · claude -p
│   │       └── generic_cli.py       白名单受限的自定义命令（拒绝 shell 展开）
│   └── tests/                       8 个文件共 126 个用例；requirements.txt / pyproject.toml
├── web/                             Vite + React + TS 控制台
│   ├── src/App.tsx                  四页外壳、令牌门、健康轮询、Toast、配对弹窗
│   ├── src/api/{client,types}.ts    API 方法、类型、SSE 帧解析（手动 read loop）
│   ├── src/components/PairingPanel.tsx  地址选择 → 生成二维码 → 轮询 claim 状态
│   ├── src/pages/BridgePage.tsx     派单、实时日志、审批、取消、运行列表
│   ├── src/pages/{Memory,Cost}Page.tsx  记忆检索/编辑；用量区间、预算红线、明细
│   └── src/pages/ModelsPage.tsx     Provider/模型 CRUD、密钥录入、目录导出
├── mac/
│   ├── start-mac.sh                 检查环境 → 建 venv → 构建前端 → 后台起 → 开控制台
│   ├── stop-mac.sh                  SIGTERM → 等 10s → SIGKILL（含 pid 身份校验）
│   ├── install-launchagent.sh       生成 / --load / --unload LaunchAgent
│   └── tray_status.py               一次性状态、--watch、--tray（无 rumps 降级）、--json
├── win/
│   ├── start-win.ps1                一键启动：建 venv → 构建前端 → 后台起 → 打印扫码地址与令牌
│   ├── stop-win.ps1                 优雅停止 → 超时改 taskkill /T /F（含 pid 身份校验）
│   ├── tray-status.py               纯标准库状态查看，与 mac/tray_status.py 输出对齐
│   └── e2e-check.ps1                真 uvicorn 进程上的 8 步端到端自检
└── LICENSE / NOTICE                 Apache-2.0 与来源、许可范围说明
```

## 快速开始

### 方式一：macOS 一键启动

```bash
cd /Users/<user>/Documents/JarvisDesktop
./mac/start-mac.sh
```

脚本按序做四件事，任一步失败即打印原因退出：校验 `python3 ≥ 3.9`（`JARVIS_DESKTOP_PYTHON` 可换解释器）→ 首次建 `daemon/.venv` 并装依赖 → `web/dist` 缺失或带 `--rebuild` 时 `npm install && npm run build`（无 npm 只警告不中断）→ `nohup` 后台起 `python -m app`，PID 写进 `~/.jarvis-desktop/daemon.pid`，轮询 `/api/v1/health` 最多 40 次，就绪后打印地址与令牌并打开浏览器。

```bash
./mac/start-mac.sh --port 17890     # 换端口
./mac/start-mac.sh --foreground     # 前台运行（调试 / LaunchAgent 用）
./mac/start-mac.sh --rebuild        # 强制重建前端
./mac/start-mac.sh --no-open        # 不自动开浏览器
./mac/stop-mac.sh                   # 停止：SIGTERM → 等 10s → SIGKILL
```

`stop-mac.sh` 先用 `ps -p <pid> -o command=` 确认该 PID 真是 `-m app`，不是就拒绝终止（防伪造 pid 文件），再退回按端口 `lsof` 找监听进程。

### 方式二：手动启动（任意 POSIX 平台）

```bash
# 守护进程
cd daemon && python3 -m venv .venv && .venv/bin/pip install -r requirements.txt
.venv/bin/python -m app

# 控制台（另开终端）
cd web && npm install && npm run build     # 产出 web/dist，由守护进程同源托管
```

### 访问与令牌

```bash
open http://127.0.0.1:7890                  # 控制台
cat ~/.jarvis-desktop/token                 # 令牌：首次启动自动生成，0600
curl -s http://127.0.0.1:7890/api/v1/health # 唯一免鉴权接口
```

浏览器首次打开要求输入令牌，随后存 `localStorage`，**不出现在 URL、Referer 或访问日志里**。SSE 同样用 `fetch` 读流而非 `EventSource`，正是为了把令牌留在请求头。

> 换端口或换 home：`JARVIS_DESKTOP_PORT=17890 JARVIS_DESKTOP_HOME=~/jarvis-test ./mac/start-mac.sh`。

### 方式三：Windows 一键启动（PowerShell 5.1+）

```powershell
# 第一次：建 venv、装依赖、构建前端、后台启动并打开浏览器
powershell -ExecutionPolicy Bypass -File .\win\start-win.ps1

powershell -ExecutionPolicy Bypass -File .\win\start-win.ps1 -Port 17890
powershell -ExecutionPolicy Bypass -File .\win\start-win.ps1 -Rebuild    # 强制重建前端
powershell -ExecutionPolicy Bypass -File .\win\start-win.ps1 -Foreground # 前台运行，Ctrl-C 停
powershell -ExecutionPolicy Bypass -File .\win\stop-win.ps1            # 停止
```

脚本从 `$PSScriptRoot` 推导布局，不写死任何绝对路径：独立仓库里布局根就是仓库根，在 `desktop/` 子目录形态里则是 `desktop\`。两边同一份脚本都能用。

Windows 与 POSIX 的差异集中在三层，其余代码完全共用：

| 关注点 | macOS / POSIX | Windows |
| --- | --- | --- |
| 平台标识 | `platform_name()` → `darwin` | → `win32`，`platform_label()` 给人类可读的 `Windows` |
| 进程组 | `start_new_session=True` + `os.killpg` | `CREATE_NEW_PROCESS_GROUP` + `taskkill /PID <pid> /T /F` |
| CLI 探测 | `PATH` + 可执行位 + shebang | `PATH` + `PATHEXT`（`.exe/.cmd/.bat/.ps1`）+ 每用户安装目录 |
| 子进程编码 | 继承 UTF-8 locale | 强制 `PYTHONIOENCODING=utf-8`、`PYTHONUTF8=1`、`PYTHONLEGACYWINDOWSSTDIO=0` |
| CC Switch 只读 URI | `file:///home/...?mode=ro` | `file:///C:/...?mode=ro`（盘符不能落进 scheme） |
| 默认监听 | 回环，跨设备走 SSH 隧道 | `0.0.0.0`（手机扫码需要），`-BindHost 127.0.0.1` 可收回 |

局域网绑定需要显式开启：配置里的 `listen_host` 只接受回环值，除非 `JARVIS_DESKTOP_ALLOW_LAN=1` —— `start-win.ps1` 会自己设好这个变量，手动 `python -m app` 时默认仍是回环。

**防火墙**：首次要在「以管理员身份运行的 PowerShell」放行端口（脚本会把命令打出来）：

```powershell
New-NetFirewallRule -DisplayName 'Jarvis Desktop 7890' -Direction Inbound -Protocol TCP -LocalPort 7890 -Action Allow
```

**手机扫码地址**：`start-win.ps1` 不自己猜 IP，它向已启动的守护进程要 `/api/v1/pairing/network-candidates`。这一步值得单说，因为它踩过一个真实的坑：Windows 上如果装了 Clash/TUN 这类虚拟网卡，UDP 默认路由探测和 `gethostname()` 解析**都会指向它**（典型的 `198.18.0.1`，RFC 2544 基准网段），而真实的 Wi-Fi 地址根本探测不到 —— 手机扫了也连不上。所以 `netinfo.py` 在 Windows 上额外枚举网卡（`ipconfig`），过滤掉 Hyper-V/vEthernet/Npcap 等虚拟适配器，再用 `classify()` 统一判废回环、链路本地、RFC 2544、组播与保留段。Tailscale 的 `100.64.0.0/10` 保留并单独标注，因为那是异地配对的正常路径。

端口、令牌与 home 都在 `%USERPROFILE%\.jarvis-desktop\`，不写进仓库：

```powershell
Get-Content $env:USERPROFILE\.jarvis-desktop\token
Invoke-RestMethod http://127.0.0.1:7890/api/v1/health
```

JSON 响应带 `application/json; charset=utf-8`。这不是可选的礼仪：Windows PowerShell 5.1 的 `Invoke-RestMethod` 在没有 `charset` 时会按 OEM 代码页解码，中文全变乱码，
而它正是脚本自带的健康检查方式。

## 开机自启与状态查看

```bash
./mac/install-launchagent.sh            # 默认只生成 plist，不动系统状态
./mac/install-launchagent.sh --load     # 真正注册为登录项（可 --unload 回退）
./mac/install-launchagent.sh --unload   # 卸载并删除 plist
```

默认只写文件是刻意的：无人值守环境里静默改用户的登录项不是脚本该干的事。plist 中 `RunAtLoad` 为真、`KeepAlive.SuccessfulExit` 为假（异常退出才拉起），内容是本机绝对路径，因此**不能提交到任何仓库**；日志写 `~/.jarvis-desktop/launchagent.{out,err}.log`。

状态查看是纯标准库，只读本地文件与回环 HTTP，永不打印令牌：

```bash
python3 mac/tray_status.py              # 进程 / 端口 / 设备名 / JME / CC Switch / 可用 App / 今日预算
python3 mac/tray_status.py --watch 3    # 每 3 秒原地刷新
python3 mac/tray_status.py --json       # 给脚本消费
python3 mac/tray_status.py --tray       # 菜单栏图标（需 pip install rumps）
```

未装 `rumps` 时 `--tray` **降级为命令行输出**并正常退出（码 0）。pid 文件可能陈旧，所以当 HTTP 探测到进程活着而 pid 已失效时，以回环接口为准显示「运行中」。

Windows 侧没有 LaunchAgent / 菜单栏，但状态查看等价：

```powershell
python win\tray-status.py            # 一次性：进程 / 端口 / 设备名 / JME / CC Switch / 可用 App
python win\tray-status.py --watch    # 每 3 秒原地刷新
python win\tray-status.py --json     # 给脚本消费
python win\tray-status.py --open     # 打开控制台
```

它只用标准库，能在系统 Python、venv 或裸 `py -3` 下跑，且与 macOS 那份一样**从不打印令牌**。开机自启在 Windows 上故意没有脚本：静默改登录项不是启动脚本该干的事。需要时自己用「任务计划程序」指向 `start-win.ps1 -NoOpen` 即可。

## 四大模块

### 1. 电脑桥接（Bridge）

- 探测：一次返回 5 类适配器的 `path`/`version`/`status`；`generic_cli` 无白名单时是 `disabled` 而非报错，`?refresh=true` 强制重探。
- 派单校验：`workspace_id` 须在白名单，`prompt` 非空、≤20000 字符、不含 NUL，`agent` 匹配 `^[a-z][a-z0-9_]{0,31}$`，`adapter_options` ≤8 项，`timeout_seconds` 夹紧到 5..86400（默认 1800）。
- 事件类型 `status`/`stdout`/`stderr`/`progress`/`approval_required`/`exit`/`heartbeat`/`gap`；输出剥 ANSI 与控制字符、单行裁到 4000 字符，防日志注入。
- 审批：`decision: approve|reject`，`approval_id` 一次性且常量时间比对；`reject` 直接终态 `cancelled`，进程从未创建。
- 取消、超时、服务关闭三条路径共用同一 `killpg`；`shutdown()` 把活跃任务标成 `cancelled/shutdown`，不留僵尸。

### 2. 记忆后台（Memory）

- 代理 JME 真实路由：列表 → `GET /api/v1/memories`（`page/page_size`）；带 `q` → `/api/v1/memories/search`；`offset` 换算成页码。
- 六种 `memory_type`：`PROFILE`/`SEMANTIC`/`EPISODIC`/`PROJECT`/`WORKING`/`REFLECTION`，其它值 400。
- 写入校验：`content` 非空且 ≤100000 字符，`importance` 0..10，`confidence` 0..1，`summary` ≤5000 字符。
- 删除受遗忘审批约束：必须带 `forget_request_id` + `confirmation_token`，否则 JME 的 `403 forget_approval_required` **原样透出**，不会假装删成功。
- 降级：不可达时读取 200 + `connected:false`，写入返回 503 `jme_unreachable`（写入无法假装成功）。
- 审计只记 `memory_id`、字段名、`content_length` 与 `content_fingerprint`（SHA-256 前 16 位），没有正文。

### 3. 成本管控（Cost）

- 汇总：`days` 夹紧 1..365（默认 30），返回 `totals`/`daily_trend`/`by_app`/`by_provider`/`by_model`，费用同时给 USD 与按汇率折算的 CNY。
- 只读：`file:<path>?mode=ro` 打开，锁失败退化到 `mode=ro&immutable=1`；`assert_sql_safe()` 拒绝任何提到 `settings_config` 的 SQL。
- 精度：列是文本十进制串，全程 `Decimal` 累加，最后才 `float()` 输出，避免浮点吃掉「分」。
- 预算：`daily_ratio`/`monthly_ratio` 取大者判 `ok`/`warn`(≥0.8)/`exceeded`(≥1.0)，预算与汇率可在控制台改（落 `/settings`）。
- 明细读 `proxy_request_logs`，可按 `app_type`/`provider_id` 过滤，`limit` 夹紧 1..100，时间戳统一 ISO-8601；库或表不存在时返回 `available:false` + 原因，页面提示「安装/启动 CC Switch 后刷新」。

### 4. 模型管理（Models）

- 首次运行播种 4 个**无密钥**模板：Anthropic、OpenAI、DeepSeek、Ollama(local)。
- 密钥两形态：`api_key` 直写则 Fernet 加密存 `api_key_enc`；或只填 `api_key_env`（如 `OPENAI_API_KEY`）让 Key 完全不落盘。两者对外都只有 `has_api_key` 与 `api_key_masked`。
- 模型元数据：`model_id`、`display_name`、输入/输出/缓存读每百万 token 单价、`context_window`、`reasoning_efforts`（`minimal/low/medium/high/xhigh`）、`tags`；单 Provider 上限 500 个。
- 删除保护：Provider 下仍有模型时必须 `?cascade=true`，否则 409 `provider_in_use` 并告知会级联删多少个。
- 导出：`/models/export-client-config` 返回 `schema: jarvis.models.client.v1` 与 `secret_policy: no_plaintext_keys`，可安全交给手机或 Linux 中枢。

## API 一览

统一前缀 `/api/v1`。**除 `GET /api/v1/health` 外，所有接口都需要 `Authorization: Bearer <token>`**（也接受 `X-Api-Token` 头或裸 token 的 curl 便利用法）。错误形状固定为 `{"error": {"code": "workspace_busy", "message": "该工作区已有运行中的任务（…）"}}`。参数校验失败 `400 invalid_request`（附 `detail`，最多 8 条），未鉴权 `401 unauthorized`，内部异常 `500 internal_error`（不回显 traceback，里面可能有令牌）。控制台本身也是这套 API 的消费者：`web/src/api/client.ts` 的每个方法都能在下表找到对应行，没有隐藏端点。

| 方法 | 路径 | 说明 |
| --- | --- | --- |
| GET | `/health` | 免鉴权。版本、`node_id`、`device_name`、`jme_connected`、`cc_switch_available`、`detected_apps`、监听地址 |
| GET | `/settings` | 读取配置；JME 令牌只回脱敏值 |
| PUT | `/settings` | 局部更新；工作区须绝对路径（≤64 项），`jme_token` 传空即清除 |
| GET | `/pairing/network-candidates` | 手机可达的 IPv4 候选，带 `kind`（`lan`/`tailscale`/`other`）与唯一 `recommended` |
| POST | `/pairing/qr` | 生成 180 秒一次性码与本地渲染的 SVG 二维码；`host_ip` 必填，服务勾选至少一项 |
| GET | `/pairing/status/{pair_id}` | 查询会话状态（`pending`/`claimed`/`expired`/`cancelled`） |
| DELETE | `/pairing/session/{pair_id}` | 作废进行中的配对会话 |
| POST | `/pairing/claim` | **免 bearer**（码即凭证）。核销后返回服务清单，同码重放回 `410` |
| GET | `/bridge/apps` | 适配器探测；`?refresh=true` 跳过 30 秒缓存 |
| GET | `/bridge/workspaces` | 白名单工作区；含 `status`、`locked`、`locked_by`、`git.branch`、`git.dirty_count` |
| POST | `/bridge/runs` | 派单，返回 `202`；高危或显式要求时状态为 `awaiting_approval` |
| GET | `/bridge/runs` | 运行列表，`?limit=` 夹紧 1..200（默认 50） |
| GET | `/bridge/runs/{run_id}` | 单次详情，含最近 200 条事件 |
| GET | `/bridge/runs/{run_id}/events` | SSE 流；`Last-Event-ID` 头或 `last_event_id` 参数续传 |
| POST | `/bridge/runs/{run_id}/approve` | 审批；body `{approval_id, decision: approve\|reject, reason?}` |
| POST | `/bridge/runs/{run_id}/cancel` | 取消；按进程组 killpg，最多等 5 秒后返回真实终态 |
| GET | `/memory/status` | JME 连通性、上游版本/数据库、记忆总数；不可达时 `connected:false` |
| GET | `/memory/items` | 列表/检索；`q`（≤500 字符）、`limit`（1..100）、`offset`、`memory_type`、`status` |
| GET | `/memory/items/{memory_id}` | 单条记忆；写一条 `memory.read` 审计 |
| POST | `/memory/items` | 新增；`content` 必填，可选 `summary/importance/confidence/metadata` |
| PATCH | `/memory/items/{memory_id}` | 局部更新；无可更新字段时 400 |
| DELETE | `/memory/items/{memory_id}` | 删除；需 `forget_request_id` + `confirmation_token`，否则上游 403 原样透出 |
| GET | `/cost/summary` | 成本汇总；`?days=` 夹紧 1..365（默认 30） |
| GET | `/cost/logs` | 明细；`?limit=`（1..100）、`?app_type=`、`?provider_id=` |
| GET | `/cost/sync-payload` | 幂等增量载荷；`?since_ts=` 游标，单页最多 500 条 |
| GET | `/models` | Provider 列表（内嵌模型）；只含 `has_api_key` 与脱敏尾号 |
| GET | `/models/export-client-config` | 无密钥目录快照，供手机 / Linux 中枢消费 |
| POST | `/models/providers` | 新建 Provider；`id` 重复 409 |
| PUT | `/models/providers/{provider_id}` | 更新 Provider；可轮换或清空 `api_key` |
| DELETE | `/models/providers/{provider_id}` | 删除；`?cascade=true` 才允许级联删模型 |
| POST | `/models/items` | 新建模型行；`provider_id` 必须存在 |
| PUT | `/models/items/{model_row_id}` | 更新模型行；可改归属 Provider |
| DELETE | `/models/items/{model_row_id}` | 删除模型行 |

```bash
TOKEN=$(cat ~/.jarvis-desktop/token)

# 派单（低危任务会立刻开跑；高危则停在 awaiting_approval）
curl -s -X POST http://127.0.0.1:7890/api/v1/bridge/runs \
  -H "Authorization: Bearer $TOKEN" -H "Content-Type: application/json" \
  -d '{"workspace_id":"my-repo","prompt":"跑一遍单元测试并总结失败原因","agent":"opencode"}'

# 跟随事件流（断线后带上次的 Last-Event-ID 续传）
curl -N http://127.0.0.1:7890/api/v1/bridge/runs/<run_id>/events \
  -H "Authorization: Bearer $TOKEN" -H "Last-Event-ID: 0"
```

## 安全与隐私边界

本项目的本地状态只有一处：`~/.jarvis-desktop/`（`JARVIS_DESKTOP_HOME` 可改）。目录 `0700`、文件 `0600`，写入走 `mkstemp` + `fsync` + `os.replace` 原子替换，失败不留半截文件。

| 文件 | 内容 |
| --- | --- |
| `config.json` | 设备名、端口、JME 地址、预算/汇率、工作区白名单；JME 令牌为密文 |
| `token` | 控制台/API 的 bearer 令牌 |
| `secret.key` | Fernet 对称密钥（32 字节随机） |
| `models.json` | Provider/模型目录；`api_key` 为密文 |
| `audit.jsonl` | 审计流水（超 8MB 轮转为 `.jsonl.1`） |
| `daemon.log` / `daemon.pid` | 运行日志与进程号 |

- **只监听回环**（除非显式开局域网）：`listen_host` 默认值与白名单均为 `127.0.0.1`/`localhost`/`::1`；`0.0.0.0` 仅当 `JARVIS_DESKTOP_ALLOW_LAN=1` 时被接受（`start-win.ps1` 会设），其余值在 `sanitized()` 里夹回回环。手机扫码也因此是一件需要你主动开的动作，而不是默认暴露。
- **密钥不落明文**：`cryptography` 可用时是 Fernet（AES-128-CBC + HMAC-SHA256），不可用时**显式降级**为 `plain:v0:` 前缀并告警，不伪装成已加密；接口只回 `has_api_key` 与 `sk-...a1b2` 形态的脱敏尾号（长度 ≤8 时整串打星）。
- **非 ASCII 令牌返回 401 而非 500**：`hmac.compare_digest` 遇到非 ASCII `str` 会抛 `TypeError`，所以先在 UTF-8 bytes 上比较，并用 total function 包住。
- **CC Switch 只读且不碰密钥列**：只 SELECT `id/name/app_type/cost_multiplier/enabled`，`settings_config` 被 `assert_sql_safe()` 列为禁用片段；记忆操作全走 JME HTTP API，本仓库不写 JME 数据库、不引入其 schema 迁移。
- **日志与响应都脱敏**：`sk-*`、`AIza*`、`ghp_*`、GitHub PAT、Slack token、PEM 私钥替换为 `[REDACTED]`；未捕获异常只回「服务内部错误」，因为 traceback 里可能有令牌。

## 测试与验证

```bash
cd daemon
.venv/bin/pip install -r requirements.txt          # 已含 pytest / httpx
.venv/bin/python -m pytest -q                      # 全量 126 个用例
.venv/bin/python -m pytest tests/test_bridge.py -q  # 只跑桥接引擎
```

**用例数量：126 个**（`daemon/tests/` 下 8 个文件）。全部用 `tmp_path` 作为 home，配合假 CLI 脚本与 `httpx.MockTransport` 拦截 JME，**不触碰真实 `~/.jarvis-desktop`、真实 JME、真实 CC Switch 库**。

用例分布：`test_pairing.py` 30 · `test_win_compat.py` 21 · `test_bridge.py` 18 · `test_api.py` 12 · `test_models.py` 12 · `test_cc_switch.py` 9 · `test_jme_proxy.py` 9 · `test_security.py` 9。

Windows 上另有真进程端到端自检（不靠 TestClient，真起 uvicorn）：

```powershell
powershell -ExecutionPolicy Bypass -File .\win\e2e-check.ps1
```

八步：`/health` 报 `win32` → 地址候选 → 生成二维码（需 bearer）→ 免 bearer claim → 同码重放得 `410` → 审计文件不含码与令牌 → 真跑一条只读命令 → 取消一个派生孙进程的慢任务（验证整棵进程树被杀）。它用一次性 home 与固定端口 `17890`，结束时会确认守护进程已停、端口已释放。

覆盖那几个「不测就会出事」的点：

- **PB-1 伪造退出**：子进程往 stdout 打满伪造的 `{"type":"bridge.exit","exit_code":0}`，断言仍以真实退出码结束、写锁未释放、`/cancel` 仍有效。
- **写锁 409**：同工作区第二个任务立即 `workspace_busy`，第一个结束后可再次派单。
- **审批状态机**：`awaiting_approval` 时没有任何进程被创建；`approve` 后才起进程；`reject` 终态 `cancelled` 且不发信号（无进程）；`approval_id` 不可重放。
- **SSE 续传**：消费若干帧后断开，带 `Last-Event-ID` 重连，帧序号严格递增无重复；缓冲滚出窗口时收到 `gap`。
- **killpg**：取消一个派生了孙进程的脚本，断言整组进程消失而不只是直接子进程。
- **Decimal 金额 / 脱敏 / 文件权限**：用会让 float 掉分的数值断言汇总精确到最后一位；`/models`、`/settings` 响应与导出快照不含明文密钥；首次启动后目录 `0700`、`token`/`secret.key` `0600`。

## 与手机端 / Linux 中枢对接

守护进程有意做成「可被远程调用，但默认不可达」：只监听回环，跨机走隧道，鉴权仍是那一枚令牌。

**1. SSH 隧道（推荐，不改配置）**

```bash
ssh -N -L 7890:127.0.0.1:7890 <user>@<mac-host>
# 之后手机上的控制台/脚本照常访问 http://127.0.0.1:7890，令牌不变
curl -s http://127.0.0.1:7890/api/v1/health
```

不要把 `listen_host` 改成 `0.0.0.0` —— 接口没有 TLS，也没有限流。

**2. 成本增量上报（幂等）**

```bash
# 首次 since_ts=0；把返回的 next_since_ts 存下来，下次带回去
curl -s "http://127.0.0.1:7890/api/v1/cost/sync-payload?since_ts=0" \
  -H "Authorization: Bearer $TOKEN" > payload.json
```

幂等键是 `device_id + request_id`，中枢可直接 UPSERT；`next_since_ts` 是高水位，边界时间戳的行会重发而不是被跳过（宁可重复、不可丢失）。载荷带 `schema: jarvis.cost.sync.v1`、`has_more`、`record_count`，`target_hub_url` 取自配置里的 `linux_hub_url`。

**3. 模型目录同步（无密钥）**

```bash
curl -s http://127.0.0.1:7890/api/v1/models/export-client-config -H "Authorization: Bearer $TOKEN" > catalog.json
```

返回每个 Provider 的 `id/name/api_type/base_url/enabled/cost_multiplier/has_api_key` 与模型计价元数据，手机端可用它渲染选择器，**但永远拿不到 Key**。

**4. 指向远端 JME**（Mac 只是终端，记忆服务可跑在 Linux）

```bash
# 启动时用环境变量覆盖
JARVIS_DESKTOP_JME_BASE_URL=https://jme.internal:8443 ./mac/start-mac.sh

# 或写入配置（持久化到 config.json，JME 令牌 Fernet 加密）
curl -s -X PUT http://127.0.0.1:7890/api/v1/settings \
  -H "Authorization: Bearer $TOKEN" -H "Content-Type: application/json" \
  -d '{"jme_base_url":"https://jme.internal:8443","jme_token":"<jme-token>"}'
```

远端不可达时记忆页降级，桥接与成本不受影响 —— 三个模块之间没有硬依赖。

## 开发指南

### 环境变量

| 变量 | 默认 | 作用 |
| --- | --- | --- |
| `JARVIS_DESKTOP_HOME` | `~/.jarvis-desktop` | 状态目录；测试指向临时目录即可完全隔离 |
| `JARVIS_DESKTOP_PORT` | `7890` | 监听端口（写入配置，`--port` 优先） |
| `JARVIS_DESKTOP_TOKEN` | 自动生成 | 固定令牌便于脚本化；不设则首次启动随机生成并写入 `token` |
| `JARVIS_DESKTOP_JME_BASE_URL` | `http://127.0.0.1:8000` | JME 地址，启动时覆盖配置 |
| `JARVIS_DESKTOP_GENERIC_ALLOWLIST` | 空 | 逗号分隔的可执行文件白名单；为空则 `generic_cli` 为 `disabled` |
| `JARVIS_DESKTOP_LOG_LEVEL` | `info` | `critical/error/warning/info/debug`，非法值回落 `info`（同一份值同时喂给 `logging` 与 uvicorn） |
| `JARVIS_DESKTOP_PYTHON` | `python3` | 启动脚本使用的解释器 |

### 控制台开发

```bash
cd web && npm install
npm run dev        # Vite 5173，/api 代理到 127.0.0.1:7890，无 CORS 问题
npm run typecheck  # tsc --noEmit
npm run build      # 产出 web/dist，由守护进程同源托管
```

生产形态下前后端同源：`GET /` 返回 `dist/index.html`，`/assets/*` 是带哈希的静态资源，其余路径走 SPA 回退但 `api/*` 前缀一律 404 而不是回退成 HTML；`web/dist` 未构建时 `GET /` 返回 JSON 提示（`console: "not_built"` 与构建命令）。

**扩展一个新适配器**：继承 `BaseAdapter`，实现 `build_command(prompt, workspace, options) -> List[str]`，在 `adapters/registry.py` 的 `ADAPTER_CLASSES` 登记即可。三条硬规矩：**argv 绝不拼 shell**（列表，永不 `shell=True`）、**prompt 只占一个元素**、**不要自己判断退出码**（交给引擎的 `Popen.wait()`）。

## 已知边界

- **未安装的 CLI 就是 `missing`**：`codex`/`claude` 没装时状态为 `missing`，派单返回 `503 agent_unavailable`，不会尝试下载或代装。
- **模型管理只是目录与计价元数据**：不代理 LLM 请求、不发对话、不计费、不做路由；真正的调用在各 CLI 内部，费用由 CC Switch 记录。
- **记忆删除受 JME 遗忘审批约束**：没有审批凭据就删不掉，这是上游治理策略，本项目选择如实透出 403 而不是绕过。
- **审批门禁是「启动前拦截」**：按 prompt 文本判风险，不是运行期沙箱；已跑起来的进程做什么仍取决于那个 CLI。`require_approval` 只保证「进程在你点同意前不存在」。
- **探测依赖 PATH**：适配器用 `shutil.which`（Windows 上含 `PATHEXT`）找可执行文件，GUI 启动环境与终端不同，可能终端能跑、开机自启后 `missing`；此时用绝对路径的 `generic_cli` 白名单更稳。
- **平台支持不对称**：macOS 与 Windows 都实跑验证过（Windows 侧有 `test_win_compat.py` 21 项与真进程 E2E），Linux 桌面未单独验证；守护进程只用标准库与跨平台接口，没有 macOS 专有 API。
- **局域网绑定需显式开启**：`listen_host` 默认与白名单都是回环，只有 `JARVIS_DESKTOP_ALLOW_LAN=1` 时接受 `0.0.0.0`。手机扫码必须走局域网绑定或 Tailscale，这是刻意的手动步骤。
- **单机单进程、SSE 缓冲 2000 条**：写锁是进程内内存状态，重启即清空，无跨机分布式锁；超长任务的早期事件会被滚出窗口，重连时收到 `gap`，需重新拉一次运行详情。

## 路线图

- [x] Windows 适配层（进程组语义、权限位、启动脚本、扫码配对）
- [ ] 运行历史持久化（当前 `MAX_RUNS=200` 且只在内存，重启即失）
- [ ] `cost/sync-payload` 推送端：定时把增量 POST 到 `linux_hub_url`，而不只是提供拉取
- [ ] Tauri 2 套壳（协议层已就绪，`web/` 可直接复用）
- [ ] 审计流水查询接口（当前只有文件，没有 `/audit` 端点）

## 许可证

本项目以 **Apache-2.0** 发布，来自 [JarvisAI-public](https://github.com/2642086672/JarvisAI-public) 项目。完整条款见 [LICENSE](LICENSE)，来源与许可范围（含不在 Apache-2.0 覆盖范围内的名称、品牌与个人数据）见 [NOTICE](NOTICE)。

再发布时请保留 `LICENSE` 与 `NOTICE`；`NOTICE` 中列出的保留项目不在 Apache-2.0 授权范围内。
