"""Read-only trace from displayed API records back to the exact decoded observations."""
from collections import Counter,defaultdict
from datetime import datetime,timedelta,timezone
from decimal import Decimal
import hashlib
import json
import os
from pathlib import Path
import sys
from time import monotonic
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo

KYIV=ZoneInfo("Europe/Kyiv")
SETTINGS={21:(102,"Ah"),161:(592,"Ah"),27:(108,"A"),28:(109,"A"),
          33:(115,"%"),34:(116,"%"),35:(117,"%")}
TEXT={"Switch enabled":"Дозволено","Switch disabled":"Заборонено","Power on":"Увімкнено","Power off":"Вимкнено"}


def emit(name,**data):
    print(name,json.dumps(data,ensure_ascii=False,default=str),flush=True)


def require(ok,what):
    if not ok:
        raise ValueError(what)


def digest(salt,num,text):
    value=format(Decimal(str(num)).normalize(),"f") if num is not None else None
    return hashlib.sha256(json.dumps([salt,value,text],ensure_ascii=False).encode()).hexdigest()


def display_check(field,cells):
    """Compare visible text independently of JS helpers. DATETIME(6) in Kyiv."""
    import re
    if len(cells)!=7:
        return "columns"
    group,name,address,value,unit,status,stamp=cells
    if not name or not group or unit!=(field.get("unit") or "—"):
        return "label_or_unit"
    if field.get("selected_words"):
        expected="FC"+str(field["binding_fc"])+" · "+", ".join(map(str,field["selected_words"]))
        if expected not in address:
            return "address"
    if field.get("value_text") is not None:
        text=field["value_text"]
        if value!=TEXT.get(text,str(text)):
            return "text"
    elif field.get("value_decimal") is None:
        if value!="—":
            return "missing_as_value"
    else:
        try:
            from decimal import ROUND_HALF_UP
            expected=Decimal(str(field["value_decimal"])).quantize(Decimal("0.001"),rounding=ROUND_HALF_UP)
            if Decimal("".join(value.split()).replace(",","."))!=expected:
                return "number"
        except ArithmeticError:
            return "number_format"
    wanted={"fresh":"Фізичні дані · актуальні","archived":"Фізичні дані · архів",
            "unverified":"Непідтверджений запис","missing":field.get("missing_reason_uk")}
    if not status or status!=wanted.get(field.get("coverage_state")):
        return "quality"
    if field.get("observed_at_utc"):
        t=datetime.fromisoformat(field["observed_at_utc"]).astimezone(KYIV)
        if re.findall(r"\d+",stamp)!=t.strftime("%d %m %Y %H %M %S"+(" %f" if t.microsecond else "")).split():
            return "time"
    elif stamp!="—":
        return "time"
    return None


def pages(page,fields):
    table=page.locator(".modbus-table tbody tr")
    button=page.locator(".modbus-workspace .engineering-pagination").get_by_role("button",name="Далі",exact=True)
    seen=set()
    problems=[]
    for index in range(10):
        rows=table.evaluate_all("rs=>rs.map(r=>[r.dataset.fieldKey,Array.from(r.cells,c=>c.textContent)])")
        require(rows,"empty page")
        for key,cells in rows:
            require(key in fields and key not in seen,"duplicate or unexpected key")
            seen.add(key)
            reason=display_check(fields[key],cells)
            if reason:
                problems.append([key,reason])
        if button.is_disabled():
            break
        button.click()
    require(seen==fields.keys() and button.is_disabled(),"incomplete pagination")
    return problems,index+1


