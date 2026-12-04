"""Offline audit of the full upstream Deye P3 profile, not a commissioned map.

Requires PyYAML only on the development/CI host. No sockets, SQL or device
operations. Preserve full upstream definitions rather than guessing omitted
scales, word ordering, model selection or derived expressions from the catalog.
"""
from collections import Counter
from hashlib import sha256
from pathlib import Path
import argparse
import json
import yaml

ROOT = Path(__file__).resolve().parents[2]
PROFILE = ROOT / "custom_components/solarman/inverter_definitions/deye_p3.yaml"
CATALOG = ROOT / "deploy/rakurs/modbus_full_catalog.json"
REFERENCE = ROOT / "deploy/rakurs/standalone/static/register-reference-v1053.json"
NUMERIC = {1, 2, 3, 4}
CONTROL = {"number", "switch", "select", "datetime", "time"}
TRANSFORMS = {"lookup", "mask", "bit", "bitmask", "divide", "magnitude",
              "inverted", "uint", "name_lookup", "enabled_lookup", "value"}
# Never interpret raw values as measurements for writable platform entities.
# Pack fields have their own address space and require explicit pack discovery.
def register_sets(node):
    result = []
    if isinstance(node, dict):
        if "registers" in node:
            registers = node["registers"]
            # Some sensors specify a list of register layouts indexed by
            # model. Preserve every alternative, including empty variants
            # in the original definition; inventory their union only.
            if not isinstance(registers,list):
                raise ValueError("Invalid register list")
            layouts = registers if registers and all(isinstance(x,list) for x in registers) else [registers]
            for layout in layouts:
                if any(type(x) is not int or not 0 <= x <= 65535 for x in layout):
                    raise ValueError("Invalid register layout")
                if layout:
                    result.append(layout)
        for key, value in node.items():
            if key != "registers" and isinstance(value,(dict,list)):
                result.extend(register_sets(value))
    elif isinstance(node,list):
        for value in node:
            result.extend(register_sets(value))
    return result


def classify(item, group):
    rule = item.get("rule")
    platform = item.get("platform","sensor")
    reasons = []
    if group.get("pack") is not None:
        reasons.append("pack_discovery_required")
    if platform in CONTROL or "configurable" in item:
        reasons.append("control_reference_only")
    if rule == 0:
        return "derived", reasons + ["derived_expression_required"]
    if "sensors" in item:
        return "composite", reasons + ["expression_validation_required"]
    if rule not in NUMERIC:
        return "formatted", reasons + ["non_numeric_rule"]
    if TRANSFORMS.intersection(item):
        return "transformed", reasons + ["special_transform_required"]
    if (isinstance(item.get("scale"),list) or isinstance(item.get("offset"),list)
            or any(isinstance(x,list) for x in item.get("registers",[]))):
        return "model_dependent", reasons + ["explicit_model_variant_required"]
    registers = item.get("registers",[])
    if len(registers) not in (1,2,4) or len(set(registers)) != len(registers):
        return "layout_review", reasons + ["register_layout_required"]
    if reasons:
        return "restricted_numeric", reasons
    return "scalar_reference", ["firmware_validation_required"]


def inventory(profile_path=PROFILE, catalog_path=CATALOG, reference_path=REFERENCE):
    source = profile_path.read_bytes()
    profile = yaml.safe_load(source)
    catalog = json.loads(catalog_path.read_text(encoding="utf-8"))
    reference = json.loads(reference_path.read_text(encoding="utf-8"))
    zones = {row["address"]:row for row in reference["entries"]}
    entries = [(group,item) for group in profile["parameters"] for item in group["items"]]
    catalog_fields = catalog["field_definitions"]
    if len(entries) != len(catalog_fields) or len(entries) != catalog["field_count"]:
        raise ValueError("Profile and catalog field count mismatch")
    result=[]
    seen=set()
    addresses=set()
    for (group,item), row in zip(entries,catalog_fields):
        key=row["key"]
        if (key in seen or row["group"] != group["group"]
                or str(row["rule"]) != str(item["rule"])
                or row["name"] != (item["name"] or "(unnamed switch)")):
            raise ValueError("Profile identity mismatch: "+key)
        seen.add(key)
        sets=register_sets(item)
        actual=sorted({a for values in sets for a in values})
        if actual != sorted(row["registers"]):
            raise ValueError("Profile register mismatch: "+key)
        addresses.update(actual)
        state, reasons=classify(item,group)
        result.append({"key":key,"group":group["group"],"name":item["name"],
            "classification":state,"review_reasons":reasons,
            "pack":group.get("pack"),"registers":actual,
            "register_sets_source_order":sets,
            "document_shared_addresses":[a for a in actual if zones.get(a,{}).get("origin")=="both"],
            "definition":item,
            "group_constraints":{k:v for k,v in group.items() if k!="items"},
            "profile_verified":False,"live_ingest_allowed":False})
    if len(addresses)!=catalog["register_count"]:
        raise ValueError("Profile register inventory count mismatch")
    return {"profile_sha256":sha256(source).hexdigest(),
            "profile_scope":catalog["profile_scope"],
            "fields":result,"field_count":len(result),"register_count":len(addresses),
            "classification_counts":dict(Counter(row["classification"] for row in result)),
            "pack_field_count":sum(row["pack"] is not None for row in result),
            "profile_verified":False,"live_ingest_allowed":False}


