import type { ReferenceDataset } from "../../data/reference";
import { computeValueRange, upperBound, type ValueRange } from "./live_tracking_math";

export type ReferenceSource = "archive" | "recompute" | "corrected";

export function referenceColumn(dataset: ReferenceDataset, field: string, joint: number): Float64Array {
  return Float64Array.from(dataset.time_s, (_, i) => {
    const value = dataset.series[field]?.[i]?.[joint];
    return typeof value === "number" && Number.isFinite(value) ? value : NaN;
  });
}

export function subtractColumns(a: Float64Array, b: Float64Array): Float64Array {
  return Float64Array.from(a, (v, i) => Number.isFinite(v) && Number.isFinite(b[i]) ? v - b[i] : NaN);
}

/** Full-record scale is stable while samples are revealed; ticks use useful physical units. */
export function referenceValueRange(columns: readonly Float64Array[], times: Float64Array,
  minSpan: number, scale = 1, symmetric = false): ValueRange {
  const value = computeValueRange(columns, times, { startS: 0, endS: times.at(-1) ?? 1 }, scale,
    { includeZero: true, minSpan }) ?? { min: -minSpan / 2, max: minSpan / 2 };
  const span = Math.max(minSpan, value.max - value.min);
  const power = 10 ** Math.floor(Math.log10(span / 5));
  const step = [1, 2, 2.5, 5, 10].map(v => v * power).find(v => v >= span / 5) ?? power * 10;
  if (symmetric) {
    const extent = Math.ceil(Math.max(Math.abs(value.min), Math.abs(value.max)) / step) * step;
    return { min: -extent, max: extent, tickStep: step };
  }
  const min = Math.floor(value.min / step) * step;
  return { min, max: Math.ceil(value.max / step) * step, tickStep: step };
}

export function revealedSampleCount(times: Float64Array, elapsed: number): number {
  if (!Number.isFinite(elapsed)) return 0;
  const safeElapsed = Math.max(0, elapsed);
  const last = times.length ? times[times.length - 1] : Number.NaN;
  // A completed replay can report an elapsed value within float noise of the
  // last archived sample. Snap only that endpoint; a genuinely future middle
  // sample must stay hidden during a paused partial replay.
  const endpoint = Number.isFinite(last) && Math.abs(last - safeElapsed) <= 1e-9
    ? Math.max(last, safeElapsed)
    : safeElapsed;
  return upperBound(times, endpoint);
}
