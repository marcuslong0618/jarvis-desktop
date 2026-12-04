import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { ApiClient, getToken, setToken } from "./api/client";
import type { Health } from "./api/types";
import BridgePage from "./pages/BridgePage";
import CostPage from "./pages/CostPage";
import MemoryPage from "./pages/MemoryPage";
import ModelsPage from "./pages/ModelsPage";
import PairingPanel from "./components/PairingPanel";
import { AppContext, type ToastKind } from "./context";
import { Badge, Modal } from "./components/ui";

type PageKey = "bridge" | "memory" | "cost" | "models";

/** macOS / Windows share one console; the sidebar label follows the real daemon. */
const PLATFORM_LABEL: Record<string, string> = {
  win32: "Windows",
  darwin: "macOS",
  linux: "Linux",
};

const PAGES: { key: PageKey; label: string; icon: string; title: string; subtitle: string }[] = [
  {
    key: "bridge",
    label: "电脑桥接",
    icon: "⌘",
    title: "电脑桥接",
    subtitle: "探测本机 App、派发任务、实时日志、审批与写锁",
  },
  {
    key: "memory",
    label: "记忆后台",
    icon: "◈",
    title: "JME 记忆后台",
    subtitle: "检索、新增、编辑与清理长期记忆",
  },
  {
    key: "cost",
    label: "成本管控",
    icon: "◎",
    title: "成本管控",
    subtitle: "CC Switch 用量汇总、预算红线与明细",
  },
  {
    key: "models",
    label: "模型管理",
    icon: "◇",
    title: "模型管理",
    subtitle: "Provider 与模型增删改，Key 加密脱敏",
  },
];

interface Toast {
  id: number;
  kind: ToastKind;
  message: string;
}

