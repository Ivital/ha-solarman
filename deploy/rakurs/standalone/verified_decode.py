"""Deterministic decoding of physical, independently validated frame data.

No Modbus I/O, dynamic eval, generated readings, or automatic approval.
Only operator-approved device-specific bindings may enter the decoded archive.
The dedicated decoder account is separate from the raw collector.
"""
from datetime import datetime
from decimal import Decimal, InvalidOperation
from hashlib import sha256
import json
import re

SOURCE="rakurs_verified_decoder"
RAW_SOURCES=("rakurs_poll_worker","rakurs_full_scan")


class DecodeError(ValueError):
    pass


def decimal(value):
    try:
        result=Decimal(str(value))
    except (InvalidOperation,ValueError,TypeError) as exc:
        raise DecodeError("Invalid decimal") from exc
    if not result.is_finite():
        raise DecodeError("Nonfinite decimal")
    return result


def parse_json(value):
    return json.loads(value) if isinstance(value,(str,bytes,bytearray)) else value


def rule_revision(rule,identity,serial,fc,start,count):
    canonical=json.dumps({"rule":rule,"identity":identity,"serial":serial,
                          "function":fc,"start":start,"count":count},
                         sort_keys=True,separators=(",",":"),ensure_ascii=False,
                         allow_nan=False)
    return sha256(canonical.encode()).hexdigest()