def decode_scalar_reference(entry, words, *, variant=None):
    """Offline numeric reference conversion; never publish as telemetry.

    Words must be from one frame in upstream register order (LSW first).
    No fallback defaults, model inference, pack discovery or control writes.
    """
    from decimal import Decimal, localcontext
    item=entry["definition"]
    rule=item.get("rule")
    state=entry["classification"]
    if state not in ("scalar_reference","model_dependent","restricted_numeric"):
        return {"state":"unsupported_reference","value":None,"live_ingest_allowed":False}
    if rule not in NUMERIC or TRANSFORMS.intersection(item) or "sensors" in item:
        return {"state":"unsupported_reference","value":None,"live_ingest_allowed":False}
    if variant is not None and (type(variant) is not int or variant<0):
        raise ValueError("Explicit nonnegative model variant index required")
    def select(value):
        if isinstance(value,list):
            if variant is None or variant>=len(value):
                raise LookupError("Model variant required")
            return value[variant]
        return value
    def result(state,value=None):
        return {"state":state,"value":value,"profile_verified":False,
                "live_ingest_allowed":False}
    try:
        registers=item.get("registers",[])
        if registers and all(isinstance(x,list) for x in registers):
            registers=select(registers)
        scale=Decimal(str(select(item.get("scale",1))))
        offset=Decimal(str(select(item.get("offset",0))))
        bounds={}
        for name in ("range","validation"):
            spec=item.get(name) or {}
            if not isinstance(spec,dict) or not set(spec)<= {"min","max","default"}:
                return result("unsupported_reference")
            bounds[name]=tuple(Decimal(str(select(spec[k]))) if spec.get(k) is not None
                               else None for k in ("min","max"))
    except LookupError:
        return result("variant_required")
    except (ValueError,TypeError,ArithmeticError):
        return result("unsupported_reference")
    if (len(registers) not in (1,2,4) or len(set(registers))!=len(registers)
            or not scale.is_finite() or not offset.is_finite() or scale==0
            or any(b is not None and not b.is_finite() for pair in bounds.values() for b in pair)):
        return result("unsupported_reference")
    if (len(words)!=len(registers) or any(type(w) is not int or not 0<=w<=65535 for w in words)):
        raise ValueError("Exact uint16 words required")
    raw=sum(w << (16*i) for i,w in enumerate(words))
    bits=16*len(words)
    if rule in (2,4) and raw & (1 << (bits-1)):
        raw -= 1 << bits
    def within(value,pair):
        lo,hi=pair
        return (lo is None or lo<=value) and (hi is None or value<=hi)
    if not within(raw,bounds["range"]):
        return result("raw_out_of_range")
    with localcontext() as ctx:
        ctx.prec=80
        value=(Decimal(raw)-offset)*scale
    if not within(value,bounds["validation"]):
        return result("physical_out_of_range")
    return {**result("candidate",str(value)),"registers_source_order":registers,
            "raw_words":list(words),"model_variant":variant,
            "scale":str(scale),"offset_subtracted":str(offset)}


