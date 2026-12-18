import test from "node:test";
import assert from "node:assert/strict";
import { readFile } from "node:fs/promises";
import vm from "node:vm";

const js = await readFile(new URL("../pilot_live_voice.js", import.meta.url), "utf8");
const load = name => import("data:text/javascript;base64," +
    Buffer.from(js + "\n// " + name).toString("base64"));
const frames = (n, value) => Array.from({length: n}, () => new Float32Array(1024).fill(value));
function controls() {
  let aria = {};
  const button = {
    disabled: false, isConnected: true, getRootNode: () => ({}), checkVisibility: () => true,
    setAttribute: (key, val) => { aria[key] = val; },
    getAttribute: key => aria[key],
  };
  const draft = {value: "", readOnly: false};
  const status = {textContent: ""};
  const details = {hidden: true};
  const selector = {".voice-mic": button, ".voice-status": status,
                    "#voice-details": details, "#voice-transcript": draft};
  return {button, draft, status, details, parentElement: {querySelector: key => selector[key]}};
}

test("plain HTTP exposes explanation and leaves voice details collapsed", async () => {
  globalThis.window = {isSecureContext: false};
  globalThis.document = {hidden: false, addEventListener() {}, removeEventListener() {}};
  const {default: connect} = await load("http");
  const ctrl = controls();
  const events = [];
  const detach = connect({...ctrl, setTriggerValue: (...args) => events.push(args)});
  assert.equal(ctrl.button.disabled, true);
  assert.equal(ctrl.details.hidden, true);
  assert.match(ctrl.status.textContent, /requires HTTPS or localhost/);
  ctrl.draft.value = "Harbour Pharmacy";
  ctrl.draft.onkeydown({key: "Enter", preventDefault() {}});
  assert.equal(events[0][1].text, "Harbour Pharmacy");
  assert.match(events[0][1].id, /^[a-f0-9]{32}$/);
  detach();
});

test("secure browser renders interim without searching and sends final only after preview ack; spoken Stop closes mic", async () => {
  globalThis.document = {hidden: false, addEventListener() {}, removeEventListener() {}};
  let mic, workletSource, stopped = false;
  const track = {enabled: true, stop() { stopped = true }, addEventListener() {}};
  const stream = {getTracks: () => [track], getAudioTracks: () => [track]};
  Object.defineProperty(globalThis.navigator, "mediaDevices", {
    configurable: true, value: { getUserMedia: async () => stream }
  });
  const noop = () => {};
  globalThis.window = {
    isSecureContext: true,
    AudioContext: class {
      constructor() {
        this.sampleRate = 48000;
        this.destination = {};
        this.audioWorklet = {addModule: async url => { workletSource = await (await fetch(url)).text(); }};
      }
      resume() { return Promise.resolve(); }
      close() { return Promise.resolve(); }
      createMediaStreamSource() { return {connect: noop, disconnect: noop}; }
    },
    AudioWorkletNode: class {
      constructor() { mic = this.port = {}; }
      connect() {}
      disconnect() {}
    }
  };
  const events = [];
  const {default: connect} = await load("secure");
  const ctrl = controls();
  const send = (...args) => events.push(args);
  const component = data => connect({...ctrl, setTriggerValue: send, data});
  let detach = component({});
  assert.equal(ctrl.details.hidden, true);
  ctrl.button.onclick();
  assert.equal(ctrl.details.hidden, false);
  assert.equal(ctrl.button.textContent, "Cancel chat");
  const start = events.at(-1)[1];
  for (let i=0; !mic && i<100; i++) await new Promise(resolve => setTimeout(resolve, 5));
  assert.ok(mic, "capture must start at native 48 kHz");
  detach(); detach = component({reply_id: start.id});
  for (const data of frames(20,.04)) mic.onmessage({data});
  const [type, preview] = events.at(-1);
  assert.equal(type, "preview");
  detach(); detach = component({preview_id: preview.id, preview_text: "Harbour"});
  assert.equal(ctrl.draft.value, "Harbour");
  for (const data of frames(24,.04)) mic.onmessage({data});
  const preview2 = events.at(-1)[1];
  assert.notEqual(preview2.id, preview.id);
  for (const data of frames(11,0)) mic.onmessage({data});
  assert.equal(events.at(-1)[0], "preview");
  detach(); detach = component({preview_id: preview2.id, preview_text: "Harbour Pharmacy"});
  assert.equal(events.at(-1)[0], "turn");
  const final = events.at(-1)[1];
  detach(); detach = component({reply_id: final.id, heard: "Harbour Pharmacy"});
  for (const data of [...frames(7,.04), ...frames(11,0)]) mic.onmessage({data});
  assert.equal(events.at(-1)[0], "turn");
  const stop = events.at(-1)[1];
  detach(); detach = component({reply_id: stop.id, finished: true, heard: "Harbour Pharmacy"});
  assert.equal(track.enabled, false);
  assert.equal(stopped, true);
  assert.equal(ctrl.button.textContent, "Chat");
  assert.equal(ctrl.draft.value, "Harbour Pharmacy");
  assert.equal(ctrl.details.hidden, false);

  let Processor;
  const posted = [];
  const audioScope = {Float32Array, sampleRate: 48000,
                      AudioWorkletProcessor: class {port = {postMessage: value => posted.push(value)};},
                      registerProcessor: (name, klass) => { Processor = klass; }};
  vm.runInNewContext(workletSource, audioScope);
  new Processor().process([[new Float32Array(3072).fill(.25)]]);
  assert.equal(posted.length, 1);
  assert.equal(posted[0].length, 1024);
  assert.equal(posted[0][1023], .25);
  detach();
});