def check_settings(page,report):
    require(report["control_commands"] is False and report["physical_limits_verified"] is False
            and report["physical_capacity_verified"] is False,"battery limits")
    rows=page.locator(".battery-setting-pairs tbody tr")
    rows.first.wait_for()
    states={}
    for i,(n,(address,unit)) in enumerate(SETTINGS.items()):
        key=f"p3_{n:04d}"
        compare=report["setting_pairs"][key]
        row=rows.nth(i).locator("td").all_text_contents()
        require(compare["address"]==address and compare["unit"]==unit and row[0].endswith(" · "+str(address)),"setting address")
        values=[]
        for slot in (1,2):
            f=report["slots"][str(slot)]["settings"].get(key)
            if f is None:
                require(row[slot]=="—","missing setting")
                continue
            require(row[slot]==f'{f["value"]} {unit} · {f["age_seconds"]} с' and f["unit"]==unit
                    and f["fc"]==3 and f["words"]==[address] and f["numeric"],"setting source")
            values.append(Decimal(f["value"]))
        if len(values)==2:
            delta=values[0]-values[1]
            require(Decimal(compare["difference"])==delta and compare["state"]==("equal" if delta==0 else "different"),"setting delta")
            if delta:
                require(row[3].startswith("№1 − №2 = ") and Decimal("".join(row[3].split("=")[1].split()[:-1]).replace(",","."))==delta,"rendered delta")
            else:
                require(row[3]=="Збігаються","agreement")
        else:
            require(compare["state"]=="missing" and row[3]=="Неповні дані","missing pair")
        states[address]=dict(state=compare["state"],values=values)
    emit("BATTERY_SETTINGS",pairs=states,reserve_candidate=report["scenario_reserve_candidate_pct"],physical_verified=False)


def browser(output):
    from manual_rakurs_v173_derived import BASE,main
    salt=os.urandom(16).hex()
    proof=[]
    def check(page,responses):
        catalogs=[]
        def collect(r):
            u=urlsplit(r.url)
            if u.path=="/api/v1/modbus-fields" and "summary" not in u.query and r.status==200:
                catalogs.append(r)
        page.on("response",collect)
        page.goto(BASE+"/#/modbus")
        picker=page.locator("#device-select")
        page.locator(".register-inventory").wait_for()
        for slot in (1,2):
            device=f"deye_inverter_{slot}"
            if picker.input_value()!=device:
                picker.select_option(device)
            page.locator(f'.register-inventory[data-slot="{slot}"]').wait_for()
            report=catalogs[-1].json()
            fields={f["field_key"]:f for f in report["fields"]}
            require(report["slot_no"]==slot and report["device_key"]==device and report["data_source"]=="mysql"
                    and len(fields)==len(report["fields"])==report["count"] and len(fields)>=624,"catalog")
            problems,count=pages(page,fields)
            active=[r for r in fields.values() if r["binding_active"]==1]
            emit("MODBUS_DOM",slot=slot,rows=len(fields),pages=count,active=len(active),
                 missing_reasons=report["missing_reasons"],problems=len(problems),first=problems[:10])
            require(not problems and len(active)==report["coverage"]["active"]>0,"display mismatch")
            for f in active:
                require(f["physical_verified"]==1 and f["quality"]=="good" and
                        f["ingest_source"]=="rakurs_verified_decoder","unverified "+f["field_key"])
                proof.append(dict(slot=slot,key=f["field_key"],at=f["observed_at_utc"],unit=f["unit"],
                       revision=f["evidence_mapping_revision"],frame=f["evidence_frame_id"],poll=f["evidence_poll_id"],
                       fc=f["binding_fc"],words=f["selected_words"],digest=digest(salt,f["value_decimal"],f["value_text"])))
        page.goto(BASE+"/#/battery")
        page.locator(".battery-tabs").get_by_role("button",name="Планування заряду",exact=True).click()
        night=page.locator(".battery-night-plan")
        night.locator("summary").first.click()
        with page.expect_response(lambda r:urlsplit(r.url).path=="/api/v1/battery/tou-settings") as response:
            night.get_by_text("Time of Use та налаштування АКБ · архів",exact=True).click()
        check_settings(page,response.value.json())
    main(check)
    with open(output,"x") as f:
        json.dump(dict(salt=salt,proof=proof),f)


