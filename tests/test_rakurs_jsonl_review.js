"use strict";
const test=require("node:test");
const assert=require("node:assert/strict");
const fs=require("node:fs");
const vm=require("node:vm");
const path=require("node:path");
const context={window:{}};
vm.runInNewContext(fs.readFileSync(path.join(__dirname,"../deploy/rakurs/standalone/static/rakurs-system-routes.js"),"utf8"),context);
const review=context.window.RakursSystemRoutes.reviewJsonl;
test("JSONL accepts BOM and CRLF",()=>{const r=review('\uFEFF{"a":1}\r\n{"a":2,"b":null}\r\n');assert.equal(r.lines,2);assert.equal(r.valid,2);assert.equal(r.invalid,0);assert.equal(r.fields[0].count,2);});
test("JSONL rejects non-object and malformed records",()=>{const r=review('{}\n[]\nnull\n\n{bad}\n');assert.equal(r.valid,1);assert.equal(r.invalid,4);});
test("JSONL rejects oversized rows and files with too many rows",()=>{assert.equal(review(" ".repeat(1048577)+"{}\n").invalid,1);assert.throws(()=>review("{}\n".repeat(100001)));assert.equal(review("x\n".repeat(25)).errors.length,20);});
test("JSONL safely counts unusual names",()=>{assert.equal(review("").valid,0);assert.equal(review('{"__proto__":1,"constructor":2}').valid,1);});

test("V1066 is classified by exact digest, never by a filename",()=>{
  const conditional=context.window.RakursSystemRoutes.conditionalReceipt;
  const digest="bfafc001ea655db79d851b8cac8975e7153289255e2a4ccccd2f3c480dac1314";
  assert.equal(conditional(digest),true);
  assert.equal(conditional("RAKURS-V1066-R12-CONDITIONAL-68.jsonl"),false);
  assert.equal(conditional(digest.slice(0,-1)+"5"),false);
  assert.equal(context.window.RakursSystemRoutes.archiveReplayCandidate(JSON.stringify({format:"rakurs.conditional-candidate.v1",quality:"conditional_unapproved"})+"\n"),false);
});
