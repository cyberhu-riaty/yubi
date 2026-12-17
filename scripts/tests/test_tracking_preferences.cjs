const assert = require("node:assert");
const { loadFrontendModule } = require("./frontend_test_loader.cjs");
const prefs = loadFrontendModule("data/tracking_preferences.ts");
const tracking = loadFrontendModule("data/live_tracking.ts");

function memoryStorage() {
  const values = new Map();
  return {
    getItem: (key) => values.has(key) ? values.get(key) : null,
    setItem: (key, value) => { values.set(key, String(value)); },
    dump: () => values,
  };
}

const JOINT_NAMES = [
  "shoulder_pan_joint", "shoulder_lift_joint", "elbow_joint",
  "wrist_1_joint", "wrist_2_joint", "wrist_3_joint",
];
const WS = "workspace:ur5e-demo";
const WS_B = "workspace:ur10-demo";

// --- per-workspace persistence, complete display state -----------------------
const storage = memoryStorage();
assert.deepEqual(prefs.readTrackingPreferences(WS, storage), prefs.defaultTrackingPreferences());
const saved = prefs.updateTrackingPreferences(WS, {
  jointIndex: 3, jointName: JOINT_NAMES[3], angleUnit: "rad", windowSeconds: 30,
  view: "all", expandedTools: ["velocity", "analysis", "velocity"], scrollTop: 120.5,
}, storage);
assert.equal(saved.jointIndex, 3);
assert.equal(saved.angleUnit, "rad");
assert.equal(saved.windowSeconds, 30);
assert.equal(saved.view, "all");
assert.deepEqual(saved.expandedTools, ["velocity", "analysis"], "expanded tools are de-duplicated");
assert.equal(saved.scrollTop, 120.5);
assert.deepEqual(prefs.readTrackingPreferences(WS, storage), saved);
assert.deepEqual(prefs.readTrackingPreferences(WS_B, storage), prefs.defaultTrackingPreferences(),
  "another workspace must not inherit this selection");

// View switch / sidebar collapse / opening the parameter pane / chart
// enlarge-restore re-read the same per-workspace record; none of them is a
// reset.  Simulate remounts simply by reading the persisted record again.
for (let remount = 0; remount < 4; remount++) {
  assert.deepEqual(prefs.readTrackingPreferences(WS, storage), saved);
}

// --- bad stored values are clamped, never allowed to break rendering --------
const dirty = prefs.sanitizeTrackingPreferences({
  jointIndex: -4, jointName: 5, angleUnit: "turn", windowSeconds: 17,
  view: "   ", expandedTools: ["a", "a", "", 7], scrollTop: -8,
});
assert.equal(dirty.jointIndex, 0);
assert.equal(dirty.jointName, "");
assert.equal(dirty.angleUnit, "deg");
assert.equal(dirty.windowSeconds, 10);
assert.equal(dirty.view, "single");
assert.deepEqual(dirty.expandedTools, ["a"]);
assert.equal(dirty.scrollTop, 0);

const broken = memoryStorage();
broken.setItem(prefs.TRACKING_PREFERENCES_STORAGE_KEY, "{not json");
assert.deepEqual(prefs.readTrackingPreferences(WS, broken), prefs.defaultTrackingPreferences());
prefs.updateTrackingPreferences(WS, { windowSeconds: 60 }, broken);
assert.equal(prefs.readTrackingPreferences(WS, broken).windowSeconds, 60);

const multi = memoryStorage();
prefs.updateTrackingPreferences(WS, { windowSeconds: 30 }, multi);
prefs.updateTrackingPreferences(WS_B, { windowSeconds: 60 }, multi);
assert.equal(prefs.readTrackingPreferences(WS, multi).windowSeconds, 30);
assert.equal(prefs.readTrackingPreferences(WS_B, multi).windowSeconds, 60);

// --- joint validation: name first, keep while loading, fallback after load --
let resolution = prefs.validateTrackingJoint(
  { jointIndex: 3, jointName: "wrist_1_joint" }, JOINT_NAMES);
assert.equal(resolution.status, "valid");
assert.equal(resolution.index, 3);
assert.equal(resolution.changed, false);

resolution = prefs.validateTrackingJoint({ jointIndex: 3, jointName: "wrist_1_joint" }, null);
assert.equal(resolution.status, "pending");
assert.equal(resolution.index, 3, "loading list must keep the stored selection");
assert.equal(resolution.changed, false);