def decode_formatted_reference(entry, words):
    """Decode literal P3 text, version, clock and simple unsigned bit/enum forms.

    Offline reference only; no implicit enum defaults, no write controls,
    no cross-frame assembly, no selection of unspecified model variants.
    """
    from datetime import datetime, time
    item=entry["definition"]
    rule=item.get("rule")
    registers=item.get("registers",[])
    def result(state,value=None,**extra):
        return {"state":state,"value":value,"profile_verified":False,
                "live_ingest_allowed":False,**extra}
    if (not registers or any(type(r) is not int for r in registers)
            or "sensors" in item or len(set(registers))!=len(registers)):
        return result("unsupported_reference")
    if len(words)!=len(registers) or any(type(w) is not int or not 0<=w<=65535 for w in words):
        raise ValueError("Exact uint16 words required")
    def done(value,**extra):
        return result("candidate",value,raw_words=list(words),
                      registers_source_order=registers,**extra)
    if rule==5:
        data=b"".join(w.to_bytes(2,"little" if "reverse_bytes" in item else "big")
                      for w in words)
        # Keep original words; strip only trailing NUL padding.
        try:
            value=data.rstrip(b"\x00").decode("ascii")
        except UnicodeDecodeError:
            return result("invalid_ascii")
        if any(not 32<=ord(c)<=126 for c in value):
            return result("invalid_ascii")
        return done(value)
    if rule==7:
        delimiter=item.get("delimiter",".")
        if isinstance(delimiter,str):
            digit,register=delimiter,"-"
        elif isinstance(delimiter,dict):
            digit,register=delimiter.get("digit","."),delimiter.get("register","-")
        else:
            return result("unsupported_reference")
        if not isinstance(digit,str) or not isinstance(register,str):
            return result("unsupported_reference")
        parts=[]
        for word in words:
            nibbles=[(word>>shift)&15 for shift in (12,8,4,0)]
            parts.append(digit.join(format(n,"X") if "hex" in item else str(n)
                                    for n in nibbles))
        value=register.join(parts)
        if item.get("remove") is not None:
            value=value.replace(item["remove"],"")
        return done(value)
    if rule==9 and len(words)==1 and not {"hex","dec","offset"}.intersection(item):
        h,m=divmod(words[0],100)
        try:
            return done(time(h,m).strftime("%H:%M"))
        except ValueError:
            return result("invalid_time")
    if rule==8 and len(words)==3:
        y,month=divmod(words[0],256)
        day,hour=divmod(words[1],256)
        minute,second=divmod(words[2],256)
        # P3 uses a two-digit year. Preserve it; do not infer the century
        # or assign a timezone to the inverter clock.
        if not 0<=y<=99:
            return result("invalid_datetime")
        try:
            datetime(2000+y,month,day,hour,minute,second)
        except ValueError:
            return result("invalid_datetime")
        return done(f"{y:02d}/{month:02d}/{day:02d} {hour:02d}:{minute:02d}:{second:02d}",
                    century_confirmed=False,timezone_confirmed=False)
    if rule not in (1,3) or len(words)>4 or not {"lookup","mask","bit"}.intersection(item):
        return result("unsupported_reference")
    if {"bitmask","magnitude","inverted","uint","name_lookup","enabled_lookup","value",
        "scale","offset"}.intersection(item):
        return result("unsupported_reference")
    raw=sum(w << (16*i) for i,w in enumerate(words))
    def bounded(value,spec):
        if not isinstance(spec,dict) or {"dev","invalidate_all"}.intersection(spec):
            return None
        for name in ("min","max"):
            b=spec.get(name)
            if b is not None and type(b) is not int:
                return None
            if b is not None and (value<b if name=="min" else value>b):
                return False
        return True
    valid=bounded(raw,item.get("range") or {})
    if valid is None:return result("unsupported_reference")
    if not valid:return result("raw_out_of_range")
    value=raw
    if "mask" in item:
        mask=item["mask"]
        if type(mask) is not int or not 0<=mask<1<<(16*len(words)):
            return result("unsupported_reference")
        value &= mask
    if "bit" in item:
        bit=item["bit"]
        if type(bit) is not int or not 0<=bit<16*len(words):
            return result("unsupported_reference")
        value=(value>>bit)&1
    if "divide" in item:
        divisor=item["divide"]
        if type(divisor) is not int or divisor<=0 or "lookup" in item:
            return result("unsupported_reference")
        value//=divisor
    valid=bounded(value,item.get("validation") or {})
    if valid is None:return result("unsupported_reference")
    if not valid:return result("physical_out_of_range")
    if "lookup" in item:
        matches=[]
        for option in item["lookup"]:
            if not isinstance(option,dict) or {"mode","bit"}.intersection(option):
                return result("unsupported_reference")
            keys=option.get("key")
            keys=keys if isinstance(keys,list) else [keys]
            if any(type(k) is int and k==value for k in keys):
                matches.append(option.get("value"))
        if len(matches)!=1:
            return result("unknown_enum" if not matches else "ambiguous_enum",raw_code=value)
        return done(matches[0],raw_code=value)
    return done(value)


