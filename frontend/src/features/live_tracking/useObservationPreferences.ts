import { useLayoutEffect, useRef, useState } from "react";
import { readTrackingPreferences, reconcileTrackingJoint, updateTrackingPreferences,
  type TrackingPreferencePatch, type TrackingJointFallback } from "../../data/tracking_preferences";

export function useObservationPreferences(workspace: string, names: readonly string[] | null) {
  const root = useRef<HTMLElement>(null);
  const [prefs, setPrefs] = useState(() => readTrackingPreferences(workspace));
  const [fallback, setFallback] = useState<TrackingJointFallback | null>(null);
  useLayoutEffect(() => {
    const result = reconcileTrackingJoint(workspace, names);
    if (result.resolution.fallback) setFallback(result.resolution.fallback);
    setPrefs(result.preferences);
  }, [workspace, names]);
  useLayoutEffect(() => {
    const panel = root.current?.closest<HTMLElement>(".sidebar-scroll, .workbench-content");
    if (!panel) return;
    const element = root.current;
    const resize = new ResizeObserver(() => {
      if (panel.clientHeight) element?.style.setProperty("--obs-available", panel.clientHeight + "px");
    });
    resize.observe(panel);
    const restore = () => { panel.scrollTop = readTrackingPreferences(workspace).scrollTop; };
    restore();
    const frame = requestAnimationFrame(restore);
    let timer = 0;
    let last = readTrackingPreferences(workspace).scrollTop;
    const save = () => updateTrackingPreferences(workspace, { scrollTop: last });
    const scroll = () => {
      if (!panel.clientHeight) return;
      last = panel.scrollTop;
      clearTimeout(timer);
      timer = window.setTimeout(save, 120);
    };
    panel.addEventListener("scroll", scroll);
    return () => {
      resize.disconnect();
      cancelAnimationFrame(frame);
      panel.removeEventListener("scroll", scroll);
      clearTimeout(timer);
      save();
    };
  }, [workspace]);
  const update = (changes: TrackingPreferencePatch) => setPrefs(updateTrackingPreferences(workspace, changes));
  const tool = (id: string, open: boolean) => {
    const previous = readTrackingPreferences(workspace).expandedTools.filter(t => t !== id);
    update({ expandedTools: open ? [...previous, id] : previous });
  };
  return { root, prefs, update, tool, fallback, clearFallback: () => setFallback(null) };
}