resolution = prefs.validateTrackingJoint({ jointIndex: 3, jointName: "wrist_1_joint" }, []);
assert.equal(resolution.status, "empty");
assert.equal(resolution.index, -1);
assert.equal(resolution.changed, false, "an empty list does not destroy the stored selection");

const reordered = ["elbow_joint", "wrist_1_joint", "shoulder_pan_joint"];
resolution = prefs.validateTrackingJoint({ jointIndex: 0, jointName: "wrist_1_joint" }, reordered);
assert.equal(resolution.status, "valid");
assert.equal(resolution.index, 1, "joint name identity wins over a stale index");
assert.equal(resolution.changed, true);

resolution = prefs.validateTrackingJoint({ jointIndex: 4, jointName: "" }, JOINT_NAMES);
assert.equal(resolution.status, "valid");
assert.equal(resolution.index, 4);
assert.equal(resolution.name, "wrist_2_joint");
assert.equal(resolution.changed, true, "index-only selection is filled in with its name once known");

resolution = prefs.validateTrackingJoint(
  { jointIndex: 4, jointName: "wrist_2_joint" }, ["base_joint", "mid_joint", "tip_joint"]);
assert.equal(resolution.status, "fallback");
assert.equal(resolution.index, 0);
assert.equal(resolution.name, "base_joint");
assert.equal(resolution.changed, true);
assert.deepEqual(resolution.fallback, {
  fromIndex: 4, fromName: "wrist_2_joint", toIndex: 0, toName: "base_joint",
});

// A mis-typed index (with an empty name and no matching joint) falls back to J1.
resolution = prefs.validateTrackingJoint({ jointIndex: 9, jointName: "" }, JOINT_NAMES);
assert.equal(resolution.status, "fallback");
assert.equal(resolution.fallback.fromName, "J10");
assert.equal(resolution.index, 0);

// --- reconciliation persists a real fallback, but not pending/empty --------
const resume = memoryStorage();
prefs.updateTrackingPreferences(WS, {
  jointIndex: 4, jointName: "wrist_2_joint", angleUnit: "rad", windowSeconds: 30, view: "all",
  expandedTools: ["velocity"], scrollTop: 64,
}, resume);
let reconciled = prefs.reconcileTrackingJoint(WS, null, resume);
assert.equal(reconciled.resolution.status, "pending");
assert.equal(reconciled.preferences.jointIndex, 4);
reconciled = prefs.reconcileTrackingJoint(WS, [], resume);
assert.equal(reconciled.resolution.status, "empty");
assert.equal(prefs.readTrackingPreferences(WS, resume).jointIndex, 4,
  "an empty loading list must not overwrite the stored selection");
reconciled = prefs.reconcileTrackingJoint(WS, JOINT_NAMES, resume);
assert.equal(reconciled.resolution.status, "valid");
assert.equal(reconciled.preferences.jointIndex, 4, "UR10-style six-axis list keeps J5");

const loadedThree = ["base_joint", "mid_joint", "tip_joint"];
reconciled = prefs.reconcileTrackingJoint(WS, loadedThree, resume);
assert.equal(reconciled.resolution.status, "fallback");
assert.equal(reconciled.preferences.jointIndex, 0);
assert.equal(reconciled.preferences.jointName, "base_joint");
assert.equal(reconciled.preferences.angleUnit, "rad", "other display choices survive a joint fallback");
assert.equal(reconciled.preferences.windowSeconds, 30);
assert.equal(reconciled.preferences.view, "all");
assert.deepEqual(reconciled.preferences.expandedTools, ["velocity"]);
assert.equal(reconciled.preferences.scrollTop, 64);
assert.equal(prefs.readTrackingPreferences(WS, resume).jointName, "base_joint",
  "the fallback is written so a remount does not show the stale joint again");
reconciled = prefs.reconcileTrackingJoint(WS, loadedThree, resume);
assert.equal(reconciled.resolution.status, "valid", "a second validation must not report the fallback again");

// --- selecting a joint / updating only its index ----------------------------
const chosen = prefs.selectTrackingJoint(WS, 2, JOINT_NAMES, resume);
assert.equal(chosen.jointIndex, 2);
assert.equal(chosen.jointName, "elbow_joint");
assert.equal(chosen.angleUnit, "rad");
const unchanged = prefs.selectTrackingJoint(WS, 99, JOINT_NAMES, resume);
assert.equal(unchanged.jointIndex, 2);
const indexOnly = prefs.updateTrackingPreferences(WS, { jointIndex: 1 }, resume);
assert.equal(indexOnly.jointName, "", "an index-only update cannot keep a stale name");
assert.equal(prefs.validateTrackingJoint(indexOnly, JOINT_NAMES).index, 1);

