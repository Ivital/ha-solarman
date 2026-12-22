"use strict";
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");
const source = fs.readFileSync(path.join(__dirname, "../deploy/rakurs/standalone/static/rakurs-equipment-routes.js"), "utf8");
const handler = source.indexOf("ctLoad.onclick=async()=>{");
const begin = source.indexOf("    const finite=v=>", handler);
const end = source.indexOf("\n  };", begin);
assert(handler >= 0 && begin > handler && end > begin);

class Node {
  constructor(tag, text = "") { this.tag = tag; this.textContent = text; this.children = []; }
  appendChild(child) { this.children.push(child); return child; }
}
const sandbox = {
  element: (tag, _class, value) => new Node(tag, value),
  add: (node, ...children) => children.forEach(child => node.appendChild(child)),
  pretty: (v, places) => Number(v).toFixed(places), time: value => value,
  Number, Date, Array, Math, Object, String,
};
vm.runInNewContext("this.render=(ctBody,g,date,window)=>{\n" + source.slice(begin, end) + "\n}", sandbox);
const phase = {min_w: -20, max_w: 30, counts: {positive: 1, negative: 1, zero: 0},
  endpoint_seconds: {positive: 0, negative: 0, zero: 0, transition: 10}};
const report = {method: "master_external_ct_signed_frames_v1", source_slot: 1,
  source_scope: "paired_external_ct", paired_slots: [1, 2],
  pair_max_skew_seconds: 2, pair_time: "later_observation", selected_day: "2026-12-22", window: 3,
  state: "available", unit: "W", accepted_frames: 2, rejected_timestamps: 1,
  supported_seconds: 10, unsupported_seconds: 20, mixed_phase_frames: 1,
  start: "2026-12-22T16:00:00Z", end: "2026-12-22T22:00:00Z", settings: [],
  phases: {L1: phase, L2: phase, L3: phase, total: phase},
  physical_direction_verified: false, continuous_compliance_established: false};
const content = node => [node.textContent, ...node.children.flatMap(content)].join(" ");
const table = node => node.tag === "table" || node.children.some(table);

let body = new Node("div");
sandbox.render(body, report, "2026-12-22", "3");
assert(table(body));
assert.match(content(body), /Deye №1 \+ №2/);
assert.match(content(body), /повні пари 2/);
assert.match(content(body), /фізична межа не підтверджена/);
assert.doesNotMatch(content(body), /Deye №2 не додається/);

body = new Node("div");
sandbox.render(body, {...report, pair_time: undefined}, "2026-12-22", "3");
assert(!table(body));
assert.match(content(body), /недоступні/);

body = new Node("div");
sandbox.render(body, {...report, source_scope: "master_external_ct_only"}, "2026-12-22", "3");
assert(table(body));
assert.match(content(body), /Deye №2 не додається/);

body = new Node("div");
sandbox.render(body, {...report, physical_direction_verified: true}, "2026-12-22", "3");
assert(!table(body));
assert.match(content(body), /недоступні/);
console.log("paired CT evidence rendering: PASS");