def replay(web,cur,data):
    from standalone.ops.replay_v173_outside import stored_rows,load_frame
    from standalone.verified_decode import decode_binding,binding_offsets
    from standalone.paired_snapshot import compare_wide_binding,WIDE_REVIEW_MAX_BINDINGS
    rows=web.rows("SELECT b.*,f.field_key,f.unit AS field_unit,s.unit AS signal_unit,s.signal_key "
        "FROM rakurs_decoder_bindings b JOIN rakurs_modbus_fields f ON f.id=b.field_id "
        "JOIN rakurs_devices d ON d.id=b.device_id AND d.serial_number=b.serial_number "
        "LEFT JOIN rakurs_signals s ON s.id=b.signal_id "
        "WHERE b.enabled=1 AND b.device_id IN (1,2) AND d.kind='inverter' "
        "ORDER BY b.device_id,b.field_id LIMIT %s",(WIDE_REVIEW_MAX_BINDINGS+1,))
    bindings={(b["device_id"],b["field_key"]):b for b in rows}
    api={(x["slot"],x["key"]):x for x in data["proof"]}
    require(bindings.keys()==api.keys() and 0<len(rows)==len(bindings)==len(data["proof"])<=WIDE_REVIEW_MAX_BINDINGS,"binding set")
    for slot in (1,2):
        started=monotonic()
        targets=[]
        for (dev,key),b in bindings.items():
            if dev!=slot:
                continue
            x=api[slot,key]
            t=datetime.fromisoformat(x["at"])
            require(t.utcoffset()==timedelta(0) and x["unit"]==b["field_unit"] and x["fc"]==b["function_code"]
                    and x["revision"]==b["mapping_revision"] and
                    x["words"]==[b["start_address"]+o for o in binding_offsets(b)],"binding mismatch "+key)
            targets.append((b,t.replace(tzinfo=None)))
        require(targets,"empty slot")
        grouped=defaultdict(list)
        for i in range(0,len(targets),8):
            inputs=targets[i:i+8]
            stored=stored_rows(web,slot,inputs)
            keyed={(r["field_id"],r["sample_stamp"]):r for r in stored}
            require(len(keyed)==len(stored)==len(inputs),"storage cardinality")
            for b,t in inputs:
                row=keyed[b["field_id"],t]
                x=api[slot,b["field_key"]]
                require(same_record(x,row,data["salt"]),"API/storage mismatch "+b["field_key"])
                grouped[x["frame"]].append((b,t,row))
        states=Counter()
        problems=[]
        for fid,group in grouped.items():
            require(monotonic()-started<25,"replay budget")
            frame,identity,state,why=load_frame(cur,slot,fid,group)
            for b,t,row in group:
                if state:
                    result,reason=state,why
                else:
                    decoded=decode_binding(b,frame,identity)
                    result,reason=compare_wide_binding(b,frame,decoded,row)
                states[result]+=1
                if result!="PASS":
                    problems.append((b["field_key"],reason))
        emit("WIRE_TO_SCREEN",slot=slot,frames=len(grouped),active=len(targets),states=states,
             projected_signals=sum(b["signal_id"] is not None for b,t in targets),issues=problems[:10],
             same_cycle=False,elapsed_ms=round(1000*(monotonic()-started)))
        require(states["PASS"]==len(targets),"wire mismatch")


def same_record(x,row,salt):
    return (x["frame"]==row["evidence_frame_id"] and x["poll"]==row["evidence_poll_id"] and
            x["revision"]==row["evidence_revision"] and
            x["digest"]==digest(salt,row["sample_decimal"],row["sample_text"]))


