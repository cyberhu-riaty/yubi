/** Bind the active replay, immutable dataset and persistent observation context. */
import { useEffect, useState } from "react";
import { workspaceId } from "../data/observation";
import { commands, useStore } from "../data/store";
import type { ReferenceSource } from "../features/live_tracking/reference_math";
import { ReferenceComparisonPanel } from "../features/live_tracking/ReferenceComparisonPanel";
import { referenceComparisonLabels } from "../features/live_tracking/reference_labels";
import {
  clearReferenceError,
  ensureReferenceSummary,
  referenceIndexFromParameters,
  referenceWorkbenchReady,
  selectReferenceIndex,
  setReferenceSource,
  setSelectedReferenceJoint,
  switchReferenceTrajectory,
  useReferenceWorkbench,
} from "../data/reference_workbench";
import { useLanguage } from "./i18n";

export function ReferenceComparisonView() {
  const workspace = useStore(workspaceId);
  const tracking = useStore((s) => s.liveTracking);
  const parameters = useStore((s) => s.parameters.data);
  const connected = useStore((s) => s.connection === "connected");
  const result = useStore((s) => s.referenceResult);
  const automaticDirectory = useStore((s) => s.experiment.data?.result_directory ?? "");
  const locale = useLanguage();
  const labels = referenceComparisonLabels[locale];
  const workbench = useReferenceWorkbench((state) => state);
  const backendIndex = referenceIndexFromParameters(parameters);
  const [localError, setLocalError] = useState("");
  const [requestId, setRequestId] = useState("");
  const [manualDirectory, setManualDirectory] = useState("");
  const [exportBusy, setExportBusy] = useState(false);

  // The store starts the request as soon as all run identities agree.
  useEffect(() => {
    if (!requestId || result?.request_id !== requestId) return;
    if (result.status === "saved") { setManualDirectory(result.directory); setExportBusy(false); }
    else if (result.status === "error") { setLocalError(result.error); setExportBusy(false); }
    else if (result.status === "opened") setExportBusy(false);
  }, [result, requestId]);
  useEffect(() => { if (!connected) setExportBusy(false); }, [connected]);
  useEffect(() => {
    setManualDirectory("");
    setRequestId("");
    setExportBusy(false);
  }, [tracking.runId]);
  useEffect(() => { if (automaticDirectory) setManualDirectory(""); }, [automaticDirectory]);

  const switchTrajectory = async (next: number) => {
    if (next === backendIndex || workbench.switching || backendIndex === null) return;
    if (tracking.status === "running") { setLocalError(labels.selectorLocked); return; }
    setLocalError("");
    clearReferenceError();
    await switchReferenceTrajectory(next);
  };

  const resultDirectory = manualDirectory || automaticDirectory;
  const perform = async (action: "export" | "open_results",
                        source: ReferenceSource = "archive", until = -1, joint = 0) => {
    if (backendIndex === null || exportBusy) return;
    const id = crypto.randomUUID();
    setRequestId(id);
    setExportBusy(true);
    setLocalError("");
    try {
      const receipt = await commands.reference({
        action, request_id: id, index: backendIndex, source, until_s: until, joint,
        run_id: tracking.runId, directory: resultDirectory,
      });
      if (!receipt.passed) throw new Error(receipt.description);
    } catch (error) {
      setExportBusy(false);
      setLocalError(error instanceof Error ? error.message : String(error));
    }
  };

  const ready = referenceWorkbenchReady(backendIndex);
  const waiting = backendIndex !== null && !workbench.error
    && (workbench.switching || workbench.loading || workbench.desiredIndex !== backendIndex);
  const dataset = ready || (backendIndex !== null && workbench.dataset?.index === backendIndex
    && !workbench.switching && !workbench.error)
    ? workbench.dataset : null;
  const error = localError
    || (backendIndex === null ? (locale === 'zh' ? '找不到参考轨迹编号' : 'Reference index missing') : '')
    || (workbench.error === "switch_failed" ? labels.switchFailed
      : workbench.error.startsWith("load_failed:")
        ? `${labels.loadFailed}: ${workbench.error.slice("load_failed:".length).trim()}`
        : workbench.error)
    || (workbench.summaryError ? `${labels.loadFailed}: ${workbench.summaryError}` : "");

  if (!ready || !workbench.summary) {
    const zh = locale === "zh";
    return <div role="status" className="obs-wait" data-step="dataset">
      <strong>{zh ? "UR10 实机存档回放" : "UR10 archive replay"}</strong>
      <span>{error || (workbench.switching ? (zh ? "正在切换轨迹" : "Switching trajectory") :
        (zh ? "正在核对参考数据" : "Verifying reference data"))}</span>
      {error && <button disabled={!connected} onClick={() => {
        if (workbench.summaryError) ensureReferenceSummary();
        if (workbench.retryIndex !== null) void switchReferenceTrajectory(workbench.retryIndex, true);
        else if (backendIndex !== null) selectReferenceIndex(backendIndex);
        else void commands.loadExperiment("ur10_reference_replay");
      }}>{zh ? "重试" : "Retry"}</button>}
    </div>;
  }
  return <ReferenceComparisonPanel
    workspace={workspace}
    dataset={dataset}
    summary={workbench.summary}
    selectedIndex={backendIndex ?? 0}
    locale={locale}
    currentTimeS={tracking.elapsedS}
    status={waiting ? "loading" : tracking.status}
    runId={tracking.runId}
    connected={connected}
    canSwitch={connected && tracking.status !== "running" && !waiting && !workbench.switching
      && backendIndex !== null}
    busy={waiting}
    error={error}
    onRetry={workbench.error === "switch_failed" && workbench.retryIndex !== null
      ? () => void switchReferenceTrajectory(workbench.retryIndex!, true) : undefined}
    onSelect={(next) => void switchTrajectory(next)}
    selectedJoint={workbench.selectedJoint}
    onSelectJoint={setSelectedReferenceJoint}
    selectedSource={backendIndex === null ? undefined : workbench.sources[backendIndex]}
    onSelectSource={(source) => {
      if (backendIndex !== null) setReferenceSource(backendIndex, source);
    }}
    resultDirectory={resultDirectory}
    exportBusy={exportBusy}
    onExport={(source, until, joint) => void perform("export", source, until, joint)}
    onOpenResults={() => void perform("open_results")}
  />;
}
