import { useState } from "react";
import type { OperationResult } from "../../data/observation";
import type { ParameterItem } from "../../data/store";

export interface ObservationActions {
  parameters: Record<string, ParameterItem>;
  outcomes: readonly OperationResult[];
  apply: (key: string, value: number) => Promise<OperationResult>;
  save?: () => Promise<OperationResult>;
}

export function QuickTune({ parameters, zh, apply, enabled, paused }: ObservationActions &
  { zh: boolean; enabled: boolean; paused: boolean }) {
  const [chosen, choose] = useState("");
  const [draft, edit] = useState<string | null>(null);
  const [busy, wait] = useState(false);
  const [error, fail] = useState("");
  const [confirmed, confirm] = useState<OperationResult>();
  const keys = Object.keys(parameters);
  const key = keys.includes(chosen) ? chosen : keys.find(k => parameters[k].parameter?.toLowerCase() === "kd") || keys[0];
  const item = parameters[key];
  if (!item) return <div className="obs-tuner">{zh ? "当前控制器没有可调参数" : "No adjustable parameters"}</div>;
  const [min, max] = item.range ?? [-Infinity, Infinity];
  const value = Number(draft);
  const invalid = draft !== null && (!draft.trim() || !Number.isFinite(value) || value < min || value > max);
  const reset = () => { edit(null); fail(""); confirm(undefined); };
  const submit = async () => {
    if (invalid || busy || draft === null || !enabled) return;
    wait(true); fail("");
    try {
      const result = await apply(key, value);
      confirm(result); edit(null);
    } catch (e) {
      fail(e instanceof Error ? e.message : String(e));
    } finally { wait(false); }
  };
  const text = busy ? (zh ? "等待确认" : "Confirming") : invalid || error ?
    (zh ? "已拒绝 · " : "Rejected · ") + (error || `${min} – ${max}`)
    : draft !== null ? (zh ? "待应用" : "Pending") : confirmed?.key === key && confirmed.value === item.value ?
    `${zh ? "已生效" : "Applied"} ${confirmed.value} · ${confirmed.elapsed_s.toFixed(3)} s`
    : `${zh ? "当前" : "Current"} ${item.value} · ${min} – ${max} ${item.unit || ""}`;
  return <form className="obs-tuner" onSubmit={e => { e.preventDefault(); void submit(); }}>
    <select aria-label={zh ? "参数" : "Parameter"} value={key} disabled={busy} onChange={e => { reset(); choose(e.target.value); }}>
      {keys.map(k => <option key={k} value={k}>{parameters[k].parameter} · {zh ? parameters[k].plugin : parameters[k].plugin_english || parameters[k].plugin_id}</option>)}
    </select>
    <input aria-label={item.parameter} aria-invalid={invalid || !!error} inputMode="decimal" type="number" step="any"
      disabled={busy} value={draft ?? item.value ?? ""}
      onChange={e => { edit(e.target.value); fail(""); confirm(undefined); }} onKeyDown={e => { if (e.key === "Escape") reset(); }}/>
    <button className="obs-primary" disabled={!enabled || busy || invalid || draft === null}>{error ? (zh ? "重试" : "Retry") : (zh ? "应用" : "Apply")}</button>
    <button type="button" disabled={busy || draft === null} onClick={reset}>{zh ? "恢复原值" : "Revert"}</button>
    <div role="status" data-error={invalid || !!error}>{text}{paused && (zh ? " · 继续后的第一步使用新值" : " · Used on the next step")}</div>
  </form>;
}
