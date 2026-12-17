/**
 * Per-workspace display preferences for the observation workbench (UI-06).
 *
 * The data layer owns only what should survive a view switch / replay /
 * sidebar collapse / parameter pane / chart enlarge-restore:
 *   joint, angle unit, time window, view id, expanded tools, scroll position.
 *
 * Run-scoped state (samples, cursor, selection range) deliberately stays in
 * `live_tracking.ts` and is cleared by a run-id change.  This module never
 * reads the run history and `emptyTrackingHistory()` never touches it.
 *
 * A supplies a stable `workspaceId` (for example the current project id);
 * the caller validates a joint only when a *loaded* joint list changes.
 * `jointNames === null | undefined` means "not loaded yet": keep the stored
 * selection untouched.  The first authoritative list that really lacks the
 * old joint falls back to J1 and returns a structured fallback record so A
 * can show an explicit notice.
 */

// ASCII persistent key (naming policy).  The previous Chinese key is still
// read for users who saved preferences in the first delivery; it is migrated
// only after the new key has been written successfully.
export const TRACKING_PREFERENCES_STORAGE_KEY = "yubi.trackingPreferences";
export const TRACKING_PREFERENCES_LEGACY_STORAGE_KEY = "\u9a6d\u81c2.\u89c2\u6d4b\u504f\u597d";
export const TRACKING_PREFERENCES_VERSION = 1;
export const TRACKING_WINDOW_OPTIONS = [10, 30, 60] as const;

export type TrackingAngleUnit = "deg" | "rad";
export type TrackingWindowSeconds = typeof TRACKING_WINDOW_OPTIONS[number];
/** A views the panel can show ("single", "all", ...); kept open for A/B. */
export type TrackingViewId = string;

export interface TrackingPreferences {
  /** Zero-based index into the scalar hinge-joint list. */
  jointIndex: number;
  /** Stored with the index: name identity survives reordering and model swaps. */
  jointName: string;
  angleUnit: TrackingAngleUnit;
  windowSeconds: TrackingWindowSeconds;
  view: TrackingViewId;
  /** Ids of expanded tool/accordion sections (deduplicated). */
  expandedTools: string[];
  /** Sidebar scroll offset in pixels; restored after remount. */
  scrollTop: number;
}

export interface TrackingPreferencePatch {
  jointIndex?: number;
  jointName?: string;
  angleUnit?: TrackingAngleUnit;
  windowSeconds?: TrackingWindowSeconds;
  view?: TrackingViewId;
  expandedTools?: readonly string[];
  scrollTop?: number;
}

export interface TrackingPreferenceStorage {
  getItem(key: string): string | null;
  setItem(key: string, value: string): void;
  removeItem?(key: string): void;
}

const DEFAULT_VIEW: TrackingViewId = "single";

export function defaultTrackingPreferences(): TrackingPreferences {
  return {
    jointIndex: 0,
    jointName: "",
    angleUnit: "deg",
    windowSeconds: 10,
    view: DEFAULT_VIEW,
    expandedTools: [],
    scrollTop: 0,
  };
}

export const DEFAULT_TRACKING_PREFERENCES: Readonly<TrackingPreferences> =
  Object.freeze({ ...defaultTrackingPreferences(), expandedTools: Object.freeze([]) as unknown as string[] });

/** In-memory fallback so view switches work when localStorage is unavailable. */
const memoryStore = new Map<string, string>();
const memoryStorage: TrackingPreferenceStorage = {
  getItem: (key) => memoryStore.get(key) ?? null,
  setItem: (key, value) => { memoryStore.set(key, value); },
  removeItem: (key) => { memoryStore.delete(key); },
};

function resolveStorage(storage?: TrackingPreferenceStorage | null): TrackingPreferenceStorage {
  if (storage !== undefined && storage !== null) return storage;
  try {
    if (typeof window !== "undefined" && window.localStorage) return window.localStorage;
  } catch {
    /* storage blocked (private mode, sandboxed webview): use memory */
  }
  return memoryStorage;
}

