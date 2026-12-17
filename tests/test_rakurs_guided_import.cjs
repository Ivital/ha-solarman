// Run with node --test tests/test_rakurs_guided_import.cjs
const test=require("node:test");
const assert=require("node:assert/strict");
const fs=require("node:fs");
const vm=require("node:vm");
const path=require("node:path");
const window={};
vm.runInNewContext(fs.readFileSync(path.join(__dirname,"../deploy/rakurs/standalone/static/rakurs-system-routes.js"),"utf8"),{window});
const {archiveReplayCandidate,importJobLabel}=window.RakursSystemRoutes;
const record=(frame_id=1)=>JSON.stringify({frame_id,device:1,policy:"bracket_good_vacant",proof:{policy:"historical_bracket_600_v1"}});
test("archive UI candidate only for bounded proven packet",()=>{
 assert.equal(archiveReplayCandidate(record()+"\n"+record(2)+"\n"),true);
 assert.equal(archiveReplayCandidate("\uFEFF"+record()+"\r\n"),true);
 for(const raw of ["","{","{}","{\"format\":\"rakurs.signal-audit.v1\"}",record()+"\n\n"+record(),Array.from({length:65},(_,i)=>record(i+1)).join("\n"),Array(1001).fill(record()).join("\n"),record(0)])assert.equal(archiveReplayCandidate(raw),false);
});
test("completed job label is not duplicated",()=>{
 assert.equal(importJobLabel({phase:"complete",state:"done"}),"Завершено");
 assert.equal(importJobLabel({phase:"audit",state:"queued"}),"Перевірка архіву · У черзі");
});
