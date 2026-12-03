import { useCallback, useState } from "react";
import type { ModelEntry, Provider } from "../api/types";
import { useApp } from "../context";
import { formatUsd, useAsync } from "../hooks";
import { Badge, Banner, Card, Empty, Field, Modal, Spinner } from "../components/ui";

const API_TYPES = ["openai", "anthropic", "azure-openai", "ollama", "custom"];
const EFFORTS = ["minimal", "low", "medium", "high", "xhigh"];

interface ProviderForm {
  id: string;
  name: string;
  api_type: string;
  base_url: string;
  api_key: string;
  api_key_env: string;
  cost_multiplier: string;
  enabled: boolean;
}

interface ModelForm {
  id: string;
  provider_id: string;
  model_id: string;
  display_name: string;
  input_cost_per_million: string;
  output_cost_per_million: string;
  cache_read_cost_per_million: string;
  context_window: string;
  reasoning_efforts: string[];
  tags: string;
  enabled: boolean;
}

const emptyProvider = (): ProviderForm => ({
  id: "",
  name: "",
  api_type: "openai",
  base_url: "",
  api_key: "",
  api_key_env: "",
  cost_multiplier: "1",
  enabled: true,
});

const emptyModel = (providerId: string): ModelForm => ({
  id: "",
  provider_id: providerId,
  model_id: "",
  display_name: "",
  input_cost_per_million: "0",
  output_cost_per_million: "0",
  cache_read_cost_per_million: "0",
  context_window: "0",
  reasoning_efforts: [],
  tags: "",
  enabled: true,
});

