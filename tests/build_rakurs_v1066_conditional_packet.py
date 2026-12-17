"""Build a private, NON-IMPORTABLE evidence packet for V1066.

This records reference-decoded candidates, not verified telemetry. The
normal importer must reject this format; do not rewrite it to a replay
packet. No SQL, equipment access, secrets, or production changes.
"""
from pathlib import Path
from datetime import datetime
from hashlib import sha256
import json
import sys

NAMES = (
    "RAKURS-V1062-MANIFEST-20261217-211456.log",
    "RAKURS-V1063-INTEGRATED-AUDIT-20261217-223921.log",
    "RAKURS-V1065-R12-AUDIT-R3-20261217-235550.log",
)
HASHES = (
    "4e3c2fdac5e53e071f203b18206970c65554e04b93bf09178153e5e8bc5d8d20",
    "b05abf4825b9082477671cd25ca4a5ce2c8c4f2513b7fae99d1d5fd9048a47bb",
    "41bdb2d5d7acb83400f415e27a08d864e7dbb8bd742a601c07c5bf31ee4d318b",
)
FRAMES = {1271477, 1271506, 1271534, 1271538}
FIELDS = {153,154,155,156,160,161,180,185,186,187,188,189,190,191,192,193,194}

def require(ok, message):
    if not ok:
        raise ValueError(message)

def records(lines, tag):
    return [json.loads(l.split(" ",1)[1]) for l in lines if l.startswith(tag+" ")]

def key(r):
    return r["device"], r["frame"], r["field_id"]

def canonical(r):
    return json.dumps(r, sort_keys=True, separators=(",",":"), ensure_ascii=False, allow_nan=False)

def load(root):
    logs = []
    for name,digest in zip(NAMES,HASHES):
        raw = (root/name).read_bytes()
        require(sha256(raw).hexdigest()==digest, "source hash: "+name)
        logs.append(raw.decode("utf-8").splitlines())
    m,a,v = logs
    require("V1062_MANIFEST_AUDIT=COMPLETE" in m and "V1063_INTEGRATED_AUDIT=COMPLETE" in a
            and "V1065_R12_AUDIT=COMPLETE" in v, "completion")
    summary = records(v,"V1065_SUMMARY")
    require(len(summary)==1 and summary[0]["counts"]=={
        "candidate_fields":68,"candidate_signals":64,"context_frames":70,
        "target_frames":4,"verified_context_fields":1154}
        and not summary[0]["compatibility_proven"] and not summary[0]["write_authorized"], "summary")
    manifest = {key(r):r for r in records(m,"V1062_MANIFEST_ROW")
                if r["classification"]=="unapproved_identity_quarantine"}
    audit = {key(r):r for r in records(a,"V1063_FIELD")
             if r["classification"]=="unapproved_identity_quarantine"}
    candidates = records(v,"V1065_CANDIDATE")
    require(len(candidates)==len(manifest)==len(audit)==68
            and set(map(key,candidates))==set(manifest)==set(audit)=={(1,f,i) for f in FRAMES for i in FIELDS}, "scope")
    require(sum(r["signal_id"] is not None for r in candidates)==64, "signal count")
    series = records(v,"V1065_IDENTITY_SERIES")
    require(len(series)==13 and {r["address"] for r in series if r["distinct_values"]!=1}=={12}, "identity scope")
    r12 = records(v,"V1065_R12")
    require(len(r12)==1 and not r12[0]["compatibility_proven"], "R12 evidence")
    event = r12[0]
    require([event[k]["frame_id"] for k in ("before","anomaly","after")]==[1271406,1271462,1271542], "identity frames")
    tele = records(v,"V1065_TELEMETRY")
    peer = [t for t in tele if t["device"]==2 and not t["target"] and t["matched_context_fields"]==16]
    target = {t["frame"]:t for t in tele if t["target"]}
    require(len(peer)==36 and set(target)==FRAMES, "context scope")
    output = []
    for r in sorted(candidates,key=key):
        x,y = manifest[key(r)],audit[key(r)]
        ref = x["after"]
        approved = [p for p in y["approved_profiles"] if not p["differs_after"]]
        require(len(approved)==1 and approved[0]["decoded"]==ref and y["all_approved_values_equal"]
                and y["existing"] is None and y["strict_decoded"] is None, "qualification")
        require(not r["write_authorized"] and not x["write_authorized"] and not y["write_authorized"]
                and r["captured_identity_status"]=="unapproved", "write state")
        require((r["at_utc"],r["field"],r["signal_id"],r["reference_revision"],r["raw_words"],r["value"],r["signal_value"])
                ==(x["at_utc"],x["field"],x["signal_id"],ref["revision"],ref["words"],ref["field"],ref["signal"]),
                "value comparison")
        stamp = datetime.fromisoformat(r["at_utc"])
        require(datetime.fromisoformat(event["anomaly"]["observed_at_utc"])<stamp<
                datetime.fromisoformat(event["after"]["observed_at_utc"]), "time bounds")
        other = min(peer,key=lambda t:abs((datetime.fromisoformat(t["at_utc"])-stamp).total_seconds()))
        delta = abs((datetime.fromisoformat(other["at_utc"])-stamp).total_seconds())
        require(delta<=2, "peer timing")
        t=target[r["frame"]]
        require(t["strict_r12"]==256 and t["reference_r12"]==53770 and t["candidate_fields"]==17, "target context")
        output.append({
            "format":"rakurs.conditional-candidate.v1","scope":"V1066_R12_TRANSIENT",
            "quality":"conditional_unapproved","archive_write_authorized":False,"aggregate_eligible":False,
            "device_id":1,"field_id":r["field_id"],"field_key":r["field"],
            "signal_id":r["signal_id"],"signal_key":r["signal"] if r["signal_id"] is not None else None,
            "frame_id":r["frame"],"poll_id":x["poll"],
            "observed_at_utc":stamp.isoformat(timespec="microseconds")+"Z",
            "raw_words":r["raw_words"],"candidate_value_decimal":r["value"],
            "candidate_value_text":ref["text"],"candidate_signal_value":r["signal_value"],
            "reference_mapping_revision":r["reference_revision"],
            "captured_identity_status":"unapproved","observed_r12":256,"reference_r12":53770,
            "before_source_frames":x["before_source_frames"],"after_source_frames":x["after_source_frames"],
            "r12_event":event,"approved_variants_value_equivalent":True,"firmware_compatibility_proven":False,
            "nearest_peer":{"frame_id":other["frame"],
                "observed_at_utc":datetime.fromisoformat(other["at_utc"]).isoformat(timespec="microseconds")+"Z",
                "absolute_delta_s":format(delta,".6f"),
                "signal_value":other["values"].get(r["signal"]) if r["signal_id"] is not None else None},
            "source_log_sha256":dict(zip(NAMES,HASHES)),
        })
    require(len({(r["device_id"],r["field_id"],r["observed_at_utc"]) for r in output})==68, "unique fields")
    return ("\n".join(map(canonical,output))+"\n").encode()

if __name__=="__main__":
    data=load(Path(sys.argv[1]))
    with Path(sys.argv[2]).open("xb") as f:
        f.write(data)
    print("V1066_CONDITIONAL_PACKET=PASS FIELDS=68 SIGNALS=64 FRAMES=4 SHA256="+sha256(data).hexdigest()+
          " ARCHIVE_WRITE_AUTHORIZED=NO MYSQL_WRITES=0")
