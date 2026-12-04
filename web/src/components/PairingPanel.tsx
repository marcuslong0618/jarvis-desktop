/**
 * Desktop-side QR pairing centre (`DESKTOP-WIN-QR-V1` §1.2).
 *
 * Flow: pick the address the phone can reach → tick which services to hand over →
 * the daemon mints a 180 s one-shot code and an **inline, locally rendered** SVG
 * QR → the console counts down and polls for "claimed".
 *
 * Two rules drive the implementation:
 *
 * 1. The QR never carries a long-lived token. The markup rendered here is the
 *    `qr_svg` string the daemon produced with `segno`, and it is inserted with
 *    `dangerouslySetInnerHTML` — safe only because `render_qr_svg` emits pure
 *    inline `<path>` geometry with no `<image>`, no `xlink:href` and no `<script>`
 *    (a test asserts exactly that). No third-party QR image API is ever called,
 *    so the LAN address never leaves the machine.
 * 2. The countdown is cosmetic. Expiry, single use and lockout are enforced by the
 *    daemon on claim; the console only stops *offering* the code so the operator
 *    is not misled into scanning a dead QR.
 */
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import type { NetworkCandidate, PairingQr, PairingStatus } from "../api/types";
import { useApp } from "../context";
import { Badge, Banner, Field, Spinner } from "../components/ui";
import { useAsync } from "../hooks";

const PLATFORM_LABEL: Record<string, string> = {
  win32: "Windows",
  darwin: "macOS",
  linux: "Linux",
};

const KIND_LABEL: Record<string, string> = {
  lan: "局域网",
  tailscale: "Tailscale",
  other: "其他网络",
};

/** 180 s is the contract default; the daemon clamps anything the console sends. */
const DEFAULT_TTL = 180;

type Phase = "idle" | "minting" | "waiting" | "claimed" | "expired" | "locked" | "error";

interface Created {
  qr: PairingQr;
}