/**
 * Failed writes live in this per-storage session overlay until a later write
 * succeeds.  This is why a quota/privacy error cannot make the next read fall
 * back to an older persisted value.  A cleared workspace uses `null` as a
 * tombstone so it reads as the defaults for the rest of the session.
 */
const sessionOverlays = new WeakMap<object, Map<string, TrackingPreferences | null>>();

function overlayFor(storage: TrackingPreferenceStorage): Map<string, TrackingPreferences | null> {
  let overlay = sessionOverlays.get(storage);
  if (!overlay) {
    overlay = new Map();
    sessionOverlays.set(storage, overlay);
  }
  return overlay;
}

function workspaceKey(workspaceId: string): string {
  const key = String(workspaceId ?? "").trim();
  return key || "__default__";
}

interface StoredEnvelope {
  version: number;
  workspaces: Record<string, unknown>;
}

function isRecord(value: unknown): value is Record<string, unknown> {
  return !!value && typeof value === "object" && !Array.isArray(value);
}

function emptyEnvelope(): StoredEnvelope {
  return { version: TRACKING_PREFERENCES_VERSION, workspaces: {} };
}

function parseEnvelope(raw: string | null): StoredEnvelope | null {
  if (!raw) return null;
  try {
    const decoded: unknown = JSON.parse(raw);
    if (isRecord(decoded) && isRecord(decoded.workspaces)) {
      return { version: TRACKING_PREFERENCES_VERSION, workspaces: { ...decoded.workspaces } };
    }
  } catch {
    /* malformed old value: start clean, never break the view */
  }
  return null;
}

function safeGet(storage: TrackingPreferenceStorage, key: string): string | null {
  try {
    return storage.getItem(key);
  } catch {
    return null;
  }
}

function safeSet(storage: TrackingPreferenceStorage, key: string, value: string): boolean {
  try {
    storage.setItem(key, value);
    return true;
  } catch {
    return false;
  }
}

function safeRemove(storage: TrackingPreferenceStorage, key: string): void {
  try {
    storage.removeItem?.(key);
  } catch {
    /* the migrated new key is already in place; leaving the old key is harmless */
  }
}

/** Read the new key; if it is absent, read the legacy key and try to migrate. */
function readEnvelope(storage: TrackingPreferenceStorage): StoredEnvelope {
  const current = parseEnvelope(safeGet(storage, TRACKING_PREFERENCES_STORAGE_KEY));
  if (current) return current;
  const legacyRaw = safeGet(storage, TRACKING_PREFERENCES_LEGACY_STORAGE_KEY);
  const legacy = parseEnvelope(legacyRaw);
  if (!legacy) return emptyEnvelope();
  // Only after a successful write to the new key may the old key be removed.
  // A failed migration leaves the original value untouched and still readable.
  if (legacyRaw !== null
      && safeSet(storage, TRACKING_PREFERENCES_STORAGE_KEY, legacyRaw)) {
    safeRemove(storage, TRACKING_PREFERENCES_LEGACY_STORAGE_KEY);
  }
  return legacy;
}

function applyOverlay(storage: TrackingPreferenceStorage, envelope: StoredEnvelope): StoredEnvelope {
  for (const [key, value] of overlayFor(storage)) {
    if (value === null) delete envelope.workspaces[key];
    else envelope.workspaces[key] = value;
  }
  return envelope;
}