def decode_composite_reference(entry, payload, *, variant=None, mppt_count=None,
                               pack_count=None, phase_count=None, io_mode=None,
                               maximum_span_seconds=60):
    """Evaluate P3 expressions against a single wire-validated capture.

    All words of a term must occur in one successful FC03 frame. Multiple
    terms may come from separate frames of the same device/poll, within a
    bounded interval. No cross-poll or cross-inverter assembly.
    """
    from decimal import Decimal, localcontext
    from standalone.modbus_archive import normalize, payload_fingerprint
    item=entry["definition"]
    def result(state,value=None,**extra):
        return {"state":state,"value":value,"profile_verified":False,
                "live_ingest_allowed":False,**extra}
    if entry["classification"]!="composite" or item.get("rule") not in NUMERIC:
        return result("unsupported_reference")
    if type(maximum_span_seconds) is not int or not 1<=maximum_span_seconds<=60:
        raise ValueError("Invalid capture time window")
    if variant is not None and (type(variant) is not int or variant<0):
        raise ValueError("Explicit nonnegative model variant required")
    for count,lo,limit in ((mppt_count,1,12),(pack_count,0,20),(phase_count,1,3)):
        if count is not None and (type(count) is not int or not lo<=count<=limit):
            raise ValueError("Invalid explicit equipment count")
    group=entry.get("group_constraints",{})
    for required,available in ((group.get("pack"),pack_count),
                               (item.get("mppt"),mppt_count),(item.get("l"),phase_count)):
        if required is not None:
            if available is None:return result("context_required")
            if available<required:return result("not_applicable")
    capture=normalize(payload)
    if capture["quality"]=="simulated":
        raise ValueError("Wire-validated capture required")
    frames=[f for f in capture["frames"] if f["status"]=="ok" and f["function_code"]==3]
    if {"lookup","mask","bit","bitmask","divide","magnitude","inverted",
        "name_lookup","enabled_lookup","value"}.intersection(item):
        return result("unsupported_reference")
    def select(value):
        if isinstance(value,list):
            if variant is None or variant>=len(value):
                raise LookupError("Explicit model variant required")
            return value[variant]
        return value
    def bound(value,spec):
        if not isinstance(spec,dict) or not set(spec)<= {"min","max","default","invalidate_all"}:
            raise ValueError("Unsupported dynamic validation")
        for k in ("min","max"):
            if spec.get(k) is not None:
                limit=Decimal(str(select(spec[k])))
                if not limit.is_finite():raise ValueError("Invalid bound")
                if value<limit if k=="min" else value>limit:
                    return False
        return True
    evidence=[]
    timestamps=[]
    skipped=[]
    try:
        with localcontext() as ctx:
            ctx.prec=80
            total=Decimal(0)
            for index,term in enumerate(item["sensors"]):
                if not set(term)<= {"registers","enabled_lookup","operator","signed","mppt","scale"}:
                    return result("unsupported_reference")
                required=term.get("mppt")
                if required is not None:
                    if mppt_count is None:return result("context_required")
                    if required>mppt_count:
                        skipped.append(index)
                        continue
                registers=term["registers"]
                if registers and all(isinstance(x,list) for x in registers):
                    registers=select(registers)
                if not registers:
                    skipped.append(index)
                    continue
                condition=term.get("enabled_lookup")
                if condition is not None:
                    if set(condition)!={"io_mode_select"}:
                        return result("unsupported_reference")
                    if io_mode is None:return result("context_required")
                    if io_mode not in condition["io_mode_select"]:
                        skipped.append(index)
                        continue
                if (len(registers) not in (1,2,4) or len(set(registers))!=len(registers)
                        or any(type(r) is not int for r in registers)):
                    return result("unsupported_reference")
                matches=[]
                observations={r:set() for r in registers}
                for frame in frames:
                    start=frame["start_address"]
                    words=frame["words"]
                    for address in registers:
                        if start<=address<start+len(words):
                            observations[address].add(words[address-start])
                    if all(start<=r<start+len(words) for r in registers):
                        matches.append((tuple(words[r-start] for r in registers),frame))
                if any(len(v)>1 for v in observations.values()):
                    return result("conflicting_registers",term=index)
                if not matches:
                    return result("incomplete_term",term=index,registers=registers)
                words,frame=matches[0]
                raw=sum(w << (16*i) for i,w in enumerate(words))
                bits=16*len(words)
                if "signed" in term and raw & (1<<(bits-1)):
                    raw-=1<<bits
                # Upstream bulk_inherit applies parent scale to each term
                # unless that term explicitly defines its own scale.
                scale=Decimal(str(select(term.get("scale",item.get("scale",1)))))
                if not scale.is_finite() or scale==0:return result("unsupported_reference")
                value=Decimal(raw)*scale
                operator=term.get("operator","add")
                if operator=="add":total+=value
                elif operator=="subtract":total-=value
                else:return result("unsupported_reference")
                timestamps.append(frame["captured"])
                evidence.append({"term":index,"registers":registers,"raw_words":list(words),
                    "sequence_no":frame["sequence_no"],"operator":operator,
                    "scale":str(scale),"signed":"signed" in term,"value":str(value)})
            if not evidence:return result("no_applicable_terms")
            if (max(timestamps)-min(timestamps)).total_seconds()>maximum_span_seconds:
                return result("capture_span_exceeded")
            # Unlike upstream uint=enforce, do not disguise a negative
            # result as zero; retain the discrepancy for engineering review.
            if "uint" in item and total<0:
                return result("negative_unsigned_result",raw_result=str(total))
            if not bound(total,item.get("validation") or {}):
                return result("physical_out_of_range")
    except LookupError:
        return result("variant_required")
    except (ArithmeticError,ValueError,TypeError,KeyError):
        return result("unsupported_reference")
    return result("candidate",str(total),device_key=capture["device_key"],
                  poll_uid=capture["poll_uid"],payload_sha256=payload_fingerprint(capture),
                  slave_id=capture["slave_id"],terms=evidence,skipped_terms=skipped,
                  capture_span_seconds=(max(timestamps)-min(timestamps)).total_seconds(),
                  variant=variant,mppt_count=mppt_count,pack_count=pack_count,
                  phase_count=phase_count,io_mode=io_mode)


