import { useCallback, useMemo, useState } from "react";
import type { CostSummary } from "../api/types";
import { useApp } from "../context";
import { formatNumber, formatRatio, formatUsd, shortDate, useAsync } from "../hooks";
import { Badge, Banner, Card, Empty, Field, Modal, Progress, Spinner, Stat } from "../components/ui";

const RANGES = [7, 30, 90, 180];

export default function CostPage() {
  const { client, notify } = useApp();
  const [days, setDays] = useState(30);
  const [appType, setAppType] = useState("");

  const summary = useAsync(() => client.costSummary(days), [days], {});
  const logs = useAsync(() => client.costLogs({ limit: 50, app_type: appType || undefined }), [appType], {});
  const sync = useAsync(() => client.costSyncPayload(0), [], {});

  const [showBudget, setShowBudget] = useState(false);
  const [dailyLimit, setDailyLimit] = useState("5");
  const [monthlyLimit, setMonthlyLimit] = useState("100");
  const [rate, setRate] = useState("7.2");

  const data: CostSummary | null = summary.data;

  const openBudget = useCallback(async () => {
    try {
      const settings = await client.settings();
      setDailyLimit(String(settings.budget_daily_usd));
      setMonthlyLimit(String(settings.budget_monthly_usd));
      setRate(String(settings.usd_to_cny_rate));
      setShowBudget(true);
    } catch (error) {
      notify("error", (error as Error).message);
    }
  }, [client, notify]);

  const saveBudget = useCallback(async () => {
    try {
      await client.updateSettings({
        budget_daily_usd: Number(dailyLimit),
        budget_monthly_usd: Number(monthlyLimit),
        usd_to_cny_rate: Number(rate),
      });
      notify("ok", "预算与汇率已保存");
      setShowBudget(false);
      summary.reload();
    } catch (error) {
      notify("error", (error as Error).message);
    }
  }, [client, dailyLimit, monthlyLimit, notify, rate, summary]);

  const trendMax = useMemo(() => {
    if (!data?.daily_trend?.length) return 0;
    return Math.max(...data.daily_trend.map((point) => point.cost_usd), 0.000001);
  }, [data]);

  const alertTone = data?.budget.alert_level ?? "ok";

  if (summary.loading && !data) return <Spinner />;
  if (summary.error) return <Banner kind="error">{summary.error}</Banner>;
  if (!data) return <Empty>暂无成本数据</Empty>;

  return (
    <div className="stack">
      <Card
        title="用量范围"
        hint={data.available ? data.db_path : "CC Switch 数据库不可用"}
        actions={
          <>
            {RANGES.map((range) => (
              <button
                key={range}
                className={`btn btn-sm ${range === days ? "btn-primary" : ""}`}
                onClick={() => setDays(range)}
              >
                {range} 天
              </button>
            ))}
            <button className="btn btn-sm" onClick={openBudget}>
              预算设置
            </button>
            <button className="btn btn-sm" onClick={() => { summary.reload(); logs.reload(); sync.reload(); }}>
              刷新
            </button>
          </>
        }
      >
        {!data.available && (
          <Banner kind="warn">
            {data.reason ?? "CC Switch 数据库不可用"}。安装/启动 CC Switch 后刷新即可看到真实用量。
          </Banner>
        )}
        <div className="grid grid-4">
          <Stat
            label={`近 ${data.days} 天花费`}
            value={formatUsd(data.totals.total_cost_usd)}
            sub={`≈ ¥${data.totals.total_cost_cny.toFixed(2)} @ ${data.usd_to_cny_rate}`}
          />
          <Stat
            label="请求数"
            value={formatNumber(data.totals.request_count)}
            sub={`成功 ${formatNumber(data.totals.success_count)}`}
          />
          <Stat
            label="Token"
            value={formatNumber(data.totals.input_tokens + data.totals.output_tokens)}
            sub={`输入 ${formatNumber(data.totals.input_tokens)} · 输出 ${formatNumber(data.totals.output_tokens)}`}
          />
          <Stat
            label="缓存读 Token"
            value={formatNumber(data.totals.cache_read_tokens)}
            sub={`缓存写 ${formatNumber(data.totals.cache_creation_tokens)}`}
          />
        </div>
      </Card>

      <Card
        title="预算红线"
        hint="超出即告警（当日 08:00 前的花费按本地日期统计）"
        actions={
          <Badge kind={alertTone === "exceeded" ? "danger" : alertTone === "warn" ? "warn" : "ok"} dot>
            {alertTone === "exceeded" ? "已超预算" : alertTone === "warn" ? "接近上限" : "预算正常"}
          </Badge>
        }
      >
        <div className="grid grid-2">
          <div className="stack" style={{ gap: 6 }}>
            <div className="row">
              <span className="stat-label">今日</span>
              <span className="spacer" />
              <span className="mono">
                {formatUsd(data.budget.today_cost_usd)} / {formatUsd(data.budget.daily_limit_usd)}
              </span>
            </div>
            <Progress percent={data.budget.daily_ratio * 100} over={data.budget.daily_ratio >= 1} />
            <span className="help">已使用 {formatRatio(data.budget.daily_ratio)}</span>
          </div>
          <div className="stack" style={{ gap: 6 }}>
            <div className="row">
              <span className="stat-label">本月</span>
              <span className="spacer" />
              <span className="mono">
                {formatUsd(data.budget.month_cost_usd)} / {formatUsd(data.budget.monthly_limit_usd)}
              </span>
            </div>
            <Progress percent={data.budget.monthly_ratio * 100} over={data.budget.monthly_ratio >= 1} />
            <span className="help">已使用 {formatRatio(data.budget.monthly_ratio)}</span>
          </div>
        </div>
      </Card>

      <Card title="每日趋势" hint={`近 ${data.days} 天`}>
        {data.daily_trend.length === 0 ? (
          <Empty>该区间没有用量记录</Empty>
        ) : (
          <div className="stack" style={{ gap: 5, maxHeight: 260, overflow: "auto" }}>
            {data.daily_trend.map((point) => (
              <div key={point.date} className="row" style={{ gap: 10 }}>
                <span className="mono faint" style={{ width: 48, fontSize: 11 }}>
                  {shortDate(point.date)}
                </span>
                <div style={{ flex: 1 }}>
                  <Progress percent={trendMax ? (point.cost_usd / trendMax) * 100 : 0} />
                </div>
                <span className="mono" style={{ width: 86, textAlign: "right", fontSize: 11.5 }}>
                  {formatUsd(point.cost_usd)}
                </span>
                <span className="faint" style={{ width: 62, textAlign: "right", fontSize: 11 }}>
                  {formatNumber(point.request_count)} 次
                </span>
              </div>
            ))}
          </div>
        )}
      </Card>

      <div className="grid grid-2">
        <Card title="按 App 拆分">
          {data.by_app.length === 0 ? (
            <Empty>暂无数据</Empty>
          ) : (
            <table className="table">
              <thead>
                <tr>
                  <th>App</th>
                  <th className="num">请求</th>
                  <th className="num">Token</th>
                  <th className="num">花费</th>
                </tr>
              </thead>
              <tbody>
                {data.by_app.map((row) => (
                  <tr key={row.app_type}>
                    <td>
                      <Badge kind="accent">{row.app_type}</Badge>
                    </td>
                    <td className="num">{formatNumber(row.request_count)}</td>
                    <td className="num">{formatNumber(row.total_tokens)}</td>
                    <td className="num">{formatUsd(row.cost_usd)}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          )}
        </Card>

        <Card title="按 Provider 拆分">
          {data.by_provider.length === 0 ? (
            <Empty>暂无数据</Empty>
          ) : (
            <div className="table-wrap">
              <table className="table">
                <thead>
                  <tr>
                    <th>Provider</th>
                    <th>App</th>
                    <th className="num">请求</th>
                    <th className="num">花费</th>
                  </tr>
                </thead>
                <tbody>
                  {data.by_provider.map((row) => (
                    <tr key={`${row.provider_id}-${row.app_type}`}>
                      <td>
                        <div>{row.provider_name}</div>
                        <div className="faint mono" style={{ fontSize: 10.5 }}>
                          {row.provider_id}
                        </div>
                      </td>
                      <td className="faint">{row.app_type}</td>
                      <td className="num">{formatNumber(row.request_count)}</td>
                      <td className="num">{formatUsd(row.cost_usd)}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )}
        </Card>
      </div>

      <Card title="按模型拆分">
        {data.by_model.length === 0 ? (
          <Empty>暂无数据</Empty>
        ) : (
          <div className="table-wrap">
            <table className="table">
              <thead>
                <tr>
                  <th>模型</th>
                  <th>Provider</th>
                  <th className="num">请求</th>
                  <th className="num">输入</th>
                  <th className="num">输出</th>
                  <th className="num">花费</th>
                </tr>
              </thead>
              <tbody>
                {data.by_model.slice(0, 30).map((row) => (
                  <tr key={`${row.model}-${row.provider_id}`}>
                    <td className="mono">{row.model}</td>
                    <td className="faint mono" style={{ fontSize: 11 }}>
                      {row.provider_id}
                    </td>
                    <td className="num">{formatNumber(row.request_count)}</td>
                    <td className="num">{formatNumber(row.input_tokens)}</td>
                    <td className="num">{formatNumber(row.output_tokens)}</td>
                    <td className="num">{formatUsd(row.cost_usd)}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </Card>

      <Card
        title="明细日志"
        hint="只读查询 proxy_request_logs"
        actions={
          <select value={appType} onChange={(event) => setAppType(event.target.value)} style={{ width: 150 }}>
            <option value="">全部 App</option>
            {(data.by_app ?? []).map((row) => (
              <option key={row.app_type} value={row.app_type}>
                {row.app_type}
              </option>
            ))}
          </select>
        }
      >
        {logs.loading && !logs.data ? (
          <Spinner />
        ) : logs.error ? (
          <Banner kind="error">{logs.error}</Banner>
        ) : (logs.data?.logs ?? []).length === 0 ? (
          <Empty>没有匹配的请求日志</Empty>
        ) : (
          <div className="table-wrap">
            <table className="table">
              <thead>
                <tr>
                  <th>时间</th>
                  <th>App</th>
                  <th>模型</th>
                  <th>Provider</th>
                  <th className="num">输入</th>
                  <th className="num">输出</th>
                  <th className="num">延迟</th>
                  <th className="num">状态</th>
                  <th className="num">花费</th>
                </tr>
              </thead>
              <tbody>
                {(logs.data?.logs ?? []).map((log) => (
                  <tr key={log.request_id}>
                    <td className="faint mono" style={{ fontSize: 11 }}>
                      {log.created_at.replace("T", " ").replace("Z", "").slice(5, 19)}
                    </td>
                    <td>{log.app_type}</td>
                    <td className="mono" style={{ fontSize: 11 }}>
                      {log.model}
                    </td>
                    <td className="faint" style={{ fontSize: 11 }}>
                      {log.provider_name}
                    </td>
                    <td className="num">{formatNumber(log.input_tokens)}</td>
                    <td className="num">{formatNumber(log.output_tokens)}</td>
                    <td className="num">{log.latency_ms}ms</td>
                    <td className="num">
                      <Badge kind={log.status_code < 400 ? "ok" : "danger"}>{log.status_code}</Badge>
                    </td>
                    <td className="num">{formatUsd(log.total_cost_usd)}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </Card>

      <Card
        title="多端上报格式（预留）"
        hint={`幂等键 ${sync.data?.idempotency_key ?? "device_id+request_id"}`}
        actions={
          <button
            className="btn btn-sm"
            onClick={() => {
              if (!sync.data) return;
              void navigator.clipboard
                ?.writeText(JSON.stringify(sync.data, null, 2))
                .then(() => notify("ok", "已复制上报 JSON"))
                .catch(() => notify("error", "复制失败"));
            }}
          >
            复制 JSON
          </button>
        }
      >
        <div className="grid grid-3">
          <div>
            <div className="stat-label">设备 ID</div>
            <div className="mono">{sync.data?.device_id || "—"}</div>
          </div>
          <div>
            <div className="stat-label">游标 next_since_ts</div>
            <div className="mono">{sync.data?.next_since_ts ?? 0}</div>
          </div>
          <div>
            <div className="stat-label">本次记录</div>
            <div className="mono">{sync.data?.record_count ?? 0}</div>
          </div>
        </div>
        <pre
          className="mono"
          style={{
            maxHeight: 200,
            overflow: "auto",
            background: "var(--surface-2)",
            borderRadius: 9,
            padding: 10,
            fontSize: 11,
            margin: "10px 0 0",
          }}
        >
          {JSON.stringify(sync.data?.records?.slice(0, 3) ?? [], null, 2)}
        </pre>
      </Card>

      {showBudget && (
        <Modal
          title="预算与汇率"
          onClose={() => setShowBudget(false)}
          footer={
            <>
              <button className="btn" onClick={() => setShowBudget(false)}>
                取消
              </button>
              <button className="btn btn-primary" onClick={saveBudget}>
                保存
              </button>
            </>
          }
        >
          <div className="grid grid-2">
            <Field label="每日预算 (USD)" htmlFor="budget-daily">
              <input
                id="budget-daily"
                type="number"
                min={0}
                step={0.5}
                value={dailyLimit}
                onChange={(event) => setDailyLimit(event.target.value)}
              />
            </Field>
            <Field label="每月预算 (USD)" htmlFor="budget-monthly">
              <input
                id="budget-monthly"
                type="number"
                min={0}
                step={1}
                value={monthlyLimit}
                onChange={(event) => setMonthlyLimit(event.target.value)}
              />
            </Field>
          </div>
          <Field label="USD → CNY 汇率" htmlFor="budget-rate">
            <input
              id="budget-rate"
              type="number"
              min={0}
              step={0.01}
              value={rate}
              onChange={(event) => setRate(event.target.value)}
            />
          </Field>
        </Modal>
      )}
    </div>
  );
}
