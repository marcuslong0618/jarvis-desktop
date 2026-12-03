import type { ReactNode } from "react";
import type { RunStatus } from "../api/types";

export function Card(props: {
  title?: string;
  hint?: string;
  actions?: ReactNode;
  children: ReactNode;
  className?: string;
}) {
  return (
    <section className={`card ${props.className ?? ""}`}>
      {(props.title || props.actions) && (
        <header className="card-head">
          <div>
            {props.title && <h2>{props.title}</h2>}
            {props.hint && <div className="hint">{props.hint}</div>}
          </div>
          {props.actions && <div className="row">{props.actions}</div>}
        </header>
      )}
      {props.children}
    </section>
  );
}

export type BadgeKind = "ok" | "warn" | "danger" | "accent" | "neutral";

export function Badge(props: { kind?: BadgeKind; children: ReactNode; dot?: boolean }) {
  const kind = props.kind ?? "neutral";
  return (
    <span className={`badge ${kind === "neutral" ? "" : `badge-${kind}`}`}>
      {props.dot && <span className="dot" />}
      {props.children}
    </span>
  );
}

export function Stat(props: { label: string; value: ReactNode; sub?: ReactNode; tone?: BadgeKind }) {
  return (
    <div className="stat">
      <div className="stat-label">{props.label}</div>
      <div
        className="stat-value"
        style={
          props.tone === "danger"
            ? { color: "var(--danger)" }
            : props.tone === "warn"
              ? { color: "var(--warn)" }
              : undefined
        }
      >
        {props.value}
      </div>
      {props.sub && <div className="stat-sub">{props.sub}</div>}
    </div>
  );
}

export function Empty(props: { children: ReactNode }) {
  return <div className="empty">{props.children}</div>;
}

export function Banner(props: { kind: "error" | "warn" | "info"; children: ReactNode; action?: ReactNode }) {
  return (
    <div className={`banner banner-${props.kind}`} role={props.kind === "error" ? "alert" : undefined}>
      <div style={{ flex: 1 }}>{props.children}</div>
      {props.action}
    </div>
  );
}

export function Spinner({ label }: { label?: string }) {
  return (
    <span className="row faint" style={{ fontSize: 12 }}>
      <span className="spinner" />
      {label ?? "加载中…"}
    </span>
  );
}

export function Progress({ percent, over }: { percent: number; over?: boolean }) {
  const clamped = Math.max(0, Math.min(100, percent));
  return (
    <div className={`progress ${over ? "progress-over" : ""}`}>
      <span style={{ width: `${clamped}%` }} />
    </div>
  );
}

export function Field(props: {
  label: string;
  hint?: string;
  children: ReactNode;
  htmlFor?: string;
}) {
  return (
    <div className="field">
      <label htmlFor={props.htmlFor}>{props.label}</label>
      {props.children}
      {props.hint && <span className="help">{props.hint}</span>}
    </div>
  );
}

export function Modal(props: {
  title: string;
  children: ReactNode;
  onClose: () => void;
  footer?: ReactNode;
}) {
  return (
    <div
      className="modal-backdrop"
      role="presentation"
      onClick={(event) => {
        if (event.target === event.currentTarget) props.onClose();
      }}
    >
      <div className="modal" role="dialog" aria-modal="true" aria-label={props.title}>
        <header className="row">
          <h2 style={{ flex: 1 }}>{props.title}</h2>
          <button className="btn btn-ghost btn-sm" onClick={props.onClose} aria-label="关闭">
            ✕
          </button>
        </header>
        {props.children}
        {props.footer && <div className="row" style={{ justifyContent: "flex-end" }}>{props.footer}</div>}
      </div>
    </div>
  );
}

const RUN_BADGE: Record<RunStatus, { kind: BadgeKind; label: string }> = {
  queued: { kind: "neutral", label: "排队中" },
  running: { kind: "accent", label: "运行中" },
  awaiting_approval: { kind: "warn", label: "待审批" },
  completed: { kind: "ok", label: "已完成" },
  failed: { kind: "danger", label: "失败" },
  cancelled: { kind: "neutral", label: "已取消" },
};

export function RunStatusBadge({ status }: { status: RunStatus }) {
  const meta = RUN_BADGE[status] ?? { kind: "neutral" as BadgeKind, label: status };
  return (
    <Badge kind={meta.kind} dot>
      {meta.label}
    </Badge>
  );
}