def summarize_history(fields,records,slot):
    from standalone.archive_integrity import extended_summary,register_numbers,MODULE_NAME
    fields=[f for f in fields if MODULE_NAME.fullmatch(f["group_name"])]
    report=extended_summary(fields,records,slot)
    spans=[set(range(r["start"],r["start"]+r["count"])) for r in report["ranges"]]
    attempts=set().union(*spans)
    complete={k for m in report["modules"] for k in m["complete_field_keys"]}
    all_words=set().union(*(m["addresses"] for m in report["modules"]))
    require(len(report["modules"])==20 and len(all_words)==540,"module catalog")
    metrics={}
    for label,suffix in [("soh"," SOH"),("cycles"," Cycles"),("min_v"," Min Cell Voltage"),("max_v"," Max Cell Voltage")]:
        subset=[f for f in fields if f["field_name"]==f["group_name"]+suffix]
        require(len(subset)==20,"metric "+label)
        metrics[label]=dict(attempted=sum(any(set(register_numbers(f["registers_json"]))<=span for span in spans)
                                             for f in subset),
                            answered=sum(f["field_key"] in complete for f in subset))
    return dict(observed=report["frames"],outcomes=report["outcomes"],candidate_addresses=len(attempts),
                module_addresses=len(all_words & attempts),module_not_attempted=len(all_words-attempts),
                answered_addresses=report["answered_words"],complete_fields=len(complete),metrics=metrics,
                last_verified_attempt_utc=max((r["last_at"] for r in report["ranges"]),default=None),
                protocol_support_verified=False,module_identity_verified=False)


def history(web,now):
    from standalone.archive_integrity import EXTENDED_SQL
    start=monotonic()
    fields=web.rows("SELECT field_key,field_name,group_name,registers_json FROM rakurs_modbus_fields "
                    "WHERE group_name LIKE %s ORDER BY id LIMIT 701",("Battery %",))
    require(len(fields)<=700,"catalog overflow")
    settings=web.rows("SELECT device_id,transport,enabled,verified_connection FROM rakurs_device_settings "
                      "WHERE device_id IN (1,2) ORDER BY device_id")
    require([s["device_id"] for s in settings]==[1,2],"device settings")
    today=now.replace(tzinfo=timezone.utc).astimezone(KYIV).date()
    def midnight(d):
        return datetime.combine(d,datetime.min.time(),KYIV).astimezone(timezone.utc).replace(tzinfo=None)
    first=today-timedelta(days=13)
    emit("EXTENDED_PERIOD",first_kyiv=first,until_utc=now,current_day_partial=True,
         source="stored_fc03_start_10000_19999",days=14)
    unknown=0
    for setting in settings:
        slot=setting["device_id"]
        records=[]
        per_day={}
        for i in range(14):
            day=first+timedelta(days=i)
            lo=midnight(day)
            end=min(midnight(day+timedelta(days=1)),now)
            before=len(records)
            while lo<end:
                if monotonic()-start>48:
                    raise TimeoutError("extended period budget")
                hi=min(end,lo+timedelta(hours=3))
                rows=web.rows(EXTENDED_SQL,(slot,lo,hi))
                require(len(rows)<=1024 and len(records)+len(rows)<=24000,"extended archive cap")
                records.extend(rows)
                lo=hi
            per_day[str(day)]=len(records)-before
        result=summarize_history(fields,records,slot)
        unknown+=result["outcomes"].get("unverified",0)
        emit("EXTENDED_HISTORY",slot=slot,transport=setting["transport"],enabled=setting["enabled"],
             connection_verified=setting["verified_connection"],daily=per_day,**result)
    require(unknown==0,"unverified historical requests")


def database(mode):
    from standalone import app as web
    from standalone.paired_snapshot import physical_pair
    with web.app.app_context():
        db=web.conn()
        try:
            with db.cursor() as cur:
                cur.execute("SET SESSION MAX_EXECUTION_TIME=2000")
                cur.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ")
                cur.execute("START TRANSACTION WITH CONSISTENT SNAPSHOT, READ ONLY")
                require(physical_pair(web.parallel_registered_devices()),"unverified pair")
                now=web.one("SELECT UTC_TIMESTAMP(6) AS utc")["utc"]
                if mode=="--archive":
                    history(web,now)
                else:
                    data=json.load(sys.stdin)
                    require(all(datetime.fromisoformat(x["at"]).replace(tzinfo=None)<=now for x in data["proof"]),"future")
                    replay(web,cur,data)
        finally:
            db.rollback()


if __name__=="__main__":
    if sys.argv[1]=="--browser":
        browser(sys.argv[2])
    elif sys.argv[1] in ("--archive","--replay"):
        database(sys.argv[1])
    else:
        raise SystemExit("unknown mode")
