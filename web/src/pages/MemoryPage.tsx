import { useCallback, useEffect, useMemo, useState } from "react";
import type { MemoryItem } from "../api/types";
import { useApp } from "../context";
import { formatNumber, shortTime, useAsync, usePolling } from "../hooks";
import { Badge, Banner, Card, Empty, Field, Modal, Spinner } from "../components/ui";

const MEMORY_TYPES = ["PROFILE", "SEMANTIC", "EPISODIC", "PROJECT", "WORKING", "REFLECTION"];
const PAGE_SIZE = 20;

export default function MemoryPage() {
  const { client, notify } = useApp();

  const [query, setQuery] = useState("");
  const [committedQuery, setCommittedQuery] = useState("");
  const [offset, setOffset] = useState(0);
  const [typeFilter, setTypeFilter] = useState("");

  const status = useAsync(() => client.memoryStatus(), [], {});
  const list = useAsync(
    () =>
      client.memoryList({
        q: committedQuery || undefined,
        limit: PAGE_SIZE,
        offset,
        memory_type: typeFilter || undefined,
      }),
    [committedQuery, offset, typeFilter],
    {},
  );

  const [selected, setSelected] = useState<MemoryItem | null>(null);
  const [editContent, setEditContent] = useState("");
  const [editSummary, setEditSummary] = useState("");
  const [editImportance, setEditImportance] = useState(5);
  const [saving, setSaving] = useState(false);
  const [creating, setCreating] = useState(false);
  const [newType, setNewType] = useState("SEMANTIC");
  const [newContent, setNewContent] = useState("");
  const [newSummary, setNewSummary] = useState("");
  const [newImportance, setNewImportance] = useState(5);
  const [showConnect, setShowConnect] = useState(false);
  const [jmeUrl, setJmeUrl] = useState("");
  const [jmeToken, setJmeToken] = useState("");

  const items = list.data?.items ?? [];
  const total = list.data?.total ?? 0;
  const connected = list.data?.connected ?? false;

  useEffect(() => {
    if (!selected) return;
    setEditContent(selected.content);
    setEditSummary(selected.summary ?? "");
    setEditImportance(selected.importance);
  }, [selected]);

  usePolling(() => {
    status.reload();
  }, 20000);

  const page = Math.floor(offset / PAGE_SIZE) + 1;
  const pageCount = Math.max(1, Math.ceil(total / PAGE_SIZE));

  const refresh = useCallback(() => {
    list.reload();
    status.reload();
  }, [list, status]);

  const saveEdit = useCallback(async () => {
    if (!selected) return;
    setSaving(true);
    try {
      const updated = await client.memoryUpdate(selected.id, {
        content: editContent,
        summary: editSummary,
        importance: editImportance,
      });
      setSelected(updated.item);
      notify("ok", "记忆已更新");
      refresh();
    } catch (error) {
      notify("error", (error as Error).message);
    } finally {
      setSaving(false);
    }
  }, [client, editContent, editImportance, editSummary, notify, refresh, selected]);

  const createMemory = useCallback(async () => {
    if (!newContent.trim()) {
      notify("error", "内容不能为空");
      return;
    }
    setSaving(true);
    try {
      await client.memoryCreate({
        memory_type: newType,
        content: newContent.trim(),
        summary: newSummary.trim() || undefined,
        importance: newImportance,
      });
      notify("ok", "记忆已创建");
      setCreating(false);
      setNewContent("");
      setNewSummary("");
      refresh();
    } catch (error) {
      notify("error", (error as Error).message);
    } finally {
      setSaving(false);
    }
  }, [client, newContent, newImportance, newSummary, newType, notify, refresh]);

  const deleteMemory = useCallback(async () => {
    if (!selected) return;
    if (!window.confirm("删除需要 JME 侧的遗忘审批凭据；未提供时会被 JME 拒绝。继续尝试？")) return;
    try {
      await client.memoryDelete(selected.id);
      notify("ok", "记忆已删除");
      setSelected(null);
      refresh();
    } catch (error) {
      notify("error", (error as Error).message);
    }
  }, [client, notify, refresh, selected]);

  const saveConnection = useCallback(async () => {
    try {
      await client.updateSettings({
        jme_base_url: jmeUrl.trim(),
        ...(jmeToken.trim() ? { jme_token: jmeToken.trim() } : {}),
      });
      notify("ok", "JME 连接配置已保存");
      setShowConnect(false);
      setJmeToken("");
      refresh();
    } catch (error) {
      notify("error", (error as Error).message);
    }
  }, [client, jmeToken, jmeUrl, notify, refresh]);

  const openConnect = useCallback(async () => {
    try {
      const settings = await client.settings();
      setJmeUrl(settings.jme_base_url);
      setShowConnect(true);
    } catch (error) {
      notify("error", (error as Error).message);
    }
  }, [client, notify]);

  const statusBadge = useMemo(() => {
    if (status.loading && !status.data) return <Spinner />;
    if (!status.data) return <Badge kind="neutral">未知</Badge>;
    return status.data.connected ? (
      <Badge kind="ok" dot>
        已连接 JME
      </Badge>
    ) : (
      <Badge kind="warn" dot>
        JME 不可达
      </Badge>
    );
  }, [status.data, status.loading]);

  return (
    <div className="stack">
      <Card
        title="JME 连接状态"
        hint="本地或未来的 Linux 远程 JME"
        actions={
          <>
            {statusBadge}
            <button className="btn btn-sm" onClick={openConnect}>
              连接设置
            </button>
            <button className="btn btn-sm" onClick={refresh}>
              刷新
            </button>
          </>
        }
      >
        <div className="grid grid-3">
          <div>
            <div className="stat-label">目标地址</div>
            <div className="mono">{status.data?.target_url ?? "—"}</div>
          </div>
          <div>
            <div className="stat-label">记忆总量</div>
            <div className="mono">{formatNumber(status.data?.stats?.total_memories ?? 0)}</div>
          </div>
          <div>
            <div className="stat-label">上游版本</div>
            <div className="mono">{String(status.data?.upstream?.version ?? "—")}</div>
          </div>
        </div>
        {status.data && !status.data.connected && (
          <Banner kind="warn">
            JME 当前不可达：{status.data.reason ?? "连接失败"}。控制台仍可安全浏览其他模块，写入操作会返回明确错误。
          </Banner>
        )}
      </Card>

      <div className="split">
        <Card
          title="检索记忆"
          hint={`共 ${formatNumber(total)} 条`}
          actions={
            <button className="btn btn-sm btn-primary" onClick={() => setCreating(true)}>
              新增
            </button>
          }
        >
          <form
            className="stack"
            onSubmit={(event) => {
              event.preventDefault();
              setOffset(0);
              setCommittedQuery(query.trim());
            }}
          >
            <input
              type="text"
              placeholder="搜索内容，回车检索"
              value={query}
              onChange={(event) => setQuery(event.target.value)}
            />
            <select value={typeFilter} onChange={(event) => { setOffset(0); setTypeFilter(event.target.value); }}>
              <option value="">全部类型</option>
              {MEMORY_TYPES.map((type) => (
                <option key={type} value={type}>
                  {type}
                </option>
              ))}
            </select>
          </form>

          {list.loading && !list.data ? (
            <Spinner />
          ) : list.error ? (
            <Banner kind="error">{list.error}</Banner>
          ) : items.length === 0 ? (
            <Empty>
              {connected ? "没有匹配的记忆" : "JME 不可达，无法列出记忆"}
            </Empty>
          ) : (
            <div className="stack" style={{ gap: 4 }}>
              {items.map((item) => (
                <div
                  key={item.id}
                  className="list-item"
                  aria-selected={selected?.id === item.id}
                  onClick={() => setSelected(item)}
                  role="button"
                  tabIndex={0}
                  onKeyDown={(event) => {
                    if (event.key === "Enter") setSelected(item);
                  }}
                >
                  <div style={{ flex: 1, minWidth: 0 }}>
                    <div
                      style={{
                        fontSize: 12.5,
                        overflow: "hidden",
                        textOverflow: "ellipsis",
                        whiteSpace: "nowrap",
                      }}
                    >
                      {item.summary || item.content.slice(0, 80)}
                    </div>
                    <div className="faint" style={{ fontSize: 10.5 }}>
                      {item.memory_type} · {shortTime(item.updated_at)} · 重要度 {item.importance}
                    </div>
                  </div>
                  <Badge kind={item.status === "ACTIVE" ? "ok" : "neutral"}>{item.status}</Badge>
                </div>
              ))}
            </div>
          )}

          <div className="row" style={{ marginTop: 10, justifyContent: "space-between" }}>
            <button
              className="btn btn-sm"
              disabled={page <= 1}
              onClick={() => setOffset(Math.max(0, offset - PAGE_SIZE))}
            >
              上一页
            </button>
            <span className="faint" style={{ fontSize: 11 }}>
              第 {page} / {pageCount} 页
            </span>
            <button
              className="btn btn-sm"
              disabled={offset + PAGE_SIZE >= total}
              onClick={() => setOffset(offset + PAGE_SIZE)}
            >
              下一页
            </button>
          </div>
        </Card>

        <Card
          title={selected ? "记忆详情" : "选择一条记忆"}
          hint={selected ? selected.id : "左侧列表中选择"}
          actions={
            selected ? (
              <>
                <button className="btn btn-sm" onClick={deleteMemory}>
                  删除
                </button>
                <button className="btn btn-sm btn-primary" disabled={saving} onClick={saveEdit}>
                  {saving ? "保存中…" : "保存修改"}
                </button>
              </>
            ) : undefined
          }
        >
          {!selected ? (
            <Empty>从左侧选择一条记忆查看详情与编辑</Empty>
          ) : (
            <div className="stack">
              <div className="row" style={{ gap: 6 }}>
                <Badge kind="accent">{selected.memory_type}</Badge>
                <Badge kind={selected.status === "ACTIVE" ? "ok" : "neutral"}>{selected.status}</Badge>
                <span className="faint" style={{ fontSize: 11 }}>
                  更新 {shortTime(selected.updated_at)} · 置信度 {selected.confidence}
                </span>
              </div>
              <Field label="内容" htmlFor="mem-content">
                <textarea
                  id="mem-content"
                  rows={8}
                  value={editContent}
                  onChange={(event) => setEditContent(event.target.value)}
                />
              </Field>
              <div className="grid" style={{ gridTemplateColumns: "2fr 1fr" }}>
                <Field label="摘要" htmlFor="mem-summary">
                  <input
                    id="mem-summary"
                    type="text"
                    value={editSummary}
                    onChange={(event) => setEditSummary(event.target.value)}
                  />
                </Field>
                <Field label="重要度 (0-10)" htmlFor="mem-importance">
                  <input
                    id="mem-importance"
                    type="number"
                    min={0}
                    max={10}
                    step={0.5}
                    value={editImportance}
                    onChange={(event) => setEditImportance(Number(event.target.value))}
                  />
                </Field>
              </div>
              <span className="help">
                编辑走 JME 的 PATCH /api/v1/memories/{"{id}"}；若上游关闭了直接写入（JME_DIRECT_WRITE_ENABLED=0），会返回 403 并原样展示。
              </span>
            </div>
          )}
        </Card>
      </div>

      {creating && (
        <Modal
          title="新增记忆"
          onClose={() => setCreating(false)}
          footer={
            <>
              <button className="btn" onClick={() => setCreating(false)}>
                取消
              </button>
              <button className="btn btn-primary" disabled={saving} onClick={createMemory}>
                {saving ? "提交中…" : "创建"}
              </button>
            </>
          }
        >
          <Field label="类型" htmlFor="new-type">
            <select id="new-type" value={newType} onChange={(event) => setNewType(event.target.value)}>
              {MEMORY_TYPES.map((type) => (
                <option key={type} value={type}>
                  {type}
                </option>
              ))}
            </select>
          </Field>
          <Field label="内容" htmlFor="new-content">
            <textarea
              id="new-content"
              rows={6}
              value={newContent}
              onChange={(event) => setNewContent(event.target.value)}
              placeholder="要长期记住的事实…"
            />
          </Field>
          <div className="grid" style={{ gridTemplateColumns: "2fr 1fr" }}>
            <Field label="摘要（可选）" htmlFor="new-summary">
              <input
                id="new-summary"
                type="text"
                value={newSummary}
                onChange={(event) => setNewSummary(event.target.value)}
              />
            </Field>
            <Field label="重要度" htmlFor="new-importance">
              <input
                id="new-importance"
                type="number"
                min={0}
                max={10}
                step={0.5}
                value={newImportance}
                onChange={(event) => setNewImportance(Number(event.target.value))}
              />
            </Field>
          </div>
        </Modal>
      )}

      {showConnect && (
        <Modal
          title="JME 连接设置"
          onClose={() => setShowConnect(false)}
          footer={
            <>
              <button className="btn" onClick={() => setShowConnect(false)}>
                取消
              </button>
              <button className="btn btn-primary" onClick={saveConnection}>
                保存
              </button>
            </>
          }
        >
          <Field label="JME 基地址" htmlFor="jme-url" hint="本地默认 http://127.0.0.1:8000">
            <input id="jme-url" type="url" value={jmeUrl} onChange={(event) => setJmeUrl(event.target.value)} />
          </Field>
          <Field
            label="JME 访问令牌（留空表示不修改）"
            htmlFor="jme-token"
            hint="以 Fernet 对称加密写入 ~/.jarvis-desktop/config.json，接口仅返回脱敏尾号"
          >
            <input
              id="jme-token"
              type="password"
              value={jmeToken}
              onChange={(event) => setJmeToken(event.target.value)}
              placeholder="粘贴 JME_API_TOKEN"
            />
          </Field>
        </Modal>
      )}
    </div>
  );
}
