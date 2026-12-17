/** Single-joint, multi-quantity reference replay. All graphs share backend time. */
import { useObservationPreferences } from "./useObservationPreferences";
import { useEffect, useMemo, useRef, useState } from "react";
import type { ReferenceDataset, ReferenceSummary } from "../../data/reference";
import { LiveTrackingChart, type LiveTrackingSeries } from "./LiveTrackingChart";
import { liveTrackingLabels, type LiveTrackingLocale } from "./labels";
import { referenceComparisonLabels } from "./reference_labels";
import { referenceColumn, referenceValueRange, revealedSampleCount, subtractColumns, type ReferenceSource } from "./reference_math";
import { nearestIndex } from "./live_tracking_math";
import type { LiveTrackingStatus } from "./types";
import "./live_tracking.css";
import "./reference_comparison.css";

export interface ReferenceComparisonPanelProps {
  workspace: string;
  dataset: ReferenceDataset | null; summary: ReferenceSummary | null; selectedIndex: number;
  locale: LiveTrackingLocale; currentTimeS: number; status: LiveTrackingStatus; runId: string;
  connected: boolean; canSwitch: boolean; busy: boolean; error: string; resultDirectory: string; exportBusy: boolean;
  onRetry?: () => void;
  onSelect: (index: number) => void;
  selectedJoint: number;
  onSelectJoint: (joint: number) => void;
  selectedSource?: ReferenceSource;
  onSelectSource: (source: ReferenceSource) => void;
  onExport: (source: ReferenceSource, untilS: number, joint: number) => void;
  onOpenResults: () => void;
}
const number = (v: number | undefined, digits = 2) => typeof v === "number" && Number.isFinite(v) ? v.toFixed(digits).replace(/^-0(?=\.0+$|$)/,"0") : "—";