def decode_profile_capture(payload, *, variant=None, mppt_count=None,
                           pack_count=None, phase_count=None, io_mode=None,
                           maximum_span_seconds=60, report=None):
    """Return one auditable status for every catalog field from one capture.

    Does not generate polls or write data. Caller-supplied model context is
    explicitly unverified. A successful candidate is not a commissioned
    measurement. Multiword values are never stitched across frames.
    """
    from standalone.modbus_archive import normalize, payload_fingerprint
    if type(maximum_span_seconds) is not int or not 1<=maximum_span_seconds<=60:
        raise ValueError("Invalid capture time window")
    if variant is not None and (type(variant) is not int or variant<0):
        raise ValueError("Invalid model variant")
    for count,lo,hi in ((mppt_count,1,12),(pack_count,0,20),(phase_count,1,3)):
        if count is not None and (type(count) is not int or not lo<=count<=hi):
            raise ValueError("Invalid equipment count")
    if io_mode is not None and io_mode not in ("Generator","SmartLoad","Microinverter"):
        raise ValueError("Unknown explicit IO mode")
    report=inventory() if report is None else report
    if report["field_count"]!=624 or len(report["fields"])!=624:
        raise ValueError("Expected full 624-field inventory")
    capture=normalize(payload)
    if capture["quality"]=="simulated":
        raise ValueError("Wire-validated capture required")
    frames=[f for f in capture["frames"] if f["status"]=="ok" and f["function_code"]==3]
    stamps=[f["captured"] for f in frames]
    if stamps and (max(stamps)-min(stamps)).total_seconds()>maximum_span_seconds:
        raise ValueError("Capture time span exceeds review limit")
    fingerprint=payload_fingerprint(capture)
    by_address={}
    for frame in frames:
        for offset,word in enumerate(frame["words"]):
            by_address.setdefault(frame["start_address"]+offset,[]).append((word,frame))
    context=dict(variant=variant,mppt_count=mppt_count,pack_count=pack_count,
                 phase_count=phase_count,io_mode=io_mode)
    def evaluate(entry):
        item=entry["definition"]
        group=entry["group_constraints"]
        if item.get("rule")==0:
            return {"state":"derived_dependency_required","value":None}
        for required,available in ((group.get("pack"),pack_count),
                                   (item.get("mppt"),mppt_count),(item.get("l"),phase_count)):
            if required is not None:
                if available is None:return {"state":"context_required","value":None}
                if available<required:return {"state":"not_applicable","value":None}
        condition=item.get("enabled_lookup")
        if condition is not None:
            if not isinstance(condition,dict) or set(condition)!={"io_mode_select"}:
                return {"state":"unsupported_reference","value":None}
            if io_mode is None:return {"state":"context_required","value":None}
            if io_mode not in condition["io_mode_select"]:
                return {"state":"not_applicable","value":None}
        if entry["classification"]=="composite":
            return decode_composite_reference(entry,payload,maximum_span_seconds=maximum_span_seconds,
                                              **context)
        registers=item.get("registers",[])
        if registers and all(isinstance(r,list) for r in registers):
            if variant is None or variant>=len(registers):
                return {"state":"variant_required","value":None}
            registers=registers[variant]
        if not registers:
            return {"state":"not_applicable","value":None}
        if any(type(r) is not int for r in registers) or len(set(registers))!=len(registers):
            return {"state":"unsupported_reference","value":None}
        observations=[by_address.get(r,[]) for r in registers]
        if any(len({word for word,_ in obs})>1 for obs in observations):
            return {"state":"conflicting_registers","value":None}
        if not all(observations):
            return {"state":"incomplete_frame" if any(observations) else "missing_registers","value":None}
        match=next((f for _,f in observations[0]
                    if all(f["start_address"]<=r<f["start_address"]+len(f["words"])
                           for r in registers)),None)
        if match is None:
            return {"state":"incomplete_frame","value":None}
        words=[match["words"][r-match["start_address"]] for r in registers]
        if entry["classification"] in ("scalar_reference","model_dependent","restricted_numeric"):
            value=decode_scalar_reference(entry,words,variant=variant)
        elif entry["classification"] in ("formatted","transformed"):
            value=decode_formatted_reference(entry,words)
        else:
            value={"state":"unsupported_reference","value":None}
        return dict(value,sequence_no=match["sequence_no"],
                    captured_at_utc=match["captured"].isoformat()+"Z",
                    registers_source_order=registers,raw_words=words)
    results=[]
    for entry in report["fields"]:
        value=evaluate(entry)
        results.append({**value,"field_key":entry["key"],"name":entry["name"],
                        "group":entry["group"],"classification":entry["classification"],
                        "review_reasons":entry["review_reasons"],
                        "unit":entry["definition"].get("uom"),
                        "profile_verified":False,"live_ingest_allowed":False})
    if len({r["field_key"] for r in results})!=624:
        raise ValueError("Duplicate profile field keys")
    return {"device_key":capture["device_key"],"slave_id":capture["slave_id"],
            "poll_uid":capture["poll_uid"],"payload_sha256":fingerprint,
            "observed_at_utc":capture["observed"].isoformat()+"Z",
            "profile_sha256":report["profile_sha256"],"context":context,
            "field_count":624,"candidate_count":sum(r["state"]=="candidate" for r in results),
            "state_counts":dict(Counter(r["state"] for r in results)),
            "fields":results,"profile_verified":False,"live_ingest_allowed":False,
            "database_writes":0}


