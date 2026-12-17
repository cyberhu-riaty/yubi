import type { UIState } from "./store";

export interface OperationResult {
  request_id: string;
  run_id: string;
  elapsed_s: number;
  simulation_time_s: number;
  key: string;
  value?: number;
  directory?: string;
  error?: string;
}

export interface Opening {
  previous: string;
  experiment?: string;
  model?: string;
  displayName?: string;
  reset?: boolean;
  error?: string;
}

export const referenceKey = "ur10_reference_replay";

// Never infer a completed switch from a command receipt. Model, project,
// experiment, parameters and tracking arrive independently, even when paused.
export function openingStep(s: UIState) {
  const request = s.opening;
  const exp = s.experiment.data;
  const t = s.liveTracking;
  const project = s.project.data;
  const path = s.model.data?.current_path?.replaceAll("\\", "/");
  if (!t.runId || request?.previous === t.runId) return "run";
  if (request?.reset && t.elapsedS > 1e-8) return "reset";
  if (!exp || exp.run_id !== t.runId || (request?.experiment && exp.current !== request.experiment)
    || (request?.model && exp.current) || (exp.name || "") !== t.experimentName) return "experiment";
  if (exp.current || request?.model) {
    const expected = (request?.model || exp.model || "").replaceAll("\\", "/");
    if (!path || (expected && path !== expected && !path.endsWith("/" + expected))) return "model";
    if (!project || (exp.project && project.project !== exp.project)
        || project.model_path?.replaceAll("\\", "/") !== path) return "project";
  }
  if (exp.current === referenceKey && (t.sourceKind !== "reference_playback"
      || s.parameters.data?.run_id !== t.runId)) return "reference";
  return "";
}

export const confirmedTime = (s: UIState) => s.liveTracking.runId
  ? s.liveTracking.elapsedS : s.simulation.data?.simulation_time ?? 0;

export const workspaceId = (s: UIState) => (s.experiment.data?.current === referenceKey
  ? "reference/" : "tracking/") + (s.project.data?.project || s.model.data?.current_path
    || s.liveTracking.modelName || "default");