// --- a new run clears history but keeps every display preference ------------
const frame = (runId, points, extra = {}) => ({
  run_id: runId, joint_names: ["hinge"], experiment_name: "", model_name: "UR5e",
  status: "running", elapsed_s: points.at(-1)?.elapsed_s ?? 0, duration_s: null,
  compensation_state: "unavailable", samples: points, ...extra,
});
const point = (index, time) => ({
  sample_index: index, elapsed_s: time, position_rad: [0.1], reference_rad: [null],
  velocity_rad_s: [0], error_rad: [null], actuator_torque_nm: [2], compensation_torque_nm: null,
});
let history = tracking.receiveTracking(tracking.emptyTrackingHistory(), frame("run-a", [point(1, 0)]), 10);
history = tracking.receiveTracking(history, frame("run-a", [point(1, 0), point(2, .05)]), 20);
assert.equal(history.samples.length, 2);
history = tracking.receiveTracking(history, frame("run-b", [point(1, 0)]), 30);
assert.equal(history.runId, "run-b");
assert.equal(history.samples.length, 1, "a new run id cannot inherit old samples");
assert.deepEqual(prefs.readTrackingPreferences(WS, resume), indexOnly,
  "the new run leaves display preferences untouched");
assert.equal(prefs.readTrackingPreferences(WS, resume).angleUnit, "rad");
assert.equal(prefs.readTrackingPreferences(WS, resume).windowSeconds, 30);
assert.equal(prefs.readTrackingPreferences(WS, resume).scrollTop, 64);

// --- clearing one workspace is explicit and scoped --------------------------
prefs.clearTrackingPreferences(WS, multi);
assert.equal(prefs.readTrackingPreferences(WS, multi).windowSeconds, 10);
assert.equal(prefs.readTrackingPreferences(WS_B, multi).windowSeconds, 60);

// --- F6: a failed browser-storage write must not lose the new choice --------
const restricted = { getItem: () => null, setItem: () => { throw new Error("QuotaExceededError"); } };
const restrictedSaved = prefs.updateTrackingPreferences("restricted-A", {
  jointIndex: 3, jointName: "wrist_1_joint", angleUnit: "rad", windowSeconds: 30,
}, restricted);
let restrictedRead = prefs.readTrackingPreferences("restricted-A", restricted);
assert.equal(restrictedRead.jointIndex, 3, "failed write: current session keeps the new joint");
assert.equal(restrictedRead.angleUnit, "rad");
assert.equal(restrictedRead.windowSeconds, 30);
assert.equal(restrictedRead.jointName, restrictedSaved.jointName);
// A component remount is another read in the same JS session.
restrictedRead = prefs.readTrackingPreferences("restricted-A", restricted);
assert.equal(restrictedRead.jointIndex, 3, "remount still restores the in-memory overlay");
assert.equal(restrictedRead.windowSeconds, 30);

// Workspace isolation while every write fails: B keeps its persisted choice.
const storedB = prefs.sanitizeTrackingPreferences({
  jointIndex: 1, jointName: "shoulder_lift_joint", angleUnit: "deg", windowSeconds: 60, view: "all",
});
const storedOldA = prefs.sanitizeTrackingPreferences({
  jointIndex: 0, jointName: "shoulder_pan_joint", angleUnit: "deg", windowSeconds: 10,
});
const seeded = new Map([[prefs.TRACKING_PREFERENCES_STORAGE_KEY,
  JSON.stringify({ version: 1, workspaces: { "seeded-A": storedOldA, "seeded-B": storedB } })]]);
const seededRestricted = {
  getItem: (key) => seeded.has(key) ? seeded.get(key) : null,
  setItem: () => { throw new Error("QuotaExceededError"); },
};
prefs.updateTrackingPreferences("seeded-A", {
  jointIndex: 4, jointName: "wrist_2_joint", angleUnit: "rad", windowSeconds: 30,
}, seededRestricted);
assert.equal(prefs.readTrackingPreferences("seeded-A", seededRestricted).jointIndex, 4);
assert.equal(prefs.readTrackingPreferences("seeded-A", seededRestricted).windowSeconds, 30,
  "the old persisted value must not override the newer in-memory choice");