def battery_derived_review(review, *, nominal_voltage=None, cycle_rating=None,
                           power_direction_confirmed=False):
    """Five P3 rule-0 references, with explicit inputs and no live authorization.

    Formulas follow SolarmanBatteryCustomSensor in sensor.py. Capacity
    estimation requires a separate historical series, not a snapshot.
    The SOH formula is a throughput-based model, NOT BMS-measured SOH.
    """
    from decimal import Decimal, localcontext
    fields={f["field_key"]:f for f in review["fields"]}
    def positive(value):
        if value is None:return None
        if isinstance(value,bool):raise ValueError("Invalid battery context")
        number=Decimal(str(value))
        if not number.is_finite() or number<=0:
            raise ValueError("Positive finite battery context required")
        return number
    voltage=positive(nominal_voltage)
    rating=positive(cycle_rating)
    if type(power_direction_confirmed) is not bool:
        raise ValueError("Explicit direction confirmation required")
    def read(key):
        row=fields.get(key,{})
        if row.get("state")!="candidate" or row.get("value") is None:
            return None
        n=Decimal(str(row["value"]))
        return n if n.is_finite() else None
    def result(key,state,value=None,**extra):
        return {"field_key":key,"state":state,"value":value,
                "profile_verified":False,"live_ingest_allowed":False,**extra}
    capacity=read("p3_0021")
    corrected=read("p3_0161")
    capacity_source="p3_0021"
    if capacity is not None and capacity<=0:
        capacity=None
    if capacity is not None and corrected is not None and corrected>0:
        if abs(corrected-capacity)<=capacity*Decimal(".05"):
            capacity=corrected
            capacity_source="p3_0161"
    with localcontext() as ctx:
        ctx.prec=80
        nominal_kwh=capacity*voltage/1000 if capacity is not None and voltage is not None else None
        output=[]
        for key,dependency in (("p3_0130","p3_0126"),("p3_0131","p3_0128")):
            charge=read(dependency)
            if charge is None or nominal_kwh is None:
                output.append(result(key,"derived_dependency_required"))
            elif charge<0:
                output.append(result(key,"physical_out_of_range"))
            else:
                cycles=charge/nominal_kwh
                # Preserve P3 total-cycle minimum; zero remains a known
                # zero but is not silently promoted to a validated value.
                if key=="p3_0131" and 0<cycles<Decimal(".1"):
                    output.append(result(key,"physical_out_of_range",raw_result=str(cycles)))
                else:
                    output.append(result(key,"candidate",str(cycles),
                        dependency_keys=[dependency,capacity_source],nominal_kwh=str(nominal_kwh),
                        method="charge_throughput_equivalent_cycles"))
        charge=read("p3_0128")
        if charge is None or nominal_kwh is None or rating is None:
            output.append(result("p3_0157","derived_dependency_required"))
        else:
            soh=100-charge/nominal_kwh/(rating*Decimal(".05"))
            if charge<0 or not 0<=soh<=100:
                output.append(result("p3_0157","physical_out_of_range",raw_result=str(soh)))
            else:
                output.append(result("p3_0157","candidate",str(soh),
                    dependency_keys=["p3_0128",capacity_source],method="throughput_soh_estimate",
                    bms_measured=False,cycle_rating=str(rating)))
        output.append(result("p3_0158","historical_series_required"))
        power=read("p3_0156")
        if power is None or not power_direction_confirmed:
            output.append(result("p3_0159","derived_dependency_required"))
        else:
            output.append(result("p3_0159","candidate",
                "discharging" if power>50 else "charging" if power<-50 else "idle",
                dependency_keys=["p3_0156"],method="explicit_p3_power_polarity_threshold"))
    return {"device_key":review["device_key"],"poll_uid":review["poll_uid"],
            "payload_sha256":review["payload_sha256"],"profile_sha256":review["profile_sha256"],
            "fields":output,"nominal_voltage":str(voltage) if voltage is not None else None,
            "profile_verified":False,"live_ingest_allowed":False,"database_writes":0}


