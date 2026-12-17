import { useId, useMemo, type PointerEvent } from "react";
import type { OperationResult } from "../../data/observation";
import type { LiveTrackingSample } from "./types";

export type Frame = LiveTrackingSample & { simulationTimeS?: number | null };
export interface Interval { startS: number; endS: number }
export type Quantity = "positionRad" | "actuatorTorqueNm" | "errorRad" | "velocityRadS";
type Field = Quantity | "referenceRad" | "compensationTorqueNm";
export function numberText(n: number | null | undefined, digits = 2) {
  if (n == null || !Number.isFinite(n)) return "—";
  return n.toFixed(digits).replace(/^-0(?=\.0+$|$)/, "0");
}
const at = (frame: Frame | undefined, field: Field, j: number, scale: number) => {
  const v = frame?.[field]?.[j];
  return v == null || !Number.isFinite(v) ? null : v * scale;
};

interface Props {
  field: Quantity;
  frames: readonly Frame[];
  sample?: Frame;
  range: Interval;
  cursor: boolean;
  selection?: Interval;
  joint: number;
  angleUnit: "rad" | "deg";
  mini?: boolean;
  zh: boolean;
  marks: readonly OperationResult[];
  gesture: (phase: "start" | "move" | "end" | "cancel" | "leave", fraction: number) => void;
  step: (direction: number) => void;
}

// Encode each run of finite values separately. Never bridge an explicit gap,
// even in miniatures. Use the real timestamps, including irregular last steps.
function geometry(frames: readonly Frame[], range: Interval, field: Quantity, joint: number, scale: number) {
  const second: Field | undefined = field === "positionRad" ? "referenceRad" :
    field === "actuatorTorqueNm" ? "compensationTorqueNm" : undefined;
  const xs = frames.map(f => 1000 * (f.elapsedS - range.startS) / (range.endS - range.startS));
  const primary = frames.map(f => at(f, field, joint, scale));
  const extra = second && frames.map(f => at(f, second, joint, scale));
  let lo = Infinity, hi = -Infinity;
  for (const line of [primary, extra]) {
    if (line) for (const v of line) if (v !== null) {
      lo = Math.min(lo, v);
      hi = Math.max(hi, v);
    }
  }
  const empty = lo > hi;
  if (empty) { lo = -1; hi = 1; }
  const pad = Math.max((hi - lo) * 0.12, scale === 1 ? 0.00005 : 0.001);
  lo -= pad; hi += pad;
  const y = (v: number) => 100 * (hi - v) / (hi - lo);
  const path = (points: (number | null)[]) => {
    let line = "", fill = "", segment = "", start = "", end = "";
    const finish = () => {
      if (!segment) return;
      line += segment;
      fill += segment + `L${end},100H${start}Z`;
      segment = "";
    };
    points.forEach((v, i) => {
      if (v === null) { finish(); return; }
      end = xs[i].toFixed(2);
      if (!segment) start = end;
      segment += (segment ? "L" : "M") + end + "," + y(v).toFixed(2);
    });
    finish();
    return { line, fill };
  };
  return { ...path(primary), secondary: extra ? path(extra).line : "", second,
    empty, y, lo, hi, digits: Math.min(7, Math.max(1, 1 - Math.floor(Math.log10(hi - lo)))) };
}