def decode_words(words, rule):
    if not isinstance(rule,dict) or not words or len(words)>8 or any(
            type(w) is not int or not 0<=w<=65535 for w in words):
        raise DecodeError("Expected explicit uint16 words and rule")
    mode=rule.get("mode")
    order=rule.get("word_order",list(range(len(words))))
    if not isinstance(order,list) or any(type(x) is not int for x in order) or sorted(order)!=list(range(len(words))):
        raise DecodeError("Invalid word order")
    invalid=rule.get("invalid_words",[])
    if not isinstance(invalid,list) or any(not isinstance(x,list) or len(x)!=len(words) or any(
            type(w) is not int or not 0<=w<=65535 for w in x) for x in invalid):
        raise DecodeError("Invalid sentinel definition")
    if list(words) in invalid:
        return None,None,"sentinel"
    arranged=[words[i] for i in order]
    raw=0
    for word in arranged:
        raw=(raw<<16)|word
    bits=len(words)*16
    if mode in ("numeric","sum_words"):
        signed=rule.get("signed")
        if type(signed) is not bool:
            raise DecodeError("Explicit signedness required")
        if mode=="sum_words":
            components=[w-65536 if signed and w>=32768 else w for w in arranged]
            if any(w in rule.get("invalid_components",[]) for w in arranged):
                return None,None,"sentinel"
            raw=sum(components)
        elif signed and raw&(1<<(bits-1)):
            raw-=1<<bits
        scale=decimal(rule.get("scale"))
        offset=decimal(rule.get("offset","0"))
        if scale==0:
            raise DecodeError("Zero scale")
        value=decimal(raw)*scale+offset
        if rule.get("minimum") is not None and value<decimal(rule["minimum"]):
            return None,None,"out_of_range"
        if rule.get("maximum") is not None and value>decimal(rule["maximum"]):
            return None,None,"out_of_range"
        # DECIMAL(24,9) supports at most 15 integer and 9 fractional digits.
        if abs(value)>=Decimal("1000000000000000") or value!=value.quantize(Decimal(".000000001")):
            return None,None,"out_of_range"
        return value,None,"good"
    if mode=="deye_bms_current":
        # Candidate for the observed LV BMS: 214 SOC, 215 centivolts,
        # 216 signed current in amperes. Require the same-frame context.
        # V94.3 verified both signs; Deye V105.3 specifies 1 A/word.
        # 0 and 0xffff remain ambiguous pending explicit contextual evidence.
        if len(words)!=3 or order!=[0,1,2]:
            raise DecodeError("Deye BMS current requires SOC, voltage, current")
        soc,voltage,current=arranged
        if not 0<=soc<=100 or not 4000<=voltage<=8000:
            return None,None,"invalid_bms_context"
        if current in (0,65535):
            return None,None,"unverified_current_regime"
        current=current-65536 if current>=32768 else current
        if abs(current)>1000:
            return None,None,"out_of_range"
        return Decimal(current),None,"good"
    if mode=="deye_bms_temperature":
        # V105.3 p22: same-frame 214 SOC, 215 centivolts, 217 temperature.
        # Never interpret missing BMS data as -100 C.
        if len(words)!=3 or order!=[0,1,2]:
            raise DecodeError("Deye BMS temperature requires SOC, voltage, temperature")
        soc,voltage,temperature=arranged
        if not 0<=soc<=100 or not 4000<=voltage<=8000:
            return None,None,"invalid_bms_context"
        value=Decimal(temperature)/10-100
        if not -40<=value<=100:
            return None,None,"out_of_range"
        return value,None,"good"
    if mode=="deye_switch_status":
        # V105.3 p39: only the low four bits describe on/off.
        if len(words)!=1:
            raise DecodeError("Deye switch status requires one word")
        code=arranged[0]&15
        return (None,{0:"Power off",1:"Power on"}[code],"good") if code in (0,1) else (None,None,"unknown_enum")
    if mode=="deye_sum_s32_pairs":
        # Two sparse signed32 pairs in one atomic frame: [a_lo, b_lo, b_hi, a_hi].
        # Verified for p3_0204..p3_0207 (External CT s32 + Inverter Output s32 = Load).
        if len(words)!=4 or order!=[0,1,2,3]:
            raise DecodeError("Deye signed32 pair sum requires four ordered words")
        def _s32(lo,hi):
            v=(hi<<16)|lo
            return v-(1<<32) if v&(1<<31) else v
        total=_s32(arranged[0],arranged[3])+_s32(arranged[1],arranged[2])
        scale=decimal(rule.get("scale","1"))
        if scale==0:
            raise DecodeError("Zero scale")
        value=decimal(total)*scale
        if rule.get("minimum") is not None and value<decimal(rule["minimum"]):
            return None,None,"out_of_range"
        if rule.get("maximum") is not None and value>decimal(rule["maximum"]):
            return None,None,"out_of_range"
        if abs(value)>=Decimal("1000000000000000") or value!=value.quantize(Decimal(".000000001")):
            return None,None,"out_of_range"
        return value,None,"good"
    if mode=="deye_power_losses":
        # One-frame power balance: Battery(590 s16) + PV1..4(672..675 u16) - InvOut(636,694 s32).
        # Words order: [bat_590, out_lo_636, pv1_672, pv2_673, pv3_674, pv4_675, out_hi_694].
        if len(words)!=7 or order!=[0,1,2,3,4,5,6]:
            raise DecodeError("Deye power losses requires seven ordered words")
        invalid_comp=rule.get("invalid_components",[65535])
        pv_words=arranged[2:6]
        if any(w in invalid_comp for w in pv_words):
            return None,None,"sentinel"
        bat=arranged[0]-65536 if arranged[0]>=32768 else arranged[0]
        out_raw=(arranged[6]<<16)|arranged[1]
        inv_out=out_raw-(1<<32) if out_raw&(1<<31) else out_raw
        scale=decimal(rule.get("scale","1"))
        if scale==0:
            raise DecodeError("Zero scale")
        value=decimal(bat+sum(pv_words)-inv_out)*scale
        if rule.get("minimum") is not None and value<decimal(rule["minimum"]):
            return None,None,"out_of_range"
        if rule.get("maximum") is not None and value>decimal(rule["maximum"]):
            return None,None,"out_of_range"
        if abs(value)>=Decimal("1000000000000000") or value!=value.quantize(Decimal(".000000001")):
            return None,None,"out_of_range"
        return value,None,"good"
    if mode=="deye_daily_losses":
        # One-frame daily energy balance (500..542):
        # (-BatChg_514 + BatDis_515 + GridImp_520 - GridExp_521 - Load_526 + PV_529 + Gen_536) * 0.1 kWh.
        if len(words)!=7 or order!=[0,1,2,3,4,5,6]:
            raise DecodeError("Deye daily losses requires seven ordered words")
        invalid_comp=rule.get("invalid_components",[65535])
        if any(w in invalid_comp for w in arranged):
            return None,None,"sentinel"
        chg,dis,imp,exp,load,pv,gen=arranged
        scale=decimal(rule.get("scale","0.1"))
        if scale==0:
            raise DecodeError("Zero scale")
        value=decimal(-chg+dis+imp-exp-load+pv+gen)*scale
        if rule.get("minimum") is not None and value<decimal(rule["minimum"]):
            return None,None,"out_of_range"
        if rule.get("maximum") is not None and value>decimal(rule["maximum"]):
            return None,None,"out_of_range"
        if abs(value)>=Decimal("1000000000000000") or value!=value.quantize(Decimal(".000000001")):
            return None,None,"out_of_range"
        return value,None,"good"
    if mode=="deye_clock":
        # Binary YY/MM, DD/HH, MM/SS; local wall clock, not archive UTC.
        if len(words)!=3 or order!=[0,1,2]:
            raise DecodeError("Deye clock requires three ordered words")
        yy,month=divmod(arranged[0],256)
        day,hour=divmod(arranged[1],256)
        minute,second=divmod(arranged[2],256)
        if yy>99:
            return None,None,"invalid_datetime"
        try:
            value=datetime(2000+yy,month,day,hour,minute,second)
        except ValueError:
            return None,None,"invalid_datetime"
        return None,value.isoformat(timespec="seconds"),"good"
    if mode=="ascii":
        byte_order=rule.get("byte_order")
        if byte_order not in ("big","little"):
            raise DecodeError("Explicit ASCII byte order required")
        try:
            value=b"".join(w.to_bytes(2,byte_order) for w in arranged).rstrip(b"\x00").decode("ascii")
        except UnicodeDecodeError:
            return None,None,"invalid_ascii"
        if any(not 32<=ord(c)<=126 for c in value):
            return None,None,"invalid_ascii"
        return None,value,"good"
    if mode=="hex":
        return None,f"{raw:0{len(words)*4}X}","good"
    if mode=="enum":
        lookup=rule.get("lookup")
        if not isinstance(lookup,dict) or any(not isinstance(v,str) or len(v)>512 for v in lookup.values()):
            raise DecodeError("Invalid enum lookup")
        value=lookup.get(str(raw))
        return (None,value,"good") if value is not None else (None,None,"unknown_enum")
    if mode=="bitmask":
        lookup=rule.get("lookup",{})
        if not isinstance(lookup,dict) or any(not isinstance(v,str) for v in lookup.values()):
            raise DecodeError("Invalid bit lookup")
        active=[i for i in range(bits) if raw&(1<<i)]
        result=json.dumps({"raw":f"0x{raw:0{len(words)*4}X}","bits":active,
                           "labels":[lookup.get(str(i),f"bit {i}") for i in active]},
                          ensure_ascii=False,separators=(",",":"))
        return (None,result,"good") if len(result)<=512 else (None,None,"out_of_range")
    if mode=="bit":
        bit=rule.get("bit")
        if type(bit) is not int or not 0<=bit<bits:
            raise DecodeError("Invalid bit position")
        return Decimal((raw>>bit)&1),None,"good"
    raise DecodeError("Unsupported decoding rule")