export default function App() {
  const [tokenReady, setTokenReady] = useState<boolean>(() => Boolean(getToken()));
  const [tokenInput, setTokenInput] = useState("");
  const [authError, setAuthError] = useState<string | null>(null);
  const [page, setPage] = useState<PageKey>("bridge");
  const [health, setHealth] = useState<Health | null>(null);
  const [toasts, setToasts] = useState<Toast[]>([]);
  const [pairingOpen, setPairingOpen] = useState(false);
  const toastSeq = useRef(0);

  const notify = useCallback((kind: ToastKind, message: string) => {
    const id = ++toastSeq.current;
    setToasts((current) => [...current, { id, kind, message }]);
    window.setTimeout(() => {
      setToasts((current) => current.filter((toast) => toast.id !== id));
    }, kind === "error" ? 6500 : 3200);
  }, []);

  const signOut = useCallback(() => {
    setToken(null);
    setTokenReady(false);
    setHealth(null);
  }, []);

  const client = useMemo(
    () =>
      new ApiClient(() => {
        setAuthError("令牌无效或已失效，请重新输入");
        setToken(null);
        setTokenReady(false);
      }),
    [],
  );

  const refreshHealth = useCallback(() => {
    if (!getToken()) return;
    client
      .health()
      .then((value) => setHealth(value))
      .catch(() => setHealth(null));
  }, [client]);

  useEffect(() => {
    if (!tokenReady) return;
    refreshHealth();
    const timer = window.setInterval(refreshHealth, 15000);
    return () => window.clearInterval(timer);
  }, [tokenReady, refreshHealth]);

  const submitToken = useCallback(
    (event: React.FormEvent) => {
      event.preventDefault();
      const trimmed = tokenInput.trim();
      if (!trimmed) {
        setAuthError("请粘贴守护进程令牌");
        return;
      }
      setToken(trimmed);
      setAuthError(null);
      setTokenReady(true);
      setTokenInput("");
    },
    [tokenInput],
  );

  const contextValue = useMemo(
    () => ({ client, health, refreshHealth, notify, signOut }),
    [client, health, refreshHealth, notify, signOut],
  );

  if (!tokenReady) {
    return (
      <div className="gate">
        <form className="gate-card" onSubmit={submitToken}>
          <div className="row" style={{ gap: 10 }}>
            <div className="brand-mark">J</div>
            <div>
              <h1>Jarvis Desktop</h1>
              <p>本机控制台 · 仅监听回环地址</p>
            </div>
          </div>
          <p>
            控制台需要守护进程的 Bearer 令牌。令牌保存在{" "}
            <code className="inline">~/.jarvis-desktop/token</code>，可用{" "}
            <code className="inline">cat ~/.jarvis-desktop/token</code> 查看。
          </p>
          <div className="field">
            <label htmlFor="token-input">访问令牌</label>
            <input
              id="token-input"
              type="password"
              autoComplete="off"
              spellCheck={false}
              placeholder="粘贴令牌后回车"
              value={tokenInput}
              onChange={(event) => setTokenInput(event.target.value)}
            />
          </div>
          {authError && <div className="banner banner-error">{authError}</div>}
          <button className="btn btn-primary" type="submit">
            进入控制台
          </button>
          <p className="help">
            令牌只保存在浏览器 localStorage 中，不会出现在 URL、访问日志或 Referer 里。
          </p>
        </form>
      </div>
    );
  }

  const active = PAGES.find((item) => item.key === page) ?? PAGES[0];

  return (
    <AppContext.Provider value={contextValue}>
      <div className="shell">
        <aside className="sidebar">
          <div className="brand">
            <div className="brand-mark">J</div>
            <div className="brand-text">
              <strong>Jarvis Desktop</strong>
              <span>V1 · {PLATFORM_LABEL[health?.platform ?? ""] ?? "桌面端"}</span>
            </div>
          </div>
          {PAGES.map((item) => (
            <button
              key={item.key}
              className="nav-item"
              aria-current={item.key === page ? "page" : undefined}
              onClick={() => setPage(item.key)}
            >
              <span className="nav-icon" aria-hidden="true">
                {item.icon}
              </span>
              {item.label}
            </button>
          ))}
          <div className="sidebar-footer">
            <button className="btn btn-sm" onClick={() => setPairingOpen(true)}>
              手机扫码配对
            </button>
            <span className="mono">{health?.device_name ?? "未连接"}</span>
            <span className="mono">{health?.node_id?.slice(0, 12) ?? "—"}</span>
            <button className="btn btn-ghost btn-sm" style={{ padding: 0 }} onClick={signOut}>
              退出登录
            </button>
          </div>
        </aside>

        <main className="main">
          <div className="topbar">
            <div>
              <h1>{active.title}</h1>
              <p>{active.subtitle}</p>
            </div>
            <div className="topbar-right">
              <button className="btn btn-sm" onClick={() => setPairingOpen(true)} title="生成 180 秒一次性二维码">
                <span aria-hidden="true">▣</span> 扫码配对
              </button>
              <Badge kind={health ? "ok" : "danger"} dot>
                {health ? `守护进程 v${health.version}` : "守护进程离线"}
              </Badge>
              <Badge kind={health?.jme_connected ? "ok" : "neutral"} dot>
                JME {health?.jme_connected ? "已连接" : "未连接"}
              </Badge>
              <Badge kind={health?.cc_switch_available ? "ok" : "neutral"} dot>
                CC Switch {health?.cc_switch_available ? "可用" : "缺失"}
              </Badge>
              <button className="btn btn-ghost btn-sm" onClick={refreshHealth} title="刷新健康状态">
                刷新
              </button>
            </div>
          </div>

          {page === "bridge" && <BridgePage />}
          {page === "memory" && <MemoryPage />}
          {page === "cost" && <CostPage />}
          {page === "models" && <ModelsPage />}
        </main>
      </div>

      <div className="toasts">
        {toasts.map((toast) => (
          <div key={toast.id} className={`toast toast-${toast.kind}`}>
            {toast.message}
          </div>
        ))}
      </div>

      {pairingOpen && (
        <Modal title="手机扫码配对" onClose={() => setPairingOpen(false)}>
          <PairingPanel onClose={() => setPairingOpen(false)} />
        </Modal>
      )}
    </AppContext.Provider>
  );
}
