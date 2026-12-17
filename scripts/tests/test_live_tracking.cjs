const assert = require("node:assert/strict");
const { loadFrontendModule } = require("./frontend_test_loader.cjs");
const { emptyTrackingHistory, receiveTracking } = loadFrontendModule("data/live_tracking.ts");
const point = (index, time, q = .1) => ({ sample_index: index, elapsed_s: time,
  position_rad: [q], reference_rad: [.2], error_rad: [.2 - q],
  velocity_rad_s: [.5], actuator_torque_nm: [2], compensation_torque_nm: null });
const frame = (points, extra = {}) => ({ run_id: "first", joint_names: ["hinge"],
  experiment_name: "experiment", model_name: "model", status: "running",
  elapsed_s: points.at(-1)?.elapsed_s ?? 0, duration_s: 14,
  compensation_state: "unavailable", samples: points, ...extra });
let history = receiveTracking(emptyTrackingHistory(), frame([point(1, 0)]), 100);
assert.equal(history.samples.length, 1, "t=0 must be retained");
history = receiveTracking(history, frame([point(1, 0), point(2, .05)]), 150);
assert.equal(history.samples.length, 2);
const samples = history.samples;
history = receiveTracking(history, frame([point(1, 0), point(2, .05)], { status: "paused" }), 200);
assert.equal(history.samples, samples, "heartbeat must not copy or append history");
assert.equal(history.receivedAtMs, 150, "paused heartbeat is not a new reading");
history = receiveTracking(history, frame([point(5, .2)]), 300);
assert.equal(history.samples.length, 4);
assert.equal(history.samples[2].positionRad[0], null, "dropped points produce an explicit gap");
assert.equal(history.samples[3].elapsedS, .2);
const oldHistory = history;
assert.equal(receiveTracking(history, frame([], { run_id: null }), 400), history);
assert.equal(receiveTracking(history, frame([point(6, .1)]), 400), history, "time reversal in one run rejected");
history = receiveTracking(history, frame([point(1, 0, null)], { run_id: "reset" }), 500);
assert.equal(history.samples.length, 1);
assert.equal(history.samples[0].positionRad[0], null, "missing stays missing");
assert.equal(oldHistory.samples.length, 4, "published history is immutable");
history = receiveTracking(history, frame([point(2, 121)], { run_id: "reset" }), 600);
assert.equal(history.samples.length, 1, "history is bounded by simulation time");

// UI-08: an ordinary project has no experiment name, but still decodes. Its
// absolute simulation time (the export time_s) is carried separately from
// the run-relative elapsedS used by the cursor.
const ordinaryPoint = { ...point(1, 0.25), simulation_time_s: 0.25, source: "project", control_input: [0.3] };
let ordinary = receiveTracking(
  emptyTrackingHistory(),
  frame([ordinaryPoint], { experiment_name: "", model_name: "UR5e" }),
  10,
);
assert.equal(ordinary.experimentName, "");
assert.equal(ordinary.samples[0].simulationTimeS, 0.25);
assert.equal(ordinary.samples[0].source, "project");
assert.deepEqual(ordinary.samples[0].controlInput, [0.3]);
assert.equal(ordinary.sourceKind, "project");
const legacy = receiveTracking(emptyTrackingHistory(), frame([point(1, 0)]), 10);
assert.equal(legacy.samples[0].simulationTimeS, null, "older frames still decode");
assert.equal(legacy.sourceKind, null);
const expected = ordinary;
assert.equal(
  receiveTracking(expected, frame([point(2, .05)], { run_id: "stale" }), 20, "fresh-run"),
  expected,
  "a switch barrier can reject late frames from the previous run",
);
assert.notEqual(
  receiveTracking(expected, frame([point(2, .05)], { run_id: "fresh-run" }), 20, "fresh-run"),
  expected,
);
let gapped = receiveTracking(
  ordinary,
  frame([{ ...point(3, .3), simulation_time_s: .3, source: "project", control_input: [0.3] }],
    { experiment_name: "" }),
  30,
);
assert.equal(gapped.samples[1].simulationTimeS, null, "a gap marker has no readings and no time");
assert.equal(gapped.samples[1].source, null);
assert.equal(gapped.samples[2].simulationTimeS, .3);
assert.equal(gapped.sourceKind, "project");

// F5: absolute simulation time must also be monotonic inside one run.
let monotonic = receiveTracking(
  emptyTrackingHistory(),
  frame([{ ...point(1, .1), simulation_time_s: 1.1, source: "experiment" }], { elapsed_s: .1 }),
  1,
);
monotonic = receiveTracking(
  monotonic,
  frame([{ ...point(2, .2), simulation_time_s: 1.0, source: "experiment" }], { elapsed_s: .2 }),
  2,
);
assert.equal(
  monotonic.samples.map((item) => item.simulationTimeS).filter(Number.isFinite).join(","),
  "1.1",
  "a backward simulation_time_s is rejected even though elapsed_s increased",
);
monotonic = receiveTracking(
  monotonic,
  frame([{ ...point(3, .3), simulation_time_s: 1.3, source: "experiment" }], { elapsed_s: .3 }),
  3,
);
assert.equal(
  monotonic.samples.map((item) => item.simulationTimeS).filter(Number.isFinite).join(","),
  "1.1,1.3",
);
const restarted = receiveTracking(
  monotonic,
  frame([{ ...point(1, 0), simulation_time_s: 0, source: "experiment" }], { run_id: "run-restart" }),
  4,
);
assert.equal(restarted.samples.length, 1, "a new run replaces the old history");
assert.equal(restarted.samples[0].simulationTimeS, 0, "a new run may start from simulation time 0");
console.log("Live tracking stream passed: t=0, overlap, pause, reset, gaps, null, immutability, retention.");