def binding_offsets(binding):
    """word_count counts selected words; explicit sparse offsets retain one-frame provenance."""
    count=binding["word_count"]
    if type(count) is not int or not 1<=count<=8:
        raise DecodeError("Invalid binding word count")
    rule=parse_json(binding["rule_json"])
    offsets=rule.get("word_offsets",list(range(count)))
    if (not isinstance(offsets,list) or len(offsets)!=count or
            any(type(i) is not int or not 0<=i<125 for i in offsets) or
            offsets!=sorted(set(offsets)) or offsets[0]!=0):
        raise DecodeError("Invalid binding word offsets")
    return offsets


def binding_span(binding):
    return binding_offsets(binding)[-1]+1


def approved_identity_variants(binding):
    """Operator-approved exact identities, anchored to the unchanged rule.

    A new firmware identity has its own mapping hash. A rule change invalidates
    variants of the former base revision; never infer firmware compatibility.
    """
    variants=parse_json(binding.get("identity_variants_json"))
    if variants is None:
        return ()
    if not isinstance(variants,list) or len(variants)>8:
        raise DecodeError("Invalid identity variant inventory")
    if not variants:
        return ()
    base=binding["mapping_revision"]
    expected=parse_json(binding["identity_words_json"])
    rule=parse_json(binding["rule_json"])
    serial=binding.get("serial_number",binding.get("source_serial"))
    args=(serial,binding["function_code"],binding["start_address"],binding["word_count"])
    if not isinstance(expected,dict) or rule_revision(rule,expected,*args)!=base:
        raise DecodeError("Invalid base mapping revision")
    result=[]
    seen={base}
    for item in variants:
        if not isinstance(item,dict):
            raise DecodeError("Invalid identity variant")
        # Retain superseded records for audit, not as current authorization.
        if item.get("base_revision")!=base:
            continue
        identity=item.get("identity")
        revision=item.get("mapping_revision")
        if (not isinstance(identity,dict) or set(identity)!=set(expected)
                or any(type(v) is not int or not 0<=v<=65535 for v in identity.values())
                or any(identity.get(str(k))!=expected.get(str(k)) for k in range(3,8))
                or not isinstance(revision,str) or revision in seen
                or not re.fullmatch(r"[a-f0-9]{64}",revision)
                or revision!=rule_revision(rule,identity,*args)):
            raise DecodeError("Invalid approved identity revision")
        seen.add(revision)
        result.append((identity,revision))
    return tuple(result)