export function ObservationPlot(p: Props) {
  const { frames, field, sample, range, joint, mini, zh } = p;
  const id = useId().replace(/[^a-zA-Z0-9]/g, "");
  const torque = field === "actuatorTorqueNm";
  const position = field === "positionRad";
  const unit = torque ? "N·m" : (p.angleUnit === "deg" ? "°" : "rad") + (field === "velocityRadS" ? "/s" : "");
  const scale = torque || p.angleUnit === "rad" ? 1 : 180 / Math.PI;
  const title = torque ? (zh ? "关节力矩" : "Torque") : position ? (zh ? "关节位置" : "Position")
    : field === "errorRad" ? (zh ? "跟踪误差" : "Error") : (zh ? "关节速度" : "Velocity");
  const g = useMemo(() => geometry(frames, range, field, joint, scale), [frames, range, field, joint, scale]);
  const digits = scale === 1 && !torque ? 4 : 2;
  const value = at(sample, field, joint, scale);
  const x = (time: number) => 100 * (time - range.startS) / (range.endS - range.startS);
  const pointer = (e: PointerEvent<HTMLDivElement>, phase: Parameters<Props["gesture"]>[0]) => {
    if (!e.isPrimary || (phase === "start" && e.button !== 0)) return;
    if (phase === "start") e.currentTarget.setPointerCapture(e.pointerId);
    const rect = e.currentTarget.getBoundingClientRect();
    p.gesture(phase, Math.min(1, Math.max(0, (e.clientX - rect.left) / rect.width)));
  };
  const side = g.second && at(sample, g.second, joint, scale);
  const desc = `J${joint + 1} ${title} ${numberText(value, digits)} ${unit}`;
  return <article className="obs-plot" data-field={field} data-mini={!!mini}
    data-time={sample?.elapsedS} data-sim-time={sample?.simulationTimeS} data-value={sample?.[field]?.[joint] ?? ""}>
    {!mini && <header>
      <strong><svg width="17" height="17" viewBox="0 0 20 20" aria-hidden="true">
        <path stroke="currentColor" strokeWidth="1.7" strokeLinecap="round" strokeLinejoin="round" fill="none"
          d={torque ? "M1 11h4L8 3l4 14 3-8 2 2h2" : "M2 3v14h16M5 12l4-5 4 3 5-7"}/>
      </svg>{title}</strong>
      {g.secondary && <span className="obs-comparison">{position ? (zh ? "目标" : "Target") : (zh ? "补偿" : "Comp.")} <b>{numberText(side, digits)}</b></span>}
      {position && g.secondary && <span>{zh ? "误差" : "Error"} <b>{numberText(at(sample,"errorRad",joint,scale), digits)}</b></span>}
      <output aria-label={desc}><small>{position ? (zh ? "实际" : "Actual") : torque ? (zh ? "执行器" : "Actuator") : ""}</small> {numberText(value, digits)}<small> {unit}</small></output>
    </header>}
    <div className="obs-graph" aria-label={desc} role="group" tabIndex={0}
      onKeyDown={e => {
        if (["ArrowLeft", "ArrowRight", "Escape"].includes(e.key)) {
          e.preventDefault(); p.step(e.key === "Escape" ? 0 : e.key === "ArrowLeft" ? -1 : 1);
        }
      }} onPointerDown={e => pointer(e,"start")} onPointerMove={e => pointer(e,"move")}
      onPointerUp={e => pointer(e,"end")} onPointerCancel={e => pointer(e,"cancel")}
      onPointerLeave={e => pointer(e,"leave")} onBlur={() => p.gesture("leave",0)}>
      {!g.empty && (mini ? [0,1] : [0,.5,1]).map(f => <span key={f} className="obs-y" style={{top: f*100+"%"}}>
        {numberText(g.hi - f * (g.hi - g.lo), g.digits)}</span>)}
      <svg className="obs-traces" viewBox="0 0 1000 100" preserveAspectRatio="none" aria-hidden="true">
        <defs><linearGradient id={id} x2="0" y2="1">
          <stop stopColor="currentColor" stopOpacity=".14"/><stop offset="1" stopColor="currentColor" stopOpacity=".015"/>
        </linearGradient></defs>
        <path fill={`url(#${id})`} d={g.fill}/>
        <path stroke="currentColor" strokeWidth={mini ? 1.55 : 2} strokeLinejoin="round" strokeLinecap="round" vectorEffect="non-scaling-stroke" fill="none" d={g.line}/>
        {g.secondary && <path stroke="var(--fg-dim)" strokeWidth="1.45" strokeDasharray="5 4" vectorEffect="non-scaling-stroke" fill="none" d={g.secondary}/>}
      </svg>
      {g.empty && <span className="obs-none">{zh ? "暂无数据" : "No data"}</span>}
      {p.marks.map((m, i) => <i key={m.request_id} className="obs-mark" style={{left:x(m.elapsed_s)+"%"}} title={`${m.key} = ${m.value} · ${m.elapsed_s} s`}>
        {!mini && (i === p.marks.length-1 || x(p.marks[i+1].elapsed_s) - x(m.elapsed_s) > 25) && <span style={{transform:x(m.elapsed_s)>72?"translateX(-100%)":""}}>{m.key.split("·").at(-1)} {m.value}</span>}
      </i>)}
      {p.selection && <i className="obs-drag" style={{left:x(p.selection.startS)+"%",width:x(p.selection.endS)-x(p.selection.startS)+"%"}}/>}
      {sample && <i className="obs-cursor" data-active={p.cursor} style={{left:x(sample.elapsedS)+"%"}}>
        {value !== null && <i style={{top:g.y(value)+"%"}}/>}
      </i>}
      {(mini ? [0,1] : [0,.25,.5,.75,1]).map(f => <span className="obs-x" data-minor={f===.25 || f===.75} key={f} style={{left:f*100+"%",transform:`translateX(-${f===0?0:f===1?100:50}%)`}}>
        {numberText(range.startS + (range.endS - range.startS)*f, range.endS-range.startS<1?3:2)}{f===1?" s":""}</span>)}
    </div>
    {mini && <b className="obs-mini-value">{numberText(value,digits)}</b>}
  </article>;
}