/** Drop non-finite / out-of-range values; keep a usable partial preference. */
export function sanitizeTrackingPreferences(value: unknown): TrackingPreferences {
  const source = isRecord(value) ? value : {};
  const jointIndex = typeof source.jointIndex === "number" && Number.isFinite(source.jointIndex)
    ? Math.max(0, Math.floor(source.jointIndex)) : 0;
  const jointName = typeof source.jointName === "string" ? source.jointName.slice(0, 512) : "";
  const angleUnit: TrackingAngleUnit = source.angleUnit === "rad" ? "rad" : "deg";
  const windowValue = source.windowSeconds;
  const windowSeconds = (TRACKING_WINDOW_OPTIONS as readonly number[]).includes(windowValue as number)
    ? windowValue as TrackingWindowSeconds : 10;
  const view = typeof source.view === "string" && source.view.trim()
    ? source.view.slice(0, 80) : DEFAULT_VIEW;
  const expandedTools = Array.isArray(source.expandedTools)
    ? [...new Set(source.expandedTools
      .filter((item): item is string => typeof item === "string" && item.length > 0)
      .map((item) => item.slice(0, 128)))].slice(0, 64)
    : [];
  const scrollTop = typeof source.scrollTop === "number" && Number.isFinite(source.scrollTop)
    ? Math.min(10_000_000, Math.max(0, source.scrollTop)) : 0;
  return { jointIndex, jointName, angleUnit, windowSeconds, view, expandedTools, scrollTop };
}

export function readTrackingPreferences(workspaceId: string,
  storage?: TrackingPreferenceStorage | null): TrackingPreferences {
  const store = resolveStorage(storage);
  const key = workspaceKey(workspaceId);
  const overlay = overlayFor(store);
  if (overlay.has(key)) {
    const pending = overlay.get(key);
    return pending === null || pending === undefined
      ? defaultTrackingPreferences()
      : sanitizeTrackingPreferences(pending);
  }
  const envelope = readEnvelope(store);
  return sanitizeTrackingPreferences(envelope.workspaces[key]);
}

export function writeTrackingPreferences(workspaceId: string, preferences: TrackingPreferences,
  storage?: TrackingPreferenceStorage | null): TrackingPreferences {
  const store = resolveStorage(storage);
  const key = workspaceKey(workspaceId);
  const normalized = sanitizeTrackingPreferences(preferences);
  const envelope = applyOverlay(store, readEnvelope(store));
  envelope.workspaces[key] = normalized;
  if (safeSet(store, TRACKING_PREFERENCES_STORAGE_KEY, JSON.stringify(envelope))) {
    // The merged writes (including any earlier failed ones) are durable now.
    overlayFor(store).clear();
  } else {
    // Quota / privacy mode: the current session must still return this newer
    // value instead of the older persisted one.
    overlayFor(store).set(key, normalized);
  }
  return normalized;
}

export function updateTrackingPreferences(workspaceId: string, patch: TrackingPreferencePatch,
  storage?: TrackingPreferenceStorage | null): TrackingPreferences {
  const current = readTrackingPreferences(workspaceId, storage);
  const next: TrackingPreferences = { ...current };
  if (patch.jointIndex !== undefined) {
    next.jointIndex = patch.jointIndex;
    // Index-only updates must not keep a stale name that would win at the
    // next validation; set a name together or clear the old one.
    if (patch.jointName === undefined) next.jointName = "";
  }
  if (patch.jointName !== undefined) next.jointName = patch.jointName;
  if (patch.angleUnit !== undefined) next.angleUnit = patch.angleUnit;
  if (patch.windowSeconds !== undefined) next.windowSeconds = patch.windowSeconds;
  if (patch.view !== undefined) next.view = patch.view;
  if (patch.expandedTools !== undefined) next.expandedTools = [...patch.expandedTools];
  if (patch.scrollTop !== undefined) next.scrollTop = patch.scrollTop;
  return writeTrackingPreferences(workspaceId, next, storage);
}

/** Select one joint from a loaded list, storing both index and stable name. */
export function selectTrackingJoint(workspaceId: string, jointIndex: number,
  jointNames: readonly string[], storage?: TrackingPreferenceStorage | null): TrackingPreferences {
  if (!Number.isInteger(jointIndex) || jointIndex < 0 || jointIndex >= jointNames.length) {
    return readTrackingPreferences(workspaceId, storage);
  }
  return updateTrackingPreferences(workspaceId, {
    jointIndex, jointName: jointNames[jointIndex],
  }, storage);
}

export type TrackingJointResolutionStatus = "pending" | "valid" | "fallback" | "empty";

