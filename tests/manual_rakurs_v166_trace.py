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
    """Compare visible text independently of JS helpers. Kyiv time shown to the second."""
    import re
    if len(cells)!=7:
        return "columns"
    group,name,address,value,unit,status,stamp=cells
    if not name or not group or unit!=(field.get("unit_uk") or field.get("unit") or "—"):
        return "label_or_unit"
    if field.get("selected_words"):
        expected="FC"+str(field["binding_fc"])+" · "+", ".join(map(str,field["selected_words"]))
        if expected not in address:
            return "address"
    if field.get("value_label_uk"):
        label=field["value_label_uk"]
        if value!=(label+" ("+str(field["value_text"])+")" if field.get("value_text") is not None else label):
            return "label"
    elif field.get("value_text") is not None:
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
        if re.findall(r"\d+",stamp)!=t.strftime("%d %m %Y %H %M %S").split():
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


def classify(row,slot):
    from standalone.archive_integrity import extended_outcome
    if row["requested_count"] is None:
        row["requested_count"]=0
    outcome=extended_outcome(row,slot)
    reason=None
    if outcome=="unverified":
        reason=("fingerprint_missing" if not row["fingerprint_poll_id"] else
                "multi_request" if row["request_count"]!=1 else
                "missing_request" if not row["request_bytes"] else "metadata_or_wire")
    return row["start_address"],row["requested_count"],outcome,reason


def summarize_history(fields,records,slot):
    return summarize_checked(fields,[(r["captured_at_utc"],*classify(r,slot)) for r in records],slot)


def summarize_checked(fields,rows,slot):
    from standalone.archive_integrity import extended_summary,register_numbers,MODULE_NAME
    fields=[f for f in fields if MODULE_NAME.fullmatch(f["group_name"])]
    report=extended_summary(fields,[],slot)
    tried={(a,n) for _,a,n,state,_ in rows if state!="unverified"}
    good={(a,n) for _,a,n,state,_ in rows if state=="ok"}
    spans=[set(range(a,a+n)) for a,n in tried]
    successful=[set(range(a,a+n)) for a,n in good]
    attempts=set().union(*spans)
    complete={f["field_key"] for f in fields
              if any(set(register_numbers(f["registers_json"]))<=span for span in successful)}
    all_words=set().union(*(m["addresses"] for m in report["modules"]))
    require(len(report["modules"])==20 and len(all_words)==540,"module catalog")
    metrics={}
    for label,suffix in [("soh"," SOH"),("cycles"," Cycles"),("min_v"," Min Cell Voltage"),("max_v"," Max Cell Voltage")]:
        subset=[f for f in fields if f["field_name"]==f["group_name"]+suffix]
        require(len(subset)==20,"metric "+label)
        metrics[label]=dict(attempted=sum(any(set(register_numbers(f["registers_json"]))<=span for span in spans)
                                             for f in subset),
                            answered=sum(f["field_key"] in complete for f in subset))
    return dict(observed=len(rows),outcomes=Counter(r[3] for r in rows),candidate_addresses=len(attempts),
                module_addresses=len(all_words & attempts),module_not_attempted=len(all_words-attempts),
                answered_addresses=len(set().union(*successful)),complete_fields=len(complete),metrics=metrics,
                last_verified_attempt_utc=max((r[0] for r in rows if r[3]!="unverified"),default=None),
                protocol_support_verified=False,module_identity_verified=False)


# The (device, capture time) index includes the InnoDB primary key. Use it
# only for day bounds and counts. Capture order need not match insert order.
BOUNDS_SQL="""SELECT /*+ MAX_EXECUTION_TIME(1600) */ COUNT(*) AS n,
    MIN(id) AS first_id, MAX(id) AS last_id
    FROM rakurs_modbus_frames FORCE INDEX (ix_modbus_frames_device_time)
    WHERE device_id=%s AND captured_at_utc>=%s AND captured_at_utc<%s"""
CANDIDATE_SQL="""SELECT /*+ MAX_EXECUTION_TIME(1600) */ id AS frame_id,device_id,captured_at_utc,
    SHA2(JSON_ARRAY(poll_id,sequence_no,start_address,requested_count,status,exception_code,error_code,
                    HEX(request_bytes),HEX(response_bytes)),256) AS frame_digest
    FROM rakurs_modbus_frames FORCE INDEX (PRIMARY)
    WHERE id>=%s AND id<%s AND device_id IN (1,2)
      AND captured_at_utc>=%s AND captured_at_utc<%s
      AND function_code=3 AND start_address BETWEEN 10000 AND 19999
    ORDER BY id"""
