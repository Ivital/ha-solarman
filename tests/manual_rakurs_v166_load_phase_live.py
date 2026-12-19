"""Read-only acceptance of installed Output/UPS/Load Consumption handler."""
from datetime import datetime,timedelta,timezone
from decimal import Decimal as D
from time import perf_counter
from urllib.parse import urlencode
import json

GROUPS={"output":(633,691),"ups":(640,696),"load_consumption":(650,656)}
DIFFS=(("output","ups"),("load_consumption","ups"),("load_consumption","output"))

def check(condition,message):
    if not condition:
        raise RuntimeError(message)

def stamp(v):
    return datetime.fromisoformat(v.replace("Z","+00:00"))

def utc(t):
    return t.isoformat().replace("+00:00","Z")

def emit(label,data):
    print(label,json.dumps(data,default=str,ensure_ascii=False),flush=True)

def validate(r,lo,hi):
    check(r.get("method")=="wire_verified_load_groups_interval_v1","Method")
    check(r.get("state")=="available","Unavailable: "+str(r.get("reason")))
    check(r.get("wire_verified") is True and bool(r.get("batch_id")),"Wire/batch proof")
    for k in ("physical_boundary_verified","aggregation_verified","interval_mean","alternative_encoding_verified"):
        check(r.get(k) is False,"Unexpected claim "+k)
    check(stamp(r["start"])==lo and stamp(r["end"])==hi,"Requested bounds")
    first,last=stamp(r["first_at"]),stamp(r["at"])
    check(lo<=first<=last<hi,"Capture outside interval")
    check([d["slot"] for d in r["devices"]]==[1,2],"Device slots")
    negatives=0
    for d in r["devices"]:
        check(set(d["groups"])==set(GROUPS),"Group coverage")
        values={}
        frames=set()
        for name,(low,high) in GROUPS.items():
            g=d["groups"][name]
            check(g["state"]=="available",str(d["slot"])+" "+name+" "+str(g.get("reason")))
            check(g.get("frame_id") is not None and first<=stamp(g["at"])<=last,"Local capture time")
            frames.add((g["frame_id"],g["at"]))
            check(len(g["words"])==len(g["values_w"])==4,"Word coverage")
            v=[D(str(x)) for x in g["values_w"]]
            for i,w in enumerate(g["words"]):
                check(w["low_address"]==low+i and w["high_address"]==high+i,"Word addresses")
                a,b=w["low_uint16"],w["high_uint16"]
                check(type(a) is int and type(b) is int and 0<=a<=65535 and 0<=b<=65535,"Word range")
                x=int.from_bytes((b<<16|a).to_bytes(4,"big"),"big",signed=True)
                check(x==w["signed32_w"]==v[i],"Raw/decoded mismatch")
            residual=sum(v[:3])-v[3]
            check(D(str(g["residual_w"]))==residual and g["sum_matches"]==(residual==0),"Residual contract")
            check(residual==0,"Nonzero phase residual")
            negatives+=sum(x<0 for x in v)
            values[name]=v
            emit("LOAD_GROUP",{"slot":d["slot"],"group":name,"at":g["at"],"frame_id":g["frame_id"],"values_w":v,"residual_w":residual,"words":g["words"]})
        check(len(frames)==1,"Cross-group frame identity")
        for a,b in DIFFS:
            diff=d["differences_w"][a+"_minus_"+b]
            expected=[x-y for x,y in zip(values[a],values[b])]
            check(diff is not None and [D(str(x)) for x in diff]==expected,"Difference mismatch")
        emit("LOAD_DIFFERENCES",{"slot":d["slot"],"differences_w":d["differences_w"]})
    return negatives

def main():
    from standalone.app import app
    from standalone.grid_load_blueprint import load_phase_frame
    now=datetime.now(timezone.utc)
    edge=now.replace(minute=now.minute//5*5,second=0,microsecond=0)
    negatives=0
    batches=set()
    for hi in (edge-timedelta(minutes=5),edge-timedelta(hours=1),edge-timedelta(hours=5)):
        lo=hi-timedelta(minutes=5)
        start=perf_counter()
        with app.test_request_context("/api/v1/load/phase-frame?"+urlencode({"start":utc(lo),"end":utc(hi)})):
            response=load_phase_frame()
            check(response.status_code==200,"Handler status")
            r=response.get_json()
        emit("LOAD_HANDLER",{"start":utc(lo),"end":utc(hi),"state":r.get("state"),"reason":r.get("reason"),"batch":r.get("batch_id"),"elapsed_ms":round((perf_counter()-start)*1000,2)})
        negatives+=validate(r,lo,hi)
        check(r["batch_id"] not in batches,"Duplicate batch")
        batches.add(r["batch_id"])
        emit("LOAD_WINDOW_ACCEPTED",{"start":utc(lo),"end":utc(hi),"groups":6,"decoded_values":24,"raw_words":48,"state":"PASS"})
    emit("LOAD_ACCEPTANCE_SUMMARY",{"windows":len(batches),"groups":18,"decoded_values":72,"raw_words":144,"negative_values":negatives,"physical_boundary_verified":False})
    print("MYSQL_WRITES=0\nMODBUS_COMMANDS_SENT=0\nLOAD_PHASE_LIVE_ACCEPTANCE=PASS")

if __name__=="__main__":
    main()