def approved_mapping_revisions(binding):
    """Base revision and only the explicitly approved same-rule identities."""
    return (binding["mapping_revision"], *(r for _,r in approved_identity_variants(binding)))


def revision_filter(column,binding):
    """Preserve the indexed single-revision predicate for ordinary bindings."""
    revisions=approved_mapping_revisions(binding)
    if len(revisions)==1:
        return column+"=%s",revisions
    return column+" IN ("+",".join(["%s"]*len(revisions))+")",revisions


def decode_binding(binding, frame, identity_words):
    """Never combine words from different frames or infer identity/firmware."""
    if frame["status"]!="ok" or frame["quality"]!="good" or frame["ingest_source"] not in RAW_SOURCES:
        return None
    if binding["serial_number"]!=frame["serial_number"] or binding["device_id"]!=frame["device_id"]:
        return None
    rule=parse_json(binding["rule_json"])
    expected=parse_json(binding["identity_words_json"])
    if not isinstance(expected,dict) or not expected or not all(
            str(a) in expected for a in range(3,8)) or not any(
            str(a) in expected for a in range(11,21)):
        raise DecodeError("Serial and firmware evidence required")
    revision_expected=binding["mapping_revision"]
    def matches(identity):
        return all(type(v) is int and 0<=v<=65535 and identity_words.get(str(k))==v
                   for k,v in identity.items())
    if not matches(expected):
        eligible=[(identity,revision) for identity,revision in approved_identity_variants(binding)
                  if matches(identity)]
        if not eligible:
            return None
        if len(eligible)!=1:
            raise DecodeError("Ambiguous approved identity")
        expected,revision_expected=eligible[0]
    start,count=binding["start_address"],binding["word_count"]
    if binding["function_code"]!=frame["function_code"]:
        return None
    off=start-frame["start_address"]
    offsets=binding_offsets(binding)
    if off<0 or off+offsets[-1]>=len(frame["words"]):
        return None
    revision=rule_revision(rule,expected,binding["serial_number"],binding["function_code"],start,count)
    if not re.fullmatch(r"[a-f0-9]{64}",revision_expected) or revision!=revision_expected:
        raise DecodeError("Mapping revision mismatch")
    words=[frame["words"][off+i] for i in offsets]
    number,value,state=decode_words(words,rule)
    return {"value_decimal":number,"value_text":value,"state":state,"words":words,
            "mapping_revision":revision}