DETAIL_SQL="""SELECT /*+ MAX_EXECUTION_TIME(1600) */ f.id AS frame_id,f.poll_id,f.device_id,
    f.start_address,f.requested_count,f.status AS frame_status,f.function_code,
    f.exception_code,f.error_code,f.captured_at_utc,f.sequence_no,f.request_bytes,f.response_bytes,
    p.slave_id,p.transport,p.request_count,p.response_count,p.exception_count,p.status,p.quality,
    p.ingest_source,fp.poll_id AS fingerprint_poll_id
    FROM rakurs_modbus_frames f FORCE INDEX (PRIMARY)
    LEFT JOIN rakurs_modbus_poll_runs p ON p.id=f.poll_id AND p.device_id=f.device_id
    LEFT JOIN rakurs_modbus_poll_fingerprints fp ON fp.poll_id=p.id
    WHERE f.id IN ({ids})"""
WORDS_SQL="""SELECT /*+ MAX_EXECUTION_TIME(1600) */ poll_id,frame_id,device_id,
    observed_at_utc,function_code,register_address,raw_uint16,quality,ingest_source
    FROM rakurs_modbus_register_samples FORCE INDEX (PRIMARY)
    WHERE poll_id IN ({ids}) ORDER BY poll_id,frame_id,register_address LIMIT 4097"""


class Incomplete(Exception):
    """A failed read never means that the sampled range is empty."""