export default function PairingPanel(props: { onClose?: () => void }) {
  const { client, health, notify } = useApp();
  const candidates = useAsync(() => client.networkCandidates(), [], {});

  const [hostIp, setHostIp] = useState("");
  const [manualIp, setManualIp] = useState("");
  const [includeJme, setIncludeJme] = useState(true);
  const [includeJkg, setIncludeJkg] = useState(true);
  const [includeBridge, setIncludeBridge] = useState(true);
  const [jmeUrl, setJmeUrl] = useState("");
  const [jkgUrl, setJkgUrl] = useState("");

  const [phase, setPhase] = useState<Phase>("idle");
  const [created, setCreated] = useState<Created | null>(null);
  const [remaining, setRemaining] = useState(0);
  const [claimedBy, setClaimedBy] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [lockedSeconds, setLockedSeconds] = useState(0);
  const [copied, setCopied] = useState(false);

  const candidateList: NetworkCandidate[] = candidates.data?.candidates ?? [];
  const platform = candidates.data?.platform ?? health?.platform ?? "";
  const lanEnabled = candidates.data?.lan_enabled ?? false;

  // Preselect the recommended address exactly once; never fight the operator.
  const autoPicked = useRef(false);
  useEffect(() => {
    if (autoPicked.current || hostIp) return;
    const recommended = candidateList.find((item) => item.recommended) ?? candidateList[0];
    if (recommended) {
      autoPicked.current = true;
      setHostIp(recommended.ip);
    }
  }, [candidateList, hostIp]);

  // Seed the service URLs from what the daemon already knows.
  useEffect(() => {
    if (!jmeUrl) setJmeUrl(health?.listen ? "" : "");
  }, [health, jmeUrl]);

  const selectedIp = (manualIp.trim() || hostIp).trim();
  const canMint = Boolean(selectedIp) && (includeJme || includeJkg || includeBridge) && phase !== "minting";

  // --------------------------------------------------------------- countdown
  // One interval for the whole lifetime: it re-computes from `expires_at` so a
  // backgrounded tab cannot drift past the real deadline.
  useEffect(() => {
    if (!created) return;
    const deadline = new Date(created.qr.expires_at).getTime();
    const tick = () => {
      const left = Math.max(0, Math.round((deadline - Date.now()) / 1000));
      setRemaining(left);
      setPhase((current) => {
        if (current !== "waiting") return current;
        return left > 0 ? current : "expired";
      });
    };
    tick();
    const timer = window.setInterval(tick, 1000);
    return () => window.clearInterval(timer);
  }, [created]);

  // ------------------------------------------------------------ status poll
  // 2 s is frequent enough to feel instant and light enough for a 180 s window.
  useEffect(() => {
    if (!created || phase !== "waiting") return;
    const pairId = created.qr.pair_id;
    let cancelled = false;
    const poll = async () => {
      try {
        const status: PairingStatus = await client.pairingStatus(pairId);
        if (cancelled) return;
        if (status.status === "claimed") {
          setClaimedBy(status.claimed_by ?? "手机");
          setPhase("claimed");
        } else if (status.status === "expired") {
          setPhase("expired");
        } else if (status.status === "locked") {
          setLockedSeconds(status.locked_seconds ?? 0);
          setPhase("locked");
        }
        if (typeof status.locked_seconds === "number") setLockedSeconds(status.locked_seconds);
      } catch (err) {
        // A 404 means the session was cancelled/expired server-side; nothing to poll.
        if (!cancelled) setError((err as Error).message);
      }
    };
    const timer = window.setInterval(() => void poll(), 2000);
    return () => {
      cancelled = true;
      window.clearInterval(timer);
    };
  }, [client, created, phase]);

  const cancelExisting = useCallback(
    async (pairId: string) => {
      try {
        await client.cancelPairing(pairId);
      } catch {
        /* already gone: cancel is best effort */
      }
    },
    [client],
  );

  const mint = useCallback(async () => {
    if (!selectedIp) {
      notify("error", "请选择一个手机可访问的地址");
      return;
    }
    if (!includeJme && !includeJkg && !includeBridge) {
      notify("error", "至少要勾选一项要同步的服务");
      return;
    }
    setPhase("minting");
    setError(null);
    setClaimedBy(null);
    setCopied(false);
    if (created) await cancelExisting(created.qr.pair_id);
    try {
      const qr = await client.createPairingQr({
        host_ip: selectedIp,
        include_jme: includeJme,
        include_jkg: includeJkg,
        include_bridge: includeBridge,
        jme_url: includeJme ? jmeUrl.trim() || undefined : undefined,
        jkg_url: includeJkg ? jkgUrl.trim() || undefined : undefined,
        ttl_seconds: DEFAULT_TTL,
      });
      setCreated({ qr });
      setRemaining(qr.expires_in ?? DEFAULT_TTL);
      setPhase("waiting");
    } catch (err) {
      setPhase("error");
      setError((err as Error).message);
      notify("error", `生成配对码失败：${(err as Error).message}`);
    }
  }, [
    cancelExisting,
    client,
    created,
    includeBridge,
    includeJme,
    includeJkg,
    jmeUrl,
    jkgUrl,
    notify,
    selectedIp,
  ]);

  const reset = useCallback(async () => {
    if (created) await cancelExisting(created.qr.pair_id);
    setCreated(null);
    setPhase("idle");
    setRemaining(0);
    setClaimedBy(null);
    setError(null);
  }, [cancelExisting, created]);

  const copyUri = useCallback(async () => {
    const uri = created?.qr.pair_uri;
    if (!uri) return;
    try {
      await navigator.clipboard.writeText(uri);
      setCopied(true);
      window.setTimeout(() => setCopied(false), 2200);
    } catch {
      notify("error", "浏览器拒绝了剪贴板访问，请手动选中链接复制");
    }
  }, [created, notify]);

  const progress = useMemo(() => {
    const total = created?.qr.ttl_seconds || DEFAULT_TTL;
    return Math.max(0, Math.min(100, (remaining / total) * 100));
  }, [created, remaining]);

  const platformText = PLATFORM_LABEL[platform] ?? platform;

  return (
    <div className="stack">
      <Banner kind={lanEnabled ? "info" : "warn"}>
        {lanEnabled ? (
          <>
            手机需要与本机处于同一 Wi-Fi（或同一 Tailscale 网络）。二维码只含
            <strong> 180 秒一次性配对码</strong>，不含任何长期令牌。
          </>
        ) : (
          <>
            守护进程当前只监听回环地址，手机无法直连。请用{" "}
            <code className="inline">start-win.ps1</code> 启动（默认监听{" "}
            <code className="inline">0.0.0.0</code>），或改用 Tailscale 后重启。
          </>
        )}
      </Banner>

      <div className="pair-grid">
        <div className="stack">
          <Field
            label="手机可访问的地址"
            hint={
              candidates.data
                ? `${candidates.data.hint}${platformText ? `（本机平台：${platformText}）` : ""}`
                : undefined
            }
          >
            {candidates.loading && !candidates.data ? (
              <Spinner label="探测网络地址…" />
            ) : (
              <select
                value={hostIp}
                onChange={(event) => {
                  setHostIp(event.target.value);
                  setManualIp("");
                }}
                aria-label="网络地址"
              >
                {candidateList.length === 0 && <option value="">未探测到可用地址</option>}
                {candidateList.map((item) => (
                  <option key={item.ip} value={item.ip}>
                    {item.ip} · {KIND_LABEL[item.kind] ?? item.kind}
                    {item.recommended ? " · 推荐" : ""}
                  </option>
                ))}
              </select>
            )}
            <input
              type="text"
              placeholder="或手动填写 IPv4（如 192.168.1.23）"
              value={manualIp}
              onChange={(event) => setManualIp(event.target.value)}
              spellCheck={false}
              autoComplete="off"
            />
          </Field>

          <div className="field">
            <label>同步哪些服务</label>
            <label className="checkbox">
              <input type="checkbox" checked={includeJme} onChange={(e) => setIncludeJme(e.target.checked)} />
              JME 记忆后台（含 JKG 记忆库）
            </label>
            <label className="checkbox">
              <input type="checkbox" checked={includeJkg} onChange={(e) => setIncludeJkg(e.target.checked)} />
              JKG 知识图谱
            </label>
            <label className="checkbox">
              <input type="checkbox" checked={includeBridge} onChange={(e) => setIncludeBridge(e.target.checked)} />
              电脑工作台（Bridge 令牌）
            </label>
          </div>

          {includeJme && (
            <Field label="JME 地址（可留空）" hint="留空则使用守护进程当前配置；回环地址会自动替换为上面选的 IP">
              <input
                type="url"
                placeholder="http://192.168.1.23:8000"
                value={jmeUrl}
                onChange={(event) => setJmeUrl(event.target.value)}
                spellCheck={false}
              />
            </Field>
          )}
          {includeJkg && (
            <Field label="JKG 地址（可留空）" hint="留空则继承 JME 地址">
              <input
                type="url"
                placeholder="http://192.168.1.23:8000"
                value={jkgUrl}
                onChange={(event) => setJkgUrl(event.target.value)}
                spellCheck={false}
              />
            </Field>
          )}

          <div className="row">
            <button className="btn btn-primary" onClick={() => void mint()} disabled={!canMint}>
              {phase === "minting" ? "生成中…" : created ? "重新生成二维码" : "生成配对二维码"}
            </button>
            {created && (
              <button className="btn btn-ghost" onClick={() => void reset()}>
                关闭配对
              </button>
            )}
            {props.onClose && (
              <button className="btn btn-ghost" onClick={props.onClose}>
                返回
              </button>
            )}
          </div>

          {error && <Banner kind="error">{error}</Banner>}
        </div>

        <div className="pair-qr">
          {!created && phase !== "minting" && (
            <div className="empty">
              生成后这里会出现二维码。
              <br />
              手机扫码 → 自动写入地址与令牌 → 设置同步完成。
            </div>
          )}

          {created && (
            <>
              <div
                className="pair-qr-image"
                // Safe: `render_qr_svg` emits inline <path> geometry only — no
                // <image>, no xlink:href, no <script>, no external URL.
                dangerouslySetInnerHTML={{ __html: created.qr.qr_svg }}
                aria-label="配对二维码"
                role="img"
              />

              <div className="row" style={{ justifyContent: "center" }}>
                {phase === "waiting" && (
                  <Badge kind={remaining > 30 ? "accent" : "warn"} dot>
                    剩余 {remaining}s
                  </Badge>
                )}
                {phase === "claimed" && <Badge kind="ok" dot>已配对 · {claimedBy}</Badge>}
                {phase === "expired" && <Badge kind="warn" dot>已过期</Badge>}
                {phase === "locked" && <Badge kind="danger" dot>已锁定 {lockedSeconds}s</Badge>}
              </div>

              <div className={`progress ${phase === "expired" || phase === "locked" ? "progress-over" : ""}`}>
                <span style={{ width: `${phase === "claimed" ? 100 : progress}%` }} />
              </div>

              {phase === "claimed" && (
                <Banner kind="info">
                  手机已完成配对。此码已作废，再次提交会被拒绝（410）。
                </Banner>
              )}
              {phase === "expired" && (
                <Banner kind="warn" action={<button className="btn btn-sm" onClick={() => void mint()}>重新生成</button>}>
                  配对码已过期（180 秒）。重新生成即可。
                </Banner>
              )}
              {phase === "locked" && (
                <Banner kind="error" action={<button className="btn btn-sm" onClick={() => void mint()}>再试一次</button>}>
                  连续输错次数过多，配对已锁定 {lockedSeconds} 秒。
                </Banner>
              )}

              <div className="pair-meta">
                <div className="row">
                  <span className="faint">设备</span>
                  <span className="mono">{created.qr.preview.device_name || "—"}</span>
                  <span className="faint">平台</span>
                  <span className="mono">
                    {PLATFORM_LABEL[created.qr.preview.platform] ?? (created.qr.preview.platform || "—")}
                  </span>
                </div>
                <div className="row">
                  <span className="faint">JME</span>
                  <span className="mono">{created.qr.preview.jme_url ?? "未包含"}</span>
                </div>
                <div className="row">
                  <span className="faint">工作台</span>
                  <span className="mono">{created.qr.preview.bridge_url ?? "未包含"}</span>
                </div>
              </div>

              <div className="row">
                <button className="btn btn-sm" onClick={() => void copyUri()}>
                  {copied ? "已复制" : "复制配对链接"}
                </button>
                <span className="help">链接等价于二维码，同样在 180 秒后失效。</span>
              </div>
            </>
          )}
        </div>
      </div>
    </div>
  );
}
