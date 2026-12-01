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
                or row["name"] != (item["name"] or "(unnamed "+item.get("platform","sensor")+")")):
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


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--json",action="store_true",help="Emit complete audit JSON to stdout")
    args=parser.parse_args()
    result=inventory()
    if args.json:
        print(json.dumps(result,ensure_ascii=False,indent=2,allow_nan=False))
    else:
        for key,value in result.items():
            if key!="fields":
                print(key.upper()+"="+json.dumps(value,ensure_ascii=False,sort_keys=True))
        print("V65_PROFILE_INVENTORY=PASS")
        print("MODBUS_COMMANDS=0 MYSQL_WRITES=0")


if __name__=="__main__":
    main()
