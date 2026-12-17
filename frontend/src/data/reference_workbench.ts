/** Persistent observation context for the UR10 reference workbench.
 *
 * The view mounts only while the Verify step is visible. Dataset readiness,
 * selected trajectory/joint, source choice and an in-flight switch therefore
 * cannot live in that view's React state; they belong to this data layer.
 */
import { useSyncExternalStore } from "react";
import type { ReferenceDataset, ReferenceSummary } from "./reference";
import { fetchReferenceDataset, fetchReferenceSummary } from "./reference";
import type { ReferenceSource } from "../features/live_tracking/reference_math";
import { commands, getState as getAppState } from "./store";

export interface ReferenceWorkbenchState {
  summary: ReferenceSummary | null;
  summaryLoading: boolean;
  summaryError: string;
  dataset: ReferenceDataset | null;
  desiredIndex: number | null;
  loading: boolean;
  switching: boolean;
  error: string;
  retryIndex: number | null;
  selectedJoint: number;
  sources: Record<number, ReferenceSource>;
}

let state: ReferenceWorkbenchState = {
  summary: null,
  summaryLoading: false,
  summaryError: "",
  dataset: null,
  desiredIndex: null,
  loading: false,
  switching: false,
  error: "",
  retryIndex: null,
  selectedJoint: 0,
  sources: {},
};

const listeners = new Set<() => void>();
let datasetRequest = 0;
let summaryRequest: Promise<void> | null = null;

function setState(partial: Partial<ReferenceWorkbenchState>): void {
  state = { ...state, ...partial };
  for (const listener of listeners) listener();
}

export function getReferenceWorkbenchState(): ReferenceWorkbenchState {
  return state;
}

export function useReferenceWorkbench<T>(selector: (value: ReferenceWorkbenchState) => T): T {
  return useSyncExternalStore(
    (listener) => {
      listeners.add(listener);
      return () => listeners.delete(listener);
    },
    () => selector(state),
    () => selector(state),
  );
}

export function referenceIndexFromParameters(
  parameters: { parameters?: Record<string, { parameter?: string; plugin_id?: string; value?: number }> } | null | undefined,
): number | null {
  const entry = Object.entries(parameters?.parameters ?? {}).find(([key, item]) =>
    item?.parameter === "trajectory"
    && (item?.plugin_id === "reference_replay_player" || key.includes("reference_replay_player")));
  return entry && Number.isFinite(entry[1].value) ? Math.round(entry[1].value!) : null;
}

export function referenceWorkbenchReady(index: number | null): boolean {
  return index !== null
    && state.desiredIndex === index
    && state.dataset?.index === index
    && !state.loading
    && !state.switching
    && !state.error;
}

export function ensureReferenceSummary(): void {
  if (state.summary || summaryRequest) return;
  setState({ summaryLoading: true, summaryError: "" });
  summaryRequest = fetchReferenceSummary()
    .then((summary) => setState({ summary, summaryLoading: false }))
    .catch((error: unknown) => setState({
      summaryLoading: false,
      summaryError: error instanceof Error ? error.message : String(error),
    }))
    .finally(() => { summaryRequest = null; });
}

/** Request one dataset. Stale responses are ignored (only the latest index wins). */
export function selectReferenceIndex(index: number | null): void {
  if (index === null) {
    datasetRequest += 1;
    setState({ desiredIndex: null, loading: false, error: "" });
    return;
  }
  const normalized = Math.max(0, Math.round(index));
  if (state.desiredIndex === normalized
      && (state.loading || (state.dataset?.index === normalized && !state.error))) return;
  const token = ++datasetRequest;
  setState({ desiredIndex: normalized, loading: true, error: "" });
  void fetchReferenceDataset(normalized)
    .then((dataset) => {
      if (token !== datasetRequest || state.desiredIndex !== normalized) return;
      if (dataset.index !== normalized) throw new Error("Reference index mismatch");
      setState({ dataset, loading: false, error: "" });
    })
    .catch((error: unknown) => {
      if (token !== datasetRequest || state.desiredIndex !== normalized) return;
      setState({
        loading: false,
        error: `load_failed: ${error instanceof Error ? error.message : String(error)}`,
      });
    });
}

export function setSelectedReferenceJoint(joint: number): void {
  const normalized = Math.max(0, Math.min(5, Math.round(joint)));
  if (normalized !== state.selectedJoint) setState({ selectedJoint: normalized });
}

export function setReferenceSource(index: number, source: ReferenceSource): void {
  setState({ sources: { ...state.sources, [index]: source } });
}

export function setReferenceError(error: string): void {
  if (state.error !== error) setState({ error });
}

export function clearReferenceError(): void {
  if (state.error) setState({ error: "" });
}

/**
 * Switch the backend trajectory and wait for both a new run id and elapsed 0.
 * The operation continues even if Verify is unmounted while it is in flight.
 */
export async function switchReferenceTrajectory(nextIndex: number, force = false): Promise<void> {
  if (state.switching || (!force && state.desiredIndex === nextIndex)) return;
  const current = getAppState();
  const entry = Object.entries(current.parameters.data?.parameters ?? {}).find(([key, item]) =>
    item?.parameter === "trajectory"
    && (item?.plugin_id === "reference_replay_player" || key.includes("reference_replay_player")));
  if (!entry) {
    setState({ error: "switch_failed" });
    return;
  }
  const previousRunId = current.liveTracking.runId;
  setState({ switching: true, error: "", retryIndex: null });
  try {
    const update = await commands.updateParameters({ [entry[0]]: nextIndex });
    if (!update.passed) throw new Error(update.description);
    const acceptedBy = Date.now() + 5000;
    while (referenceIndexFromParameters(getAppState().parameters.data) !== nextIndex) {
      if (Date.now() >= acceptedBy || getAppState().liveTracking.runId !== previousRunId)
        throw new Error("Reference parameter not confirmed");
      await new Promise(resolve => setTimeout(resolve, 40));
    }
    if (getAppState().liveTracking.runId !== previousRunId) throw new Error("Run changed");
    const reset = await commands.controlSimulation("reset");
    if (!reset.passed) throw new Error(reset.description);
    const deadline = Date.now() + 8000;
    let confirmed = false;
    while (Date.now() < deadline) {
      const now = getAppState();
      const selected = Object.values(now.parameters.data?.parameters ?? {}).some((item) =>
        item?.parameter === "trajectory"
        && item?.plugin_id === "reference_replay_player"
        && Math.round(Number(item.value)) === nextIndex);
      if (selected && now.liveTracking.runId !== previousRunId && now.parameters.data?.run_id === now.liveTracking.runId
          && Math.abs(now.liveTracking.elapsedS) <= 1e-9) {
        confirmed = true;
        break;
      }
      await new Promise((resolve) => setTimeout(resolve, 40));
    }
    if (!confirmed) throw new Error("reference switch timeout");
    setState({ switching: false, retryIndex: null });
    selectReferenceIndex(nextIndex);
  } catch (error) {
    console.warn("reference trajectory switch failed", error);
    setState({ switching: false, error: "switch_failed", retryIndex: nextIndex });
  }
}

/** Test/reset hook; avoid leaking a workbench between isolated browser checks. */
export function resetReferenceWorkbenchState(): void {
  datasetRequest += 1;
  summaryRequest = null;
  state = {
    summary: null,
    summaryLoading: false,
    summaryError: "",
    dataset: null,
    desiredIndex: null,
    loading: false,
    switching: false,
    error: "",
    retryIndex: null,
    selectedJoint: 0,
    sources: {},
  };
  for (const listener of listeners) listener();
}