def dashboard_value(value, field_unit, signal_unit):
    # Explicit unit conversion only, never infer power polarity from signedness.
    aliases={"В":"V","А":"A","Гц":"Hz","кВт":"kW","Вт":"W",
             "кВт·год":"kWh","кВт·г":"kWh","А·год":"Ah","А·г":"Ah"}
    source=aliases.get(field_unit,field_unit)
    target=aliases.get(signal_unit,signal_unit)
    if value is None or source is None or target is None:
        raise DecodeError("Dashboard mapping requires numeric value and units")
    if source==target:
        return value
    if (source,target)==("W","kW"):
        return value/Decimal(1000)
    if (source,target)==("kW","W"):
        return value*Decimal(1000)
    raise DecodeError("Incompatible dashboard units")


def write_decoded(db,binding,frame,result):
    """Caller owns a transaction and has validated raw frame and current binding.

    No caller-supplied decoded values are accepted by a public API.
    Idempotent exact field/time: the same archived frame may be reviewed again,
    but conflicting evidence is rejected, never overwritten.
    """
    if not result or result["state"]!="good":
        return False
    device,field,stamp=binding["device_id"],binding["field_id"],frame["captured_at_utc"]
    signal=binding.get("signal_id")
    signal_value=(dashboard_value(result["value_decimal"],binding.get("field_unit"),binding.get("signal_unit"))
                  if signal is not None else None)
    if signal_value is not None and (abs(signal_value)>=Decimal("1000000000000000") or
            signal_value!=signal_value.quantize(Decimal(".000000001"))):
        raise DecodeError("Dashboard precision exceeds storage")
    with db.cursor() as cur:
        cur.execute("SELECT poll_id,frame_id,mapping_revision FROM rakurs_decoded_evidence "
                    "WHERE device_id=%s AND field_id=%s AND observed_at_utc=%s",
                    (device,field,stamp))
        previous=cur.fetchone()
        if previous:
            if (previous["poll_id"],previous["frame_id"],previous["mapping_revision"])!=(frame["poll_id"],frame["frame_id"],result["mapping_revision"]):
                raise DecodeError("Conflicting decoded evidence")
            return False
        cur.execute("INSERT INTO rakurs_modbus_field_samples "
                    "(device_id,field_id,observed_at_utc,received_at_utc,value_decimal,value_text,raw_registers_json,quality,ingest_source) "
                    "VALUES (%s,%s,%s,UTC_TIMESTAMP(6),%s,%s,%s,'good',%s)",
                    (device,field,stamp,result["value_decimal"],result["value_text"],json.dumps(result["words"]),SOURCE))
        if signal is not None:
            cur.execute("INSERT INTO rakurs_samples "
                        "(device_id,signal_id,observed_at_utc,received_at_utc,value_decimal,quality,ingest_source) "
                        "VALUES (%s,%s,%s,UTC_TIMESTAMP(6),%s,'good',%s)",
                        (device,signal,stamp,signal_value,SOURCE))
        cur.execute("INSERT INTO rakurs_decoded_evidence "
                    "(device_id,field_id,observed_at_utc,poll_id,frame_id,signal_id,mapping_revision) "
                    "VALUES (%s,%s,%s,%s,%s,%s,%s)",
                    (device,field,stamp,frame["poll_id"],frame["frame_id"],signal,result["mapping_revision"]))
    return True