export default function ModelsPage() {
  const { client, notify } = useApp();
  const providers = useAsync(() => client.providers(), [], {});

  const [providerForm, setProviderForm] = useState<ProviderForm | null>(null);
  const [providerEditingId, setProviderEditingId] = useState<string | null>(null);
  const [modelForm, setModelForm] = useState<ModelForm | null>(null);
  const [modelEditingId, setModelEditingId] = useState<string | null>(null);
  const [saving, setSaving] = useState(false);
  const [expanded, setExpanded] = useState<string | null>(null);

  const list: Provider[] = providers.data?.providers ?? [];

  const openCreateProvider = useCallback(() => {
    setProviderEditingId(null);
    setProviderForm(emptyProvider());
  }, []);

  const openEditProvider = useCallback((provider: Provider) => {
    setProviderEditingId(provider.id);
    setProviderForm({
      id: provider.id,
      name: provider.name,
      api_type: provider.api_type,
      base_url: provider.base_url,
      api_key: "",
      api_key_env: provider.api_key_env,
      cost_multiplier: String(provider.cost_multiplier),
      enabled: provider.enabled,
    });
  }, []);

  const submitProvider = useCallback(async () => {
    if (!providerForm) return;
    setSaving(true);
    try {
      const payload = {
        name: providerForm.name.trim(),
        api_type: providerForm.api_type,
        base_url: providerForm.base_url.trim(),
        api_key_env: providerForm.api_key_env.trim() || undefined,
        cost_multiplier: Number(providerForm.cost_multiplier || 1),
        enabled: providerForm.enabled,
        ...(providerForm.api_key.trim() ? { api_key: providerForm.api_key.trim() } : {}),
        ...(providerEditingId ? {} : { id: providerForm.id.trim() || undefined }),
      };
      if (providerEditingId) {
        await client.updateProvider(providerEditingId, payload);
        notify("ok", "Provider 已更新");
      } else {
        await client.createProvider(payload);
        notify("ok", "Provider 已创建");
      }
      setProviderForm(null);
      setProviderEditingId(null);
      providers.reload();
    } catch (error) {
      notify("error", (error as Error).message);
    } finally {
      setSaving(false);
    }
  }, [client, notify, providerEditingId, providerForm, providers]);

  const removeProvider = useCallback(
    async (provider: Provider) => {
      const cascade = provider.models.length > 0;
      if (!window.confirm(cascade ? `将同时删除 ${provider.models.length} 个模型，确认？` : "确认删除该 Provider？")) {
        return;
      }
      try {
        await client.deleteProvider(provider.id, cascade);
        notify("ok", "Provider 已删除");
        providers.reload();
      } catch (error) {
        notify("error", (error as Error).message);
      }
    },
    [client, notify, providers],
  );

  const openCreateModel = useCallback((providerId: string) => {
    setModelEditingId(null);
    setModelForm(emptyModel(providerId));
  }, []);

  const openEditModel = useCallback((model: ModelEntry) => {
    setModelEditingId(model.id);
    setModelForm({
      id: model.id,
      provider_id: model.provider_id,
      model_id: model.model_id,
      display_name: model.display_name,
      input_cost_per_million: String(model.input_cost_per_million),
      output_cost_per_million: String(model.output_cost_per_million),
      cache_read_cost_per_million: String(model.cache_read_cost_per_million),
      context_window: String(model.context_window),
      reasoning_efforts: [...model.reasoning_efforts],
      tags: model.tags.join(", "),
      enabled: model.enabled,
    });
  }, []);

  const submitModel = useCallback(async () => {
    if (!modelForm) return;
    setSaving(true);
    try {
      const payload = {
        provider_id: modelForm.provider_id,
        model_id: modelForm.model_id.trim(),
        display_name: modelForm.display_name.trim() || undefined,
        input_cost_per_million: Number(modelForm.input_cost_per_million || 0),
        output_cost_per_million: Number(modelForm.output_cost_per_million || 0),
        cache_read_cost_per_million: Number(modelForm.cache_read_cost_per_million || 0),
        context_window: Number(modelForm.context_window || 0),
        reasoning_efforts: modelForm.reasoning_efforts,
        tags: modelForm.tags
          .split(",")
          .map((tag) => tag.trim())
          .filter(Boolean),
        enabled: modelForm.enabled,
        ...(modelEditingId ? {} : { id: modelForm.id.trim() || undefined }),
      };
      if (modelEditingId) {
        await client.updateModel(modelEditingId, payload);
        notify("ok", "模型已更新");
      } else {
        await client.createModel(payload);
        notify("ok", "模型已创建");
      }
      setModelForm(null);
      setModelEditingId(null);
      providers.reload();
    } catch (error) {
      notify("error", (error as Error).message);
    } finally {
      setSaving(false);
    }
  }, [client, modelEditingId, modelForm, notify, providers]);

  const removeModel = useCallback(
    async (model: ModelEntry) => {
      if (!window.confirm(`删除模型 ${model.model_id}？`)) return;
      try {
        await client.deleteModel(model.id);
        notify("ok", "模型已删除");
        providers.reload();
      } catch (error) {
        notify("error", (error as Error).message);
      }
    },
    [client, notify, providers],
  );

  const downloadExport = useCallback(async () => {
    try {
      const snapshot = await client.exportClientConfig();
      const blob = new Blob([JSON.stringify(snapshot, null, 2)], { type: "application/json" });
      const url = URL.createObjectURL(blob);
      const anchor = document.createElement("a");
      anchor.href = url;
      anchor.download = "jarvis-models-client.json";
      anchor.click();
      URL.revokeObjectURL(url);
      notify("ok", "已导出无密钥模型目录");
    } catch (error) {
      notify("error", (error as Error).message);
    }
  }, [client, notify]);

  if (providers.loading && !providers.data) return <Spinner />;
  if (providers.error) return <Banner kind="error">{providers.error}</Banner>;

  return (
    <div className="stack">
      <Card
        title="Provider 与模型"
        hint={`${providers.data?.provider_count ?? 0} 个 Provider · ${providers.data?.model_count ?? 0} 个模型`}
        actions={
          <>
            <button className="btn btn-sm" onClick={downloadExport}>
              导出客户端目录
            </button>
            <button className="btn btn-sm" onClick={() => providers.reload()}>
              刷新
            </button>
            <button className="btn btn-sm btn-primary" onClick={openCreateProvider}>
              新增 Provider
            </button>
          </>
        }
      >
        <Banner kind="info">
          API Key 仅以 Fernet 对称加密保存在 <code className="inline">~/.jarvis-desktop/models.json</code>，
          接口与导出永远只返回 <code className="inline">has_api_key</code> 与脱敏尾号。
        </Banner>

        {list.length === 0 ? (
          <Empty>还没有 Provider，点击右上角新增。</Empty>
        ) : (
          <div className="stack" style={{ marginTop: 12 }}>
            {list.map((provider) => (
              <div key={provider.id} className="card" style={{ padding: 14 }}>
                <div className="row">
                  <div style={{ flex: 1, minWidth: 0 }}>
                    <div className="row" style={{ gap: 8 }}>
                      <strong>{provider.name}</strong>
                      <Badge kind="neutral">{provider.api_type}</Badge>
                      <Badge kind={provider.enabled ? "ok" : "neutral"} dot>
                        {provider.enabled ? "启用" : "停用"}
                      </Badge>
                      <Badge kind={provider.has_api_key ? "ok" : "warn"}>
                        {provider.has_api_key ? provider.api_key_masked : "未配置 Key"}
                      </Badge>
                      {provider.api_key_env && <Badge kind="accent">env:{provider.api_key_env}</Badge>}
                    </div>
                    <div className="mono faint" style={{ fontSize: 11, marginTop: 3, wordBreak: "break-all" }}>
                      {provider.id} · {provider.base_url} · 倍率 {provider.cost_multiplier}
                    </div>
                  </div>
                  <div className="row">
                    <button
                      className="btn btn-sm"
                      onClick={() => setExpanded(expanded === provider.id ? null : provider.id)}
                    >
                      {expanded === provider.id ? "收起" : `模型 ${provider.models.length}`}
                    </button>
                    <button className="btn btn-sm" onClick={() => openEditProvider(provider)}>
                      编辑
                    </button>
                    <button className="btn btn-sm" onClick={() => openCreateModel(provider.id)}>
                      加模型
                    </button>
                    <button className="btn btn-sm btn-danger" onClick={() => removeProvider(provider)}>
                      删除
                    </button>
                  </div>
                </div>

                {expanded === provider.id && (
                  <div className="table-wrap" style={{ marginTop: 10 }}>
                    {provider.models.length === 0 ? (
                      <Empty>该 Provider 下还没有模型</Empty>
                    ) : (
                      <table className="table">
                        <thead>
                          <tr>
                            <th>模型</th>
                            <th className="num">输入/M</th>
                            <th className="num">输出/M</th>
                            <th className="num">缓存读/M</th>
                            <th className="num">上下文</th>
                            <th>推理档位</th>
                            <th></th>
                          </tr>
                        </thead>
                        <tbody>
                          {provider.models.map((model) => (
                            <tr key={model.id}>
                              <td>
                                <div>{model.display_name}</div>
                                <div className="faint mono" style={{ fontSize: 10.5 }}>
                                  {model.model_id}
                                </div>
                              </td>
                              <td className="num">{formatUsd(model.input_cost_per_million)}</td>
                              <td className="num">{formatUsd(model.output_cost_per_million)}</td>
                              <td className="num">{formatUsd(model.cache_read_cost_per_million)}</td>
                              <td className="num">
                                {model.context_window ? model.context_window.toLocaleString("en-US") : "—"}
                              </td>
                              <td className="faint" style={{ fontSize: 11 }}>
                                {model.reasoning_efforts.length ? model.reasoning_efforts.join("/") : "—"}
                              </td>
                              <td>
                                <div className="row" style={{ gap: 4 }}>
                                  <button className="btn btn-ghost btn-sm" onClick={() => openEditModel(model)}>
                                    编辑
                                  </button>
                                  <button className="btn btn-ghost btn-sm" onClick={() => removeModel(model)}>
                                    删除
                                  </button>
                                </div>
                              </td>
                            </tr>
                          ))}
                        </tbody>
                      </table>
                    )}
                  </div>
                )}
              </div>
            ))}
          </div>
        )}
      </Card>

      {providerForm && (
        <Modal
          title={providerEditingId ? `编辑 Provider · ${providerEditingId}` : "新增 Provider"}
          onClose={() => setProviderForm(null)}
          footer={
            <>
              <button className="btn" onClick={() => setProviderForm(null)}>
                取消
              </button>
              <button className="btn btn-primary" disabled={saving} onClick={submitProvider}>
                {saving ? "保存中…" : "保存"}
              </button>
            </>
          }
        >
          <div className="grid grid-2">
            <Field label="名称" htmlFor="p-name">
              <input
                id="p-name"
                type="text"
                value={providerForm.name}
                onChange={(event) => setProviderForm({ ...providerForm, name: event.target.value })}
              />
            </Field>
            <Field label="ID（可选）" htmlFor="p-id" hint="留空按名称自动生成">
              <input
                id="p-id"
                type="text"
                disabled={Boolean(providerEditingId)}
                value={providerForm.id}
                onChange={(event) => setProviderForm({ ...providerForm, id: event.target.value })}
              />
            </Field>
          </div>
          <div className="grid grid-2">
            <Field label="API 类型" htmlFor="p-type">
              <select
                id="p-type"
                value={providerForm.api_type}
                onChange={(event) => setProviderForm({ ...providerForm, api_type: event.target.value })}
              >
                {API_TYPES.map((type) => (
                  <option key={type} value={type}>
                    {type}
                  </option>
                ))}
              </select>
            </Field>
            <Field label="成本倍率" htmlFor="p-mult">
              <input
                id="p-mult"
                type="number"
                min={0}
                step={0.1}
                value={providerForm.cost_multiplier}
                onChange={(event) => setProviderForm({ ...providerForm, cost_multiplier: event.target.value })}
              />
            </Field>
          </div>
          <Field label="Base URL" htmlFor="p-url">
            <input
              id="p-url"
              type="url"
              placeholder="https://api.example.com/v1"
              value={providerForm.base_url}
              onChange={(event) => setProviderForm({ ...providerForm, base_url: event.target.value })}
            />
          </Field>
          <div className="grid grid-2">
            <Field
              label="API Key"
              htmlFor="p-key"
              hint={providerEditingId ? "留空表示不修改；填写则覆盖" : "加密存储，接口只回脱敏尾号"}
            >
              <input
                id="p-key"
                type="password"
                autoComplete="new-password"
                value={providerForm.api_key}
                onChange={(event) => setProviderForm({ ...providerForm, api_key: event.target.value })}
              />
            </Field>
            <Field label="或用环境变量名" htmlFor="p-env" hint="例如 MY_PROVIDER_KEY">
              <input
                id="p-env"
                type="text"
                value={providerForm.api_key_env}
                onChange={(event) => setProviderForm({ ...providerForm, api_key_env: event.target.value })}
              />
            </Field>
          </div>
          <label className="checkbox">
            <input
              type="checkbox"
              checked={providerForm.enabled}
              onChange={(event) => setProviderForm({ ...providerForm, enabled: event.target.checked })}
            />
            启用该 Provider
          </label>
        </Modal>
      )}

      {modelForm && (
        <Modal
          title={modelEditingId ? `编辑模型 · ${modelEditingId}` : "新增模型"}
          onClose={() => setModelForm(null)}
          footer={
            <>
              <button className="btn" onClick={() => setModelForm(null)}>
                取消
              </button>
              <button className="btn btn-primary" disabled={saving} onClick={submitModel}>
                {saving ? "保存中…" : "保存"}
              </button>
            </>
          }
        >
          <div className="grid grid-2">
            <Field label="model_id" htmlFor="m-model" hint="上游真实模型名">
              <input
                id="m-model"
                type="text"
                value={modelForm.model_id}
                onChange={(event) => setModelForm({ ...modelForm, model_id: event.target.value })}
              />
            </Field>
            <Field label="显示名" htmlFor="m-display">
              <input
                id="m-display"
                type="text"
                value={modelForm.display_name}
                onChange={(event) => setModelForm({ ...modelForm, display_name: event.target.value })}
              />
            </Field>
          </div>
          <div className="grid grid-2">
            <Field label="输入价 / 百万 token (USD)" htmlFor="m-in">
              <input
                id="m-in"
                type="number"
                min={0}
                step={0.01}
                value={modelForm.input_cost_per_million}
                onChange={(event) => setModelForm({ ...modelForm, input_cost_per_million: event.target.value })}
              />
            </Field>
            <Field label="输出价 / 百万 token (USD)" htmlFor="m-out">
              <input
                id="m-out"
                type="number"
                min={0}
                step={0.01}
                value={modelForm.output_cost_per_million}
                onChange={(event) => setModelForm({ ...modelForm, output_cost_per_million: event.target.value })}
              />
            </Field>
          </div>
          <div className="grid grid-2">
            <Field label="缓存读价 / 百万 token (USD)" htmlFor="m-cache">
              <input
                id="m-cache"
                type="number"
                min={0}
                step={0.01}
                value={modelForm.cache_read_cost_per_million}
                onChange={(event) => setModelForm({ ...modelForm, cache_read_cost_per_million: event.target.value })}
              />
            </Field>
            <Field label="上下文窗口" htmlFor="m-ctx">
              <input
                id="m-ctx"
                type="number"
                min={0}
                step={1000}
                value={modelForm.context_window}
                onChange={(event) => setModelForm({ ...modelForm, context_window: event.target.value })}
              />
            </Field>
          </div>
          <Field label="推理档位" htmlFor="m-efforts">
            <div className="row" style={{ gap: 10 }}>
              {EFFORTS.map((effort) => (
                <label className="checkbox" key={effort}>
                  <input
                    type="checkbox"
                    checked={modelForm.reasoning_efforts.includes(effort)}
                    onChange={(event) => {
                      const next = event.target.checked
                        ? [...modelForm.reasoning_efforts, effort]
                        : modelForm.reasoning_efforts.filter((item) => item !== effort);
                      setModelForm({ ...modelForm, reasoning_efforts: next });
                    }}
                  />
                  {effort}
                </label>
              ))}
            </div>
          </Field>
          <Field label="标签（逗号分隔）" htmlFor="m-tags">
            <input
              id="m-tags"
              type="text"
              value={modelForm.tags}
              onChange={(event) => setModelForm({ ...modelForm, tags: event.target.value })}
            />
          </Field>
          <label className="checkbox">
            <input
              type="checkbox"
              checked={modelForm.enabled}
              onChange={(event) => setModelForm({ ...modelForm, enabled: event.target.checked })}
            />
            启用该模型
          </label>
        </Modal>
      )}
    </div>
  );
}