class ArchiveReader:
    def __init__(self,query,budget=48):
        self.query=query
        self.begin=monotonic()
        self.deadline=self.begin+budget
        self.reads=Counter()
        self.timeouts=Counter()
        self.sizes={"scan":32768,"details":192,"words":192}
        self.seconds=Counter()
        self.seals={}
        self.stage=None
        self.batch=0

    def request(self,stage,sql,args,size):
        self.stage,self.batch=stage,size
        if monotonic()>=self.deadline:
            raise Incomplete("deadline")
        self.reads[stage]+=1
        started=monotonic()
        try:
            result=self.query(sql,args)
        except Exception as exc:
            if not exc.args or exc.args[0]!=3024:
                raise
            self.timeouts[stage]+=1
            if size<=1 or sum(self.timeouts.values())>=12:
                raise Incomplete("mysql_3024") from None
            if stage in self.sizes:
                self.sizes[stage]=min(self.sizes[stage],max(1,size//2))
            return None
        finally:
            self.seconds[stage]+=monotonic()-started
        return result

    def bounds(self,slot,start,end):
        seconds=max(1,int((end-start).total_seconds()))
        rows=self.request("bounds",BOUNDS_SQL,(slot,start,end),seconds)
        if rows is None:
            middle=start+(end-start)//2
            yield from self.bounds(slot,start,middle)
            yield from self.bounds(slot,middle,end)
            return
        row,=rows
        if row["n"]:
            yield row["first_id"],row["last_id"]+1,row["n"]

    def candidates(self,lo,hi):
        self.seals.clear()
        ids={}
        counts=Counter()
        bounds=[]
        totals={1:{},2:{}}
        day=lo.replace(tzinfo=timezone.utc).astimezone(KYIV).date()
        cursor=lo
        while cursor<hi:
            tomorrow=datetime.combine(day+timedelta(days=1),datetime.min.time(),KYIV)
            end=min(hi,tomorrow.astimezone(timezone.utc).replace(tzinfo=None))
            for slot in (1,2):
                parts=list(self.bounds(slot,cursor,end))
                totals[slot][str(day)]=sum(n for _,_,n in parts)
                bounds.extend((a,b) for a,b,_ in parts)
            cursor=end
            day+=timedelta(days=1)
        # Coalesce overlaps from the two devices and late inserts before
        # visiting the primary key. Always recheck timestamp on each frame.
        merged=[]
        for a,b in sorted(bounds):
            if merged and a<=merged[-1][1]:
                merged[-1][1]=max(merged[-1][1],b)
            else:
                merged.append([a,b])
        if sum(b-a for a,b in merged)>4000000:
            raise Incomplete("frame_id_span")
        for a,b in merged:
            while a<b:
                stop=min(a+self.sizes["scan"],b)
                rows=self.request("scan",CANDIDATE_SQL,(a,stop,lo,hi),stop-a)
                if rows is None:
                    continue
                for r in rows:
                    fid,slot,t=r["frame_id"],r["device_id"],r["captured_at_utc"]
                    require(a<=fid<stop and fid not in ids and slot in totals and lo<=t<hi,"candidate scope")
                    self.seals[fid]=r["frame_digest"]
                    ids[fid]=(slot,t)
                    counts[slot]+=1
                    if counts[slot]>24000:
                        raise Incomplete("candidate_limit")
                a=stop
        return ids,totals

    def batches(self,stage,sql,keys):
        pos=0
        while pos<len(keys):
            part=keys[pos:pos+self.sizes[stage]]
            rows=self.request(stage,sql.format(ids=",".join(["%s"]*len(part))),tuple(part),len(part))
            if rows is None:
                continue
            if stage=="words" and len(rows)>4096:
                if len(part)==1:
                    raise Incomplete("raw_word_limit")
                self.sizes[stage]=len(part)//2
                continue
            yield part,rows
            pos+=len(part)

    def records(self,ids):
        for keys,rows in self.batches("details",DETAIL_SQL,sorted(ids)):
            frames={r["frame_id"]:r for r in rows}
            require(len(frames)==len(rows) and frames.keys()==set(keys),"frame cardinality")
            polls=sorted({r["poll_id"] for r in rows})
            retained=defaultdict(list)
            for part,words in self.batches("words",WORDS_SQL,polls):
                for w in words:
                    require(w["poll_id"] in part,"unexpected poll")
                    if w["frame_id"] in frames:
                        retained[w["frame_id"]].append(w)
            for fid,r in frames.items():
                require(ids[fid]==(r["device_id"],r["captured_at_utc"]),"frame identity")
                words=retained[fid]
                r["retained"]=None
                if words:
                    if any((w["poll_id"],w["device_id"],w["observed_at_utc"],w["function_code"],
                            w["quality"],w["ingest_source"])!=(r["poll_id"],r["device_id"],
                            r["captured_at_utc"],3,"good",r["ingest_source"]) for w in words):
                        r["retained"]="invalid"
                    else:
                        r["retained"]=str(len(words))+":"+"".join(
                            f'{w["register_address"]:04X}{w["raw_uint16"]:04X}' for w in words)
                yield r


def archive_key(*parts):
    return hashlib.sha256(json.dumps(parts,sort_keys=True,default=str,separators=(",",":")).encode()).hexdigest()


class Journal:
    """Local operator-owned file. Store decisions only, never wire payloads."""
    def __init__(self,file,key):
        self.file=file
        self.key=key

    def append(self,batch):
        line=json.dumps([archive_key(self.key,batch),batch],separators=(",",":"))
        self.file.write(line.encode()+b"\n")
        self.file.flush()
        os.fsync(self.file.fileno())

    def recover(self,ids):
        self.file.seek(0)
        results={}
        while True:
            pos=self.file.tell()
            line=self.file.readline(128*1024)
            if not line:
                return results
            try:
                if not line.endswith(b"\n"):
                    raise ValueError
                seal,batch=json.loads(line)
                if not isinstance(batch,list) or not 1<=len(batch)<=192 or seal!=archive_key(self.key,batch):
                    raise ValueError
                part={}
                for fid,start,count,state,why in batch:
                    if fid not in ids or fid in results or fid in part or (state=="unverified")!=bool(why):
                        raise ValueError
                    part[fid]=(start,count,state,why)
                results.update(part)
            except (TypeError,ValueError):
                self.file.seek(pos)
                self.file.truncate()
                emit("EXTENDED_RESET",kept=len(results),reason="changed_scope_or_invalid_record")
                return results


def read_checked(reader,ids,results,journal):
    if journal:
        results.update(journal.recover(ids))
    emit("EXTENDED_RESUME",cached=len(results),pending=len(ids)-len(results),
         multiple_snapshots=bool(results))
    batch=[]
    for row in reader.records({k:v for k,v in ids.items() if k not in results}):
        fid=row["frame_id"]
        results[fid]=classify(row,row["device_id"])
        if journal:
            batch.append([fid,*results[fid]])
            if len(batch)==192:
                journal.append(batch)
                batch=[]
        if len(results)%768==0 or len(results)==len(ids):
            emit("EXTENDED_PROGRESS",checked=len(results),expected=len(ids),
                 elapsed_ms=round(1000*(monotonic()-reader.begin)))
    if batch:
        journal.append(batch)
    if results.keys()!=ids.keys():
        raise Incomplete("missing_classifications")


def history(web,now,file=None,source=None):
    fields=web.rows("SELECT field_key,field_name,group_name,registers_json FROM rakurs_modbus_fields "
                    "WHERE group_name LIKE %s ORDER BY id LIMIT 701",("Battery %",))
    require(len(fields)<=700,"catalog overflow")
    settings=web.rows("SELECT device_id,transport,enabled,verified_connection FROM rakurs_device_settings "
                      "WHERE device_id IN (1,2) ORDER BY device_id")
    require([s["device_id"] for s in settings]==[1,2],"device settings")
    first=now.replace(tzinfo=timezone.utc).astimezone(KYIV).date()-timedelta(days=13)
    lo=datetime.combine(first,datetime.min.time(),KYIV).astimezone(timezone.utc).replace(tzinfo=None)
    emit("EXTENDED_PERIOD",first_kyiv=first,from_utc=lo,until_exclusive_utc=now,current_day_partial=True,
         source="stored_fc03_start_10000_19999",days=14)
    reader=ArchiveReader(web.rows,budget=150 if file else 48)
    results={}
    ids={}
    try:
        ids,totals=reader.candidates(lo,now)
        for slot in (1,2):
            counts=Counter(str(t.replace(tzinfo=timezone.utc).astimezone(KYIV).date())
                           for device,t in ids.values() if device==slot)
            daily={day:counts[day] if n else None for day,n in totals[slot].items()}
            emit("EXTENDED_INDEX",slot=slot,all_frames=sum(totals[slot].values()),
                 observed=sum(counts.values()),daily=daily,days_without_frames=sum(not n for n in totals[slot].values()))
        journal=Journal(file,archive_key(source,lo,now,fields,settings,totals,ids,reader.seals)) if file else None
        read_checked(reader,ids,results,journal)
        unknown=0
        for config in settings:
            slot=config["device_id"]
            if not sum(totals[slot].values()):
                raise Incomplete("no_archive_slot_"+str(slot))
            rows=[(t,*results[fid]) for fid,(device,t) in ids.items() if device==slot]
            result=summarize_checked(fields,rows,slot)
            issues=Counter(r[4] for r in rows if r[4])
            daily=defaultdict(Counter)
            for stamp,_,_,state,_ in rows:
                daily[str(stamp.replace(tzinfo=timezone.utc).astimezone(KYIV).date())][state]+=1
            unknown+=sum(issues.values())
            emit("EXTENDED_HISTORY",slot=slot,transport=config["transport"],enabled=config["enabled"],
                 connection_verified=config["verified_connection"],unconfirmed=issues,daily_outcomes=daily,
                 last_observed_utc=max((r[0] for r in rows),default=None),**result)
        if file:
            file.truncate(0)  # Complete report emitted. Never keep a stale verdict for later runs.
        if unknown:
            raise Incomplete("unverified_historical_requests")
    finally:
        emit("EXTENDED_READS",reads=reader.reads,timeouts=reader.timeouts,final_sizes=reader.sizes,
             last_stage=reader.stage,last_size=reader.batch,processed=Counter(ids[k][0] for k in results),
             stage_ms={k:round(v*1000) for k,v in reader.seconds.items()},
             elapsed_ms=round(1000*(monotonic()-reader.begin)))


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
                if mode in ("--archive","--resume-204"):
                    if mode=="--resume-204":
                        cutoff=datetime(2026,12,13,15,16,51,723111)
                        require(cutoff<=now,"cutoff after database clock")
                        now=cutoff
                    if mode=="--resume-204" and len(sys.argv)==3:
                        import fcntl
                        with os.fdopen(os.dup(0),"r+b") as file:
                            try:
                                fcntl.flock(file,fcntl.LOCK_EX|fcntl.LOCK_NB)
                            except BlockingIOError:
                                raise Incomplete("already_running") from None
                            history(web,now,file,sys.argv[2])
                    else:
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
    elif sys.argv[1] in ("--archive","--resume-204","--replay"):
        try:
            database(sys.argv[1])
        except Incomplete as exc:
            emit("ARCHIVE_REVIEW",reason=str(exc))
            raise SystemExit(2) from None
    else:
        raise SystemExit("unknown mode")
