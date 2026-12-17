/** A-owned binding between the shared store and B's presentation-only panel. */
import { workspaceId } from "../data/observation";
import { observe, useStore } from "../data/store";
import { useEffect, useState } from "react";
import { LiveTrackingPanel } from "../features/live_tracking/LiveTrackingPanel";
import { useLanguage } from "./i18n";

export function LiveTrackingView() {
  const tracking = useStore((s) => s.liveTracking);
  const connected = useStore((s) => s.connection === "connected");
  const workspace = useStore(workspaceId);
  const table = useStore(s => s.parameters.data);
  const [tick, setTick] = useState(Date.now);
  useEffect(() => {
    // Freshness is wall-clock information, independent of the plot's sim time.
    const timer = window.setInterval(() => setTick(Date.now()), 200);
    return () => window.clearInterval(timer);
  }, []);
  const locale = useLanguage();
  const active = table?.run_id === tracking.runId ? table : null;
  return <LiveTrackingPanel
    key={workspace + "/" + tracking.runId}
    workspace={workspace}
    parameters={active?.parameters ?? {}}
    outcomes={active?.outcomes ?? []}
    apply={(key, value) => observe("apply",key,value)}
    save={tracking.sourceKind === "project" ? () => observe("export") : undefined}
    runId={tracking.runId}
    experimentName={tracking.experimentName}
    modelName={tracking.modelName}
    status={tracking.status}
    connected={connected}
    locale={locale}
    jointNames={tracking.jointNames}
    samples={tracking.samples}
    elapsedS={tracking.elapsedS}
    durationS={tracking.durationS}
    dataAgeS={tracking.receivedAtMs === null ? null : Math.max(0, (tick - tracking.receivedAtMs) / 1000)}
    compensationState={tracking.compensationState}
  />;
}
