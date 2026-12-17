import { useMemo, useState } from "react";
import { referenceComparisonLabels } from "./reference_labels";
import { liveTrackingLabels } from "./labels";
import { computeTimeRange, nearestIndex } from "./live_tracking_math";
import { ObservationPlot, numberText, type Frame, type Interval, type Quantity } from "./ObservationPlot";
import { QuickTune, type ObservationActions } from "./QuickTune";
import { useObservationPreferences } from "./useObservationPreferences";
import type { LiveTrackingPanelProps } from "./types";
import "./live_tracking.css";
import "./observation.css";

interface Slice { frames: readonly Frame[]; range: Interval }
interface Drag extends Slice { anchor: number; current: number }
const interval = (a: number, b: number) => ({ startS: Math.min(a,b), endS: Math.max(a,b) });

export function LiveTrackingPanel(p: LiveTrackingPanelProps & ObservationActions & { workspace: string }) {
  const { locale, status, jointNames, samples, elapsedS } = p;
  const zh = locale === "zh";
  const labels = liveTrackingLabels[locale];
  const { root, prefs, update, tool, fallback, clearFallback } = useObservationPreferences(p.workspace, jointNames);
  const { windowSeconds, angleUnit, expandedTools } = prefs;
  const joint = prefs.jointIndex < jointNames.length ? prefs.jointIndex : 0;
  const all = prefs.view === "all";
  const tuning = expandedTools.includes("tune");
  const analysis = expandedTools.includes("analysis");
  const [review, setReview] = useState<Slice>();
  const [drag, setDrag] = useState<Drag>();
  const [cursor, setCursor] = useState<number>();
  const [saving, setSaving] = useState(false);
  const [message, setMessage] = useState("");
  const [large, setLarge] = useState(false);
  const [exportError, setExportError] = useState(false);
  const current = useMemo(() => {
    const range = computeTimeRange(null, elapsedS, windowSeconds);
    return { range, frames: samples.filter(f => f.elapsedS >= range.startS) };
  }, [samples, elapsedS, windowSeconds]);
  const { frames, range } = drag ?? review ?? current;
  const times = useMemo(() => Float64Array.from(frames, f => f.elapsedS), [frames]);
  const latest = frames.at(-1);
  const first = frames[0];
  const locate = (time: number) => {
    const i = nearestIndex(times, time);
    // A gap sentinel breaks the trace but is never a selectable observation.
    if (frames[i]?.simulationTimeS !== null) return i;
    return time <= times[i] ? i - 1 : i + 1;
  };
  const hovering = cursor !== undefined && !!first && !!latest && cursor >= first.elapsedS && cursor <= latest.elapsedS;
  const sample = hovering ? frames[locate(cursor)] : latest;
  const marks = p.outcomes.filter(m => Number.isFinite(m.value) && m.run_id === p.runId
    && m.elapsed_s >= range.startS && m.elapsed_s <= range.endS && (!review || m.elapsed_s <= review.range.endS));
  const live = () => { setReview(undefined); setCursor(undefined); setDrag(undefined); };
  const choose = (index: number) => {
    clearFallback();
    update({ jointIndex: index, jointName: jointNames[index], view:"single" });
  };
  const gesture = (phase: "start" | "move" | "end" | "cancel" | "leave", fraction: number) => {
    if (phase === "cancel") { setDrag(undefined); setCursor(undefined); return; }
    if (phase === "leave") { if (!drag) setCursor(undefined); return; }
    if (!latest) return;
    const time = range.startS + fraction * (range.endS - range.startS);
    const snapped = frames[locate(time)]?.elapsedS;
    if (snapped === undefined) return;
    setCursor(time > latest.elapsedS && !drag ? undefined : snapped);
    if (phase === "start") setDrag({ range, frames, anchor: snapped, current: snapped });
    if (phase === "move" && drag) setDrag({ ...drag, current: snapped });
    if (phase === "end" && drag) {
      const bounds = interval(drag.anchor, snapped);
      if (bounds.endS - bounds.startS > 1e-8) {
        setReview({ range: bounds, frames: frames.filter(f => f.elapsedS >= bounds.startS && f.elapsedS <= bounds.endS) });
        setCursor(undefined);
      }
      setDrag(undefined);
    }
  };
  const step = (direction: number) => {
    if (!direction) { live(); return; }
    let i = (hovering ? locate(cursor) : times.length - 1) + direction;
    if (frames[i]?.simulationTimeS === null) i += direction;
    setCursor(times[Math.max(0, Math.min(times.length - 1, i))]);
  };
  const plot = (field: Quantity, index = joint, mini = false) => <ObservationPlot
    {...{ field, frames, sample, range, mini, angleUnit, zh, marks, gesture, step }}
    joint={index} cursor={hovering} selection={drag && interval(drag.anchor, drag.current)}/>;
  const save = async () => {
    if (!p.save || saving) return;
    setSaving(true); setExportError(false);
    try { setMessage((await p.save()).directory || ""); }
    catch(e) { setExportError(true); setMessage(String(e)); }
    finally { setSaving(false); }
  };
  const stale = status === "running" && p.dataAgeS !== null && p.dataAgeS > 0.5;
  const urJoint = ["shoulder_pan_joint","shoulder_lift_joint","elbow_joint","wrist_1_joint","wrist_2_joint","wrist_3_joint"]
    .indexOf(jointNames[joint]);
  const shortName = urJoint < 0 ? jointNames[joint] : referenceComparisonLabels[locale].jointNames[urJoint];
  const caption = !p.connected ? (zh ? "连接中断 · 保留最后读数" : "Offline · last readings")
    : stale ? labels.staleUpdates(numberText(p.dataAgeS,1) + " s")
    : fallback ? `J${fallback.fromIndex+1} ${zh?"不可用，已切换至":"unavailable →"} J${fallback.toIndex+1}`
    : (p.experimentName || p.modelName) + (all ? "" : ` · J${joint+1} ${shortName || ""}`);
  return <section ref={root} className="live-tracking obs" aria-label={labels.panelAria}
    data-status={status} data-run={p.runId} data-large={large} data-tuning={tuning}
    onKeyDown={e => { if (e.key === "Escape") { setLarge(false); live(); } }}>
    <header className="obs-head">
      <h2>{zh ? "关节观测" : "Joints"}</h2>
      <span className="obs-state" role="status" data-alert={stale || !p.connected || status === "error"}>
        {p.connected ? labels.status[status] : (zh ? "离线" : "Offline")}</span>
      <b className="obs-clock" title={p.runId}>{numberText(elapsedS)} s</b>
      <span className="obs-spacing"/>
      {Object.keys(p.parameters).length > 0 && <button aria-expanded={tuning} onClick={() => tool("tune",!tuning)}>
        <svg width="15" height="15" viewBox="0 0 16 16" aria-hidden="true" fill="none" stroke="currentColor" strokeWidth="1.4"><path d="M1 5h3m4 0h7M1 11h7m4 0h3"/><circle cx="6" cy="5" r="2"/><circle cx="10" cy="11" r="2"/></svg>
        {zh ? "调参" : "Tune"}</button>}
      <button aria-pressed={large} onClick={() => setLarge(!large)}>{large ? (zh ? "还原" : "Restore") : (zh ? "放大" : "Enlarge")}</button>
    </header>
    <div className="obs-line"><span title={message || caption}>{message && p.connected && !stale
      ? (exportError ? message : (zh?"已导出 · ":"Saved · ") + message.split(/[\\/]/).at(-1)) : caption}</span><small>{zh ? "仿真" : "Sim"}{p.durationS ? " · "+numberText(p.durationS)+" s" : ""}</small></div>
    <div className="obs-tools">
      <div className="obs-switch obs-joints" role="group" aria-label={labels.jointSelection}>
        {jointNames.map((name,i) => <button key={i} title={name} aria-pressed={!all && joint === i}
          onClick={() => choose(i)}>J{i+1}</button>)}
        <button aria-pressed={all} onClick={() => update({view: all ? "single" : "all"})}>{zh ? "全部关节" : "All"}</button>
      </div>
      <div className="obs-switch" role="group" aria-label={labels.window}>{([10,30,60] as const).map(s =>
        <button key={s} aria-pressed={!review && windowSeconds === s} onClick={() => { live(); update({windowSeconds:s}); }}>{labels.windowOption(s)}</button>)}</div>
      <button title={labels.unit} aria-label={labels.unit + " · " + angleUnit}
        onClick={() => update({angleUnit:angleUnit==="deg"?"rad":"deg"})}>{angleUnit} ⇄</button>
    </div>
    <div hidden={!tuning}><QuickTune {...p} zh={zh} enabled={p.connected && status !== "completed" && status !== "error"} paused={status !== "running"}/></div>
    <div className="obs-readout">
      {review && <><b>{zh?"回看":"Review"}</b><button onClick={live}>{zh?"回到实时":"Go live"}</button></>}
      <span data-cursor={hovering}>{hovering ? (zh?"游标":"Cursor") : review ? (zh?"区间末端":"End") : (zh?"当前帧":"Latest")} {numberText(sample?.elapsedS,3)} s</span>
      <span className="obs-spacing"/>
      {all ? (zh?"各行独立刻度":"Independent row scales") : !review && (zh?"悬停读数 · 拖选回看":"Hover to inspect · Drag to review")}
    </div>
    {all ? <div className="obs-matrix">
      <header><span/><strong>{zh?"位置":"Position"} · {angleUnit}</strong><strong>{zh?"力矩":"Torque"} · N·m</strong></header>
      {jointNames.map((name,i) => <div key={i} className="obs-row">
        <button title={name} onClick={() => choose(i)}>J{i+1}</button>
        {plot("positionRad",i,true)}{plot("actuatorTorqueNm",i,true)}
      </div>)}
    </div> : <>
      {plot("positionRad")}
      {plot("actuatorTorqueNm")}
      <div className="obs-foot">
        <button aria-expanded={analysis} onClick={() => tool("analysis",!analysis)}>{analysis ? "− " : "+ "}{zh ? "误差与速度" : "Error & velocity"}</button>
        <span className="obs-spacing"/>
        {p.save && <button disabled={saving || !latest || !p.connected} onClick={() => void save()}>{saving?"…":(zh?"导出最近 120 秒 CSV":"Export last 120 s")}</button>}
      </div>
      {message && <div role="status" className="obs-message">{message} <button onClick={() => setMessage("")}>{zh?"关闭":"Dismiss"}</button></div>}
      {analysis && <>{plot("errorRad")}{plot("velocityRadS")}
        <small>{p.compensationState==="unavailable"?labels.compensationUnavailableNote:labels.simulationNote}</small></>}
    </>}
  </section>;
}
