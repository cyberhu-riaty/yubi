const assert = require("node:assert/strict");
const { loadFrontendModule } = require("./frontend_test_loader.cjs");

let publish;
let fetches = 0;
const connection = {
  BackendConnection: class {
    subscribe(cb) { publish = cb; return () => {}; }
    connect() {}
    async sendCommand(topic) { return { topic, passed: true, description: "queued" }; }
  },
  guessBackendUrl: () => "",
};
const store = loadFrontendModule("data/store.ts", {
  globals: { window: { setInterval() {}, setTimeout() {} }, requestAnimationFrame: cb => cb(), setTimeout },
  mocks: { react: {}, "./connection": connection, "./reference": {
    fetchReferenceSummary: async () => ({}),
    fetchReferenceDataset: async index => { fetches++; return { index }; },
  } },
});
store.startConnection();
publish({ state: "connected" });
let n = 0;
const frame = (topic, data, sequence = ++n) => publish({ frame: { topic, sequence, data } });
const track = (id, time, experiment = "") => frame("tracking.state", {
  run_id: id, compensation_state:"unavailable", status:"ready", elapsed_s: time, experiment_name: experiment, joint_names:["joint"],
  samples: [{ sample_index:1, elapsed_s:time, simulation_time_s:time, source:experiment?"reference_playback":"project",
    position_rad:[1], reference_rad:[null], velocity_rad_s:[1], error_rad:[null], actuator_torque_nm:[3] }],
});
(async () => {
  const key = "ur10_reference_replay";
  const path = "/root/ur10/models/ur10.xml";
  frame("model.state", { current_path:"old.xml" });
  frame("experiment.state",{run_id:"old"});
  frame("simulation.state",{simulation_time:1});
  track("old",2);
  assert.equal(store.getState().simulation.data.simulation_time,2);
  await store.commands.loadExperiment(key);
  assert.equal(store.runReady(store.getState()),false);
  assert.equal((await store.commands.controlSimulation("run")).passed,false);
  frame("experiment.state",{run_id:"new",current:key,project:key,model:"ur10/models/ur10.xml",name:"UR10"});
  frame("parameter.table",{run_id:"new",parameters:{p:{parameter:"trajectory",plugin_id:"reference_replay_player",value:1}}});
  track("new",0,"UR10");
  track("old",99);
  frame("experiment.state",{run_id:"old",name:"wrong"});
  frame("model.state",{current_path:path});
  assert.equal(store.getState().experiment.data.name,"UR10");
  assert.equal(store.getState().liveTracking.runId,"new");
  assert.equal(store.runReady(store.getState()),false);
  frame("project.state",{project:key,model_path:path});
  await new Promise(resolve=>setTimeout(resolve,5));
  assert.equal(fetches,1);
  assert.equal(store.runReady(store.getState()),true);
  frame("project.state",{project:"old"},1);
  assert.equal(store.getState().project.data.project,key);
  const reset=store.commands.controlSimulation("reset");
  track("new",4,"UR10");
  assert.equal(store.getState().liveTracking.elapsedS,0);
  track("fresh",0,"UR10");
  frame("experiment.state",{...store.getState().experiment.data,run_id:"fresh"});
  assert.equal(store.runReady(store.getState()),false);
  frame("parameter.table",{...store.getState().parameters.data,run_id:"fresh"});
  assert.equal((await reset).passed,true);
  assert.equal(store.runReady(store.getState()),true);
  console.log("PASS: switched experiment before model, old id, late sequence, reference gate, reset and clock");
})().catch(error=>{ console.error(error); process.exitCode=1; });
