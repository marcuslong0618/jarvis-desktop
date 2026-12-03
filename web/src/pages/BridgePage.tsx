import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { isActiveStatus } from "../api/client";
import type { BridgeApp, RunEvent, RunSnapshot, WorkspaceInfo } from "../api/types";
import { useApp } from "../context";
import { useAsync, usePolling, shortTime } from "../hooks";
import { Badge, Banner, Card, Empty, Field, Progress, RunStatusBadge, Spinner } from "../components/ui";

const TERMINAL = new Set(["completed", "failed", "cancelled"]);

export default function BridgePage() {
  const { client, notify, refreshHealth } = useApp();

  const apps = useAsync(() => client.apps(), [], {});
  const workspaces = useAsync(() => client.workspaces(), [], {});
  const runsQuery = useAsync(() => client.runs(50), [], {});

  const [workspaceId, setWorkspaceId] = useState("");
  const [agent, setAgent] = useState("");
  const [prompt, setPrompt] = useState("");
  const [model, setModel] = useState("");
  const [requireApproval, setRequireApproval] = useState(false);
  const [submitting, setSubmitting] = useState(false);

  const [selectedRunId, setSelectedRunId] = useState<string | null>(null);
  const [detail, setDetail] = useState<RunSnapshot | null>(null);
  const [events, setEvents] = useState<RunEvent[]>([]);
  const [streamState, setStreamState] = useState<"idle" | "live" | "closed" | "error">("idle");
  const [approvalReason, setApprovalReason] = useState("");
  const [busyApproval, setBusyApproval] = useState(false);
  const logRef = useRef<HTMLDivElement | null>(null);

  const workspaceList: WorkspaceInfo[] = workspaces.data?.workspaces ?? [];
  const appList: BridgeApp[] = apps.data?.apps ?? [];

  // Default the selectors once real data arrives.
  useEffect(() => {
    if (!workspaceId && workspaceList.length) setWorkspaceId(workspaceList[0].id);
  }, [workspaceId, workspaceList]);

  useEffect(() => {
    if (agent) return;
    const firstReady = appList.find((item) => item.available);
    if (firstReady) setAgent(firstReady.name);
  }, [agent, appList]);

  usePolling(() => {
    runsQuery.reload();
    workspaces.reload();
  }, 3000);

  const loadDetail = useCallback(
    async (runId: string) => {
      try {
        const snapshot = await client.run(runId);
        setDetail(snapshot);
        if (snapshot.events?.length) {
          setEvents((current) => mergeEvents(current, snapshot.events ?? []));
        }
        return snapshot;
      } catch (error) {
        notify("error", (error as Error).message);
        return null;
      }
    },
    [client, notify],
  );

  // SSE subscription: reconnects from the last received seq.
  useEffect(() => {
    if (!selectedRunId) {
      setEvents([]);
      setDetail(null);
      setStreamState("idle");
      return;
    }
    loadDetail(selectedRunId);
    const lastSeq = events.length ? events[events.length - 1].seq : 0;
    setStreamState("live");
    const abort = client.streamRun(selectedRunId, {
      lastEventId: lastSeq || undefined,
      onEvent: (event) => {
        if (event.type === "heartbeat") return;
        setEvents((current) =>
          mergeEvents(current, [
            {
              seq: event.id ?? (current.length ? current[current.length - 1].seq + 1 : 1),
              at: new Date().toISOString(),
              type: event.type as RunEvent["type"],
              data: event.data as RunEvent["data"],
            },
          ]),
        );
      },
      onDone: () => {
        setStreamState("closed");
        void loadDetail(selectedRunId);
        runsQuery.reload();
      },
      onError: (error) => {
        setStreamState("error");
        notify("error", `事件流中断：${error.message}`);
      },
    });
    return () => abort();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [selectedRunId, client]);

  // Keep the terminal snapshot fresh even when the stream already closed.
  useEffect(() => {
    if (!selectedRunId) return;
    if (detail && TERMINAL.has(detail.status)) return;
    const timer = window.setInterval(() => {
      void loadDetail(selectedRunId);
    }, 2000);
    return () => window.clearInterval(timer);
  }, [selectedRunId, detail, loadDetail]);

  useEffect(() => {
    const node = logRef.current;
    if (node) node.scrollTop = node.scrollHeight;
  }, [events.length]);

  const submit = useCallback(
    async (event: React.FormEvent) => {
      event.preventDefault();
      if (!workspaceId || !prompt.trim()) {
        notify("error", "请选择工作区并填写任务描述");
        return;
      }
      setSubmitting(true);
      try {
        const run = await client.createRun({
          workspace_id: workspaceId,
          prompt: prompt.trim(),
          agent: agent || undefined,
          model: model.trim() || undefined,
          require_approval: requireApproval || undefined,
        });
        setSelectedRunId(run.run_id);
        setDetail(run);
        setEvents([]);
        setPrompt("");
        notify(run.status === "awaiting_approval" ? "info" : "ok", `任务已创建（${run.status}）`);
        runsQuery.reload();
        workspaces.reload();
      } catch (error) {
        notify("error", (error as Error).message);
      } finally {
        setSubmitting(false);
      }
    },
    [agent, client, model, notify, prompt, requireApproval, runsQuery, workspaceId, workspaces],
  );

  const decide = useCallback(
    async (decision: "approve" | "reject") => {
      if (!detail?.approval_id) return;
      setBusyApproval(true);
      try {
        const updated = await client.approve(detail.run_id, detail.approval_id, decision, approvalReason);
        setDetail(updated);
        setApprovalReason("");
        notify("ok", decision === "approve" ? "已批准，任务启动" : "已拒绝，任务终止");
        runsQuery.reload();
        if (decision === "approve") setSelectedRunId(updated.run_id);
      } catch (error) {
        notify("error", (error as Error).message);
      } finally {
        setBusyApproval(false);
      }
    },
    [approvalReason, client, detail, notify, runsQuery],
  );

  const cancelRun = useCallback(async () => {
    if (!detail) return;
    try {
      const updated = await client.cancelRun(detail.run_id);
      setDetail(updated);
      notify("info", "已发送取消请求（killpg 进程组）");
      runsQuery.reload();
    } catch (error) {
      notify("error", (error as Error).message);
    }
  }, [client, detail, notify, runsQuery]);

  const activePercent = useMemo(() => {
    if (!detail) return 0;
    if (detail.status === "completed") return 100;
    if (detail.status === "running") return 55;
    if (detail.status === "awaiting_approval") return 12;
    return detail.status === "queued" ? 4 : 100;
  }, [detail]);

  const selectedWorkspace = workspaceList.find((item) => item.id === workspaceId);
  const agentInfo = appList.find((item) => item.name === agent);

  return (
    <div className="stack">
      <div className="grid grid-4">
        <div className="stat">
          <div className="stat-label">已探测 App</div>
          <div className="stat-value">{apps.data?.available_count ?? 0}</div>
          <div className="stat-sub">{appList.length} 个适配器</div>
        </div>
        <div className="stat">
          <div className="stat-label">授权工作区</div>
          <div className="stat-value">{workspaceList.length}</div>
          <div className="stat-sub">
            {workspaceList.filter((item) => item.locked).length} 个正在占用写锁
          </div>
        </div>
        <div className="stat">
          <div className="stat-label">运行中任务</div>
          <div className="stat-value">
            {(runsQuery.data?.runs ?? []).filter((run) => isActiveStatus(run.status)).length}
          </div>
          <div className="stat-sub">共 {(runsQuery.data?.runs ?? []).length} 条历史</div>
        </div>
        <div className="stat">
          <div className="stat-label">待审批</div>
          <div className="stat-value">
            {(runsQuery.data?.runs ?? []).filter((run) => run.status === "awaiting_approval").length}
          </div>
          <div className="stat-sub">高危操作必须在启动前放行</div>
        </div>
      </div>

      <div className="grid grid-2">
        <Card
          title="本机 App 探测"
          hint="适配器 discover() 的真实结果"
          actions={
            <button
              className="btn btn-sm"
              onClick={() => {
                apps.reload();
                refreshHealth();
              }}
            >
              重新探测
            </button>
          }
        >
          {apps.loading && !apps.data ? (
            <Spinner />
          ) : apps.error ? (
            <Banner kind="error">{apps.error}</Banner>
          ) : appList.length === 0 ? (
            <Empty>未注册任何适配器</Empty>
          ) : (
            <div className="grid" style={{ gridTemplateColumns: "repeat(auto-fit, minmax(180px, 1fr))" }}>
              {appList.map((item) => (
                <div className="app-tile" key={item.name}>
                  <div className="row">
                    <strong style={{ flex: 1, fontSize: 13 }}>{item.label}</strong>
                    <Badge kind={item.available ? "ok" : item.status === "disabled" ? "neutral" : "warn"} dot>
                      {item.available ? "就绪" : item.status === "disabled" ? "未启用" : "缺失"}
                    </Badge>
                  </div>
                  <div className="mono faint" style={{ fontSize: 11, wordBreak: "break-all" }}>
                    {item.path ?? item.reason ?? "—"}
                  </div>
                  <div className="faint" style={{ fontSize: 11 }}>
                    版本 {item.version ?? "未知"}
                  </div>
                </div>
              ))}
            </div>
          )}
        </Card>

        <Card title="派发任务" hint="写入受工作区白名单与单写锁保护">
          <form className="stack" onSubmit={submit}>
            <Field label="工作区" htmlFor="ws-select">
              <select
                id="ws-select"
                value={workspaceId}
                onChange={(event) => setWorkspaceId(event.target.value)}
              >
                {workspaceList.length === 0 && <option value="">（尚未授权任何工作区）</option>}
                {workspaceList.map((item) => (
                  <option key={item.id} value={item.id} disabled={item.status !== "ok"}>
                    {item.name} {item.locked ? "（写锁占用中）" : ""}
                  </option>
                ))}
              </select>
            </Field>
            <div className="grid" style={{ gridTemplateColumns: "1fr 1fr" }}>
              <Field label="执行 App" htmlFor="agent-select">
                <select id="agent-select" value={agent} onChange={(event) => setAgent(event.target.value)}>
                  {appList.map((item) => (
                    <option key={item.name} value={item.name} disabled={!item.available}>
                      {item.label} {item.available ? "" : "（不可用）"}
                    </option>
                  ))}
                </select>
              </Field>
              <Field label="模型（可选）" htmlFor="model-input" hint="留空使用 App 默认模型">
                <input
                  id="model-input"
                  type="text"
                  placeholder="provider/model"
                  value={model}
                  onChange={(event) => setModel(event.target.value)}
                />
              </Field>
            </div>
            <Field label="任务描述" htmlFor="prompt-input">
              <textarea
                id="prompt-input"
                placeholder="例如：只读检查仓库测试是否通过，不要修改文件"
                value={prompt}
                onChange={(event) => setPrompt(event.target.value)}
                rows={4}
              />
            </Field>
            <div className="row">
              <label className="checkbox">
                <input
                  type="checkbox"
                  checked={requireApproval}
                  onChange={(event) => setRequireApproval(event.target.checked)}
                />
                强制人工审批后再启动
              </label>
              <span className="spacer" />
              <button
                className="btn btn-primary"
                type="submit"
                disabled={submitting || !workspaceId || !prompt.trim() || !agentInfo?.available}
              >
                {submitting ? "派发中…" : "派发任务"}
              </button>
            </div>
            {selectedWorkspace?.status === "unavailable" && (
              <Banner kind="warn">
                工作区不可用：{selectedWorkspace.reason ?? "路径校验失败"}
              </Banner>
            )}
            {selectedWorkspace?.locked && (
              <Banner kind="warn">
                该工作区写锁已被任务 {selectedWorkspace.locked_by?.slice(0, 8)} 占用，新任务会返回 409。
              </Banner>
            )}
            <span className="help">
              命中高危模式（rm -rf、git push --force、DROP TABLE 等）时会自动进入待审批状态。
            </span>
          </form>
        </Card>
      </div>

      <Card
        title="任务队列"
        hint="点击任意任务查看实时事件流"
        actions={
          <button className="btn btn-sm" onClick={() => runsQuery.reload()}>
            刷新
          </button>
        }
      >
        {runsQuery.loading && !runsQuery.data ? (
          <Spinner />
        ) : runsQuery.error ? (
          <Banner kind="error">{runsQuery.error}</Banner>
        ) : (runsQuery.data?.runs ?? []).length === 0 ? (
          <Empty>还没有任务。上面派发一个只读任务试试。</Empty>
        ) : (
          <div className="table-wrap">
            <table className="table">
              <thead>
                <tr>
                  <th>任务</th>
                  <th>App</th>
                  <th>工作区</th>
                  <th>状态</th>
                  <th className="num">退出码</th>
                  <th className="num">行数</th>
                  <th>创建时间</th>
                </tr>
              </thead>
              <tbody>
                {(runsQuery.data?.runs ?? []).map((run) => (
                  <tr
                    key={run.run_id}
                    onClick={() => setSelectedRunId(run.run_id)}
                    style={{ cursor: "pointer" }}
                  >
                    <td>
                      <div className="mono">{run.run_id.slice(0, 8)}</div>
                      <div className="faint" style={{ fontSize: 11 }}>
                        {run.prompt_preview.slice(0, 42)}
                      </div>
                    </td>
                    <td>{run.agent}</td>
                    <td className="mono" style={{ fontSize: 11 }}>
                      {run.workspace_id}
                    </td>
                    <td>
                      <RunStatusBadge status={run.status} />
                    </td>
                    <td className="num">{run.exit_code ?? "—"}</td>
                    <td className="num">{run.line_count}</td>
                    <td className="faint">{shortTime(run.created_at)}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </Card>

      {detail && (
        <Card
          title={`任务 ${detail.run_id.slice(0, 8)}`}
          hint={`${detail.agent} · ${detail.workspace_path}`}
          actions={
            <>
              <Badge kind={streamState === "live" ? "accent" : streamState === "error" ? "danger" : "neutral"} dot>
                {streamState === "live" ? "SSE 实时" : streamState === "error" ? "流中断" : "流已关闭"}
              </Badge>
              {isActiveStatus(detail.status) && (
                <button className="btn btn-danger btn-sm" onClick={cancelRun}>
                  取消任务
                </button>
              )}
              <button className="btn btn-sm" onClick={() => loadDetail(detail.run_id)}>
                刷新详情
              </button>
            </>
          }
        >
          <div className="stack">
            <div className="row">
              <RunStatusBadge status={detail.status} />
              <span className="faint" style={{ fontSize: 12 }}>
                退出码 {detail.exit_code ?? "—"} · 耗时 {detail.duration_seconds ?? "—"}s · 事件{" "}
                {detail.event_count} · 变更文件 {detail.changed_count}
              </span>
              <span className="spacer" />
              <span className="faint" style={{ fontSize: 11 }}>
                {shortTime(detail.started_at)} → {shortTime(detail.finished_at)}
              </span>
            </div>
            <Progress percent={activePercent} over={detail.status === "failed"} />

            {detail.status === "awaiting_approval" && detail.approval_id && (
              <Banner kind="warn">
                <div className="stack" style={{ gap: 8 }}>
                  <strong>该任务被判定为高危，进程尚未启动</strong>
                  <div className="row" style={{ gap: 6 }}>
                    {detail.risk_hits.length ? (
                      detail.risk_hits.map((hit) => (
                        <Badge key={hit} kind="danger">
                          {hit}
                        </Badge>
                      ))
                    ) : (
                      <span className="faint">手动要求人工确认</span>
                    )}
                  </div>
                  <input
                    type="text"
                    placeholder="审批备注（可选）"
                    value={approvalReason}
                    onChange={(event) => setApprovalReason(event.target.value)}
                  />
                  <div className="row">
                    <button
                      className="btn btn-primary btn-sm"
                      disabled={busyApproval}
                      onClick={() => decide("approve")}
                    >
                      批准并启动
                    </button>
                    <button
                      className="btn btn-danger btn-sm"
                      disabled={busyApproval}
                      onClick={() => decide("reject")}
                    >
                      拒绝并终止
                    </button>
                  </div>
                </div>
              </Banner>
            )}

            {detail.status === "failed" && (
              <Banner kind="error">
                任务失败：{detail.error_code ?? "process_failed"}
                {detail.timed_out ? "（超时被终止）" : ""}
              </Banner>
            )}

            <div className="log" ref={logRef}>
              {events.length === 0 ? (
                <div className="log-empty">等待事件…</div>
              ) : (
                events
                  .filter((event) => event.type !== "heartbeat")
                  .map((event) => (
                    <div
                      key={`${event.seq}-${event.type}`}
                      className={`log-line ${
                        event.type === "stderr" ? "err" : event.type === "exit" ? "exit" : event.type === "status" || event.type === "progress" || event.type === "approval_required" ? "sys" : ""
                      }`}
                    >
                      {renderEvent(event)}
                    </div>
                  ))
              )}
            </div>

            {detail.changed_files.length > 0 && (
              <div>
                <div className="stat-label" style={{ marginBottom: 6 }}>
                  已修改文件（git status）
                </div>
                <div className="mono" style={{ fontSize: 11.5, maxHeight: 140, overflow: "auto" }}>
                  {detail.changed_files.map((file) => (
                    <div key={file}>{file}</div>
                  ))}
                </div>
              </div>
            )}
          </div>
        </Card>
      )}
    </div>
  );
}

function renderEvent(event: RunEvent): string {
  const { type, data } = event;
  if (type === "stdout" || type === "stderr") return data.line ?? "";
  if (type === "status") return `[状态] ${data.status ?? ""}`;
  if (type === "progress") return `[进度] ${data.stage ?? ""} ${data.percent ?? 0}%`;
  if (type === "approval_required") return `[审批] ${data.message ?? "需要人工确认"} ${data.approval_id ?? ""}`;
  if (type === "exit") return `[退出] code=${data.exit_code ?? "—"} error=${data.error_code ?? "—"}`;
  if (type === "gap") return "[事件缓冲已滚动] 请刷新运行详情";
  return `[${type}] ${JSON.stringify(data)}`;
}

function mergeEvents(current: RunEvent[], incoming: RunEvent[]): RunEvent[] {
  if (!incoming.length) return current;
  const seen = new Map<number, RunEvent>();
  for (const event of current) seen.set(event.seq, event);
  for (const event of incoming) seen.set(event.seq, event);
  return [...seen.values()].sort((a, b) => a.seq - b.seq).slice(-1500);
}