def battery_capacity_history(reviews, *, power_direction_confirmed=False,
                             maximum_gap_seconds=900):
    """Conservative throughput/SOC estimate, distinct from measured capacity.

    Review objects are offline inputs, not authenticated historical evidence.
    Use one device and profile/context only; never combine parallel members.
    Disjoint monotonic windows require >=4 distinct counter readings, >=5%
    SOC change, and >=200 W throughout. At least 11 windows are needed for
    a five-per-tail trimmed mean. No interpolation across missing samples.
    """
    from datetime import datetime
    from decimal import Decimal, localcontext
    import re
    if type(power_direction_confirmed) is not bool:
        raise ValueError("Explicit power direction confirmation required")
    if type(maximum_gap_seconds) is not int or not 1<=maximum_gap_seconds<=3600:
        raise ValueError("Invalid history gap")
    if not isinstance(reviews,list) or len(reviews)>10000:
        raise ValueError("Expected bounded review series (max 10000)")
    def result(state,value=None,**extra):
        return {"field_key":"p3_0158","state":state,"value":value,"unit":"kWh",
                "method":"disjoint_monotonic_soc_throughput_trimmed_mean",
                "profile_verified":False,"live_ingest_allowed":False,**extra}
    if not power_direction_confirmed:
        return result("derived_dependency_required")
    if not reviews:
        return result("historical_series_required",windows=[])
    first=reviews[0]
    identity=tuple(first[k] for k in ("device_key","slave_id","profile_sha256","context"))
    seen=set()
    previous=None
    window=[]
    estimates=[]
    rejected=0
    def number(fields,key):
        row=fields.get(key,{})
        if row.get("state")!="candidate" or row.get("value") is None:
            return None
        n=Decimal(str(row["value"]))
        return n if n.is_finite() else None
    with localcontext() as ctx:
        ctx.prec=80
        for review in reviews:
            if tuple(review[k] for k in ("device_key","slave_id","profile_sha256","context"))!=identity:
                raise ValueError("Mixed device, profile or model context in history")
            uid=review["poll_uid"]
            digest=review["payload_sha256"]
            if uid in seen or not isinstance(digest,str) or not re.fullmatch(r"[0-9a-f]{64}",digest):
                raise ValueError("Duplicate poll or invalid source digest")
            seen.add(uid)
            stamp=datetime.fromisoformat(review["observed_at_utc"].replace("Z","+00:00"))
            if stamp.utcoffset() is None or (previous is not None and stamp<=previous):
                raise ValueError("History must be strictly chronological and timezone-aware")
            gap=previous is not None and (stamp-previous).total_seconds()>maximum_gap_seconds
            previous=stamp
            fields={r["field_key"]:r for r in review["fields"]}
            power=number(fields,"p3_0156")
            soc=number(fields,"p3_0155")
            direction="charge" if power is not None and power<=-200 else "discharge" if power is not None and power>=200 else None
            counter=number(fields,"p3_0128" if direction=="charge" else "p3_0129") if direction else None
            if gap or direction is None or soc is None or not 0<=soc<=100 or counter is None or counter<0:
                rejected+=bool(window)
                window=[]
                if direction is None or soc is None or not 0<=soc<=100 or counter is None or counter<0:
                    continue
            point=(direction,soc,counter,uid,digest,stamp)
            if window:
                last=window[-1]
                if (direction!=last[0] or counter<last[2] or
                        (soc<last[1] if direction=="charge" else soc>last[1])):
                    rejected+=1
                    window=[]
            window.append(point)
            start=window[0]
            delta=abs(soc-start[1])
            if len({p[2] for p in window})>=4 and delta>=5 and counter>start[2]:
                estimate=(counter-start[2])*100/delta
                estimates.append({"value_kwh":str(estimate),"direction":direction,
                    "soc_delta":str(delta),"energy_delta_kwh":str(counter-start[2]),
                    "start_poll_uid":start[3],"end_poll_uid":uid,
                    "source_hashes":[p[4] for p in window]})
                window=[]
        if len(estimates)<11:
            return result("insufficient_history",windows=estimates,rejected_windows=rejected,
                          required_windows=11)
        values=sorted(Decimal(w["value_kwh"]) for w in estimates)[5:-5]
        return result("candidate",str(sum(values)/len(values)),windows=estimates,
                      rejected_windows=rejected,retained_windows=len(values),
                      device_key=identity[0],profile_sha256=identity[2],
                      bms_measured=False)


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--json",action="store_true",help="Emit complete audit JSON to stdout")
    parser.add_argument("--capture",type=Path,help="Review an existing raw Modbus JSON capture")
    parser.add_argument("--variant",type=int)
    parser.add_argument("--mppt-count",type=int)
    parser.add_argument("--pack-count",type=int)
    parser.add_argument("--phase-count",type=int)
    parser.add_argument("--io-mode",choices=("Generator","SmartLoad","Microinverter"))
    args=parser.parse_args()
    result=inventory()
    if args.capture:
        payload=json.loads(args.capture.read_text(encoding="utf-8"))
        result=decode_profile_capture(payload,report=result,variant=args.variant,
            mppt_count=args.mppt_count,pack_count=args.pack_count,
            phase_count=args.phase_count,io_mode=args.io_mode)
    if args.json:
        print(json.dumps(result,ensure_ascii=False,indent=2,allow_nan=False))
    else:
        for key,value in result.items():
            if key!="fields":
                print(key.upper()+"="+json.dumps(value,ensure_ascii=False,sort_keys=True))
        print("V65_PROFILE_CAPTURE_REVIEW=PASS" if args.capture else "V65_PROFILE_INVENTORY=PASS")
        print("MODBUS_COMMANDS=0 MYSQL_WRITES=0")


if __name__=="__main__":
    main()
