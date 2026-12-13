"""Read-only replay of the three peaks reported by PR 207 on 13 December."""
from datetime import datetime, timedelta
from decimal import Decimal as D
import json

from standalone.ops.replay_v173_outside import load_frame, stored_rows
from standalone.paired_snapshot import compare_wide_binding, physical_pair
from standalone.verified_decode import binding_offsets, decode_binding

# slot, input, exact UTC DATETIME(6), power W, voltage V, current A, signed residual W
PEAKS = (
    (1, 1, "08:18:00.190519", "2198", "420.3", "2.9", "979.13"),
    (1, 2, "09:16:52.962020", "1596", "416.4", "2.3", "638.28"),
    (2, 1, "08:21:57.347718", "95", "527.7", "3.3", "-1646.41"),
)


class Review(ValueError):
    pass


def check(condition, reason):
    if not condition:
        raise Review(reason)


def emit(name, **payload):
    print(name, json.dumps(payload, default=str), flush=True)


def channels(web, slot, n):
    prefix = f"pv{n}_"
    specs = ((prefix+"power", 671+n, "W"), (prefix+"voltage", 674+2*n, "V"),
             (prefix+"current", 675+2*n, "A"))
    data = web.rows(
        "SELECT b.*,f.field_key,f.unit AS field_unit,s.signal_key,s.unit AS signal_unit "
        "FROM rakurs_decoder_bindings b JOIN rakurs_modbus_fields f ON f.id=b.field_id "
        "JOIN rakurs_devices d ON d.id=b.device_id AND d.serial_number=b.serial_number "
        "JOIN rakurs_signals s ON s.id=b.signal_id WHERE b.enabled=1 AND b.device_id=%s "
        "AND b.function_code=3 AND s.signal_key IN (%s,%s,%s) LIMIT 4",
        (slot, *(k for k,_,_ in specs)))
    by_key = {r["signal_key"]: r for r in data}
    check(len(data)==3 and set(by_key)=={k for k,_,_ in specs}, "binding_set")
    for key,address,unit in specs:
        b = by_key[key]
        check(b["field_unit"]==unit and [b["start_address"]+o for o in binding_offsets(b)]==[address],
              "unit_or_address")
    return [by_key[k] for k,_,_ in specs]


def replay(web, cur, slot, bindings, stamp):
    rows = stored_rows(web,slot,[(b,stamp) for b in bindings])
    lookup = {r["field_id"]:r for r in rows}
    check(len(rows)==len(lookup)==3 and set(lookup)=={b["field_id"] for b in bindings}, "missing_triplet")
    group = [(b,stamp,lookup[b["field_id"]]) for b in bindings]
    fid = rows[0]["evidence_frame_id"]
    check(fid and all(r["sample_stamp"]==stamp and r["evidence_frame_id"]==fid for r in rows),
          "different_or_missing_frame")
    frame,identity,state,why = load_frame(cur,slot,fid,group)
    check(not state,why)
    check((frame["start_address"],frame["requested_count"],frame["captured_at_utc"])==(584,125,stamp),
          "wrong_wide_frame")
    numbers,words = [],[]
    for b,_,row in group:
        decoded=decode_binding(b,frame,identity)
        verdict,reason=compare_wide_binding(b,frame,decoded,row)
        check(verdict=="PASS",reason)
        numbers.append(decoded["value_decimal"])
        words.append(decoded["words"][0])
    p,u,i=numbers
    check(numbers==[D(words[0]),D(words[1])/10,D(words[2])/10],"scaling")
    return dict(at_utc=stamp,frame_id=fid,raw_pui=words,p_w=p,u_v=u,i_a=i,ui_w=u*i,residual_w=p-u*i)


def inspect(web,cur,peak):
    slot,n,clock,*expected=peak
    stamp=datetime.fromisoformat("2026-12-13T"+clock)
    bindings=channels(web,slot,n)
    exact=replay(web,cur,slot,bindings,stamp)
    check([exact[k] for k in ("p_w","u_v","i_a","residual_w")]==list(map(D,expected)),
          "reported_peak_mismatch")
    emit("MPPT_WIRE",slot=slot,mppt=n,**exact,physical_verified=False)
    # Context only. No shifting channels, interpolation or substitution for the peak.
    neighbors=[]
    for op,order in (("<","DESC"),(">","ASC")):
        row=web.one("SELECT observed_at_utc AS t FROM rakurs_samples FORCE INDEX (PRIMARY) "
                    "WHERE device_id=%s AND signal_id=%s AND observed_at_utc BETWEEN %s AND %s "
                    f"AND observed_at_utc{op}%s ORDER BY observed_at_utc {order} LIMIT 1",
                    (slot,bindings[0]["signal_id"],stamp-timedelta(seconds=30),stamp+timedelta(seconds=30),stamp))
        if not row:
            neighbors.append(dict(state="no_adjacent_sample"))
            continue
        try:
            neighbors.append(replay(web,cur,slot,bindings,row["t"]))
        except Review as exc:
            neighbors.append(dict(state="unconfirmed",reason=str(exc)))
    emit("MPPT_CONTEXT",slot=slot,mppt=n,before=neighbors[0],after=neighbors[1])


def run():
    from standalone import app as web
    with web.app.app_context():
        db=web.conn()
        matched=0
        try:
            with db.cursor() as cur:
                cur.execute("SET SESSION MAX_EXECUTION_TIME=2000")
                cur.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ")
                cur.execute("START TRANSACTION WITH CONSISTENT SNAPSHOT, READ ONLY")
                check(physical_pair(web.parallel_registered_devices()),"unverified_pair")
                for peak in PEAKS:
                    try:
                        inspect(web,cur,peak)
                        matched+=1
                    except Exception as exc:
                        code=exc.args[0] if exc.args and type(exc.args[0]) is int else None
                        emit("MPPT_REVIEW",slot=peak[0],mppt=peak[1],errno=code,
                             reason=str(exc) if isinstance(exc,Review) else type(exc).__name__)
        finally:
            db.rollback()
        emit("MPPT_REPLAY",matched=matched,expected=len(PEAKS),physical_verified=False)
        return matched==len(PEAKS)


if __name__=="__main__":
    raise SystemExit(0 if run() else 2)