def write_decoded_frame(db, frame, decoded):
    """Persist one verified frame in bounded multi-row statements.

    Same field/signal/evidence records as write_decoded. No upserts,
    no replacement of existing evidence, no commit here. The caller's
    checkpoint transaction retains all-or-nothing behavior. Timestamps
    of insertion are shared within each SQL statement, not measurement times.
    """
    if len(decoded)>624:
        raise DecodeError("Frame binding limit")
    device,stamp=frame["device_id"],frame["captured_at_utc"]
    pending={}
    for binding,result in decoded:
        if not result or result["state"]!="good":
            continue
        if binding["device_id"]!=device:
            raise DecodeError("Frame binding device mismatch")
        field=binding["field_id"]
        if field in pending:
            raise DecodeError("Duplicate frame binding")
        signal=binding.get("signal_id")
        signal_value=(dashboard_value(result["value_decimal"],binding.get("field_unit"),binding.get("signal_unit"))
                      if signal is not None else None)
        if signal_value is not None and (abs(signal_value)>=Decimal("1000000000000000") or
                signal_value!=signal_value.quantize(Decimal(".000000001"))):
            raise DecodeError("Dashboard precision exceeds storage")
        pending[field]=(signal,signal_value,result)
    if not pending:
        return 0
    with db.cursor() as cur:
        cur.execute("SELECT field_id,poll_id,frame_id,mapping_revision FROM rakurs_decoded_evidence "
                    "WHERE device_id=%s AND observed_at_utc=%s AND field_id IN ("+
                    ",".join(["%s"]*len(pending))+")",(device,stamp,*pending))
        previous=cur.fetchall()
        for row in previous:
            field=row["field_id"]
            if field not in pending:
                raise DecodeError("Unexpected or duplicate existing evidence")
            result=pending[field][2]
            if (row["poll_id"],row["frame_id"],row["mapping_revision"])!=(frame["poll_id"],frame["frame_id"],result["mapping_revision"]):
                raise DecodeError("Conflicting decoded evidence")
            del pending[field]
        field_rows=[]
        signal_rows=[]
        evidence_rows=[]
        for field,(signal,signal_value,result) in pending.items():
            field_rows.append((device,field,stamp,result["value_decimal"],result["value_text"],
                               json.dumps(result["words"]),SOURCE))
            if signal is not None:
                signal_rows.append((device,signal,stamp,signal_value,SOURCE))
            evidence_rows.append((device,field,stamp,frame["poll_id"],frame["frame_id"],signal,result["mapping_revision"]))
        def insert(prefix,pattern,records):
            # Explicit multi-row SQL: executemany can fall back to one
            # statement per row for VALUES containing UTC_TIMESTAMP(6).
            for start in range(0,len(records),128):
                chunk=records[start:start+128]
                cur.execute(prefix+"VALUES "+",".join([pattern]*len(chunk)),
                            tuple(v for row in chunk for v in row))
                if cur.rowcount!=len(chunk):
                    raise DecodeError("Unexpected decoder insert row count")
        insert("INSERT INTO rakurs_modbus_field_samples "
               "(device_id,field_id,observed_at_utc,received_at_utc,value_decimal,value_text,raw_registers_json,quality,ingest_source) ",
               "(%s,%s,%s,UTC_TIMESTAMP(6),%s,%s,%s,'good',%s)",field_rows)
        insert("INSERT INTO rakurs_samples "
               "(device_id,signal_id,observed_at_utc,received_at_utc,value_decimal,quality,ingest_source) ",
               "(%s,%s,%s,UTC_TIMESTAMP(6),%s,'good',%s)",signal_rows)
        insert("INSERT INTO rakurs_decoded_evidence "
               "(device_id,field_id,observed_at_utc,poll_id,frame_id,signal_id,mapping_revision) ",
               "(%s,%s,%s,%s,%s,%s,%s)",evidence_rows)
    return len(pending)