assert.deepEqual(prefs.readTrackingPreferences("seeded-B", seededRestricted), storedB,
  "a failed write for A must not clobber B's stored preference");

// Clearing a workspace during a failed-write session reads defaults (tombstone).
prefs.clearTrackingPreferences("seeded-A", seededRestricted);
const cleared = prefs.readTrackingPreferences("seeded-A", seededRestricted);
assert.equal(cleared.jointIndex, 0);
assert.equal(cleared.windowSeconds, 10);
assert.equal(cleared.angleUnit, "deg");
assert.deepEqual(prefs.readTrackingPreferences("seeded-B", seededRestricted), storedB);

// A later successful write flushes the earlier in-memory write into storage.
const flakyValues = new Map();
let failWrites = true;
const flaky = {
  getItem: (key) => flakyValues.has(key) ? flakyValues.get(key) : null,
  setItem: (key, value) => {
    if (failWrites) throw new Error("QuotaExceededError");
    flakyValues.set(key, String(value));
  },
  removeItem: (key) => { flakyValues.delete(key); },
};
prefs.updateTrackingPreferences("flaky-A", {
  jointIndex: 3, jointName: "wrist_1_joint", angleUnit: "rad", windowSeconds: 30,
}, flaky);
assert.equal(prefs.readTrackingPreferences("flaky-A", flaky).jointIndex, 3);
failWrites = false;
prefs.updateTrackingPreferences("flaky-B", { windowSeconds: 60 }, flaky);
const persisted = JSON.parse(flakyValues.get(prefs.TRACKING_PREFERENCES_STORAGE_KEY));
assert.equal(persisted.workspaces["flaky-A"].jointIndex, 3,
  "a later successful write carries earlier failed writes to disk");
assert.equal(persisted.workspaces["flaky-B"].windowSeconds, 60);
assert.equal(prefs.readTrackingPreferences("flaky-A", flaky).jointIndex, 3);

// --- S2: ASCII persisted key with a compatibility read of the old key ------
assert.match(prefs.TRACKING_PREFERENCES_STORAGE_KEY, /^[\x20-\x7e]+$/);
assert.equal(prefs.TRACKING_PREFERENCES_STORAGE_KEY, "yubi.trackingPreferences");
const legacyKey = prefs.TRACKING_PREFERENCES_LEGACY_STORAGE_KEY;
const legacyPrefs = prefs.sanitizeTrackingPreferences({
  jointIndex: 4, jointName: "wrist_2_joint", angleUnit: "rad", windowSeconds: 30,
  view: "all", expandedTools: ["velocity"], scrollTop: 42,
});
const legacyEnvelope = JSON.stringify({ version: 1, workspaces: { "legacy-ws": legacyPrefs } });
const legacyValues = new Map([[legacyKey, legacyEnvelope]]);
const legacyStore = {
  getItem: (key) => legacyValues.has(key) ? legacyValues.get(key) : null,
  setItem: (key, value) => { legacyValues.set(key, String(value)); },
  removeItem: (key) => { legacyValues.delete(key); },
};
assert.deepEqual(prefs.readTrackingPreferences("legacy-ws", legacyStore), legacyPrefs,
  "old preferences stay readable and are migrated");
assert.equal(legacyValues.get(prefs.TRACKING_PREFERENCES_STORAGE_KEY), legacyEnvelope,
  "migration writes the old value under the ASCII key");
assert.equal(legacyValues.has(legacyKey), false, "the old key is removed only after migration succeeded");

const legacyFailValues = new Map([[legacyKey, legacyEnvelope]]);
const legacyFailStore = {
  getItem: (key) => legacyFailValues.has(key) ? legacyFailValues.get(key) : null,
  setItem: () => { throw new Error("QuotaExceededError"); },
};
assert.deepEqual(prefs.readTrackingPreferences("legacy-ws", legacyFailStore), legacyPrefs,
  "failed migration still reads the legacy data");
assert.equal(legacyFailValues.get(legacyKey), legacyEnvelope,
  "failed migration keeps the original value instead of deleting it");
assert.equal(legacyFailValues.has(prefs.TRACKING_PREFERENCES_STORAGE_KEY), false);

console.log("Tracking preferences passed: workspace isolation, restore after remount, joint pending/fallback, run reset keeps prefs.");