export interface TrackingJointFallback {
  fromIndex: number;
  fromName: string;
  toIndex: number;
  toName: string;
}

export interface TrackingJointResolution {
  status: TrackingJointResolutionStatus;
  /** Effective zero-based index; -1 when a loaded list has no usable joint. */
  index: number;
  name: string;
  /** True when the stored selection should be written back. */
  changed: boolean;
  fallback: TrackingJointFallback | null;
}

/**
 * Validate a stored joint selection against the current joint list.
 *
 * - `null`/`undefined` list = still loading: preserve selection (`pending`).
 * - loaded list containing the stored name = valid (name wins over index).
 * - loaded list really missing that joint = fallback to J1 with a notice record.
 * - a loaded empty list has no fallback target (`empty`, index -1).
 */
export function validateTrackingJoint(
  preference: Pick<TrackingPreferences, "jointIndex" | "jointName">,
  jointNames: readonly string[] | null | undefined,
): TrackingJointResolution {
  if (jointNames == null) {
    return {
      status: "pending", index: preference.jointIndex, name: preference.jointName,
      changed: false, fallback: null,
    };
  }
  if (jointNames.length === 0) {
    return { status: "empty", index: -1, name: "", changed: false, fallback: null };
  }
  const storedName = typeof preference.jointName === "string" ? preference.jointName : "";
  if (storedName) {
    const found = jointNames.indexOf(storedName);
    if (found >= 0) {
      return {
        status: "valid", index: found, name: storedName,
        changed: found !== preference.jointIndex, fallback: null,
      };
    }
  } else if (Number.isInteger(preference.jointIndex)
      && preference.jointIndex >= 0 && preference.jointIndex < jointNames.length) {
    return {
      status: "valid", index: preference.jointIndex, name: jointNames[preference.jointIndex],
      changed: preference.jointName !== jointNames[preference.jointIndex], fallback: null,
    };
  }
  const fromIndex = Number.isInteger(preference.jointIndex) ? preference.jointIndex : -1;
  return {
    status: "fallback", index: 0, name: jointNames[0], changed: true,
    fallback: {
      fromIndex,
      fromName: storedName || (fromIndex >= 0 ? `J${fromIndex + 1}` : ""),
      toIndex: 0,
      toName: jointNames[0],
    },
  };
}

/**
 * Read a workspace preference, validate its joint when the list is
 * authoritative and persist only a real fallback. Returns the preferences
 * A should render plus the structured notice (if any).
 */
export function reconcileTrackingJoint(
  workspaceId: string,
  jointNames: readonly string[] | null | undefined,
  storage?: TrackingPreferenceStorage | null,
): { preferences: TrackingPreferences; resolution: TrackingJointResolution } {
  const preferences = readTrackingPreferences(workspaceId, storage);
  const resolution = validateTrackingJoint(preferences, jointNames);
  if (resolution.status === "fallback" && resolution.changed) {
    const next = writeTrackingPreferences(workspaceId, {
      ...preferences, jointIndex: resolution.index, jointName: resolution.name,
    }, storage);
    return { preferences: next, resolution };
  }
  if (resolution.status === "valid" && resolution.changed) {
    const next = writeTrackingPreferences(workspaceId, {
      ...preferences, jointIndex: resolution.index, jointName: resolution.name,
    }, storage);
    return { preferences: next, resolution };
  }
  return { preferences, resolution };
}

/** Delete one workspace's preferences. Reset-run flows must NEVER call this. */
export function clearTrackingPreferences(workspaceId: string,
  storage?: TrackingPreferenceStorage | null): void {
  const store = resolveStorage(storage);
  const key = workspaceKey(workspaceId);
  const envelope = applyOverlay(store, readEnvelope(store));
  delete envelope.workspaces[key];
  if (safeSet(store, TRACKING_PREFERENCES_STORAGE_KEY, JSON.stringify(envelope))) {
    overlayFor(store).clear();
  } else {
    // Tombstone: the default preference is the current session's truth even
    // though the old persisted value could not be deleted.
    overlayFor(store).set(key, null);
  }
}