export function ReferenceComparisonPanel(p: ReferenceComparisonPanelProps) {
  const { dataset, locale, status, busy } = p;
  const labels = referenceComparisonLabels[locale], liveLabels = liveTrackingLabels[locale];
  const { root, prefs, update, tool } = useObservationPreferences(p.workspace, dataset?.joint_names ?? null);
  const joint = prefs.jointIndex;
  const unit = prefs.angleUnit;
  useEffect(() => { if (p.selectedJoint !== joint) p.onSelectJoint(joint); }, [joint,p.selectedJoint,p.onSelectJoint]);
  const [hoverTime, setHoverTime] = useState<number | null>(null);
  const details = useRef<HTMLDetailsElement>(null);
  const largeChart = prefs.expandedTools.find(t => t.startsWith("large/"))?.slice(6);
  const setLargeChart = (name: string) => update({ expandedTools: [
    ...prefs.expandedTools.filter(t => !t.startsWith("large/")), ...(name ? ["large/" + name] : [])] });
  const collapsed = new Set(prefs.expandedTools.filter(t => t.startsWith("closed/")).map(t => t.slice(7)));
  const r = dataset?.recompute;
  const correction = r?.contact_correction;
  const hasRecompute = Boolean(dataset?.series.recompute_torque_friction_off_Nm && dataset?.series.recompute_current_friction_off_A);
  const defaultSource = correction ? "corrected" : "archive";
  const source = p.selectedSource;
  const effectiveSource = (source === "recompute" && !hasRecompute) || (source === "corrected" && !correction)
    ? defaultSource : source ?? defaultSource;
  const boundedTime = Math.max(0, Math.min(dataset?.duration_s ?? 0, p.currentTimeS));
  // A completed replay has revealed the whole record. Keep a tiny tolerance for
  // an intermediate frame so partial playback never includes future samples.
  const time = dataset && (status === "completed"
    || Math.abs(boundedTime - dataset.duration_s) <= 1e-9)
    ? dataset.duration_s : boundedTime;
  const times = useMemo(() => Float64Array.from(dataset?.time_s ?? []), [dataset]);
  const [review, setReview] = useState<{ startS: number; endS: number }>();
  useEffect(() => setReview(undefined), [dataset?.index, p.runId]);
  const full = useMemo(() => ({ startS: 0, endS: Math.max(0.001, dataset?.duration_s ?? 0) }), [dataset]);
  const range = review ?? full;
  const count = revealedSampleCount(times, time);
  const inspect = (a: number,b: number) => {
    if (!count) return;
    const startS = times[Math.min(nearestIndex(times,a),count-1)];
    const endS = times[Math.min(nearestIndex(times,b),count-1)];
    if (endS > startS) { setReview({ startS,endS }); setHoverTime(null); }
  };
  useEffect(() => setHoverTime(null), [dataset?.index, p.runId, joint, effectiveSource]);
  const column = useMemo(() => {
    if (!dataset) return null;
    const read = (field: string) => referenceColumn(dataset, field, joint);
    const prefix = effectiveSource === "archive" ? "model" : effectiveSource;
    const measured = read("measured_torque_Nm"), off = read(`${prefix}_torque_friction_off_Nm`), on = read(`${prefix}_torque_nonlinear_friction_Nm`);
    const make = (key: string, label: string, values: Float64Array, color: string, dashed = false): LiveTrackingSeries =>
      ({ key, label, values, colorVariable: color, dash: dashed ? [5,3] : [], marker: key === "on" ? "diamond" : key === "off" ? "square" : key === "target" ? "triangle" : "circle", lineWidth: 1.5 });
    return {
      torque: [make("measured",labels.legendEstimated,measured,"--tracking-ref-measured"),make("off",labels.legendModelOff,off,"--tracking-ref-model",true),make("on",labels.legendModelOn,on,"--tracking-ref-friction"),make("target",labels.legendTarget,read("target_moment_Nm"),"--tracking-ref-target",true)],
      current: [make("measured",labels.legendMeasured,read("measured_current_A"),"--tracking-ref-measured"),make("off",labels.legendModelOff,read(`${prefix}_current_friction_off_A`),"--tracking-ref-model",true),make("on",labels.legendModelOn,read(`${prefix}_current_nonlinear_friction_A`),"--tracking-ref-friction")],
      residual: [make("off",labels.residualOff,subtractColumns(off,measured),"--tracking-ref-model",true),make("on",labels.residualOn,subtractColumns(on,measured),"--tracking-ref-friction")],
      position: [make("record",labels.referenceRecord,read("q_actual_rad"),"--tracking-ref-measured")],
      velocity: [make("record",labels.referenceRecord,read("dq_actual_rad_s"),"--tracking-ref-model")],
      acceleration: [make("record",labels.referenceRecord,read("ddq_actual_rad_s2"),"--tracking-ref-target")],
      friction: [make("friction",labels.friction,read("friction_torque_Nm"),"--tracking-ref-friction")],
    };
  }, [dataset, joint, effectiveSource, labels]);
  const scales = useMemo(() => {
    if (!column) return null;
    const angleScale = unit === "deg" ? 180 / Math.PI : 1;
    return Object.fromEntries(Object.entries(column).map(([key, series]) => [key,
      referenceValueRange(series.map(s => s.values), times, key === "current" ? 0.2 : 1,
        ["position","velocity","acceleration"].includes(key) ? angleScale : 1, key === "residual")
    ]));
  }, [column, times, unit]);
  const hover = (requested: number) => {
    if (requested > time || !count) { setHoverTime(null); return; }
    const index = Math.min(count - 1, nearestIndex(times, requested));
    setHoverTime(index >= 0 ? times[index] : null);
  };
  const showDetails = () => { if (details.current) { details.current.open = true; details.current.scrollIntoView({ block: "start", behavior: "smooth" }); } };
  const validation = r?.status === "match" ? labels.recomputeMatch : r?.status === "contact_sensitive" ? labels.recomputeContact : labels.recomputeUnavailable;
  const chart = (key: keyof NonNullable<typeof column>, title: string, chartUnit: string, scale = 1) => column && (
    <LiveTrackingChart key={key} title={title} unit={chartUnit} series={column[key]} times={times} range={range}
      scale={scale} digits={key === "current" ? 3 : 2} includeZero minSpan={1} labels={liveLabels}
      hoverTime={hoverTime} cursorTime={review?.endS ?? time} visibleUntilS={time} onReview={inspect} valueRange={scales?.[key]}
      plotLeft={66} chartHeight={largeChart === key ? 280 : 128} collapsed={collapsed.has(key)}
      actions={<span className="reference-workbench__chart-actions">
        <button type="button" aria-label={`${title} · ${largeChart === key ? labels.restoreChart : labels.expandChart}`} disabled={collapsed.has(key)} onClick={() => setLargeChart(largeChart === key ? "" : key)}>{largeChart === key ? labels.restoreChart : labels.expandChart}</button>
        <button type="button" aria-expanded={!collapsed.has(key)} aria-label={`${title} · ${collapsed.has(key) ? labels.showChart : labels.collapseChart}`} onClick={() => tool("closed/" + key,!collapsed.has(key))}>{collapsed.has(key) ? labels.showChart : labels.collapseChart}</button>
      </span>}
      onHover={hover} onHoverEnd={() => setHoverTime(null)} hasAnySamples={count > 0} />
  );
  return <section ref={root} className="live-tracking live-tracking--reference reference-workbench" aria-label={labels.panelAria} data-status={status} onPointerLeave={() => setHoverTime(null)}>
    <header className="reference-workbench__controls">
      <div className="reference-workbench__title-row"><h2>{labels.title}</h2><span className="live-tracking__status" data-status={status}><span className="live-tracking__status-dot" />{liveLabels.status[status]}</span></div>
      <div className="reference-workbench__context"><span>{labels.archived}</span><button type="button" className="reference-workbench__link" onClick={showDetails}>{labels.details} · {effectiveSource === "corrected" ? labels.correctedStatus : validation}</button></div>
      <div className="reference-workbench__selectors">
        <label>{labels.trajectory}<select className="live-tracking__select" value={p.selectedIndex} disabled={!p.canSwitch || busy} title={!p.canSwitch ? labels.selectorLocked : labels.trajectory} onChange={e => p.onSelect(Number(e.target.value))}>{(p.summary?.trajectories ?? []).map(o => <option key={o.index} value={o.index} disabled={!o.available}>{labels.trajectoryOption(o.index)}</option>)}</select></label>
        <label>{labels.source}<select className="live-tracking__select" value={effectiveSource} disabled={!dataset}
          onChange={e => {
            const selected = e.target.value as ReferenceSource;
            if (dataset) p.onSelectSource(selected);
          }}>
          {correction ? <option value="corrected">{labels.sourceCorrected}</option> : null}
          <option value="archive">{labels.sourceArchive}</option>
          <option value="recompute" disabled={!hasRecompute}>{labels.sourceRecompute}</option>
        </select></label>
        <details className="reference-workbench__result-menu"><summary>{p.exportBusy ? labels.exporting : labels.results}</summary><div>
          <button type="button" disabled={!dataset || p.exportBusy || !p.connected || !count} onClick={() => p.onExport(effectiveSource,time,joint)}>{labels.exportSlice}</button>
          <button type="button" disabled={!dataset || p.exportBusy || !p.connected} onClick={() => p.onExport(effectiveSource,-1,joint)}>{labels.exportFull}</button>
          <button type="button" disabled={!p.resultDirectory || p.exportBusy || !p.connected} onClick={p.onOpenResults}>{labels.openResults}</button>
        </div></details>
      </div>
      <div className="reference-workbench__time"><span>{labels.playback(number(time),number(dataset?.duration_s))}</span><span>{dataset ? labels.sample(String(count),String(dataset.sample_count)) : labels.loading}</span></div>
      <div className="live-tracking__progress" role="progressbar" aria-label={labels.playback(number(time),number(dataset?.duration_s))} aria-valuemin={0} aria-valuemax={100} aria-valuenow={Math.round(100*time/full.endS)}><span className="live-tracking__progress-fill" style={{ width: `${100*time/full.endS}%` }} /></div>
      <div className="reference-workbench__joints" role="group" aria-label={labels.jointSelection}>{Array.from({ length: 6 },(_,j) => <button type="button" key={j} className="live-tracking__chip" aria-pressed={joint===j} onClick={() => update({jointIndex:j,jointName:dataset?.joint_names[j]})}>J{j+1}</button>)}</div>
      <div className="reference-workbench__joint-name"><span title={dataset?.joint_names[joint]}>J{joint+1} · {labels.jointNames[joint]}</span>{review ? <button className="reference-workbench__link" onClick={() => { setReview(undefined); setHoverTime(null); }}>
        {locale === "zh" ? "回看" : "Review"} {number(review.startS)} – {number(review.endS)} s · {locale === "zh" ? "回到实时" : "Go live"}
      </button> : <span>{labels.revealNote} · {locale === "zh" ? "拖选回看" : "Drag to review"}</span>}</div>
    </header>
    {!p.connected ? <p className="live-tracking__notice" data-tone="danger" role="status">{labels.disconnected}</p> : null}
    {p.error ? (
      <p className="live-tracking__notice" data-tone="danger" role="alert">
        <span>{p.error}</span>
        {p.onRetry ? (
          <button type="button" className="reference-workbench__link" onClick={p.onRetry}>
            {labels.retrySwitch}
          </button>
        ) : null}
      </p>
    ) : null}
    {busy ? <p className="live-tracking__notice" role="status">{labels.loading}</p> : null}
    {effectiveSource === "recompute" && r?.status === "contact_sensitive" ? <button type="button" className="reference-workbench__warning" onClick={showDetails}>{labels.recomputeWarning(number(r.max_abs_diff_nm,3))} · {labels.details}</button> : null}
    {dataset && column ? <div className="reference-workbench__charts">
      {chart("torque",labels.torque,labels.torqueUnit)}
      {chart("current",labels.current,labels.currentUnit)}
      <div>{chart("residual",labels.residual,labels.torqueUnit)}<p className="reference-workbench__note">{labels.residualNote}</p></div>
      <details open={prefs.expandedTools.includes("motion")} onToggle={e => tool("motion", e.currentTarget.open)} className="reference-workbench__details"><summary>{labels.motion}</summary><div className="reference-workbench__motion-controls"><div className="live-tracking__segmented">{(["deg","rad"] as const).map(u => <button key={u} type="button" className="live-tracking__chip" aria-pressed={unit===u} onClick={() => update({angleUnit:u})}>{u}</button>)}</div></div><div className="reference-workbench__charts">{chart("position",labels.position,unit,unit==="deg"?180/Math.PI:1)}{chart("velocity",labels.velocity,`${unit}/s`,unit==="deg"?180/Math.PI:1)}{chart("acceleration",labels.acceleration,`${unit}/s²`,unit==="deg"?180/Math.PI:1)}{chart("friction",labels.friction,labels.torqueUnit)}</div></details>
    </div> : !busy ? <p className="live-tracking__notice">{labels.noData} · {labels.noDataHint}</p> : null}
    <details ref={details} open={prefs.expandedTools.includes("details")} onToggle={e => tool("details",e.currentTarget.open)} className="reference-workbench__details reference-workbench__data"><summary>{labels.details}</summary><div className="reference-workbench__data-content">
      <p>{effectiveSource === "corrected" && correction ? labels.correctedNote(correction.corrected_sample_count)
        : effectiveSource === "archive" ? labels.archiveNote : labels.recomputeNote}</p>
      <p>{labels.preprocessingNote}</p><p>{labels.rawRtdeMissing}</p>
      <dl><dt>{labels.sourceFileLabel}</dt><dd>{dataset?.source.file ?? "—"}</dd><dt>{labels.kt}</dt><dd>{dataset?.torque_constant_Nm_per_A.join(", ") ?? "—"}</dd><dt>{labels.model}</dt><dd>{r?.model ?? p.summary?.model ?? "—"}</dd><dt>{labels.version}</dt><dd>{r?.mujoco_version ?? "—"}</dd></dl>
      <p>{validation}</p>{r?.worst ? <p>{labels.recomputeSummary(String(r.bad_sample_count),String(r.sample_count),number(r.max_abs_diff_nm,3),number(r.worst.time_s,3),String(r.worst.joint))}</p> : null}{r?.contact_pairs?.length ? <p>{labels.contactPairs(r.contact_pairs.join(", "))}</p> : null}
    </div></details>
    <footer className="reference-workbench__footer"><span>{status === "completed" ? labels.completedHint : labels.hoverHint}</span>{p.resultDirectory ? <button className="reference-workbench__link" type="button" onClick={p.onOpenResults} title={p.resultDirectory}>{labels.saved} · {labels.openResults}</button> : null}</footer>
  </section>;
}
