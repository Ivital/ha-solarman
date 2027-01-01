#!/usr/bin/env python3
"""RAKURS V7 full-page Chromium regression against the real Jinja template.

All endpoints below are local, deterministic, read-only API doubles. The test
never connects to production, MySQL, TRB145 or Modbus; it proves frontend
integration and fallback behaviour, not a live database acceptance.
"""
from __future__ import annotations

import json
import mimetypes
import os
import re
import socket
import threading
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit


HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
STATIC = ROOT / "deploy/rakurs/standalone/static"
TEMPLATES = ROOT / "deploy/rakurs/standalone/templates"
OUT = Path(os.environ.get("RAKURS_V7_SCREENSHOTS", "artifacts/rakurs-v7")).resolve()
OUT.mkdir(parents=True, exist_ok=True)
TEMPLATE = None  # assigned by run(); importable by other unittest suites
PAGE_TEMPLATES = {}
MEASURED = "2026-11-25T00:16:18.000786Z"
D1 = "integration_deye_1"
D2 = "integration_deye_2"
PAGE_GROUPS = {"pv": [("pv_power","Сонячна генерація")], "battery": [("battery_soc","Заряд"),("battery_power","Потужність АКБ"),("battery_soh","SOH")], "grid": [("grid_power","Мережа"),("grid_l1_voltage","Напруга L1"),("grid_l2_voltage","Напруга L2"),("grid_l3_voltage","Напруга L3"), *[(f"grid_l{n}_power",f"Grid L{n}") for n in (1,2,3)], *[(f"ct{n}_power",f"Internal CT{n}") for n in (1,2,3)], *[(f"external_ct{n}_power",f"External CT{n}") for n in (1,2,3)]], "load": [("load_power","Споживання"), ("load_energy_today","Споживання за добу"), *[(f"load_consumption_l{n}_power",f"Load L{n}") for n in (1,2,3)]], "inverter": [("inverter_temperature","Температура"), *[(f"output_l{n}_voltage",f"Вихід L{n} — напруга") for n in (1,2,3)], ("output_frequency","Вихідна частота")], "bms_module_1":[("bms_1_min_cell_voltage","Мін. комірка"),("bms_1_max_cell_voltage","Макс. комірка"),("bms_1_voltage","Модуль 1")]}


def reading(value, unit="кВт", stamp=MEASURED):
    return {"value_decimal": value, "unit": unit, "observed_at_utc": stamp,
            "register_verified": False, "sign_verified": False, "quality": "generated"}


def device_values(slot):
    factor = 1 if slot == 1 else 1.067
    return {
        "pv_power": reading(5.1 if slot == 1 else 5.432),
        "load_power": reading(round(6.4 * factor, 3)),
        "grid_power": reading(0),
        "battery_power": reading(-1.3 if slot == 1 else -1.385),
        "battery_soc": reading(72 if slot == 1 else 73.8, "%"),
    }


def projected_values(slot):
    values=device_values(slot)
    now=datetime.now(timezone.utc).isoformat().replace("+00:00","Z")
    def report(value,unit,**extra):
        return dict(reading(value,unit,now),quality="good",register_verified=True,
                    ingest_source="rakurs_verified_decoder",report_only=True,**extra)
    values["generator_total_hours"]=report(0.5 if slot==1 else 5161.8,"год")
    values["generator_day_hours"]=report(0,"год")
    if slot==1:
        for key,value,unit in (("bms_temperature",22,"°C"),("bms_voltage",53.4,"В"),("bms_charge_current",0,"А")):
            values[key]=report(value,unit,source_slot=1,source_scope="shared_bms",last_accepted_report=True)
    return values


def coherent_values(slot):
    return {"pv_power": reading(4), "output_power": reading(3),
            "load_power": reading(6), "battery_power": reading(-2),
            "grid_power": reading(0), "battery_soc": reading(65, "%")}


SSR = [
    {"value": "5,1", "unit": "кВт", "label": "PV", "quality": "valid", "icon": "☀"},
    {"value": "6,4", "unit": "кВт", "label": "Навантаження", "quality": "valid", "icon": "⌂"},
    {"value": "0", "unit": "кВт", "label": "Мережа", "quality": "valid", "icon": "⌁"},
    {"value": "72", "unit": "%", "label": "Заряд АКБ", "quality": "valid", "icon": "▣"},
]


class TestServer(ThreadingHTTPServer):
    daemon_threads = True
    scenario = "normal"
    projected_reports = False
    load_phase_fixture = False
    pv_profile_override = None

    def __init__(self):
        super().__init__(("127.0.0.1", 0), Handler)
        self.calls = []
        self.lock = threading.Lock()
        self.startup_gate = threading.Event()
        self.startup_gate.set()
        self.counter_report_gate = threading.Event()
        self.counter_report_gate.set()

    def record(self, verb, target):
        with self.lock:
            self.calls.append((verb, target))


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *_args):
        pass

    def respond(self, status, content, media_type="application/json; charset=utf-8"):
        self.send_response(status)
        self.send_header("Content-Type", media_type)
        self.send_header("Cache-Control", "no-store")
        if urlsplit(self.path).path=="/static/rakurs-sw.js":
            self.send_header("Service-Worker-Allowed","/")
        self.send_header("Content-Length", str(len(content)))
        try:
            self.end_headers()
            self.wfile.write(content)
        except (BrokenPipeError, ConnectionResetError):
            # Browser navigation may cancel an in-flight fixture response.
            # Keep every other exception visible to the regression runner.
            self.close_connection = True

    def reply(self, obj, status=200):
        parts=urlsplit(self.path)
        args=parse_qs(parts.query)
        if status==200 and parts.path in {"/api/v1/history","/api/v1/history/range","/api/v1/parallel/history"} and args.get("resolution")==["auto"] and args.get("format")==["compact-v1"] and "points" in obj:
            columns=["observed_at_utc","value_decimal","raw_value","quality","unit"]
            resolution=obj.get("resolution","raw")
            if resolution=="extrema":columns.append("bucket_id")
            obj={**obj,"resolution":resolution,"point_format":"compact-v1","columns":columns,
                 "points":[[p.get(k) if k!="bucket_id" else p.get(k,0) for k in columns] for p in obj["points"]]}
        self.respond(status, json.dumps(obj, ensure_ascii=False).encode("utf-8"))

    def do_POST(self):
        self.server.record("POST", self.path)
        self.reply({"error": "READ_ONLY_FIXTURE"}, 405)

    def do_GET(self):
        parts = urlsplit(self.path)
        path, args = parts.path, parse_qs(parts.query)
        if path == "/" and self.server.scenario == "offline-nav":
            self.close_connection=True
            try:
                self.connection.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
            return
        if path == "/":
            html = TEMPLATE.render(initial_cards=SSR).encode("utf-8")
            self.respond(200, html, "text/html; charset=utf-8")
            return
        if path == "/login":
            html=PAGE_TEMPLATES["login"].render(csrf="isolated-browser-fixture",error=None,next_path="/").encode("utf-8")
            self.respond(200,html,"text/html; charset=utf-8")
            return
        if path in {"/deye","/deye/modbus"}:
            section="overview" if path=="/deye" else "modbus"
            fields=[{"label_uk":"Сонячна генерація","signal_key":"pv_power","display_value":"5,1","unit":"кВт","group_name":"PV","field_name":"PV power","register_display":"—"}]
            html=PAGE_TEMPLATES["deye_server"].render(title="Архів Deye" if section=="overview" else "Modbus P3",section=section,fields=fields,summary=[{"label":"PV","value":"5,1","unit":"кВт"}],timestamp=MEASURED,count=len(fields)).encode("utf-8")
            self.respond(200,html,"text/html; charset=utf-8")
            return
        if path.startswith("/static/"):
            name = path.removeprefix("/static/")
            asset = (STATIC / name).resolve()
            if not asset.is_relative_to(STATIC.resolve()) or not asset.is_file():
                self.reply({"error": "asset missing"}, 404)
                return
            kind, _encoding = mimetypes.guess_type(asset.name)
            self.respond(200, asset.read_bytes(), kind or "application/octet-stream")
            return
        if not path.startswith("/api/v1/"):
            self.reply({"error": "not found"}, 404)
            return
        self.server.record("GET", self.path)
        scenario = self.server.scenario
        if path == "/api/v1/catalog":
            self.server.startup_gate.wait(timeout=15)
            groups={group: [{"key": key, "label": label} for key,label in items] for group,items in PAGE_GROUPS.items()}
            if scenario=="inverter-diagnostic":
                groups["inverter"] += [{"key":k,"label":label} for k,label in (
                    ("inverter_serial","Серійний номер"),("inverter_status","Стан інвертора"),
                    ("inverter_alarm","Тривога"),("inverter_fault","Маска помилки"),("inverter_power_rated","Номінальна потужність"),
                    ("inverter_mppts","Кількість MPPT"),("inverter_phases","Кількість фаз"),("inverter_control_fw","Прошивка"))]
                groups["output"]=[{"key":k,"label":label} for k,label in (("output_power","Вихідна потужність"),("power_losses","Втрати потужності"),("total_losses_today","Втрати за добу"))]
            self.reply({"groups": groups, "all_metric_count": 8})
        elif path == "/api/v1/status":
            self.reply({"mode": "real", "registered_devices": 2,
                        "displayed_signals": 10, "has_real_samples": True,
                        "has_stored_samples": True, "stored_signal_count": 10,
                        "stored_samples_provenance_verified": False, "live_telemetry_ready": False,
                        "collector_active": scenario in {"paired-live","paired-invalid","paired-gen-missing","battery-discharge"},
                        "physical_topology_verified": False,
                        "register_semantics_verified": False})
        elif path == "/api/v1/signals":
            self.reply({"signals": [{"signal_key": key, "label_uk": label, "unit": "%" if key == "battery_soc" else "кВт"} for items in PAGE_GROUPS.values() for key,label in items]})
        elif path == "/api/v1/auth":
            self.reply({"authenticated": True, "role": "viewer",
                        "username": "fixture-viewer", "csrf": "fixture-only"})
        elif path == "/api/v1/parallel":
            if scenario == "twin-down":
                self.reply({"error": "API offline"}, 503)
            else:
                self.reply({"snapshot_api":1,"devices": [
                    {"device_key": D1, "slot_no": 1, "model": "Deye 20 kW"},
                    {"device_key": D2, "slot_no": 2, "model": "Deye 20 kW"}]})
        elif path == "/api/v1/parallel/health":
            # Normal health fixture reflects uncommissioned physical devices.
            self.reply({"devices":[{"device_key":d,"slot_no":i,"member_verified":False,
                                    "transport_verified":False,"raw_capture":{"state":"not_observed","cycle_id":None}}
                                   for i,d in enumerate((D1,D2),1)]})
        elif path == "/api/v1/parallel/snapshot":
            if scenario in {"paired-live","paired-invalid","paired-gen-missing","battery-discharge"}:
                now=datetime.now(timezone.utc)
                first=(now-timedelta(seconds=4)).isoformat().replace("+00:00","Z")
                last=(now-timedelta(seconds=1)).isoformat().replace("+00:00","Z")
                balance=dict(state="available",estimated=True,physical_verified=False,
                    source_count=2,method="paired_physical_branch_sum_hypothesis",
                    grid_source="native_grid_report",first_at=first,at=last,span_seconds=3,
                    totals=dict(pv_power="3.186",battery_power="-0.106",load_power="2.874",grid_power="0.098"),
                    incoming="3.284",outgoing="2.980",residual="0.304",threshold="0.2",review=True)
                paired=dict(state="available",wire_verified=True,aggregation_verified=False,
                    physical_loss_verified=False,batch_id="v96p_"+"a"*32,device_keys=[D1,D2],
                    frame_ids=list(range(1,9)),first_at=first,at=last,span_seconds=3,
                    battery_bms_skew_seconds=.8,pair_skew_seconds=dict(battery=.5,bms=.25,ac=.48,load=.25),
                    provisional_balance=balance)
                if scenario in {"paired-live","paired-gen-missing","battery-discharge"}:
                    core=(now-timedelta(seconds=3.5)).isoformat().replace("+00:00","Z")
                    paired.update(batch_id="v100p_"+"a"*32,capture_layout="wide_v100",frame_ids=[1,2,3,4],core_span_seconds=.5,battery_bms_skew_seconds=2.5,pair_skew_seconds=dict(battery=.5,bms=.5,ac=.5,load=.5))
                    balance.update(at=core,span_seconds=.5)
                    # Supply the same exact per-device evidence as the V164.6 API.
                    # Independent latest values below deliberately remain different.
                    paired["devices"]=[]
                    layout={"pv_power":"p3_0220","load_power":"p3_0211",
                            "battery_power":"p3_0156","grid_power":"p3_0184",
                            "battery_soc":"p3_0155","generator_power":"p3_0219"}
                    reports=[dict(pv_power=1500,load_power=1400,battery_power=-50,
                                  grid_power=50,battery_soc=80,generator_power=1000),
                             dict(pv_power=1686,load_power=1474,battery_power=-56,
                                  grid_power=48,battery_soc=81,generator_power=9000)]
                    if scenario=="battery-discharge":
                        reports[0]["battery_power"]=2500
                        reports[1]["battery_power"]=-500
                        balance["totals"]["battery_power"]="2"
                        balance.update(incoming="5.284",outgoing="2.874",residual="2.410",threshold="0.2642")
                    for i,values in enumerate(reports,1):
                        fields={layout[k]:dict(value=v,unit="%" if k=="battery_soc" else "W",
                                 signal_key=k if k!="generator_power" else None,
                                 observed_at_utc=first if i==1 else core,frame_id=i,
                                 mapping_revision="a"*64)
                                for k,v in values.items()}
                        paired["devices"].append(dict(device_id=i,fields=fields))
                    paired["topology_balance"]=dict(state="available",estimated=True,
                        physical_verified=False,sign_verified=False,
                        method="paired_master_gen_grid_hypotheses_v1",generator_source="master_only",
                        first_at=first,at=core,span_seconds=.5,scenarios={"native":dict(
                            state="available",grid_source="native_branch_sum",
                            totals=dict(balance["totals"],generator_power="1"),
                            incoming="4.284",outgoing="2.980",residual="1.304",
                            threshold="0.2142",review=True)})
                    if args.get("site")==["1"] and scenario=="paired-live":
                        for d,phases in zip(paired["devices"],[(700,0,700),(300,500,674)]):
                            f=d["fields"]
                            for k,w in enumerate(phases,208):
                                f[f"p3_{k:04d}"]=dict(f["p3_0211"],signal_key=None,value=w)
                        f=paired["devices"][0]["fields"]
                        f["p3_0179"]=dict(f["p3_0211"],signal_key=None,value=-100)
                        scenarios=paired["topology_balance"]["scenarios"]
                        scenarios["master_ct"]=dict(state="available",grid_source="master_external_ct",
                            totals=dict(scenarios["native"]["totals"],grid_power="-.1"),
                            incoming="4.186",outgoing="3.08",residual="1.106")
                    if scenario=="paired-gen-missing":
                        del paired["devices"][0]["fields"]["p3_0219"]
                        paired["topology_balance"].update(state="unavailable",
                            reason="missing_or_invalid_master_gen")
                if scenario=="paired-invalid":
                    paired={"state":"incomplete_batch","provisional_balance":{"state":"unavailable"}}
                data={"snapshot_api":1,"aggregation_verified":False,"devices":[
                    {"device_key":d,"slot_no":i,"kind":"inverter","serial_number":"FIXTURE"+str(i),
                     "model":"Deye 20 kW","telemetry_error":False,
                     "values":{k:{**v,"observed_at_utc":last,"quality":"good",
                                  "register_verified":True,"ingest_source":"rakurs_verified_decoder"}
                               for k,v in coherent_values(i).items()}}
                    for i,d in enumerate((D1,D2),1)]}
                if args.get("paired")==["1"]:
                    data["paired_snapshot"]=paired
                # The canonical frame report is deliberately different from
                # the independent /latest fixture (1.4 versus 1.5 kW MASTER).
                if self.server.load_phase_fixture and args.get("site")==["1"] and scenario=="paired-live":
                    site_devices=[]
                    for d in paired["devices"]:
                        fields=d["fields"]
                        p=[fields[f"p3_{n:04d}"] for n in (208,209,210)]
                        total=fields["p3_0211"]
                        site_devices.append(dict(slot=d["device_id"],groups={"load_consumption":{
                            "phases":p,"total":total,"same_frame":True,"physical_boundary_verified":False}}))
                    data["site_measurement"]={"state":"available","contract_version":1,
                        "batch_id":paired["batch_id"],"devices":site_devices}
                self.reply(data)
            elif scenario in {"twin-down","both-down","d2-down"}:
                self.reply({"error":"API offline"},503)
            else:
                self.reply({"snapshot_api":1,"aggregation_verified":False,"devices":[
                    {"device_key":d,"slot_no":i,"model":"Deye 20 kW","telemetry_error":False,
                     "values":{} if scenario=="empty" else coherent_values(i) if scenario=="coherent" else projected_values(i) if self.server.projected_reports else device_values(i)}
                    for i,d in enumerate((D1,D2),1)]})
        elif path == "/api/v1/parallel/latest":
            key = args.get("device", [""])[0]
            if key not in {D1, D2}:
                self.reply({"error": "unregistered device"}, 404)
            elif scenario == "both-down" or (scenario == "d2-down" and key == D2):
                self.reply({"error": "API offline"}, 503)
            else:
                self.reply({"device_key": key,
                            "values": {} if scenario == "empty" else device_values(1 if key == D1 else 2)})
        elif path == "/api/v1/solar/calendar":
            self.reply({"days":{"2026-11-24":{"1":{"kwh":"8","hours":24},"2":{"kwh":"10","hours":20}},**({"2026-11-25":{"1":{"kwh":None,"hours":24},"2":{"kwh":"0","hours":24}},"2026-11-26":{"1":{"kwh":"0","hours":24},"2":{"kwh":"0","hours":24}}} if scenario=="calendar-invalid" else {})},"kwp":{}})
        elif path == "/api/v1/parallel/mppt-yield":
            self.reply({"method":"mppt_strict_completed_hour_integral_v1","data_source":"mysql","date":args["date"][0],
                "state":"estimated","estimated":True,"physical_energy_verified":False,"physical_topology_verified":False,
                "counter_energy":False,"forecast_energy":False,"completed_hours":2,"common_tracker_hours":0,
                "common_tracker_kwh":None,"common_specific_kwh_kwp":None,
                "trackers":[{"id":"1-1","slot":1,"mppt":1,"kwp":5.28,"state":"complete","estimated_kwh":"3","specific_kwh_kwp":"0.568181818","covered_hours":2,"expected_hours":2},
                    {"id":"1-2","slot":1,"mppt":2,"kwp":5.28,"state":"partial","estimated_kwh":"0","specific_kwh_kwp":"0","covered_hours":1,"expected_hours":2},
                    {"id":"2-1","slot":2,"mppt":1,"kwp":13.2,"state":"missing","estimated_kwh":None,"specific_kwh_kwp":None,"covered_hours":0,"expected_hours":2}],
                "inverter_comparisons":[{"slot":1,"common_hours":1,"expected_hours":2,"mppt_kwh":"1.5","pv_report_kwh":"1.6","pv_minus_mppt_kwh":"0.1"},
                    {"slot":2,"common_hours":0,"expected_hours":2,"mppt_kwh":None,"pv_report_kwh":None,"pv_minus_mppt_kwh":None}]})
        elif path == "/api/v1/parallel/mppt-history":
            profile=self.server.pv_profile_override
            if not profile or profile[0]!=200 or profile[1].get("topology",{}).get("state")!="configured":
                self.reply({"state":"unavailable","trackers":[],"buckets":[]})
            else:
                start=datetime.fromisoformat(args["start"][0].replace("Z","+00:00"))
                end=datetime.fromisoformat(args["end"][0].replace("Z","+00:00"))
                trackers=[{"id":f"{slot}-{mppt}","slot":slot,"mppt":mppt,"device_key":D1 if slot==1 else D2}
                          for slot,mppt in [(1,1),(1,2),(2,1)]]
                buckets=[]
                for i in range(300):
                    lo=start+timedelta(minutes=5*i)
                    hi=min(lo+timedelta(minutes=5),end)
                    if hi<=lo:break
                    vals={}
                    for j,tr in enumerate(trackers):
                        valid=i!=1 and hi>lo+timedelta(seconds=j+1)
                        vals[tr["id"]]={"state":"recorded" if valid else "missing",
                            "sample_at_utc":(lo+timedelta(seconds=j+1)).isoformat() if valid else None,
                            "values":{"power":j if valid else None,"voltage":320+j if valid else None,"current":j if valid else None}}
                    buckets.append({"start":lo.isoformat(),"end":hi.isoformat(),"coordinate":(lo+(hi-lo)/2).isoformat(),"trackers":vals})
                self.reply({"state":"available","method":"mppt_interval_last_v1","data_source":"mysql","bucket_seconds":300,"trackers":trackers,"buckets":buckets})
        elif path == "/api/v1/parallel/frame" and args.get("group")==["mppt"]:
            at=args["at"][0]
            prior=args.get("mode")==["prior"]
            stamp=(datetime.fromisoformat(at.replace("Z","+00:00"))-timedelta(microseconds=543921)).isoformat().replace("+00:00","Z")
            def triplet(n,ts,lag,voltage):
                return {f"pv{n}_{field}":dict(reading(value,unit,ts),signal_key=f"pv{n}_{field}",
                            archive_evidence_state="recorded",ingest_source="rakurs_verified_decoder",
                            quality="good",cursor_lag_us=lag)
                        for field,value,unit in [("power",0,"кВт"),("current",0,"А"),("voltage",voltage,"В")]}
            self.reply({"data_source":"mysql","at":at,"frame_mode":"prior" if prior else "exact","devices":[
                {"device_key":D1,"slot_no":1,"values":{**triplet(1,stamp,543921,322),**triplet(2,at,0,320)} if prior else {}},
                {"device_key":D2,"slot_no":2,"values":{**triplet(1,at,0,321),**triplet(2,at,0,999)}}]})
        elif path == "/api/v1/parallel/frame":
            at=args.get("at",[""])[0]
            mode=args.get("mode",["exact"])[0]
            devices=[]
            for i,d in enumerate([D1,D2],1):
                values={}
                for k,v in device_values(i).items():
                    if mode=="prior" and scenario=="dense" and i==1 and k=="load_power":
                        continue
                    lag=7 if mode=="prior" and scenario=="dense" and i==2 and k=="pv_power" else 0
                    stamp=at
                    if mode=="prior" and scenario=="minute-prior":
                        requested=datetime.fromisoformat(at.replace("Z","+00:00"))
                        stamp=requested.replace(hour=(requested.hour//2)*2,minute=0,second=0,microsecond=0).isoformat(timespec="microseconds").replace("+00:00","Z")
                    if mode=="prior" and scenario=="minute-pair-boundary":
                        stamp="2026-11-24T10:30:57.611526Z" if i==1 else "2026-11-24T10:30:58.346738Z"
                    if lag:
                        stamp=(datetime.fromisoformat(at.replace("Z","+00:00"))-timedelta(seconds=lag)).isoformat(timespec="microseconds").replace("+00:00","Z")
                    values[k]={**v,"observed_at_utc":stamp}
                    if mode=="prior":
                        values[k]["cursor_lag_us"]=lag*1000000
                if scenario=="dense" and mode=="prior":
                    values["output_power"]=dict(reading(3 if i==1 else 4,"кВт",at),
                        signal_key="output_power",quality="good",ingest_source="rakurs_verified_decoder",
                        archive_evidence_state="recorded" if i==1 else "missing_or_mismatched",
                        cursor_lag_us=0)
                devices.append({"device_key":d,"slot_no":i,"values":values})
            self.reply({"at":at,"data_source":"mysql","frame_mode":mode,"aggregate_verified":False,"devices":devices})
        elif path == "/api/v1/parallel/comparison":
            self.reply({"start":"2026-11-24T00:16:18Z","end":MEASURED,
                        "peak":"2026-11-24T12:16:18.000115Z",
                        "peak_pair":{"slot1_at":"2026-11-24T12:16:17.000115Z","slot2_at":"2026-11-24T12:16:18.000115Z","slot1_value":34,"slot2_value":38,"delta_c":4,"skew_seconds":1},
                        "temperature_pairs":2,"temperature_pair_tolerance_seconds":30,
                        "pairing_method":"mutual-nearest-common-axis-v1",
                        "paired_frames":[
                            {"t":"2026-11-24T00:16:18Z","v":[35,35.5,2,2.1,3,3.1],
                             "sample_times":["2026-11-24T00:16:18Z","2026-11-24T00:16:19Z","2026-11-24T00:16:18Z","2026-11-24T00:16:19Z","2026-11-24T00:16:18Z","2026-11-24T00:16:19Z"],
                             "pair_skew_seconds":[1,1,1,1,1,1]},
                            {"t":"2026-11-24T12:16:18.000115Z","v":[34,38,2.9,3.9,5,6],
                             "sample_times":["2026-11-24T12:16:17.000115Z","2026-11-24T12:16:18.000115Z","2026-11-24T12:16:17.000115Z","2026-11-24T12:16:18.000115Z","2026-11-24T12:16:17.000115Z","2026-11-24T12:16:18.000115Z"],
                             "pair_skew_seconds":[1,1,1,1,1,1]},
                            {"t":MEASURED,"v":[37,38,3,3.1,4,5],
                             "sample_times":[MEASURED,MEASURED,MEASURED,MEASURED,MEASURED,MEASURED],
                             "pair_skew_seconds":[0,0,0,0,0,0]}],
                        "frames":[{"t":t,"v":v} for t,v in [
                            ("2026-11-24T00:16:18Z",[35,None,2,None,3,None]),
                            ("2026-11-24T12:16:17.000115Z",[34,None,None,None,None,None]),
                            ("2026-11-24T12:16:17.500115Z",[None,None,3,4,None,None]),
                            ("2026-11-24T12:16:18.000115Z",[None,38,3,4,5,6]),
                            (MEASURED,[37,38,None,None,4,5])]]})
        elif path == "/api/v1/parallel/history":
            key = args.get("key", [""])[0]
            device = args.get("device", [""])[0]
            hours = int(args.get("hours", ["24"])[0])
            if device not in {D1, D2} or key not in {
                "pv_power", "load_power", "grid_power", "battery_power", "battery_soc"
            } or hours not in {24, 72, 168}:
                self.reply({"error": "bad query"}, 400)
                return
            start = datetime(2026, 11, 24, tzinfo=timezone.utc)
            values = []
            for i in range(12):
                stamp = (start + timedelta(hours=2 * i)).isoformat().replace("+00:00", "Z")
                value = 0 if i == 0 else i * (0.44 if device == D1 else 0.37)
                if key == "battery_soc":
                    value = 70 + i
                values.append(reading(value, "%" if key == "battery_soc" else "кВт", stamp))
            self.reply({"points": [] if scenario == "empty" else values,
                        "device_key": device, "signal_key": key, "hours": hours})
        elif path == "/api/v1/device/diagnostics":
            slot=int(args.get("device",["deye_inverter_1"])[0][-1])
            scope=args.get("scope",["inverter"])[0]
            now=datetime.now(timezone.utc)
            def report(key,kind,addresses,value,**extra):
                return dict(key=key,kind=kind,addresses=addresses,value=value,fc=3,unit="W" if kind=="power" else None,
                    age_seconds=10,age_limit_seconds=300 if key<"p3_0100" else 120,state="fresh",
                    frame_id=100+slot,poll_id=200+slot,mapping_revision="a"*64,
                    observed_at_utc=(now-timedelta(seconds=10)).isoformat().replace("+00:00","Z"))|extra
            fields={} if scenario!="inverter-diagnostic" else {
                "p3_0004":report("p3_0004","serial",[3,4,5,6,7],"DEYE-SERIAL-"+str(slot)),
                "p3_0010":report("p3_0010","power",[20,21],"20000"),
                "p3_0011":report("p3_0011","count",[22],"2"),
                "p3_0012":report("p3_0012","count",[22],"3"),
                "p3_0146":report("p3_0146","state",[500],"99"),
                "p3_0151":report("p3_0151","mask",[553,554],"0x00000000",active_bits=[]),
                "p3_0152":report("p3_0152","mask",[555,556,557,558],"0x8000000000000001",active_bits=[0,63]),
                "p3_0008":dict(state="unverified")
            }
            self.reply(dict(method="device-diagnostics-archive-v1",data_source="mysql",scope=scope,slot=slot,
                device_key="deye_inverter_"+str(slot),transport_unit_id=slot,fields=fields,atomic_snapshot=False,
                firmware_semantics_verified=False,physical_state_verified=False,control_commands=False))
        elif path == "/api/v1/parallel/gen-history" and scenario=="inverter-diagnostic":
            key=args.get("key",["generator_power"])[0];summed=key in ("generator_energy_today","generator_energy_total","generator_total_hours","generator_day_hours")
            start=args["start"][0];end=args["end"][0];r=dict(value_decimal=0,state="recorded",sample_at_utc=end)
            self.reply(dict(devices=[dict(slot=1),*([dict(slot=2)] if summed else [])],unit="кВт·год" if summed else "кВт",
                source_policy="sum_counters" if summed else "master_only",buckets=[dict(start=start,end=end,coordinate=end,value=r,reports={"1":r,"2":r})]))
        elif path == "/api/v1/latest":
            requested=set(args.get("keys",[""])[0].split(","))
            if scenario=="inverter-diagnostic":
                stamp=datetime.now(timezone.utc).isoformat().replace("+00:00","Z")
                def local(value,unit):
                    return dict(reading(value,unit,stamp),quality="good",register_verified=True,ingest_source="rakurs_verified_decoder")
                reports={"inverter_temperature":local(41.5,"°C"),"output_frequency":local(50,"Гц"),"power_losses":reading(0,"кВт",stamp),
                         "total_losses_today":reading(0,"кВт·год",stamp),
                         **{f"output_l{n}_voltage":local(v,"В") for n,v in enumerate((231.6,233,237.9),1)}}
                self.reply({"values":{k:v for k,v in reports.items() if k in requested}})
            elif self.server.load_phase_fixture and requested and requested<={"load_energy_today","load_energy_total"}:
                # Each inverter has its own energy counters; the Office value is their sum.
                stamp=datetime.now(timezone.utc).isoformat().replace("+00:00","Z")
                second=args.get("device",[""])[0]==D2
                # Deye No.2 clears its own daily register all day (observed since 2026-12-23): it must be ignored.
                # The day is the cumulative total minus the total at Kyiv midnight: 12.5 + 17.5 = 30.
                from zoneinfo import ZoneInfo
                kyiv_day=datetime.now(timezone.utc).astimezone(ZoneInfo("Europe/Kyiv")).date().isoformat()
                counters={"load_energy_today":0.1 if second else 12.5,"load_energy_total":1500.0 if second else 1000.0}
                day_start={"value":"1482.500" if second else "987.500","kyiv_day":kyiv_day,"method":"interpolated_between_samples",
                           "at_utc":stamp,"before_at_utc":stamp,"after_at_utc":stamp}
                values={k:dict(reading(v,"кВт·год",stamp),quality="good",register_verified=True,ingest_source="rakurs_verified_decoder")
                        for k,v in counters.items() if k in requested}
                if "load_energy_total" in values:values["load_energy_total"]["day_start"]=day_start
                self.reply({"values":values})
            elif self.server.load_phase_fixture and requested.intersection({"load_power",*(f"load_consumption_l{n}_power" for n in (1,2,3))}):
                stamp=datetime.now(timezone.utc).isoformat().replace("+00:00","Z")
                def local(value):
                    return dict(reading(value,"кВт",stamp),quality="good",register_verified=True,ingest_source="rakurs_verified_decoder")
                reports={"load_power":local(1.5),**{f"load_consumption_l{n}_power":local(v) for n,v in enumerate((1.2,0.2,0.1),1)}}
                self.reply({"values":{k:v for k,v in reports.items() if k in requested}})
            elif scenario == "legacy-down":
                self.reply({"error": "API offline"}, 503)
            else:
                self.reply({"values": {**device_values(1),"battery_soc":dict(reading(72,"%",datetime.now(timezone.utc).isoformat().replace("+00:00","Z")),quality="good",ingest_source="rakurs_verified_decoder"),"battery_soh":reading(98,"%"),"grid_l1_voltage":reading(237 if scenario=="phase-live" else 230,"В"),"grid_l2_voltage":reading(231,"В"),"grid_l3_voltage":reading(229,"В"),"bms_1_min_cell_voltage":reading(3.31,"В",None if scenario=="bms-undated" else MEASURED),"bms_1_max_cell_voltage":reading(3.35,"В",None if scenario=="bms-undated" else MEASURED),"bms_1_voltage":reading(53.2,"В"),"bms_1_temperature":reading(29.5,"°C")}})
        elif path == "/api/v1/load/phase-history":
            start,end=args["start"][0],args["end"][0]
            lo=datetime.fromisoformat(start.replace("Z","+00:00"))
            hi=lo+timedelta(minutes=5)
            self.reply({"method":"paired_load_phase_utc5_v1","state":"available","aggregation_verified":False,"physical_boundary_verified":False,"estimated":True,
                        "start":start,"end":end,"complete_buckets":1,"expected_completed_buckets":12,
                        "buckets":[{"start":start,"end":hi.isoformat().replace("+00:00","Z"),"state":"full","covered_seconds":300,
                        "branch_sum_mean_w":[1000,2000,3000,6000],"slot_means_w":[[500,1000,1500,3000],[500,1000,1500,3000]],"phase_magnitude_deviation_pct":50}]})
        elif path == "/api/v1/load/phase-frame":
            start,end=args["start"][0],args["end"][0]
            at=(datetime.fromisoformat(start.replace("Z","+00:00"))+timedelta(minutes=4)).isoformat().replace("+00:00","Z")
            groups={k:{"state":"available","values_w":[-2,10,20,28],"residual_w":0,
                        "words":[{"low_address":a+i,"high_address":b+i,"low_uint16":65534 if i==0 else 10,"high_uint16":65535 if i==0 else 0,"signed32_w":x} for i,x in enumerate((-2,10,20,28))]}
                    for k,a,b in (("output",633,691),("ups",640,696),("load_consumption",650,656))}
            self.reply({"method":"wire_verified_load_groups_interval_v1","state":"available","wire_verified":True,"aggregation_verified":False,"physical_boundary_verified":False,"interval_mean":False,
                        "start":start,"end":end,"first_at":at,"at":at,"devices":[{"slot":s,"groups":groups,"differences_w":{"output_minus_ups":[0,0,0,0],"load_consumption_minus_ups":[0,0,0,0],"load_consumption_minus_output":[0,0,0,0]}} for s in (1,2)]})
        elif path == "/api/v1/load/profile":
            if args.get("net")!=["1"] or "device" in args:
                self.reply({"error":"Expected common two-inverter profile"},400)
                return
            from zoneinfo import ZoneInfo
            day=datetime.fromisoformat(args["day"][0])
            zone=ZoneInfo("Europe/Kyiv")
            start=day.replace(tzinfo=zone).astimezone(timezone.utc)
            end=(day+timedelta(days=1)).replace(tzinfo=zone).astimezone(timezone.utc)
            def utc(t):
                return t.isoformat().replace("+00:00","Z")
            frames=[]
            # Only one fully covered hour; an adjacent missing interval is null.
            for i in range(13):
                lo=start+timedelta(hours=5,minutes=i*5)
                hi=lo+timedelta(minutes=5)
                value=None if i==12 else 9 if i==5 else 4
                frames.append({"t":utc(lo+timedelta(minutes=2,seconds=30)),
                    "interval_start":utc(lo),"interval_end":utc(hi),
                    "state":"missing" if value is None else "full",
                    "v":[value,None,None,None]})
            if args.get("grid_state")==["only"]:
                self.reply({"method":"master_voltage_endpoint_full_utc5_v1","state":"available","source_slot":1,"outage_verified":False,"aggregation_verified":False,"estimated":True,"elapsed_seconds":3600,"states":{"normal_window":{"seconds":1800,"load_seconds":1800,"energy_kwh":2},"all_low":{"seconds":900,"load_seconds":900,"energy_kwh":1},"partial_low":{"seconds":300,"load_seconds":0,"energy_kwh":None},"outside_window":{"seconds":0,"load_seconds":0,"energy_kwh":None},"unknown":{"seconds":600,"load_seconds":0,"energy_kwh":None}},"episodes":[{"state":"all_low","start":utc(start+timedelta(hours=5)),"end":utc(start+timedelta(hours=5,minutes=15)),"load_seconds":900,"energy_kwh":1}]})
                return
            self.reply({"method":"common_full_5min_means_complete_hour_v1",
                "scope":"common_eight_stream_estimate","estimated":True,
                "aggregation_verified":False,"state":"available",
                "start":utc(start),"end":utc(end),
                "days":[(day-timedelta(days=n)).date().isoformat() for n in range(6,-1,-1)],
                "hours":[{"day":args["day"][0],"hour":5,"peak":9}],
                "band":[],"frames":frames,
                "week_coverage":[{"day":(day-timedelta(days=n)).date().isoformat(),"complete_hours":0 if n else 1,"calendar_hours":24} for n in range(6,-1,-1)],
                "selected_day_statistics":{"peak_5min_kw":9,"complete_5min":12,"calendar_5min":288,"peak_hour_mean_kw":53/12,"complete_hours":1,"calendar_hours":24,"night_median_hour_mean_kw":53/12,"night_complete_hours":1,"night_calendar_hours":6,"instantaneous_peak_verified":False}})
        elif path == "/api/v1/grid/ct-evidence":
            stamp=args["day"][0]+"T00:00:00Z"
            phases={k:{"min_w":-10,"max_w":20,"counts":{"positive":2,"negative":1,"zero":0},"endpoint_seconds":{"positive":10,"negative":0,"zero":0,"transition":10}} for k in ("L1","L2","L3","total")}
            self.reply({"method":"master_external_ct_signed_frames_v1","state":"available","source_slot":1,"source_scope":"master_external_ct_only","unit":"W",
                        "selected_day":args["day"][0],"window":int(args["window"][0]),"physical_direction_verified":False,"continuous_compliance_established":False,
                        "start":stamp,"end":args["day"][0]+"T06:00:00Z","accepted_frames":3,"rejected_timestamps":1,"mixed_phase_frames":1,"supported_seconds":20,"unsupported_seconds":21580,
                        "phases":phases,"settings":[{"slot":1,"register":104,"value_w":20,"state":"fresh","age_seconds":29,"observed_at_utc":stamp,"mode_verified":False},{"slot":2,"register":104,"value_w":20,"state":"archived","age_seconds":217,"observed_at_utc":stamp,"mode_verified":False}]})
        elif path == "/api/v1/grid/phase-vector":
            from math import acos, degrees
            slot=int(args["slot"][0])
            scope=args["scope"][0]
            stamp=args["at"][0]
            frame=int(args["frame"][0])
            assert scope in ("grid","output") and (scope!="grid" or slot==1)
            assert frame//10==slot and int(stamp[11:13])==[1,2,3,8][frame%10]
            phases=[]
            for k,(u,i) in enumerate(zip([231,209 if frame%10==1 else 230,230],[5,4,2])):
                apparent=u*i
                p=apparent*.8
                q=apparent*-.6
                phases.append(dict(phase=k+1,u_v=u,i_a=i,p_w=p,s_va=apparent,pf=.8,
                    q_var=q if scope=="grid" else None,q_raw_s16=round(q/10),
                    angle_abs_deg=degrees(acos(.8)),angle_deg=-degrees(acos(.8)) if scope=="grid" else None,
                    direction="native_q_provisional" if scope=="grid" else "ambiguous"))
            totals={"p_w":sum(r["p_w"] for r in phases),"s_va":sum(r["s_va"] for r in phases),
                    "q_var":sum(r["q_var"] for r in phases) if scope=="grid" else None,"pf":.8,"frequency_hz":50}
            self.reply(dict(method="selected_phase_vector_v1",state="available",data_source="mysql",
                scope=scope,source_slot=slot,at=stamp,frame_id=frame,physical_verified=False,
                phase_voltage_angles_measured=False,q_polarity_verified=False,q_phase_accuracy_verified=False,
                control_commands=False,phases=phases,totals=totals,
                q_report={"at":stamp,"frame_id":frame+100,"skew_seconds":0}))
        elif path == "/api/v1/grid/day":
            date=args["day"][0]
            frames=[{"t":date+"T"+hour+":00:00Z","v":[231,v,230,50,6.4,1.3],"breaks":([0,1,2] if i==3 else [])}
                    for i,(hour,v) in enumerate([("01",230),("02",209),("03",230),("08",228)])]
            assert args["method"]==["verified-v1"]
            slot=int(args["slot"][0])
            for i,frame in enumerate(frames):
                frame.update(frame_id=slot*10+i,voltage_state="normal_window")
            if slot==2:
                frames[1].update(v=[0,221,230,50,0,0],voltage_state="partial_low")
                frames[0].update(v=[0,0,0,0,0,0],voltage_state="all_low")
                frames[2].update(v=[None,231,232,50,None,None],voltage_state="unknown")
            seconds_by_state={k:0 for k in ("normal_window","all_low","partial_low","outside_window","transition","unknown")}
            hours=[{"start":(datetime.fromisoformat(date)+timedelta(hours=i)).isoformat()+"Z","end":(datetime.fromisoformat(date)+timedelta(hours=i+1)).isoformat()+"Z","expected_seconds":3600,"state_seconds":{**seconds_by_state,"unknown":3600}} for i in range(24)]
            timeline={"method":"grid_endpoint_timeline_v1","physical_verified":False,"continuous_outage_verified":False,"max_gap_seconds":45,"start":hours[0]["start"],"end":hours[-1]["end"],"expected_seconds":86400,"state_seconds":{**seconds_by_state,"unknown":86400},"hours":hours,"events":[],"event_count":0,"events_truncated":False}
            self.reply({"timeline":timeline,"slot_no":slot,"day":date,"scope":"grid_wide_frame_v1","physical_verified":False,
                        "data_source":"mysql","observed":4,"rejected":0,"complete_day":True,"state":"available",
                        "voltage_counts":{"normal_window":4} if slot==1 else {"normal_window":1,"unknown":1,"all_low":1,"partial_low":1},
                        "zero_triplets":int(slot==2),
                        "start":date+"T00:00:00Z","end":(datetime.fromisoformat(date)+timedelta(days=1)).isoformat()+"Z",
                        "frames":frames,"plot":[0,1,2,3],"gaps":[[2,3]],"peak":1})
        elif path == "/api/v1/energy/heatmap":
            if args.get("method")!=["branch-bounded-v1"] or args.get("format",["full"])!=["full"]:
                self.reply({"error":"Expected bounded full heatmap contract"},400)
                return
            from zoneinfo import ZoneInfo
            month=args["month"][0]
            metric=args["metric"][0]
            assert metric in ("pv","load"), metric
            local=datetime.fromisoformat(month+"-01").replace(tzinfo=ZoneInfo("Europe/Kyiv"))
            cells=[]
            for i,state in enumerate(("exact","partial","estimated","missing")):
                start=local.astimezone(timezone.utc)+timedelta(hours=i+2)
                end=start+timedelta(hours=1)
                label=start.astimezone(ZoneInfo("Europe/Kyiv"))
                seconds={"exact":3600,"partial":1800,"estimated":3600,"missing":0}[state]
                value={"exact":0,"estimated":2}.get(state)
                a,b=[t.isoformat().replace("+00:00","Z") for t in (start,end)]
                readings=[{"slot":slot,"device":device,"key":"pv_energy_total","state":state,
                    "value":None if value is None else value/2,
                    "covered_seconds":seconds,"coverage_pct":100*seconds/3600,
                    "covered_kwh":None if not seconds else (0 if state=="exact" else 1),
                    "first_at":a if seconds else None,
                    "last_at":(start+timedelta(seconds=seconds)).isoformat().replace("+00:00","Z") if seconds else None,
                    "max_gap_seconds":60 if seconds else None,
                    "reasons":["gap"] if state=="partial" else []}
                    for slot,device in ((1,D1),(2,D2))]
                cells.append({"start":a,"end":b,"day":label.date().isoformat(),
                    "hour":label.hour,"fold":label.fold,"offset":label.strftime("%z"),
                    "state":state,"value":value,"readings":readings})
            if metric=="load":
                cells[2]["readings"][0].update(key="load_energy_total",value=1)
                cells[2]["readings"][1].update(key="load_energy_total",value=3)
                cells[2]["value"]=4
                for c in cells:
                    for r in c["readings"]:r["key"]="load_energy_total"
            self.reply({"month":month,"metric":metric,"unit":"kWh",
                "counter_scope":"branch_gross_sum","physical_scope_verified":False,"source_slots":[1,2],
                "method":"bounded_linear_counter_boundary_v1","aggregation_verified":False,
                "state":"available","cutoff_utc":cells[-1]["end"],
                "summary":{"expected_hours":4,"counts":{"exact":1,"partial":1,"estimated":1,"missing":1},
                    "exact_total_kwh":0,"estimated_total_kwh":4 if metric=="load" else 2,"complete_total_kwh":4 if metric=="load" else 2,"complete_max_kwh":4 if metric=="load" else 2},
                "cells":cells})
        elif path == "/api/v1/battery/profile":
            self.reply({"state":"configured","profile":{"manufacturer":"Deye","model":"SE-G5.1 Pro-B","module_count":6,"nominal_kwh":30.72,"actual_capacity_verified":False,"physical_topology_verified":False}})
        elif path == "/api/v1/battery/night-plan":
            assert args.get("method")==["site-plan-v1"]
            assert args.get("battery_charge_limit_kw")==["2"] and args.get("battery_discharge_limit_kw")==["3"]
            assert args.get("pv_dc_to_ac_efficiency")==["0.95"] or args.get("pv_dc_to_ac_efficiency")==[".95"]
            horizon=int(args["horizon_hours"][0])
            days=int(args["history_days"][0])
            missing=args.get("initial_soc")==["21"]
            common=args.get("load_history_mode")==["common_rollup"]
            manual=args.get("pv_mode")==["hourly"]
            if manual:
                assert args.get("grid_windows")==["0-3:5,8-10:4"]
                assert args.get("hourly_load")==["0:0,1:2"]
                assert args.get("hourly_pv")==[",".join(f"{i}:0" for i in range(horizon))]
            opening=datetime.fromisoformat("2025-01-01T00:00:00+00:00")
            hours=[{"start":(opening+timedelta(hours=i)).isoformat(),"end":(opening+timedelta(hours=i+1)).isoformat(),"history_samples":days if not (missing and i==0) else 1,"load_source":"missing_history" if missing and i==0 else ("common_rollup_history" if common else "joint_counter_history"),"load_kwh":None if missing and i==0 else 1,"scenario_load_kwh":1.2,"pv_kwh":0,"pv_ac_equivalent_kwh":0,"end_soc":20,"required_start_soc":60,"grid_support_kwh":0} for i in range(horizon)]
            if manual:
                for i in (0,1):
                    hours[i].update(load_source="explicit_hourly_override",load_kwh=i*2,scenario_load_kwh=i*2.4)
            self.reply({"method":"site-plan-v1","counter_scope":"common_eight_stream_estimate" if common else "branch_gross_sum_hypothesis","load_history_mode":"common_rollup" if common else "counter","load_source_signature":"a"*64 if common else None,"aggregation_verified":False,"physical_limits_verified":False,"control_commands":False,"scenario_only":True,"history_days":days,"input_coverage":{"history_hours":horizon-int(missing)-2*int(manual),"manual_load_hours":2*int(manual),"missing_load_hours":int(missing),"missing_pv_hours":0},"state":"insufficient_data" if missing else "feasible_scenario","parameters":{"pv_mode":"zero"},"summary":None if missing else {"minimum_start_soc":60,"target_soc":60,"achievable_start_soc":60,"grid_charge_required_kwh":4,"grid_charge_possible_kwh":4,"grid_support_kwh":0,"load_kwh":horizon*1.2,"pv_ac_equivalent_kwh":0,"excess_pv_kwh":0,"end_soc":20,"capacity_feasible":True,"window_feasible":True,"power_feasible":True},"hours":hours})
        elif path == "/api/v1/battery/paired-day":
            values={"net_w":-100,"w1":100,"w2":-200,"net_a":-1.25,"a1":2,"a2":-3.25,
                    "charge_a":0,"discharge_a":100,"charge_w":0,"discharge_w":5200}
            stats={k:dict(n=1,zeros=int(v==0),low=v,mean=v,high=v) for k,v in values.items()}
            self.reply(dict(data_source="mysql",state="available",day=args["day"][0],complete_day=True,
                            scope="paired_battery_frames_v1",stats=stats,pairs=1,observed=2,excluded={"timing":1},
                            bms_frames=1,bms_missing={},opposing=1,physical_verified=False,pair_limit_s=2,bms_limit_s=5,
                            peak=dict(at=["2026-11-25T01:00:00Z","2026-11-25T01:00:01Z"],frames=[1,2],net_w=-100)))
        elif path == "/api/v1/battery/tou-settings":
            from manual_rakurs_v166_trace import SETTINGS
            pairs={}
            slots={"1":{"settings":{},"bms":{"p3_0122":dict(value="8005",observed_at_utc="2026-11-25T01:00:00Z",frame_id=55)}},
                   "2":{"settings":{},"bms":{}}}
            for n,(addr,unit) in SETTINGS.items():
                key=f"p3_{n:04d}"
                values={21:[600,600],161:[424,420],27:[150,150],28:[150,150],33:[10,10],34:[15,15],35:[20,20]}[n]
                for slot,val in enumerate(values,1):
                    slots[str(slot)]["settings"][key]=dict(value=str(val),unit=unit,fc=3,words=[addr],numeric=True,age_seconds=89)
                pairs[key]=dict(state="equal" if values[0]==values[1] else "different",address=addr,unit=unit,
                                difference=str(values[0]-values[1]),oldest_seconds=89)
            self.reply(dict(method="tou-archive-v1",control_commands=False,schedule_verified=False,
                            grid_availability_verified=False,physical_limits_verified=False,physical_capacity_verified=False,
                            slots=slots,setting_pairs=pairs,scenario_reserve_candidate_pct=20))
        elif path == "/api/v1/battery/analytics":
            if args.get("rollup_only")==["1"]:
                assert args.get("period") in (["month"],["year"])
                net=dict(state="estimated",source="stored_daily_rollups",aggregation_verified=False,
                         net_charge_kwh="2",net_discharge_kwh="1",net_throughput_kwh="3",
                         gross_branch_throughput_kwh="4",equivalent_cycles_estimate=None,
                         available_days=1,elapsed_days=2,missing_days=1,coverage_pct="50",cutoff_lag_seconds=86400)
                daily=[dict(date="2026-12-01",start="2026-11-30T22:00:00Z",end="2026-12-01T22:00:00Z",
                            coverage_state="full",net_charge_kwh="2",net_discharge_kwh="1",elapsed_seconds=86400,
                            covered_seconds=86400,source_cutoff="2026-12-01T22:00:00Z"),
                       dict(date="2026-12-02",start="2026-12-01T22:00:00Z",end="2026-12-02T22:00:00Z",
                            coverage_state="missing",net_charge_kwh=None,net_discharge_kwh=None,elapsed_seconds=86400,covered_seconds=0)]
                self.reply(dict(method="battery_period_rollup_view_v1",state="estimated",detail_state="not_requested",
                                aggregation_verified=False,physical_efficiency_verified=False,
                                common_energy_estimate=net,daily_rows=daily))
                return
            stat={"samples":3,"valid_samples":3,"mean":60,"min":50,"max":70}
            data={"state":"available","capacity_kwh":None,"operation":{"interval_counts":{"charge_only":0,"discharge_only":0,"both":1,"idle":0},"excluded":{"missing_or_invalid":23,"unaligned":0},"mean_charge_kw":4,"mean_discharge_kw":2,"mean_throughput_kw":6},"summary":{"charge_kwh":4,"discharge_kwh":2,"throughput_kwh":6,"net_charge_kwh":2,"equivalent_full_cycles":None,"matched_intervals":1,"expected_intervals":24,"full_intervals":1,"coverage_pct":4.1667,"statistics":{k:stat for k in ("battery_soc","battery_soh","battery_temperature","battery_power")}},"buckets":[{"start":"2025-01-01T00:00:00Z","end":"2025-01-01T01:00:00Z","energy":{"charge_kwh":4,"discharge_kwh":2},"statistics":{"battery_soc":stat}}]}
            if args.get("method")==["branch-calendar-v1"]:
                data.update(counter_scope="branch_gross_sum",physical_scope_verified=False,aggregation_verified=False,branch_totals=[{"slot":1,"charge_kwh":4,"discharge_kwh":2,"matched_hours":1},{"slot":2,"charge_kwh":3,"discharge_kwh":1,"matched_hours":1}])
                data["summary"].update(charge_kwh=7,discharge_kwh=3,throughput_kwh=10,net_charge_kwh=4,exact_intervals=0,estimated_intervals=1)
                data["buckets"][0]["energy"].update(charge_kwh=7,discharge_kwh=3)
            if args.get("compare")==["1"] and args.get("method")!=["branch-calendar-v1"]:
                data["counter_comparison"]={"state":"independent_reports","aggregation_verified":False,
                    "primary":{"source":D1,"source_slot":1,"charge_kwh":4,"discharge_kwh":2,"matched_intervals":1},
                    "secondary":{"source":D2,"source_slot":2,"charge_kwh":3,"discharge_kwh":1,"matched_intervals":1},
                    "system_charge_kwh":None,"system_discharge_kwh":None,"system_equivalent_full_cycles":None}
            if args.get("net")==["battery-v1"] and args.get("period")==["day"]:
                data["battery_net_estimate"]=dict(method="battery_two_branch_net_v1",state="estimated",
                    aggregation_verified=False,sign_verified=False,physical_capacity_verified=False,
                    physical_efficiency_verified=False,net_charge_kwh=21.226,net_discharge_kwh=7.240,
                    net_throughput_kwh=28.466,gross_branch_throughput_kwh=30.442,
                    coverage_pct=97.31,opposing_flow_turnover_kwh=1.976,excluded_seconds=2324.16,
                    active_seconds=dict(charge=36000,discharge=18000,idle=30075.84),
                    mean_active_charge_kw=2.1226,mean_active_discharge_kw=1.448,mean_signed_kw=-0.599,
                    comparison=dict(method="battery_common_hours_v1",unit="kWh",physical_verified=False,
                        same_snapshot=False,matched=1,exact=0,estimated=1,excluded=23,
                        totals=dict(counter_charge="7",counter_discharge="3",gross_charge="7.1",
                            gross_discharge="3.2",net_charge="6.1",net_discharge="2.2",
                            counter_minus_gross="-0.3",opposing_turnover="2")))
            if args.get("net")==["1"]:
                data["common_energy_estimate"]={"state":"estimated","estimated":True,"aggregation_verified":False,
                    "net_charge_kwh":21.226,"net_discharge_kwh":7.240,"net_throughput_kwh":28.466,
                    "gross_branch_throughput_kwh":30.442,"coverage_pct":97.31,"equivalent_cycles_estimate":.463,
                    "balance_residual_kwh":3.927,"physical_loss_verified":False}
                if args.get("period") in (["month"],["year"]):
                    data["common_energy_estimate"].update(source="stored_daily_rollups",
                        available_days=2,elapsed_days=6,missing_days=4,cutoff_lag_seconds=120,
                        coverage_pct=28.4)
            data.update(aggregation_verified=False,system_equivalent_full_cycles=None)
            if args.get("method")!=["branch-calendar-v1"]:
                data["counter_scope"]="single_device_report"
            else:
                assert data["counter_scope"]=="branch_gross_sum"
                assert data["physical_scope_verified"] is False
                data["statistics_source_slot"]=1
                data["operation"].update(mean_charge_kw=7,mean_discharge_kw=3,mean_throughput_kw=10)
            self.reply(data)
        elif path == "/api/v1/bms/history":
            assert args["device"]==[D1]
            meta=dict(source_slot=1,device_key=D1,module_identity_verified=False)
            if "at" in args:
                self.reply({**meta,"at":args["at"][0],"modules":{"1":{"cell_1_voltage":3310,"cell_2_voltage":3350},"2":{"min_cell_voltage":3300,"max_cell_voltage":3360}}})
            else:
                self.reply({**meta,"peak":{"module":"2","stamp":MEASURED,"spread":60}})
        elif path == "/api/v1/bms/cells":
            assert args=={"scope":["modules-v1"],"device":[D1]}
            values={}
            for name,v,u in (("min_cell_voltage","3.31","В"),("max_cell_voltage","3350","mV"),
                             ("temperature","29.5","°C"),("cell_1_voltage","3310","мВ"),
                             ("cell_2_voltage","3.35","В"),("cycles","0",""),("soh","99","%")):
                key="bms_1_"+name
                values[key]=dict(signal_key=key,value_decimal=v,unit=u,observed_at_utc=MEASURED,quality="good")
            excluded={}
            inventory={k:{"state":"observed"} for k in values}
            inventory["bms_2_voltage"]={"state":"missing"}
            if scenario=="bms-undated":
                excluded={"timestamp":len(values)}
                inventory.update({k:{"state":"excluded","reason":"timestamp"} for k in values})
                values={}
            self.reply(dict(scope="modules-v1",source_slot=1,device_key=D1,module_identity_verified=False,
                            groups=[1] if values else [],observed=7,values=values,excluded=excluded,
                            inventory=inventory,catalog_count=8,without_sample=1))
        elif path == "/api/v1/bms/report-history":
            field=args["field"][0]
            self.reply(dict(method="bms_report_history_v1",source_slot=1,device_key=D1,field=field,
                address={"p3_0122":220,"p3_0123":221,"p3_0161":592}[field],unit="",observed=2,rejected=0,truncated=False,
                physical_meaning_verified=False,control_commands=False,
                points=[dict(observed_at_utc="2026-11-25T00:00:00Z",value_decimal=0,frame_id=1,poll_id=1),
                        dict(observed_at_utc="2026-11-25T01:00:00Z",value_decimal=15,frame_id=2,poll_id=2)]))
        elif path == "/api/v1/alerts/channels":
            uid = "v100p_"+"d"*32
            reason = {"TCP_RECEIVE_TIMEOUT":1}
            self.reply(dict(state="available",data_source="mysql",scope="wide_power_poll_metadata_v1",
                day=args["day"][0],complete_day=True,pair=dict(common=1,limit_s=2,late=0,reversed=0,only_1=0,only_2=1),
                slots=[dict(slot=slot,observed=2,accepted=1,rejected=1,runs=1,codes=reason,
                            gaps_gt_45s=0,longest_gap_s=None) for slot in (1,2)],
                incidents=[dict(slot=slot,start=MEASURED,last=MEASURED,first_uid=uid+f"_0{slot}",
                    first_poll_id=slot,first_frame_id=100+slot,attempts=1,reasons=reason,
                    next_success="2026-11-25T00:16:29Z" if slot==1 else None,
                    state="success_observed" if slot==1 else "unconfirmed") for slot in (1,2)]))
        elif path == "/api/v1/archive/gaps":
            self.reply(dict(data_source="mysql",batches=[dict(batch_id="v100p_"+"d"*32,
                failures=[dict(slot=1,poll_id=1,frame_id=101,address=584,reason="TCP_RECEIVE_TIMEOUT")])]))
        elif path == "/api/v1/alerts/timeline-rules":
            self.reply({"rules":[{"slot":1,"signal":"battery_soc","unit":"%","direction":"above","threshold":"75","hysteresis":"2","delay":60,"gap":8000}]})
        elif path == "/api/v1/alerts/incidents":
            self.reply({"state":"available","source":"local_operational_incidents","snapshot":"1","events":[{"id":"1","key":"slot_1","label":"Канал читання Deye №1","kind":"active","at":MEASURED,"start":MEASURED,"reason":None}],"has_more":False,"next_before":None,"limit":50,"retrospective":False,"physical_alarm_verified":False})
        elif path == "/api/v1/alerts":
            self.reply({"state":"running","checked_at_utc":MEASURED,"rules":[{"key":"mysql","label":"Доступність MySQL","phase":"normal"}],"events":[],"telemetry_quality":{"state":"available","series":[{"slot":1,"group":"core","key":"p3_0211","label":"Будинок","state":"fresh","samples":12,"latest_age_seconds":3,"window_max_unobserved_seconds":60,"limit_seconds":30}]}})
        elif path == "/api/v1/weather/pv-forecast/accuracy":
            pairs=[{"start":"2025-01-01T00:00:00Z","end":"2025-01-01T01:00:00Z","archive_kwh":2,"forecast_kwh":3,"error_kwh":1}]
            self.reply({"state":"available","history_state":"available","history_diagnostics":{"snapshot_count":2,"last_issued_at_utc":MEASURED,"absolute_capacity_slots":[1],"slots":[{"slot":1,"completed_hours":1,"future_hours":2},{"slot":2,"completed_hours":0,"future_hours":0}]},"arrays":[{"slot":1,"completed_hours":24,"forecast_hours":1,"matched_hours":1,"archive_kwh":2,"forecast_kwh":3,"mae_kwh":1,"rmse_kwh":1,"bias_kwh":1,"wape_pct":50,"pairs":pairs},{"slot":2,"completed_hours":24,"forecast_hours":0,"matched_hours":0,"archive_kwh":None,"forecast_kwh":None,"mae_kwh":None,"rmse_kwh":None,"bias_kwh":None,"wape_pct":None,"pairs":[]}]})
        elif path == "/api/v1/weather/forecast-archive":
            assert args.get("lead")==["3"] and args.get("period")==["day"],args
            def hour(i,state,forecast,actual,status):
                start=f"2025-01-01T{i:02d}:00:00Z";end=f"2025-01-01T{i+1:02d}:00:00Z" if i<23 else "2025-01-02T00:00:00Z"
                return {"start":start,"end":end,"label":f"{(i+2)%24:02d}:00","local_key":f"{(i+2)%24:02d}:00+0200","state":state,"selection":"prior_lead" if state=="completed" else "latest",
                        "forecast":{"1":forecast,"2":None},"forecast_kwh":forecast,"actual":{"1":{"kwh":actual,"status":status,"boundary_offsets_seconds":[2.1,4.0] if status=="full" else None},"2":{"kwh":None,"status":status}},
                        "actual_kwh":actual,"pv_weather":{"ghi_wh_m2":120,"temperature_c":-1.5},"met":{"temperature_c":-2.0,"cloud_pct":80,"precipitation_mm":0},"nasa":None}
            hours=[hour(i,"completed",1.2,1.0,"full") if i<9 else hour(i,"completed",0.8,None,"missing") if i<12 else hour(i,"future",0.5,None,"future") for i in range(24)]
            self.reply({"state":"available","date":args["date"][0],"timezone":"Europe/Kyiv","min_lead_hours":3,"boundary_tolerance_seconds":30,
                        "archive":{"state":"available","first_pv_issue_utc":MEASURED},"counter_state":"available","nasa_state":"unavailable",
                        "summary":{"matched_hours":9,"forecast_kwh":10.8,"actual_kwh":9,"mae_kwh":0.2,"wape_pct":20},"archive_provenance_verified":False,"hours":hours})
        elif path == "/api/v1/weather/pv-comparison":
            if scenario=="paired-live" and args.get("basis")==["geometry_plane"]:
                assert args.get("coverage")==["completed-v1"] and args.get("thermal")==["1"],args
                counter={"hours":2,"archive_kwh":"4","archive_specific_kwh_kwp":"0.2"}
                matched={"hours":1,"archive_kwh":"2","scenario_kwh":"2.5","archive_to_scenario_pct":80}
                self.reply({"state":"available","period":"day","date":args["date"][0],"coverage_contract":"completed_intervals_v1","expected_hours":24,"completed_hours":3,"future_interval_hours":20,"ongoing_interval_hours":1,"scenario":{"basis":"physical_inverter","orientation_state":"provisional","arrays":[{"slot":1,"kwp":20},{"slot":2,"kwp":5}]},"arrays":[{"slot":slot,"counter_only":counter,"common_counter_only":counter,"common":matched} for slot in (1,2)]})
                return
            s={"hours":1,"archive_kwh":2,"poa_wh_m2":500,"specific_kwh_kwp":.4,"scenario_kwh":None,"archive_to_scenario_pct":None}
            self.reply({"state":"available","expected_hours":24,"arrays":[{"slot":slot,"matched":s,"common":s} for slot in (1,2)],"buckets":[{"start":"2025-01-01T00:00:00Z","end":"2025-01-01T01:00:00Z","local_key":"02:00+0200","arrays":[{"slot":slot,"counter_status":"full","resource_hours":1,"expected_hours":1,"archive_kwh":2,"scenario_kwh":None} for slot in (1,2)]}]})
        elif path == "/api/v1/weather/poa/multiyear":
            months=[{"month":i,"hours":720 if i==4 else 0,"expected_hours":720} for i in range(1,13)]
            arrays=[{"slot":slot,"monthly":[{"best_tilts":[15] if i==4 else []} for i in range(1,13)],"plans":[]} for slot in (1,2)]
            self.reply({"state":"available","years":[2025,2026],"hours":720,"expected_hours":8760,"annual_eligible":False,"monthly":months,"arrays":arrays})
        elif path == "/api/v1/weather/poa/compare":
            arrays=[{"slot":i,"delta_pct":10,"values":[{"year":2025,"specific_kwh_kwp":100},{"year":2026,"specific_kwh_kwp":110}]} for i in (1,2)]
            self.reply({"state":"available","years":[2025,2026],"summary":{"hours":100,"expected_hours":8760,"arrays":arrays},"monthly":[{"month":i,"hours":10,"expected_hours":720,"arrays":arrays} for i in range(1,13)]})
        elif path == "/api/v1/weather/poa/optimize":
            candidates=[{"tilt":t,"poa_wh_m2":100-abs(t-35),"specific_kwh_kwp":(100-abs(t-35))*.0008,"scenario_kwh":None} for t in range(0,91,5)]
            self.reply({"state":"available","hours":8758,"expected_hours":8760,"complete":False,"arrays":[{"slot":i,"candidates":candidates,"baseline":candidates[12],"best_tilts":[35],"best_available":candidates[7],"gain_pct":33.3333} for i in (1,2)]})
        elif path == "/api/v1/weather/poa":
            values={"poa_wh_m2":100,"beam_wh_m2":60,"diffuse_wh_m2":30,"reflected_wh_m2":10,"specific_kwh_kwp":0.08,"scenario_kwh":None}
            summary={"arrays":[{"slot":i,"hours":1,"expected_hours":1,"available_values":values,**values} for i in (1,2)],"common_hours":1,"expected_hours":1,"available_total_kwh":None,"total_kwh":None}
            self.reply({"state":"available","scenario":{"arrays":[{"slot":i,"tilt":60,"azimuth":220,"kwp":None} for i in (1,2)]},"summary":summary,"buckets":[{"start":"2026-11-24T22:00:00Z","end":"2026-11-24T23:00:00Z",**summary}]})
        elif path == "/api/v1/weather/status":
            fields=[{"field":"ghi_wh_m2","available":12,"missing":12,"coverage_pct":50,"latest_utc":"2025-01-01T11:00:00Z","hours_behind_target":12}]
            self.reply({"nasa":{"state":"partial","rows":24,"expected_hours":24,"missing_hours":0,"last_utc":"2025-01-01T23:00:00Z","target_utc":"2025-01-01T23:00:00Z","fields":fields,"days":[{"date":"2025-01-01","rows":24,"fields":{"ghi_wh_m2":12}}]},"cams":{"state":"complete"},"met":{"state":"available","future_hours":48},"jobs":{"nasa_daily":{"state":"partial"},"cams_daily":{"state":"failed"},"nasa_weekly":{"state":"not_recorded"}}})
        elif path == "/api/v1/weather/solar":
            sample={"hours":1,"expected_hours":1,"available_values":{"ghi_wh_m2":100,"clear_wh_m2":200},"ghi_wh_m2":100,"clear_wh_m2":200}
            summary={"nasa":sample,"cams":{**sample,"reliability_mean":0.95,"reliability_below_one":1,"components":{"toa_wh_m2":300,"clear_wh_m2":200,"clear_bhi_wh_m2":140,"clear_dhi_wh_m2":60,"clear_bni_wh_m2":280,"ghi_wh_m2":100,"bhi_wh_m2":70,"dhi_wh_m2":30,"bni_wh_m2":200}},"selected":{**sample,"source_hours":{"nasa":1,"cams":0}},"overlap":{"hours":1,"cams_minus_nasa_pct":0}}
            self.reply({"state":"available","first_utc":"2025-01-01T00:00:00Z","end_utc":MEASURED,"summary":summary,"buckets":[{"start":"2026-11-24T22:00:00Z","end":"2026-11-24T23:00:00Z","label":"00:00",**summary}]})
        elif path == "/api/v1/weather/history":
            if args.get("period")==["day"]:
                complete={"temperature_c":-2,"humidity_pct":95,"precipitation_mm":0.2,"ghi_wh_m2":0,"clear_wh_m2":0,"expected_hours":1,"coverage":{"temperature_c":1,"humidity_pct":1,"precipitation_mm":1,"ghi_wh_m2":1,"clear_wh_m2":1}}
                self.reply({"state":"available","imported_at_utc":MEASURED,"summary":{"expected_hours":2,"coverage":{}},"buckets":[{"start":"2026-11-24T22:00:00Z","end":"2026-11-24T23:00:00Z","label":"00:00 +0200",**complete},{"start":"2026-11-24T23:00:00Z","end":"2026-11-25T00:00:00Z","label":"01:00 +0200","expected_hours":1,"coverage":{}}]})
                return
            self.reply({"state":"available","imported_at_utc":MEASURED,"summary":{"expected_hours":24,"ghi_wh_m2":1200,"clear_wh_m2":2000,"coverage":{"ghi_wh_m2":24,"clear_wh_m2":24}},"buckets":[{"start":"2026-11-24T22:00:00Z","end":"2026-11-24T23:00:00Z","label":"00:00 +0200","ghi_wh_m2":0,"clear_wh_m2":0,"expected_hours":1,"coverage":{"ghi_wh_m2":1,"clear_wh_m2":1}},{"start":"2026-11-24T23:00:00Z","end":"2026-11-25T00:00:00Z","label":"01:00 +0200","ghi_wh_m2":0,"clear_wh_m2":0,"expected_hours":1,"coverage":{"ghi_wh_m2":1,"clear_wh_m2":1}}]})
        elif path == "/api/v1/parallel/anomalies":
            if args.get("alignment")!=["bounded-v1"]:
                self.reply({"error":"Expected bounded temporal alignment"},400)
                return
            assert args.get("diagnostics")==["context-v1"],args
            def tracker(slot,n,flag=False):
                return dict(slot=slot,mppt=n,complete=2,partial=1,zero_power=0,zero_current=0,
                    zero_current_positive_power=0,zero_power_positive_current=0,
                    outside_rounding=2 if flag else 0,off_grid=0,screened=2,over_threshold=2 if flag else 0,
                    peak=dict(at=MEASURED,power_kw=6 if flag else 3,voltage_v=300,current_a=10,
                        residual_kw=3 if flag else 0,rounding_gap_w="2983.9975" if flag else 0,
                        threshold_kw="0.6" if flag else "0.3"))
            screen=dict(scope="archived_signal_exact_timestamp",rounding_model="nearest_1W_0.1V_0.1A",
                        floor_kw="0.1",physical_verified=False,
                        trackers=[tracker(1,1,True),tracker(1,2),tracker(2,1)],
                        pv_sums=[dict(slot=i,inputs=[1,2] if i==1 else [1],complete=2,incomplete=0,
                                      screened=2,over_threshold=0) for i in (1,2)])
            self.reply({"date":args["date"][0],"physical_fault_verified":False,
                "state":"available","full_balance_hours":1,"expected_hours":24,"valid_frame_count":2,
                "diagnostics_version":"context-v1","calendar_hours":24,"completed_hours":10,"ongoing_hours":1,"future_hours":13,
                "completed_full_balance_hours":1,"completed_incomplete_balance_hours":9,"as_of_utc":MEASURED,
                "telemetry":{"devices":[{"slot_no":1,"state":"raw_only","last_raw_utc":MEASURED,"last_decoded_utc":None}]},
                "pv_context":{"mppt_screen":screen,"configured":True,"orientation_state":"provisional","installed_kwp":{"1":19.6,"2":5.6},"mean_kw_per_kwp":{"1":0.25,"2":0},"normalized_pairs":1,"planes":[]},
                "sample_state":"available","history_days":7,"comparison_method":"mutual_nearest_unique_2s_unweighted",
                "sample_alignment":{k:{"matched_within_hour":1,"slot1_samples":2,"slot2_samples":2,
                    "crossed_hour_excluded":1} for k in ("pv_power","battery_soc")},
                "thresholds":{"mppt_power_residual":{"absolute":.2,"relative":.1,"unit":"kW"}},
                "evaluated":{"mppt_power_residual":6,"pv_sum_residual":4},
                "events":[{"category":"consistency","rule":"mppt_power_residual","slot":1,"signal_key":"pv1_power",
                    "device_key":D1,"local_key":"02:00+0200","peak_at":MEASURED,"count":2,"value":3,"threshold":.6}]})
        elif path == "/api/v1/parallel/inverter-analytics":
            if args.get("alignment")!=["bounded-v1"]:
                self.reply({"error":"Expected bounded temporal alignment"},400)
                return
            stat={"count":2,"mean":3,"min":2,"max":4,"max_at":MEASURED}
            paired={"count":1,"mean":3,"min":3,"max":3,"max_at":MEASURED}
            diff={"count":1,"mean":0,"min":0,"max":0,"max_at":MEASURED}
            self.reply({"state":"available","frame_count":2,"active_power_floor_kw":.1,
                "comparison_method":"mutual_nearest_unique_signal_tolerance_unweighted_v2",
                "comparison_physical_simultaneity_verified":False,
                "inverters":[{"slot":slot,"device_key":D1 if slot==1 else D2,"pv":stat,"ac_output":stat,
                    "temperature":stat,"simultaneous_pv_ac_samples":2,"pv_minus_mppt_sum_kw":stat,
                    "trackers":[{"mppt":n,"power":stat,"voltage":stat,"current":stat,"aligned_triplets":2,
                        "active_triplets":1,"active_absolute_residual_kw":stat} for n in (1,2)]} for slot in (1,2)],
                "aligned_comparisons":{k:{"slot1":paired,"slot2":paired,"absolute_difference":diff,
                    "matched_pairs":1,"slot1_samples":2,"slot2_samples":2,"unmatched_slot1":1,"unmatched_slot2":1,
                    "max_skew_seconds":1,"allowed_skew_seconds":30 if k=="inverter_temperature" else 2}
                    for k in ("pv_power","output_power","inverter_temperature","pv1_power","pv2_power")}})
        elif path == "/api/v1/energy/balance" and args.get("method")==["night-baseline-v1"]:
            self.reply({"method":"night-baseline-v1","state":"insufficient_history","baseline_kw":None,
                "days":[],"physical_loss_verified":False})
        elif path == "/api/v1/energy/balance":
            assert args.get("method")==["branch-calendar-v1"],args
            self.reply({"counter_scope":"branch_gross_sum","period":args.get("period",["day"])[0],"date":args.get("date",["2026-11-25"])[0],"consumption":{"mean_load_kw":5,"peak_interval_load":{"average_kw":5,"first_at":"2025-01-01T00:00:00Z","last_at":"2025-01-01T01:00:00Z"},"net_grid_import_kwh":1,"pv_to_load_energy_ratio_pct":140},"summary":{"incoming_kwh":11,"outgoing_kwh":9,"residual_kwh":2,"matched_buckets":1,"expected_buckets":24,"full_buckets":1,"exact_intervals":0,"estimated_intervals":1,"matched_seconds":3600,"expected_seconds":86400,"coverage_pct":4.1667,"channels":{"pv1":3,"pv2":4,"load_energy_total":5,"grid_import_total":2,"grid_export_total":1,"battery_charge_total":3,"battery_discharge_total":2}},"shared_comparison":{"load_energy_total":{"equal":0,"different":1,"unavailable":23}},"buckets":[{"local_key":"02:00+0200","state":"full","balance":{"incoming_kwh":11,"outgoing_kwh":9,"residual_kwh":2}}]})
        elif path == "/api/v1/weather/pv-profile":
            if self.server.pv_profile_override is not None:
                status, payload = self.server.pv_profile_override
                self.reply(payload, status)
                return
            self.reply({"state":"configured","profile":{"arrays":[{"slot":1,"confirmed":["azimuth"]},{"slot":2,"confirmed":["azimuth"]}]},"parameters":{"tilt1":60,"tilt2":60,"azimuth1":220,"azimuth2":220,"kwp1":None,"kwp2":None,"pr1":.8,"pr2":.8,"albedo":.2,"noct":45,"gamma":-.0035,"ac1":None,"ac2":None}})
        elif path == "/api/v1/weather/pv-forecast":
            if args.get("cached")==["1"]:
                now=datetime.now(timezone.utc)
                start=now.replace(minute=0,second=0,microsecond=0)+timedelta(hours=1)
                iso=lambda t:t.isoformat().replace("+00:00","Z")
                hours=[{"start_utc":iso(start+timedelta(hours=i)),"end_utc":iso(start+timedelta(hours=i+1))} for i in range(3)]
                self.reply({"state":"available","provider":"NOAA GFS","power_scope":"dc_pv_potential","updated_at_utc":iso(now-timedelta(minutes=5)),"model_cycle_utc":iso(now-timedelta(hours=6)),"arrays":[{"slot":slot,"hours":[{**h,"kw":float(i+1)*slot,"gti_w_m2":150} for i,h in enumerate(hours)]} for slot in (1,2)]})
                return
            hours=[{"start_utc":"2025-01-01T01:00:00Z","end_utc":"2025-01-01T02:00:00Z","gti_w_m2":0,"specific_kwh_kwp":0,"kw":None},{"start_utc":"2025-01-01T02:00:00Z","end_utc":"2025-01-01T03:00:00Z","gti_w_m2":500,"specific_kwh_kwp":.4,"kw":None}]
            self.reply({"state":"available","provider":"Open-Meteo","common_hours":2,"complete":False,"updated_at_utc":"2025-01-01T00:00:00Z","arrays":[{"slot":slot,"tilt":60,"azimuth":220,"specific_kwh_kwp":.4,"coverage_hours":2,"estimated_kwh":None,"hours":hours} for slot in (1,2)],"estimated_kwh":None})
        elif path == "/api/v1/solar-forecast":
            now=datetime.now(timezone.utc)
            start=now.replace(minute=0,second=0,microsecond=0)+timedelta(hours=1)
            iso=lambda t:t.isoformat().replace("+00:00","Z")
            hours=[{"start_utc":iso(start+timedelta(hours=i)),"end_utc":iso(start+timedelta(hours=i+1))} for i in range(3)]
            self.reply({"state":"available","provider":"Open-Meteo","arrays":[{"slot":slot,"hours":[{**h,"kw":float(i+1)*slot} for i,h in enumerate(hours)]} for slot in (1,2)],"total_kwh":18,"updated_at_utc":iso(now),"weather":{"hours":[{**h,"temperature_2m":2,"cloud_cover":40,"global_tilted_irradiance":150,"wind_speed_10m":3.6,"precipitation":0,"snowfall":0} for h in hours],"summary":{"temperature_min_c":2,"temperature_max_c":2,"cloud_mean_pct":40,"coverage":{"temperature_2m":3,"cloud_cover":3}}}})
        elif path == "/api/v1/energy/profile":
            mode=args.get("period",["day"])[0]
            day=datetime.fromisoformat(args.get("date",["2026-11-25"])[0]+"T00:00:00+02:00")
            count=12 if mode=="year" else 30 if mode=="month" else 24
            if mode=="year":
                day=day.replace(month=1,day=1)
            if mode=="month":
                day=day.replace(day=1)
            step=timedelta(days=1) if mode=="month" else timedelta(hours=1)
            channels=["pv1","pv2","battery_discharge_total","grid_import_total","load_energy_total","battery_charge_total","grid_export_total"]
            buckets=[]
            for i in range(count):
                if mode=="year":
                    lo=day.replace(month=i+1)
                    hi=lo.replace(month=i+2) if i<11 else lo.replace(year=lo.year+1,month=1)
                else:
                    lo=day+i*step;hi=lo+step
                a,b=[x.astimezone(timezone.utc).isoformat().replace("+00:00","Z") for x in (lo,hi)]
                values={k:{"value":str(i+j+1),"status":"full","first_at":a,"last_at":b} for j,k in enumerate(channels)}
                if i==1:values["grid_export_total"].update(value=None,status="reset")
                if i==2:values["pv2"].update(status="partial")
                if scenario=="gen-history" and mode=="day" and i==2:
                    values={k:{"value":None,"status":"partial"} for k in channels}
                if scenario in ("empty","energy-empty"):
                    values={k:{"value":None,"status":"missing"} for k in channels}
                buckets.append({"start":a,"end":b,"label":lo.strftime("%m" if mode=="year" else "%d" if mode=="month" else "%H:%M"),"local_key":lo.date().isoformat() if mode!="day" else lo.strftime("%H:%M%z"),"channels":values})
            if args.get("method")==["branch-calendar-v1"]:
                for b in buckets:
                    n=int((datetime.fromisoformat(b["end"].replace("Z","+00:00"))-datetime.fromisoformat(b["start"].replace("Z","+00:00"))).total_seconds()/3600)
                    values=b["channels"]
                    for r in values.values():
                        valid=r["status"]=="full" and r["value"] is not None
                        r.update(state="estimated" if valid else r["status"],complete_hours=n if valid else 0,expected_hours=n,available_kwh=r["value"] if valid else None,value=r["value"] if valid else None)
                    a,c=values["pv1"],values["pv2"]
                    pv=a["complete_hours"]==c["complete_hours"]==n
                    values["pv"]={"state":"estimated" if pv else "missing","value":str(float(a["value"])+float(c["value"])) if pv else None,"complete_hours":n if pv else 0,"expected_hours":n}
                    matched=all(r["complete_hours"]==n for r in values.values())
                    b.update(counter_scope="branch_gross_sum",expected_hours=n,common={"matched_hours":n if matched else 0,"channels":{k:r["value"] for k,r in values.items()} if matched else None})
                self.reply({"period":mode,"date":day.date().isoformat(),"buckets":buckets,"counter_scope":"branch_gross_sum","physical_scope_verified":False,"aggregation_verified":False})
            else:
                self.reply({"period":mode,"date":day.date().isoformat(),"buckets":buckets,"aggregation_verified":False})
        elif path == "/api/v1/energy/hourly":
            day=datetime.fromisoformat(args["day"][0])
            keys=["pv1","pv2","grid_import_total","battery_discharge_total","load_energy_total","battery_charge_total","grid_export_total"]
            hours=[]
            for h in range(24):
                t=day+timedelta(hours=h-2)
                a=t.isoformat()+"Z";b=(t+timedelta(hours=1)).isoformat()+"Z"
                channels={key:{"value":i+1,"status":"full","first_at":a,"last_at":b,"opening":100,"closing":101+i} for i,key in enumerate(keys)}
                if h==5:
                    channels["pv1"].update(value=None,status="reset",closing=0)
                if h==6:
                    for k in ("pv1","pv2"):
                        channels[k].update(status="partial",last_at=(t+timedelta(minutes=30)).isoformat()+"Z")
                if h==7:
                    channels["pv1"].update(value="bad",status="full")
                matches={key:{"current":2,"previous":1,"seconds":3600,"first_at":a,"last_at":b,"prior_first":a,"prior_last":b} for key in ["pv"]+keys[2:]}
                hours.append({"start":a,"end":b,"label":f"{h:02}:00","offset":"+0200","channels":channels,"comparison":matches if args.get("compare")==["1"] else {}})
            assert args.get("method")==["branch-calendar-v1"]
            for h in hours:
                values=h["channels"]
                for r in values.values():
                    valid=r["status"]=="full" and isinstance(r["value"],(int,float))
                    state="estimated" if valid else "invalid" if r["status"]=="full" else r["status"]
                    r.update(state=state,complete_hours=int(valid),expected_hours=1,value=r["value"] if valid else None)
                a,c=values["pv1"],values["pv2"]
                pv=a["complete_hours"]==c["complete_hours"]==1
                values["pv"]={"state":"estimated" if pv else a["state"],"value":a["value"]+c["value"] if pv else None,"complete_hours":int(pv),"expected_hours":1}
                matched=all(r["complete_hours"]==1 for r in values.values())
                h.update(counter_scope="branch_gross_sum",expected_hours=1,common={"matched_hours":int(matched),"channels":{k:r["value"] for k,r in values.items()} if matched else None},
                         balance={"residual_kwh":sum(values[k]["value"] for k in ("pv","grid_import_total","battery_discharge_total"))-sum(values[k]["value"] for k in ("load_energy_total","grid_export_total","battery_charge_total"))} if matched else None,
                         primary_branch={k:dict(values[k]) for k in keys[2:]},secondary_shared={k:dict(values[k]) for k in keys[2:]})
                if not matched:h["comparison"]={}
            self.reply({"hours":hours,"prior_day":(day-timedelta(days=1)).date().isoformat(),"counter_scope":"branch_gross_sum","physical_scope_verified":False})
        elif path == "/api/v1/energy":
            if not self.server.counter_report_gate.wait(timeout=45):
                self.reply({"error":"counter report gate timeout"},503)
                return
            self.reply({"period":args.get("period",["day"])[0],"date":args.get("date",[None])[0],"start":"2026-11-24T22:00:00Z","anchor":MEASURED,"daily":[{"day":"2026-11-24","value":"12.5"}],"counters":[{"key":"pv_energy_total","unit":"кВт·год","value":"12.5","samples":8,"first_at":"2026-11-24T22:00:00Z","last_at":MEASURED,"decreases":"0"}],"aggregate_verified":False})
        elif path == "/api/v1/parallel/site-rollup" and scenario in ("paired-live","gen-history"):
            if scenario=="paired-live":
                day=args.get("date",["2026-11-25"])[0]
                opening=datetime.fromisoformat(day+"T00:00:00+02:00").astimezone(timezone.utc)
                closing=opening+timedelta(days=1)
                total=1 if day=="2026-11-25" else 2
                totals={k:{"positive_kwh":str(v),"negative_kwh":"0"} for k,v in {"pv":4,"load":8,"battery":1,"grid":2,"generator":total}.items()}
                s={"state":"estimated","covered_seconds":86400,"excluded_seconds":0,"coverage_pct":100,"elapsed_days":1,"available_days":1,"totals":totals,"incoming_kwh":str(7+total),"outgoing_kwh":"8","residual_kwh":str(total-1),"days":[{"date":day,"state":"estimated","covered_seconds":86400,"elapsed_seconds":86400,"data_end_utc":closing.isoformat().replace("+00:00","Z"),"snapshot_utc":closing.isoformat().replace("+00:00","Z")}]}
                self.reply({"schema":"rakurs-site-daily-rollup-v2","cache":"persisted_v2","method":"site_common_utc5_barrier_v2","source_signature":"a"*64,"period":"day","date":day,"first":opening.isoformat().replace("+00:00","Z"),"last":closing.isoformat().replace("+00:00","Z"),"period_end":closing.isoformat().replace("+00:00","Z"),"elapsed_seconds":86400,"sign_verified":False,"aggregation_verified":False,"physical_loss_verified":False,"scenarios":{"native_branch_sum":s}})
                return
            day=args.get("date",["2026-11-25"])[0]
            opening=datetime.fromisoformat(day+"T00:00:00+02:00").astimezone(timezone.utc)
            cutoff=opening+timedelta(hours=12)
            data_end=cutoff-timedelta(minutes=10)+timedelta(microseconds=447387)
            totals={k:{"positive_kwh":v,"negative_kwh":0} for k,v in {"pv":4,"load":8,"battery":1,"grid":2,"generator":1}.items()}
            self.reply({"cache":"persisted_v2","period":"day","date":day,"first":opening.isoformat().replace("+00:00","Z"),"last":cutoff.isoformat().replace("+00:00","Z"),
                        "elapsed_seconds":43200,"scenarios":{"native_branch_sum":{"covered_seconds":39600,"totals":totals,
                        "incoming_kwh":8,"outgoing_kwh":8,"residual_kwh":0,
                        "days":[{"date":day,"data_end_utc":data_end.isoformat().replace("+00:00","Z")}]}}})
        elif path == "/api/v1/parallel/site-history":
            start=datetime.fromisoformat(args["start"][0].replace("Z","+00:00"))
            end=datetime.fromisoformat(args["end"][0].replace("Z","+00:00"))
            assert timedelta(0)<end-start<=timedelta(hours=12)
            def utc(t):return t.isoformat(timespec="microseconds").replace("+00:00","Z")
            buckets=[]
            t=start
            while t<end:
                finish=min(end,t.replace(minute=t.minute//5*5,second=0,microsecond=0)+timedelta(minutes=5))
                elapsed=(finish-t).total_seconds()
                vals={"pv":1,"load":2,"battery":0,"grid":1,"generator":0}
                channels={ch:{"mean_kw":str(v) if v else "0E-19","covered_min_kw":str(v),"covered_max_kw":str(v),"positive_kwh":str(v*elapsed/3600),"negative_kwh":"0"} for ch,v in vals.items()}
                buckets.append({"start":utc(t),"end":utc(finish),"state":"full","expected_seconds":str(elapsed),"covered_seconds":str(elapsed),"channels":channels,"incoming_kwh":str(2*elapsed/3600),"outgoing_kwh":str(2*elapsed/3600),"residual_kwh":"0"})
                t=finish
            self.reply({"method":"site_common_utc5_barrier_v2","timezone":"UTC","interval":"half_open","bucket_seconds":300,"power_unit":"kW","energy_unit":"kWh","generator_source":"master_only","sign_verified":False,"aggregation_verified":False,"source_signature":"a"*64,"data_revision":"b"*64,"source_cutoff_utc":utc(end),"start":utc(start),"end":utc(end),"scenarios":{scope:{"grid_source":scope,"buckets":buckets} for scope in ("native_branch_sum","master_external_ct")}})
        elif path == "/api/v1/history/range" and args.get("net")==["1"] and args.get("method")==["paired-v1"]:
            start=datetime.fromisoformat(args["start"][0].replace("Z","+00:00"))
            end=datetime.fromisoformat(args["end"][0].replace("Z","+00:00"))
            assert timedelta(0)<end-start<=timedelta(minutes=10)
            def utc(t):return t.isoformat(timespec="microseconds").replace("+00:00","Z")
            points=[]
            if scenario=="paired-detail":
                for i in range(3):
                    t=start+timedelta(seconds=10*i+1)
                    if t+timedelta(seconds=1)>end:break
                    batch="v100p_"+str(i+1)*32
                    if i==1:
                        points.append({"batch_id":batch,"at":utc(t),"state":"incomplete_batch",
                                       "devices":[],"totals":None,"aggregation_verified":False})
                        continue
                    devices=[]
                    for d in (1,2):
                        values={"pv_power":1000*d,"load_power":2000*d,"grid_power":-500*d,
                                "battery_power":250*d,"battery_soc":70+d}
                        channels={k:{"value":v,"unit":"%" if k=="battery_soc" else "W",
                                     "frame_id":d,"mapping_revision":"a"*64,
                                     "observed_at_utc":utc(t+timedelta(milliseconds=100*d))}
                                  for k,v in values.items()}
                        devices.append({"device_id":d,"channels":channels})
                    points.append({"batch_id":batch,"at":utc(t),"last_at":utc(t+timedelta(milliseconds=600)),
                                   "state":"available","capture_layout":"wide_v100","wire_verified":True,
                                   "estimated":True,"aggregation_verified":False,"frame_ids":[1,2,3,4],
                                   "devices":devices,"totals":{"pv_power":3,"load_power":6,"grid_power":-1.5,"battery_power":.75},
                                   "generator_power_master":{"value":1234,"unit":"W","frame_id":1,"mapping_revision":"a"*64,"observed_at_utc":utc(t)} if i==0 else None})
            if scenario=="minute-pair-boundary":
                # Reproduce the live 16 December failure: both core reads fit,
                # but two supplemental frames finish beyond the newest raw field.
                t=datetime.fromisoformat("2026-11-24T10:30:57.611526+00:00")
                t2=datetime.fromisoformat("2026-11-24T10:30:58.346738+00:00")
                last=datetime.fromisoformat("2026-11-24T10:30:59.526284+00:00")
                if start<=t<=end:
                    batch="v100p_"+"f"*32
                    if last>end:
                        points.append(dict(batch_id=batch,at=utc(t),state="boundary_incomplete",
                                           devices=[],totals=None,aggregation_verified=False))
                    else:
                        devices=[]
                        for d,stamp,vals in [(1,t,(503,2386,0,1970,87)),(2,t2,(880,2408,0,1663,87))]:
                            channels={k:{"value":v,"unit":"%" if k=="battery_soc" else "W",
                                         "frame_id":d,"mapping_revision":"a"*64,"observed_at_utc":utc(stamp)}
                                      for k,v in zip(("pv_power","load_power","grid_power","battery_power","battery_soc"),vals)}
                            devices.append({"device_id":d,"channels":channels})
                        points.append(dict(batch_id=batch,at=utc(t),last_at=utc(last),state="available",
                            capture_layout="wide_v100",wire_verified=True,estimated=True,aggregation_verified=False,
                            frame_ids=[1,2,3,4],devices=devices,
                            totals=dict(pv_power=1.383,load_power=4.794,grid_power=0,battery_power=3.633),
                            generator_power_master=dict(value=0,unit="W",frame_id=1,
                                mapping_revision="a"*64,observed_at_utc=utc(t))))
            complete=sum(p["state"]=="available" for p in points)
            self.reply({"scope":"physical_paired_history","method":"physical_batch_v1","time_axis":"first_request_utc",
                        "start":utc(start),"end":utc(end),"aggregation_verified":False,"physical_loss_verified":False,
                        "estimated":True,"state":"available" if complete else "unavailable","points":points,
                        "complete_points":complete,"excluded_batches":len(points)-complete})
        elif path == "/api/v1/history/range" and args.get("net")==["1"]:
            # Exercise the production common-history wire contract independently
            # of raw per-device measurements. Missing means must remain null.
            key=args.get("key",[""])[0]
            start=datetime.fromisoformat(args["start"][0].replace("Z","+00:00"))
            end=datetime.fromisoformat(args["end"][0].replace("Z","+00:00"))
            minute=args.get("grid")==["utc1"]
            if (any(k in args for k in ("device","around","before")) or
                    key not in {"pv_power","load_power","battery_power","grid_power"} or
                    not timedelta(0)<end-start<=timedelta(hours=25) or
                    (minute and (args.get("method")!=["aligned-v1"] or end-start>timedelta(hours=24)))):
                self.reply({"error":"invalid common history request"},400)
                return
            def utc(t):
                return t.isoformat(timespec="microseconds").replace("+00:00","Z")
            buckets=[]
            t=start
            if minute and getattr(self.server,"minute_grid_down",False):
                self.reply({"error":"minute grid unavailable"},503)
                return
            grid=minute or (getattr(self.server,"utc_history_grid",False) and args.get("grid")==["utc5"])
            step=1 if minute else 5
            while t<end:
                boundary=(t.replace(second=0,microsecond=0,minute=t.minute//step*step)+timedelta(minutes=step)
                          if grid else t+timedelta(minutes=5))
                finish=min(end,boundary)
                seconds=(finish-t).total_seconds()
                missing=scenario in {"empty","dense","d2-down","both-down","twin-down"}
                if minute and getattr(self.server,"minute_gap",False) and "2026-11-24T18:10:00"<=utc(t)<"2026-11-24T18:13:00":
                    missing=True
                values={"pv":10.53,"load":13.216,"battery":-2.685,"grid":(-1.25,0,2.5)[len(buckets)%3]}
                buckets.append({"start":utc(t),"end":utc(finish),
                    "state":"missing" if missing else "full",
                    "covered_seconds":0 if missing else seconds,"expected_seconds":seconds,
                    "channels":{k:{"mean_kw":None if missing else v,
                                   "positive_kwh":None if missing else max(v,0)*seconds/3600,
                                   "negative_kwh":None if missing else max(-v,0)*seconds/3600}
                                for k,v in values.items()},
                    "aligned_values":{"pv1":None if missing else 5.1,"pv2":None if missing else 5.43,
                                      "soc":None if scenario=="empty" else 71,"soc-other":None if scenario=="empty" else 72},
                    "branch_values":{k:None if missing else v for k,v in {"load1":6.1,"load2":7.116,"battery1":-1.2,"battery2":-1.485,"grid1":0.5,"grid2":values["grid"]-0.5}.items()},
                    **({"generator_mean_kw":None if missing else (0,-1.5,2)[len(buckets)%3]} if scenario=="gen-history" else {})})
                t=finish
            payload={"signal_key":key,"scope":"common_eight_stream_history",
                "method":"common_covered_linear_segments_signed_sum_before_direction_split_bracket_v2",
                "estimated":True,"aggregation_verified":False,"physical_loss_verified":False,
                "resolution":"common_bucket_mean","bucket_seconds":60 if minute else 300,"source_signature":"a"*64,
                "aligned_axis":"interval_midpoint_utc_v1","soc_method":"bounded_interval_mean",
                "aligned_channels":["pv1","pv2","pv","load","battery","grid","soc","soc-other"],
                "branch_history":"common_signed_mean_v1","branch_channels":["load1","load2","battery1","battery2","grid1","grid2"],
                "state":"unavailable" if all(b["state"]=="missing" for b in buckets) else "estimated",
                "first":utc(start),"last":utc(end),"buckets":buckets,
                **({"generator_history":"verified_master_full_interval_v1","generator_source":"master_only"} if scenario=="gen-history" else {}),
                **({"history_grid":"utc1_clipped_v1" if minute else "utc5_clipped_v1"} if grid else {})}
            if args.get("format")==["common-compact-v1"]:
                payload["bucket_format"]="common-compact-v1"
                payload["buckets"]=[
                    [b[k] for k in ("start","end","covered_seconds","expected_seconds","state")]
                    + [b["channels"][ch][k] for ch in ("load","battery","grid","pv") for k in ("positive_kwh","negative_kwh","mean_kw")]
                    + [b["aligned_values"][k] for k in ("pv1","pv2","soc","soc-other")]
                    + [b["branch_values"][k] for k in payload["branch_channels"]]
                    + ([b["generator_mean_kw"]] if "generator_history" in payload else [])
                    for b in buckets]
            self.reply(payload)
        elif path in {"/api/v1/history","/api/v1/history/range"} and scenario=="inverter-diagnostic":
            key=args.get("key",[""])[0]
            device=args.get("device",[D1])[0]
            if device not in {D1,D2}:
                self.reply({"error":"wrong source"},400)
                return
            end=datetime.now(timezone.utc)
            start=end-timedelta(hours=int(args.get("hours",["24"])[0]))
            unit="°C" if key=="inverter_temperature" else "Гц" if key=="output_frequency" else "кВт"
            offset=0 if device==D1 else 5
            values=[40+offset,41+offset,42+offset] if key=="inverter_temperature" else [50,50,50] if key=="output_frequency" else [-.010,0,.120]
            points=[dict(reading(v,unit,(end-timedelta(minutes=10-i*3)).isoformat()),quality="good") for i,v in enumerate(values)]
            # Never promote generated data or an inherited empty range to a real measurement.
            points.append(reading(999,unit,(end-timedelta(minutes=1)).isoformat()))
            if path.endswith("/range"):
                points=[]; start=datetime.fromisoformat(args["start"][0].replace("Z","+00:00")); end=datetime.fromisoformat(args["end"][0].replace("Z","+00:00"))
            self.reply(dict(data_source="mysql",device_key=device,signal=dict(signal_key=key,unit=unit),
                            start=start.isoformat(),end=end.isoformat(),resolution="raw",points=points,sample_count=len(points),truncated=False))
        elif path == "/api/v1/history/range" and args.get("device") and "start" in args:
            key=args.get("key",[""])[0]
            device=args["device"][0]
            start=datetime.fromisoformat(args["start"][0].replace("Z","+00:00"))
            end=datetime.fromisoformat(args["end"][0].replace("Z","+00:00"))
            if device not in {D1,D2} or len(args["device"]) != 1:
                self.reply({"error":"bad device"},400)
                return
            points=[]
            for i in range(12):
                stamp=datetime(2026,11,24,tzinfo=timezone.utc)+timedelta(hours=i*2)
                if start<=stamp<=end:
                    value=70+i if key=="battery_soc" else i*(.44 if device==D1 else .37)
                    point=reading(value,"%" if key=="battery_soc" else "кВт",stamp.isoformat().replace("+00:00","Z"))
                    points.append(point)
            if key in ("pv1_power","pv2_power") and not points:
                points=[reading(0,"кВт",(start+timedelta(seconds=5)).isoformat())]
            # Include a real latest-row fixture with sub-millisecond MySQL precision.
            latest_stamp=datetime.fromisoformat(MEASURED.replace("Z","+00:00"))
            latest_row=device_values(1 if device==D1 else 2).get(key)
            if latest_row and start<=latest_stamp<=end:
                if device==D2 and key=="pv_power":
                    points.append({**latest_row,"observed_at_utc":MEASURED.replace("000786","000785")})
                points.append(dict(latest_row))
            # Internal archive also uses this route; keep its fixture deterministic.
            if not points and scenario=="normal" and key=="pv_power" and end>datetime(2026,11,25,12,tzinfo=timezone.utc):
                points=[reading(1,"кВт","2026-11-24T10:00:00Z"),reading(2,"кВт","2026-11-24T11:00:00Z")]
            # Handler.reply packs compact-v1 once for all device channels.
            self.reply({"data_source":"mysql","signal_key":key,"points":[] if scenario=="empty" else points,
                        "truncated":False,"resolution":"extrema" if scenario=="dense" else "raw"})
        elif path in {"/api/v1/history", "/api/v1/history/range"}:
            end=datetime(2026,11,24,12,tzinfo=timezone.utc)
            start=end-timedelta(hours=int(args.get("hours",["72"])[0]))
            self.reply({"signal":{"unit":"кВт"},"start":args.get("start",[start.isoformat()])[0],
                        "end":args.get("end",[end.isoformat()])[0],
                        "points":[reading(1,"кВт","2026-11-24T10:00:00Z"),reading(4,"кВт","2026-11-24T11:00:00Z"),reading(2,"кВт","2026-11-24T12:00:00Z")],"truncated":False})
        elif path == "/api/v1/modbus/extended-day":
            key=args["device"][0]
            self.reply(dict(state="available",slot=1 if key==D1 else 2,day=args["day"][0],device_key=key,
                scope="extended_fc03_day_v1",complete_day=True,module_identity_verified=False,
                protocol_support_verified=False,data_source="mysql",frames=2,attempted_words=1,answered_words=0,
                outcomes={"TCP_RECEIVE_TIMEOUT":1,"unverified":1},
                modules=[dict(group=1,addresses=[10040],attempted=1,answered=0,complete_field_keys=[],fields=1)],
                ranges=[dict(start=10040,count=1,outcomes={"TCP_RECEIVE_TIMEOUT":1},last_at=MEASURED,last_frame=9)]))
        elif path in {"/api/v1/modbus-fields","/api/v1/parallel/modbus-fields"}:
            if args.get("summary")==["1"]:
                self.reply({"catalog":{"field_count":3,"unique_field_addresses":3}})
                return
            key=args.get("device",[D1])[0]
            self.reply({"device_key":key,"slot_no":1 if key==D1 else 2,
                "address_inventory":dict(bound_fc_words=1,verified_fc_words=1,
                    device_state=dict(code=5,reference=None,observed_at_utc=MEASURED,frame_id=7),
                    catalog_shared=0,active_shared=0,empty_fields=[],invalid_fields=[],unresolved_active=[],
                    module_groups=1,module_words=1),
                "register_policy":dict(method="reference_register_policy_v1",limits_seconds={"identity":300,"settings":600,"telemetry":120},
                    counts={k:dict(total=1 if k!="identity" else 0,within_budget=int(k=="telemetry"),over_budget=int(k=="settings"),
                        verified_unclassified=0,unverified=0,missing=int(k=="unclassified"),invalid_time=0) for k in ("identity","settings","telemetry","unclassified")},
                    focus=[dict(field_key="fixture_gen",field_name="IO Mode",addresses=[133],roles=["gen_port_role"],policy={"state":"unverified"},
                        evidence_verified=False,value_text=None,value_decimal=None,frame_id=None,poll_id=None)],gen_port_role_verified=False),
                "catalog":{"field_count":3,"unique_field_addresses":3},"fields":[
                {"field_key":"pv_power","coverage_state":"fresh","register_policy":{"state":"within_budget"},"field_name":"PV power","group_name":"Power","registers_json":"[672]","value_decimal":"5.1","value_text":None,"unit":"кВт","observed_at_utc":MEASURED},
                {"field_key":"p3_0016","field_name":"(unnamed switch)","field_name_uk":"Дозвіл увімкнення інвертора","group_name":"Control","registers_json":"[80]","value_text":"Switch enabled","coverage_state":"fresh","physical_verified":1},
                {"field_key":"p3_0246","field_name":"Battery 1 Voltage","field_name_uk":"Модуль 1 · Напруга","group_name":"Battery 1","group_name_uk":"Батарейний модуль 1","registers_json":"[10040]","value_decimal":None,"value_text":None,"coverage_state":"missing","missing_reason":"extended_battery_unavailable","missing_reason_uk":"Розширений батарейний протокол недоступний"}],
                "missing_reasons":{"extended_battery_unavailable":1}})
        elif path == "/api/v1/parallel/wide-review":
            uid="v100p_"+"a"*32+"_04"
            cycle=args.get("cycle",[None])[0]
            if cycle is not None and cycle!=uid:
                self.reply({"state":"PARTIAL","reason":"archive_cycle_not_found_or_incomplete","cycle":cycle})
                return
            row={"signal":"load_power","start_address":653,"at":MEASURED,
                 "raw_words":[0],"decoded":"0","stored":"0","unit":"W",
                 "stored_quality":"good","stored_source":"rakurs_verified_decoder",
                 "mapping_revision":"a"*64,"paired_projection":"0",
                 "projection_state":"PASS","state":"PASS","reason":"exact_raw_decode_db_match"}
            self.reply({"state":"PARTIAL","scope":"exact_completed_wide_cycle_enabled_bindings",
                        "cycle":uid,"review_mode":"archive" if cycle else "recent",
                        "first_at":MEASURED,"last_at":MEASURED,"covered_bindings":3,
                        "profile_enabled":4,"span_seconds":1.2,"counts":{"PASS":1,"PARTIAL":1,"FAIL":1},
                        "projection_counts":{"PASS":1,"not_projected":2},
                        "frames":[{"slot":1,"frame_id":11,"poll_id":12,"function_code":3,
                                   "start":584,"requested":125,"raw_words":125,"at":MEASURED,
                                   "words":[0]*125}],
                        "fields":[dict(row,slot=1,field="p3_0211"),
                                  dict(row,slot=2,field="p3_0211",stored=None,state="PARTIAL",
                                       paired_projection=None,projection_state="not_projected",
                                       reason="exact_sample_or_evidence_missing"),
                                  dict(row,slot=2,field="p3_0156",stored="1",state="FAIL",
                                       paired_projection=None,projection_state="not_projected",
                                       reason="decoded_field_mismatch")],
                        "outside_cycle":[{"slot":1,"field":"p3_9999"}]})
        elif path == "/api/v1/parallel/raw-latest":
            self.reply({"total":2,"catalog_addresses":1280,"observed_addresses":2,
                        "raw_registers":[{"register_address":672,"function_code":3,"raw_uint16":510,"observed_at_utc":MEASURED},
                                         {"register_address":588,"function_code":3,"raw_uint16":70,"observed_at_utc":MEASURED}]})
        elif path == "/api/v1/parallel/raw":
            self.reply({"total":1,"raw_registers":[{"register_address":672,"function_code":3,"raw_uint16":510}]})
        elif path == "/api/v1/config/manual-poll":
            self.reply({"available":True,"worker_online":False,"job":{"state":"idle"}})
        elif path == "/api/v1/config":
            self.reply({"available":True,"devices":[{"id":i,"device_key":key,"slot_no":i,"display_name":f"Deye №{i}","verified_connection":False,"enabled":False} for i,key in enumerate((D1,D2),1)],"shared_rs485_buses":[],"enabled":False,"interval_seconds":60,"worker_online":False})
        elif path == "/api/v1/devices":
            self.reply({"devices":[{"device_key":D1,"kind":"inverter","model":"Deye 20 kW"}]})
        elif path == "/api/v1/batches":
            self.reply({"batches":[]})
        elif path == "/api/v1/parallel/events":
            self.reply({"events": []})
        elif path == "/api/v1/events":
            if args.get("method")==["keyset-v1"]:
                assert args.get("offset")==["0"]
                if args.get("q")==["%_!"]:
                    base_id=9007199254741100
                    ids=list(range(base_id,base_id-51,-1))
                    if args.get("before_id"):
                        assert args["snapshot"]==[str(base_id)]
                        assert args["before_at"]==["2026-11-24T12:00:00.123456Z"]
                        ids=[i for i in ids if i<int(args["before_id"][0])]
                    selected=ids[:50]
                    items=[{"id":str(i),"observed_at_utc":"2026-11-24T12:00:00.123456Z","severity":"warning","event_code":"FIXTURE","message":"literal %_!","device_key":D1} for i in selected]
                    more=len(ids)>50
                    self.reply({"method":"keyset-v1","snapshot":str(base_id),"events":items,"has_more":more,"next_cursor":{"before_id":str(selected[-1]),"before_at":"2026-11-24T12:00:00.123456Z"} if more else None})
                else:
                    self.reply({"method":"keyset-v1","snapshot":"0","events":[],"has_more":False,"next_cursor":None})
            else:
                self.reply({"events":[]})
        else:
            self.reply({"error": "not implemented by test double"}, 404)


def counters_section(page):
    """The energy section with the «За лічильниками» method selected (power is the default)."""
    section=page.locator(".rakurs-energy-section");section.scroll_into_view_if_needed()
    button=section.get_by_role("button",name="За лічильниками")
    if button.get_attribute("aria-pressed")!="true":
        button.click()
    return section


def open_engineering(page):
    """The collapsed «Інженерний режим» block, opened; counter diagnostics live inside it."""
    eng=page.locator("#rv7-engineering")
    eng.scroll_into_view_if_needed()
    if eng.get_attribute("open") is None:
        eng.locator(":scope > summary").click()
    try:eng.screenshot(path=str(OUT/f"overview_engineering_{page.viewport_size['width']}.png"))
    except Exception:pass
    return eng


def wait_rendered(page):
    # Poll a primitive and dispose the returned JSHandle. Even Locator.wait_for
    # can retain a detached element on some Playwright/Chromium combinations.
    page.wait_for_function("""()=>!!document.querySelector(".rv7 [data-node='pv1']")&&!!document.querySelector(".rv7-echarts[data-engine=echarts]")""",timeout=20000).dispose()
    assert page.evaluate("""()=>echarts.getInstanceByDom(document.querySelector(".rv7-echarts")).getOption().series.some(s=>s.type==='line'&&s.data.some((p,i)=>i>0&&p[1]!=null&&s.data[i-1][1]!=null))"""), "Regular sparse history must retain visible line segments"


def has_real_ssr(page):
    return page.locator('[aria-label="Показники Deye з бази даних"]').count() == 1


def check_pv_topology(browser, base, server):
    """Exercise production profile serialization and real Chromium DOM via local HTTP."""
    import sys
    from unittest.mock import patch
    sys.path.insert(0, str(ROOT / "deploy/rakurs"))
    from standalone import pv_profile as pv

    raw = json.loads((ROOT / "deploy/rakurs/standalone/pv_topology.example.json").read_text(encoding="utf-8"))
    # The production loader requires a root-owned file. Mock only the file
    # loading boundary; do not reimplement topology calculations in the fixture.
    with patch.object(pv, "load", return_value=None), patch.object(pv, "load_scenario", return_value=None):
        with patch.object(pv, "load_topology", return_value=pv.validate_topology(raw)):
            configured = pv.public_profile()
        with patch.object(pv, "load_topology", return_value=None):
            missing = pv.public_profile()
        with patch.object(pv, "load_topology", side_effect=ValueError("invalid fixture")):
            invalid = pv.public_profile()
    expected_ids = ["d1-mppt1-s1", "d1-mppt2-s1", "d2-mppt1-s1", "d2-mppt1-s2"]
    for width, height in [(390, 844), (1440, 900)]:
        for theme in ("light", "dark"):
            context = browser.new_context(viewport={"width": width, "height": height},
                                          locale="uk-UA", reduced_motion="reduce", service_workers="block",
                                          has_touch=width==390, is_mobile=width==390)
            context.add_init_script(script=f"localStorage.setItem('rakurs_theme','{theme}')")
            page = context.new_page()
            errors = []
            page.on("pageerror", lambda error: errors.append(str(error)))
            try:
                for label, status, payload in [
                    ("configured", 200, configured),
                    ("missing", 200, missing),
                    ("invalid", 200, invalid),
                    ("unavailable", 503, {"error": "TEST_UNAVAILABLE"}),
                    ("restored", 200, configured),
                ]:
                    server.pv_profile_override = (status, payload)
                    check_mppt = width==1440 and theme=="light" and label=="configured"
                    if check_mppt:
                        mppt_responses=[]
                        page.on("response",lambda response: mppt_responses.append(response))
                    with page.expect_response(lambda r: urlsplit(r.url).path == "/api/v1/weather/pv-profile") as event:
                        page.goto(base + "/#/pv", wait_until="load") if label == "configured" else page.reload(wait_until="load")
                    response = event.value
                    assert response.status == status, (label, response.status)
                    assert response.json() == payload, label
                    page.locator(".product-poa-history").wait_for(state="attached")
                    topology = page.locator(".pv-topology")
                    if label in ("configured", "restored"):
                        topology.wait_for(state="visible")
                        assert topology.count() == 1
                        assert topology.locator("[data-pv-string]").evaluate_all(
                            "els=>els.map(el=>el.dataset.pvString)") == expected_ids
                        assert topology.locator(".product-phase-card").count() == 2
                        content = topology.inner_text().replace(",", ".")
                        # Production pretty() uses minimumFractionDigits=0.
                        # Compare numeric text in its own semantic card, not a
                        # fixed-width string or an unrelated card's capacity.
                        cards = topology.locator(".product-phase-card")
                        for slot, capacity, panels in [(1, 10.56, 16), (2, 13.2, 20)]:
                            card = cards.filter(has=page.get_by_role("heading", name=f"Deye №{slot} · {'MASTER' if slot == 1 else 'SLAVE'}", exact=True))
                            assert card.count() == 1
                            passport = card.locator("p").first.inner_text()
                            shown_panels, shown_capacity, _ = passport.split(" · ")
                            assert shown_panels == f"{panels} панелей"
                            assert float(shown_capacity.split()[0].replace(",", ".")) == capacity
                        for label_text, capacity in [("Встановлена DC потужність", 23.76),
                                                     ("Геометричний масив 1", 18.48),
                                                     ("Геометричний масив 2", 5.28)]:
                            tile = topology.locator(".weather-stat").filter(
                                has=page.get_by_text(label_text, exact=True))
                            assert tile.count() == 1, label_text
                            assert float(tile.locator("strong").inner_text().split()[0].replace(",", ".")) == capacity
                        for value in ("Не підключено (штатний стан)",
                                      "Струм MPPT сумарний", "гіпотеза V151.1"):
                            assert value in content, (width, theme, value)
                        assert topology.locator("[data-pv-string]").count() == 4
                        assert topology.locator("[data-pv-tracker]").count()==4
                        assert topology.locator(".pv-module-icon").count()==36
                        history=page.locator("[data-mppt-history=true]")
                        history.locator("[data-mppt-history-metric=power]").wait_for(state="visible")
                        assert history.locator("[data-mppt-history-metric]").count()==3
                        assert history.locator("[data-mppt-history-tracker]").evaluate_all("els=>els.map(e=>e.dataset.mpptHistoryTracker)")==["1-1","1-2","2-1"]
                        assert "Вимірювання" in history.locator("[data-mppt-history-cursor]").inner_text()
                        if check_mppt:
                            from manual_rakurs_v173_mppt import actions as mppt_actions
                            assert not any(urlsplit(r.url).path=="/api/v1/parallel/mppt-yield" for r in mppt_responses)
                            box=history.locator(".mppt-yield")
                            box.locator("summary").click()
                            with page.expect_response(lambda r:urlsplit(r.url).path=="/api/v1/parallel/mppt-yield") as y:
                                box.get_by_role("button",name="Розрахувати виробіток MPPT").click()
                            assert y.value.ok
                            tiles=box.locator("[data-mppt-yield]")
                            tiles.last.wait_for(state="visible")
                            assert tiles.count()==3
                            assert tiles.evaluate_all("els=>els.map(e=>e.dataset.mpptYield)")==["1-1","1-2","2-1"]
                            assert tiles.nth(1).get_attribute("data-energy")=="0"
                            assert tiles.nth(2).get_attribute("data-energy") is None
                            assert tiles.nth(2).get_attribute("data-state")=="missing"
                            assert box.locator("[data-mppt-yield-comparison]").count()==2
                            box.locator("summary").click()
                            print("RAKURS_V166_MPPT_YIELD_LAZY=PASS")
                            mppt_actions(page,"pv",mppt_responses,print)
                            assert page.locator(".product-mppt .solar-tracker-row[data-state=recorded]").count()==3
                            assert "999 В" not in page.locator(".product-mppt").inner_text()
                            page.locator(".solar-tabs").get_by_role("button",name="Огляд",exact=True).click()
                        assert history.get_by_role("button",name="CSV · завантажені дані графіка").count()==3
                        assert topology.locator("[data-pv-tracker][data-connected=false]").count()==1
                        assert all(x["telemetry_scope"] == "mppt_aggregate"
                                   for x in payload["topology"]["physical_strings"])
                        assert page.locator(".product-poa-history").get_by_text(
                            "Геометричні масиви 1/2 не є Deye №1/2.", exact=False).count() == 1
                        assert page.evaluate("document.documentElement.scrollWidth<=window.innerWidth+2")
                    else:
                        assert topology.count() == 0, (label, "stale inventory")
                        assert page.locator("[data-pv-string]").count() == 0
                        assert page.locator(".pv-topology-notice").is_visible()
                        if label == "missing":
                            assert page.get_by_text("Паспорт PV не опубліковано", exact=True).is_visible()
                        else:
                            assert page.get_by_text("Паспорт PV недоступний", exact=True).is_visible()
                    assert not errors, (label, width, theme, errors)
                server.pv_profile_override=(200,configured)
                def with_mppt(route):
                    response=route.fetch()
                    data=response.json()
                    stamp=datetime.now(timezone.utc).isoformat().replace("+00:00","Z")
                    assert parse_qs(urlsplit(route.request.url).query).get("mppt")==["1"]
                    assert parse_qs(urlsplit(route.request.url).query).get("generator")==["1"]
                    for d in data["devices"]:
                        slot=int(d["slot_no"])
                        d["values"]["generator_power"]=dict(reading(1.5 if slot==1 else 0,"кВт",stamp),quality="good",ingest_source="rakurs_verified_decoder",register_verified=True)
                        for n in (1,2):
                            power={(1,1):1.25,(1,2):0.75,(2,1):2.5,(2,2):0}[(slot,n)]
                            for field,value,unit in (("power",power,"кВт"),("voltage",320 if power else 0,"В"),("current",4 if power else 0,"А")):
                                d["values"][f"pv{n}_{field}"]=dict(reading(value,unit,stamp),quality="good",ingest_source="rakurs_verified_decoder",register_verified=True)
                    route.fulfill(response=response,json=data)
                page.route("**/api/v1/parallel/snapshot?*",with_mppt)
                page.goto(base+"/",wait_until="load")
                diagram=page.locator(".rv7-mobile" if width<600 else ".rv7-desktop")
                diagram.locator("[data-pv-tracker]").first.wait_for(state="visible")
                assert diagram.locator("[data-pv-tracker]").count()==3
                assert diagram.locator("[data-tracker-branch]").count()==3
                assert diagram.locator("[data-tracker-branch][data-connected=false]").count()==0
                assert diagram.locator("[data-pv-module]").count()==36
                assert diagram.locator("[data-tracker-branch] [data-flow-kw]").count()==3
                paths=diagram.locator("[data-tracker-branch] [data-flow-kw]").evaluate_all("els=>els.map(el=>el.getAttribute('d'))")
                assert len(set(paths))==3
                assert diagram.locator(".rv7-pv-panels").evaluate_all("els=>els.every(el=>el.getBBox().width>=82)")
                assert diagram.locator("[data-tracker-branch][transform]").count()==0
                for branch,expected in [("1-1","1.25"),("1-2","0.75"),("2-1","2.5")]:
                    assert diagram.locator(f'[data-tracker-branch="{branch}"] [data-flow-kw]').get_attribute("data-flow-kw")==expected
                assert diagram.locator('[data-tracker-branch="2-2"]').count()==0
                assert diagram.locator("[data-node=generator]").count()==1
                assert diagram.locator("[data-flow=generator]").count()==1
                assert diagram.locator("[data-flow=generator]").get_attribute("data-flow-kw") is None
                if width==390 and theme=="dark":
                    from manual_rakurs_v173_comparison import tap_nodes
                    tap_nodes(page,lambda k,v:print(k,v))
                diagram.locator("[data-node=generator]").click()
                assert page.locator("[data-generator-detail]").count()==2
                assert "Generator Input" in page.get_by_role("dialog").inner_text()
                assert "1,500 кВт" in page.locator('[data-generator-detail="1"]').inner_text()
                assert "0,000 кВт" in page.locator('[data-generator-detail="2"]').inner_text()
                page.keyboard.press("Escape")
                assert diagram.locator("[data-node=inv1], [data-node=inv2]").count()==2
                assert diagram.locator("[data-node=load], [data-node=battery], [data-node=grid]").count()==3
                diagram.locator("[data-node=pv1]").click()
                assert page.locator("[data-mppt-detail]").count()==2
                assert "320,0 В" in page.locator('[data-mppt-detail="1-1"]').inner_text()
                assert "4,00 А" in page.locator('[data-mppt-detail="1-1"]').inner_text()
                page.keyboard.press("Escape")
                page.get_by_role("button",name="Голограма",exact=True).click()
                assert diagram.locator("[data-pv-tracker]").count()==3
                assert diagram.locator("[data-pv-module]").count()==36
                assert diagram.locator("[data-node=generator]").count()==1
                assert diagram.locator("[data-tracker-branch][transform]").count()==0
                assert len(set(diagram.locator("[data-tracker-branch] [data-flow-kw]").evaluate_all("els=>els.map(el=>el.getAttribute('d'))")))==3
                assert page.evaluate("document.documentElement.scrollWidth<=window.innerWidth+2")
                assert not errors, errors
                print(f"RAKURS_V159_MPPT_DIAGRAM_{width}_{theme}=PASS")
                if width==1440 and theme=="light":
                    page.goto("about:blank")
                    mppt_responses.clear()
                    page.goto(base+"/#/trends",wait_until="load")
                    page.locator(".product-device-comparison .product-echarts").first.wait_for()
                    mppt_actions(page,"trends",mppt_responses,print)
                print(f"RAKURS_V153_2_PV_TOPOLOGY_{width}_{theme}=PASS")
            finally:
                context.close()
                server.pv_profile_override = None


def run():
    global TEMPLATE
    from jinja2 import Environment, FileSystemLoader
    from playwright.sync_api import sync_playwright
    env=Environment(loader=FileSystemLoader(str(TEMPLATES)), autoescape=True)
    TEMPLATE=env.get_template("index.html")
    PAGE_TEMPLATES.update({name:env.get_template(name+".html") for name in ("login","deye_server")})
    server = TestServer()
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    base = "http://127.0.0.1:" + str(server.server_port)

    report = []
    try:
        with sync_playwright() as p:
            browser = p.chromium.launch(
                headless=True, args=["--no-sandbox", "--disable-dev-shm-usage"])
            try:
                server.scenario="inverter-diagnostic"
                ctx=browser.new_context(viewport={"width":1440,"height":900},locale="uk-UA",reduced_motion="reduce")
                try:
                    page=ctx.new_page()
                    page.goto(base+"/#/inverter",wait_until="load")
                    catalog=page.locator(".product-metric-catalog").first
                    serial=catalog.locator("[data-signal-key=inverter_serial] .metric-reading .number")
                    page.locator(".equipment-catalog-details > summary").first.click()
                    serial.wait_for()
                    assert catalog.get_attribute("data-evidence")=="compact"
                    history=page.locator(".product-equipment-history").first
                    assert history.get_attribute("open") is not None
                    page.wait_for_function("document.querySelector('.product-equipment-history')?.dataset.historyState==='available'")
                    assert history.get_attribute("data-history-points")=="3"
                    assert history.get_attribute("data-history-mode")=="latest"
                    assert history.get_by_label("Період обладнання").input_value()=="24"
                    assert "999" not in history.locator(".equipment-history-stats").inner_text()
                    assert history.locator(".equipment-history-stats .product-phase-card").count()==3
                    assert "40 °C" in history.locator(".equipment-history-stats").inner_text()
                    history.locator(".product-echarts").first.scroll_into_view_if_needed()
                    page.wait_for_function("document.querySelector('.product-equipment-history .product-echarts')?.dataset.engine==='echarts'")
                    catalog.locator("[data-signal-key=output_frequency] .equipment-metric-graph").click()
                    page.wait_for_function("document.querySelector('.product-equipment-history')?.dataset.historyKey==='output_frequency'&&document.querySelector('.product-equipment-history')?.dataset.historyState==='available'")
                    assert "50 Гц" in history.locator(".equipment-history-stats").inner_text()
                    page.locator(".equipment-evidence-toggle").first.click()
                    assert catalog.get_attribute("data-evidence")=="full"
                    assert serial.inner_text()=="DEYE-SERIAL-1"
                    assert catalog.locator("[data-signal-key=inverter_mppts] .number").inner_text()=="2"
                    assert catalog.locator("[data-signal-key=inverter_phases] .number").inner_text()=="3"
                    assert catalog.locator("[data-signal-key=inverter_power_rated] .number").inner_text()=="20,000"
                    assert catalog.locator("[data-signal-key=inverter_status] .number").inner_text()=="Код 99"
                    assert catalog.locator("[data-signal-key=inverter_fault] .number").inner_text()=="0x8000000000000001"
                    assert catalog.locator("[data-signal-key=inverter_alarm] .number").inner_text()=="0x00000000"
                    assert catalog.locator("[data-signal-key=inverter_control_fw] .number").inner_text()=="—"
                    assert catalog.locator("[data-signal-key=power_losses] .number").inner_text()=="—"
                    assert catalog.locator("[data-signal-key=total_losses_today] .number").inner_text()=="—"
                    assert page.locator(".inverter-generator-grid [data-generator-key]").count()==4
                    generator=page.locator("[data-gen-history=true]")
                    assert generator.get_attribute("open") is None
                    assert not any(urlsplit(path).path=="/api/v1/parallel/gen-history" for _,path in server.calls)
                    generator.locator("summary").click()
                    inspector=generator.locator(".solar-trackers")
                    inspector.wait_for()
                    assert inspector.locator(".product-phase-card").count()==1
                    page.get_by_label("Показник генератора").select_option("generator_energy_total")
                    page.wait_for_function("document.querySelectorAll('[data-gen-history=true] .solar-trackers .product-phase-card').length===3")
                    # A stale shared date is explicit, not the default of a new local chart.
                    page.evaluate("setRange(Date.parse('2026-11-01T00:00:00Z'),Date.parse('2026-11-02T00:00:00Z'))")
                    # Both inverters are shown on one page: no picker, one block per Deye, the generator once.
                    assert page.locator("#device-context").is_hidden()
                    # The shared date was set after the first render: re-render so both blocks inherit it.
                    with page.expect_response(lambda r:urlsplit(r.url).path=="/api/v1/latest" and parse_qs(urlsplit(r.url).query).get("device")==[D2]):
                        page.locator("#refresh-data").click()
                    page.wait_for_function("document.querySelectorAll('.product-metric-catalog').length===2&&document.querySelectorAll('.product-equipment-history').length===2")
                    assert page.locator(".product-metric-catalog").count()==2
                    assert page.locator("[data-gen-history=true]").count()==1
                    page.locator(".equipment-catalog-details > summary").nth(1).click()
                    page.wait_for_function("document.querySelectorAll('[data-signal-key=inverter_serial] .number')[1]?.textContent==='DEYE-SERIAL-2'")
                    phases=page.locator(".phase-summary")
                    assert phases.count()==2
                    assert phases.nth(0).get_attribute("data-source-slot")=="1" and phases.nth(1).get_attribute("data-source-slot")=="2"
                    history2=page.locator(".product-equipment-history").nth(1)
                    page.wait_for_function("document.querySelectorAll('.product-equipment-history')[1]?.dataset.historyState==='available'")
                    assert history2.get_by_label("Період обладнання").input_value()=="24"
                    assert "45 °C" in history2.locator(".equipment-history-stats").inner_text()
                    with page.expect_response(lambda r:urlsplit(r.url).path=="/api/v1/history/range" and parse_qs(urlsplit(r.url).query).get("device")==[D2]):
                        history2.get_by_label("Період обладнання").select_option("custom")
                    page.wait_for_function("document.querySelectorAll('.product-equipment-history')[1]?.dataset.historyState==='empty'")
                    assert history2.get_attribute("data-history-points")=="0"
                    history2.get_by_role("button",name="Останні 24 години",exact=True).click()
                    page.wait_for_function("document.querySelectorAll('.product-equipment-history')[1]?.dataset.historyState==='available'")
                    page.locator(".equipment-catalog-details > summary").first.click()
                    page.get_by_label("Доступність параметрів інвертора").first.select_option("excluded")
                    assert catalog.locator("[data-signal-key=power_losses]").is_visible()
                    assert not catalog.locator("[data-signal-key=inverter_serial]").is_visible()
                    page.get_by_label("Доступність параметрів інвертора").first.select_option("")
                    diagnostics=page.locator(".device-diagnostics").first
                    diagnostics.locator("summary").click()
                    assert diagnostics.locator("[data-diagnostic-key=p3_0010] .number").inner_text()=="20,000 кВт"
                    assert diagnostics.locator("[data-diagnostic-key=p3_0152] .number").inner_text()=="0x8000000000000001"
                    diagnostics.locator("summary").click()
                    page.locator(".equipment-catalog-details > summary").first.click()
                    print("RAKURS_EQUIPMENT_ROLLING_SHARED_HISTORY_AND_LAZY_DETAILS=PASS")
                    for width,height in [(1440,900),(390,844)]:
                        page.set_viewport_size({"width":width,"height":height})
                        for theme in ("light","dark"):
                            if page.locator("body").get_attribute("data-theme")!=theme:page.locator("#theme-toggle").click()
                            assert page.evaluate("document.documentElement.scrollWidth<=innerWidth+2"),(width,theme)
                            page.screenshot(path=str(OUT/f"inverter_diagnostic_{width}_{theme}.png"),full_page=True)
                    # A12: on a low desktop window every sidebar item stays reachable by scrolling the sidebar itself.
                    page.set_viewport_size({"width":1366,"height":480})
                    sidebar_state=page.evaluate("""()=>{const s=document.querySelector('.sidebar');
                        const links=[...s.querySelectorAll('a[href^="#/"]')];
                        const out=[];
                        for(const a of links){a.scrollIntoView({block:'nearest'});const r=a.getBoundingClientRect();
                            out.push(r.height>0&&r.top>=-1&&r.bottom<=innerHeight+1);}
                        return {overflow:getComputedStyle(s).overflowY,links:out.length,reachable:out.every(Boolean),
                            page_scrolls:document.documentElement.scrollWidth<=innerWidth+2};}""")
                    assert sidebar_state["overflow"] in ("auto","scroll") and sidebar_state["links"]>=5 and sidebar_state["reachable"] and sidebar_state["page_scrolls"],sidebar_state
                    page.set_viewport_size({"width":1440,"height":900})
                    print("RAKURS_AUDIT_A12_LOW_WINDOW_SIDEBAR=PASS")
                    assert not any(method=="POST" for method,path in server.calls)
                    print("RAKURS_INVERTER_DIAGNOSTIC_CATALOG_AND_SLOT=PASS")
                finally:
                    ctx.close()
                    server.scenario="normal"
                # Verify actual visibility before JavaScript and while the API is delayed.
                for width,height in [(390,844),(1440,900)]:
                    server.scenario = "normal"
                    nojs = browser.new_context(viewport={"width":width,"height":height},java_script_enabled=False)
                    page = nojs.new_page()
                    page.goto(base+"/",wait_until="load")
                    assert has_real_ssr(page)
                    assert not page.locator(".rakurs-server-fallback").is_visible()
                    assert page.locator(".rakurs-startup").is_visible()
                    assert page.locator('.rakurs-startup a[href="/deye"]').is_visible()
                    nojs.close()
                    ctx=browser.new_context(viewport={"width":width,"height":height})
                    page=ctx.new_page()
                    for attempt in range(2):
                        server.startup_gate.clear()
                        try:
                            if attempt==0: page.goto(base+"/",wait_until="domcontentloaded")
                            else: page.reload(wait_until="domcontentloaded")
                            assert page.locator(".rakurs-startup").is_visible()
                            assert not page.locator(".rakurs-server-fallback").is_visible()
                            assert page.locator(".rakurs-server-fallback .card:visible").count()==0
                            page.screenshot(path=str(OUT/f"startup_{width}_{attempt}.png"))
                        finally:
                            server.startup_gate.set()
                        wait_rendered(page)
                        assert page.locator(".rakurs-startup").count()==0
                        assert not has_real_ssr(page)
                    ctx.close()
                print("RAKURS_STARTUP_NO_LEGACY_CARD_FLASH=PASS")
                # A paired RTU batch can be rejected while the historical
                # common archive remains available. Missing live values must
                # not disable the range selector or substitute independent data.
                server.scenario="normal"
                isolated=browser.new_context(viewport={"width":1440,"height":900},service_workers="block")
                try:
                    page=isolated.new_page()
                    def missing_live_core(route):
                        response=route.fetch()
                        data=response.json()
                        data["paired_snapshot"]={"state":"unavailable","reason":"incomplete_batch","core_state":"unavailable"}
                        for device in data["devices"]:
                            for key in ("pv_power","load_power","grid_power","battery_power","battery_soc"):
                                device.get("values",{}).pop(key,None)
                        route.fulfill(response=response,json=data)
                    page.route("**/api/v1/parallel/snapshot?*",missing_live_core)
                    before=len(server.calls)
                    page.goto(base+"/",wait_until="load")
                    page.locator(".rv7-echarts[data-engine=echarts]").wait_for(timeout=20000)
                    assert "Немає даних" in page.locator(".rv7-top").text_content()
                    assert page.locator(".rv7-custom-period").count()==1
                    assert page.locator(".rv7-history-error").inner_text()==""
                    calls=[parse_qs(urlsplit(path).query) for _,path in server.calls[before:] if urlsplit(path).path=="/api/v1/history/range"]
                    assert any(q.get("method")==["aligned-v1"] for q in calls),calls
                    assert page.locator(".rv7-echarts").evaluate("""el=>{const lines=echarts.getInstanceByDom(el).getOption().series.filter(s=>['pv1','pv2','load','battery','grid','soc'].includes(s.id));return lines.length===6&&lines.every(s=>s.data.length>0&&s.data.map(p=>p[0]).join(',')===lines[0].data.map(p=>p[0]).join(','));}""")
                    print("RAKURS_V173_MISSING_LIVE_CORE_HISTORY_AVAILABLE=PASS")
                finally:
                    isolated.close()
                gen_context=browser.new_context(viewport={"width":1440,"height":900})
                try:
                    server.scenario="gen-history"
                    gen_page=gen_context.new_page();gen_page.goto(base+"/",wait_until="load")
                    gen_page.locator(".rv7-echarts[data-engine=echarts]").wait_for(timeout=20000)
                    # A 24 h window is read on the one-minute grid and the page says which grid it shows.
                    gen_page.wait_for_function("()=>document.querySelector('.rv7-note')?.dataset.historyGrid==='utc1'",timeout=20000)
                    assert "крок 1 хв" in gen_page.locator(".rv7-note").inner_text()
                    assert gen_page.locator(".rv7-series-button[data-series=generator]").get_attribute("aria-pressed")=="true"
                    assert gen_page.locator(".rv7-echarts").evaluate("""el=>{const lines=echarts.getInstanceByDom(el).getOption().series;const gen=lines.find(s=>s.id===\'generator\'),pv=lines.find(s=>s.id===\'pv1\');return gen&&gen.data.map(p=>p[0]).join(\',\')===pv.data.map(p=>p[0]).join(\',\')&&gen.data.some(p=>p[1]===0)&&gen.data.some(p=>p[1]===-1.5);}""")
                    balance=gen_page.locator(".overview-site-balance")
                    balance.scroll_into_view_if_needed()
                    balance.get_by_text("Межа готового архіву:",exact=False).wait_for(timeout=20000)
                    assert "91,67%" in balance.inner_text()
                    gen_page.wait_for_function("document.querySelectorAll('.rv7-balance-card .overview-methods-row .overview-methods-tile').length===3",timeout=20000)
                    card=gen_page.locator(".rv7-balance-card")
                    assert card.locator(".overview-methods-tile[data-method=power] strong").inner_text().endswith("%")
                    assert card.locator(".rv7-card-title").inner_text()=="Баланс енергосистеми"
                    assert card.get_by_role("button",name="Зараз").get_attribute("aria-pressed")=="true"
                    assert card.locator(".rv7-balance-day").is_hidden() and card.locator(".rv7-frame-balance").is_visible()
                    card.get_by_role("button",name="За добу").click()
                    card.locator(".rv7-balance-day .rv7-frame-group").first.wait_for(timeout=20000)
                    assert card.locator(".rv7-balance-day .rv7-frame-group").count()==2
                    assert card.locator(".rv7-frame-balance").is_hidden()
                    assert "Нев’язка" in card.locator(".rv7-balance-day").inner_text()
                    card.get_by_role("button",name="Зараз").click()
                    assert card.locator(".rv7-frame-balance").is_visible()
                    assert card.locator(".rv7-balance-method").get_attribute("open") is None
                    assert gen_page.locator(".rv7-balance-row > .rv7-autonomy").count()==1
                    boundary=balance.get_by_text("Межа готового архіву:",exact=False)
                    assert "447387" not in boundary.inner_text()
                    assert "447387" in boundary.get_attribute("title")
                    # One section, two methods: power is the default, the counters profile is one click away.
                    energy=gen_page.locator(".rakurs-energy-section")
                    assert energy.get_by_role("button",name="За потужністю").get_attribute("aria-pressed")=="true"
                    # The selected method must look selected: different background from the idle one.
                    chip=lambda name:energy.get_by_role("button",name=name).evaluate("el=>getComputedStyle(el).backgroundColor")
                    assert chip("За потужністю")!=chip("За лічильниками"),"selected energy method is not visually distinct"
                    assert balance.is_visible() and energy.locator(".rakurs-energy-body").first.is_hidden()
                    energy.get_by_role("button",name="За лічильниками").click()
                    assert balance.is_hidden() and energy.get_by_role("button",name="За лічильниками").get_attribute("aria-pressed")=="true"
                    profile=gen_page.locator(".rakurs-energy-section .product-energy-profile[data-engine=echarts]")
                    profile.wait_for(timeout=20000)
                    assert profile.get_attribute("data-energy-interval")=="1", profile.get_attribute("data-energy-interval")
                    # Manual selection of the missing interval must not borrow energy.
                    profile.evaluate("(el)=>el.selectEnergyInterval(2)")
                    assert gen_page.locator(".rv7-energy-range-info").is_visible()
                    selected=gen_page.locator(".rakurs-energy-selected")
                    assert selected.locator("strong").first.inner_text().startswith("02:00–03:00")
                    control=gen_page.locator(".overview-counter-control")
                    assert control.is_visible(), "counter shares are shown directly under the «За лічильниками» method"
                    # The counters table, data quality and hour boundaries moved into the collapsed engineering block.
                    assert gen_page.locator(".rakurs-energy-section .rakurs-energy-table").count()==0
                    assert gen_page.locator("#rv7-engineering").get_attribute("open") is None
                    eng=open_engineering(gen_page)
                    table_details=eng.locator(".rakurs-energy-table")
                    table_details.locator("summary").click()
                    table=table_details.locator(".rakurs-energy-records table")
                    assert table.locator("thead tr").count()==2
                    assert table.locator("tfoot tr").count()==1
                    assert table.locator("thead tr").first.inner_text().count("Надходження")==1
                    table.locator("tbody tr").nth(1).get_by_role("button").click()
                    assert profile.get_attribute("data-energy-interval")=="1"
                    assert table.locator("tbody tr").nth(1).get_attribute("data-selected")=="true"
                    table_details.locator("summary").click()
                    profile.evaluate("(el)=>el.selectEnergyInterval(2)")
                    assert selected.locator(".rakurs-energy-value strong").all_text_contents()==["—"]*6
                    # Back to the default method: the power balance is visible again and the counters pane is hidden.
                    energy.get_by_role("button",name="За потужністю").click()
                    assert balance.is_visible() and energy.locator(".rakurs-energy-body").first.is_hidden()
                    assert balance.get_by_role("heading",name="Енергобаланс · за потужністю",exact=True).count()==1
                    assert balance.locator(".overview-v2-total").count()==2
                    assert balance.locator(".overview-v2-row .overview-energy-share-percent").count()==8
                    assert balance.locator(".overview-v2-coverage-title strong").text_content()=="91,67%"
                    assert balance.locator(".overview-v2-coverage-legend [data-segment=full]").inner_text().startswith("Є дані")
                    assert balance.locator(".overview-v2-coverage-legend [data-segment=partial]").count()==0
                    hourly=balance.locator(".overview-hourly-profile")
                    hourly.wait_for(state="attached",timeout=15000)
                    balance.page.wait_for_function("()=>document.querySelector('.overview-hourly-profile .overview-hourly-plot')||/недоступний/.test(document.querySelector('.overview-hourly-profile')?.textContent||'')",timeout=20000)
                    print("RAKURS_OVERVIEW_HOURLY_PROFILE_STATE="+("plot" if hourly.locator(".overview-hourly-plot").count() else "unavailable"))
                    assert hourly.locator(".overview-hourly-plot").count()==1,hourly.inner_text()
                    assert hourly.locator(".overview-hourly-col").count()>=23
                    assert hourly.locator(".overview-hourly-col[data-state]").count()>=1
                    assert hourly.locator(".overview-hourly-legend i[data-series=pv]").count()==1
                    hourly.screenshot(path=str(OUT/"overview_hourly_profile.png"))
                    forecast=balance.page.locator(".overview-forecast-plot")
                    if forecast.count() and forecast.first.is_visible():
                        forecast.first.scroll_into_view_if_needed();balance.page.wait_for_timeout(500)
                        forecast.first.screenshot(path=str(OUT/"overview_forecast_plot.png"))
                    method=balance.locator("details.overview-energy-method-note")
                    assert method.get_attribute("open") is None
                    method.locator("summary").click()
                    assert "Фізичну межу і знак CT ще не підтверджено" in method.inner_text()
                    method.locator("summary").click()
                    assert "11 із 12 год" in balance.inner_text()
                    assert "Генератор" in balance.inner_text() and "1,000 кВт·год" in balance.inner_text()
                    # Confirm supported GEN V1 and an actual V2 archive transition.
                    server.utc_history_grid=True
                    gen_page.goto(base+"/#/trends",wait_until="load")
                    trend=gen_page.locator(".full-trends")
                    gen=trend.locator(".trend-generator .product-echarts[data-engine=echarts]")
                    gen.wait_for(timeout=25000)
                    assert gen.evaluate("""g=>{const d=g.chartInstance().getOption().series.find(s=>s.id==='line-0').data;return d.some(p=>p[1]===0)&&d.some(p=>p[1]===-1.5);}""")
                    trend.get_by_label("Джерело історії потужності").select_option("native_branch_sum")
                    trend.get_by_role("button",name="CSV потужностей V2",exact=True).wait_for()
                    gen_page.wait_for_function("""()=>[...document.querySelectorAll('.full-trends button')].some(b=>b.textContent==='CSV потужностей V2'&&!b.disabled)""",timeout=25000)
                    bounds=gen_page.evaluate("RakursProductCharts.getRange()")
                    solar=trend.locator(".trend-solar")
                    solar.get_by_role("button",name="Відкрити в архіві",exact=True).click()
                    wb=gen_page.locator(".archive-workbench")
                    wb.locator(".period-reading").wait_for(timeout=25000)
                    query=parse_qs(urlsplit(gen_page.url).fragment.split("?",1)[1])
                    assert query["mode"]==["system"] and query["scope"]==["native_branch_sum"]
                    assert int(datetime.fromisoformat(query["a"][0].replace("Z","+00:00")).timestamp()*1000)==bounds["start"]
                    assert int(datetime.fromisoformat(query["b"][0].replace("Z","+00:00")).timestamp()*1000)==bounds["end"]
                    assert wb.get_by_label("Джерело системних інтервалів").input_value()=="native_branch_sum"
                    assert wb.get_by_role("button",name="Інженерний CSV",exact=True).count()==0
                    print("RAKURS_V166_GEN_AND_V2_ARCHIVE_NAVIGATION=PASS")
                finally:
                    server.utc_history_grid=False
                    server.scenario="normal"
                    gen_context.close()
                check_pv_topology(browser, base, server)
                pwa=browser.new_context(viewport={"width":390,"height":844})
                page=pwa.new_page();page.goto(base+"/",wait_until="load");wait_rendered(page)
                page.wait_for_function("navigator.serviceWorker.controller !== null",timeout=15000)
                assert page.locator('link[rel="manifest"]').get_attribute("href")=="/static/rakurs.webmanifest"
                assert page.evaluate("async()=>await caches.keys()")==[]
                server.scenario="offline-nav"
                try:
                    page.goto(base+"/",wait_until="load")
                    assert "Показники не завантажено" in page.locator("body").inner_text()
                    assert "5,100 кВт" not in page.locator("body").inner_text()
                finally:
                    server.scenario="normal"
                    pwa.close()
                print("RAKURS_PWA_NETWORK_ONLY_OFFLINE_NO_TELEMETRY_CACHE=PASS")
                detail=browser.new_context(viewport={"width":1366,"height":768})
                try:
                    server.scenario="normal"
                    page=detail.new_page()
                    page.goto(base+"/",wait_until="load")
                    wait_rendered(page)
                    server.scenario="paired-detail"
                    page.locator(".rv7-custom-period summary").click()
                    period=page.locator(".rv7-custom-period .settings-fields")
                    period.locator("input[type=datetime-local]").first.fill("2026-11-25T02:10")
                    period.locator("input[type=datetime-local]").last.fill("2026-11-25T02:15")
                    period.get_by_role("button",name="Застосувати період").click()
                    page.wait_for_function("""()=>document.querySelector(".rv7-note")?.dataset.historyMode==="physical_batch_v1"&&document.querySelector(".rv7-echarts[data-engine=echarts]")""",timeout=20000)
                    assert "Неповних пакетів: 1" in page.locator(".rv7-history-error").inner_text()
                    assert page.locator(".rv7-echarts").evaluate("""el=>{const o=echarts.getInstanceByDom(el).getOption();const lines=o.series.filter(s=>['pv1','pv2','load','battery','grid','soc'].includes(s.id));return lines.length===6&&lines.every(s=>s.data.length===3&&s.data[1][1]===null)&&lines.every(s=>s.data.map(p=>p[0]).join(',')===lines[0].data.map(p=>p[0]).join(','));}""")
                    assert page.locator(".rv7-echarts").evaluate("""el=>{const lines=echarts.getInstanceByDom(el).getOption().series;const gen=lines.find(s=>s.id===\'generator\'),pv=lines.find(s=>s.id===\'pv1\');return gen&&gen.data.map(p=>p[0]).join(\',\')===pv.data.map(p=>p[0]).join(\',\')&&gen.data[0][1]===1.234&&gen.data[1][1]===null&&gen.data[2][1]===null;}""")
                    print("RAKURS_V100_9A_PHYSICAL_BATCH_CHART_AXIS=PASS")
                    # A physically empty short interval must not silently
                    # become an interval average or independent device history.
                    server.scenario="normal"
                    before_empty=len(server.calls)
                    page.locator(".rv7-custom-period").evaluate("(el)=>{el.open=true}")
                    period=page.locator(".rv7-custom-period .settings-fields")
                    # The previous step leaves its last paired point (02:10:21) as the
                    # cursor; pick a window that cannot contain it so the cursor is
                    # dropped and only the empty-period message remains.
                    period.locator("input[type=datetime-local]").first.fill("2026-11-25T02:00")
                    period.locator("input[type=datetime-local]").last.fill("2026-11-25T02:05")
                    period.get_by_role("button",name="Застосувати період").click()
                    page.wait_for_function("""()=>document.querySelector(".rv7-note")?.dataset.historyMode==="physical_batch_v1"&&document.querySelector(".rv7-chart-status")?.textContent.includes("За цей період немає архівних вимірювань")""",timeout=20000)
                    detail_requests=[parse_qs(urlsplit(p).query) for _,p in server.calls[before_empty:] if urlsplit(p).path=="/api/v1/history/range"]
                    assert any(q.get("method")==["paired-v1"] for q in detail_requests),detail_requests
                    assert not any(q.get("method")==["aligned-v1"] or q.get("device") for q in detail_requests),detail_requests
                    print("RAKURS_V133_EMPTY_PAIRED_WINDOW_NO_FALLBACK=PASS")
                finally:
                    server.scenario="normal"
                    detail.close()
                # The cache path must retain the exact latest timestamp and
                # 24-hour duration even when neither bound is on the UTC grid.
                server.utc_history_grid=True
                server.calls=[]
                cached=browser.new_context(viewport={"width":1366,"height":768})
                try:
                    page=cached.new_page()
                    page.add_init_script("""localStorage.setItem(\'rakurs.overview.preferences\',JSON.stringify({series:[\'pv1\',\'pv2\',\'load\',\'soc\'],seriesVersion:2}));""")
                    page.goto(base+"/",wait_until="load")
                    wait_rendered(page)
                    ranges=[parse_qs(urlsplit(path).query) for verb,path in server.calls
                            if urlsplit(path).path=="/api/v1/history/range"]
                    common=[q for q in ranges if q.get("net")==["1"]]
                    # Live one-minute reads cost ~0.4 s per hour against an 8 s server budget:
                    # the 24 h window is requested as contiguous chunks of at most six hours.
                    assert len(common)==4 and all(q["grid"]==["utc1"] for q in common),common
                    spans=sorted((q["start"][0],q["end"][0]) for q in common)
                    assert spans[0][0]=="2026-11-24T00:16:18.000Z" and spans[-1][1]=="2026-11-25T00:16:18.000Z",spans
                    assert all(spans[i][1]==spans[i+1][0] for i in range(3)),spans
                    assert all((datetime.fromisoformat(b.replace("Z","+00:00"))-datetime.fromisoformat(a.replace("Z","+00:00"))).total_seconds()<=6*3600+60 for a,b in spans),spans
                    assert page.locator(".rv7-echarts").evaluate("""el=>{const o=echarts.getInstanceByDom(el).getOption(),lines=o.series.filter(s=>['pv1','pv2','load','battery','grid','soc'].includes(s.id)).map(s=>{const t=o.series.find(x=>x.id===s.id+"-tail");return {data:t?s.data.concat(t.data.slice(1)):s.data};});return lines.length===6&&lines.every(s=>s.data.length===1441)&&lines.every(s=>s.data.map(p=>p[0]).join(',')===lines[0].data.map(p=>p[0]).join(','));}""")
                    assert page.evaluate("""()=>JSON.parse(localStorage.getItem(\'rakurs.overview.preferences\')).seriesVersion===4""")
                    assert page.locator(".rv7-series-button[data-series=grid]").get_attribute("aria-pressed")=="true"
                    print("RAKURS_V104_LEGACY_GRID_VISIBILITY_MIGRATION=PASS")
                    print("RAKURS_V103_3_UTC_GRID_EXACT_RANGE=PASS")
                finally:
                    server.utc_history_grid=False
                    cached.close()
                # A failed one-minute request must not leave the overview empty:
                # the page asks for the cached five-minute grid and still draws.
                server.minute_grid_down=True
                server.calls=[]
                fallback=browser.new_context(viewport={"width":1366,"height":768})
                try:
                    page=fallback.new_page()
                    page.add_init_script("""localStorage.setItem(\'rakurs.overview.preferences\',JSON.stringify({series:[\'pv1\',\'pv2\',\'load\',\'soc\'],seriesVersion:2}));""")
                    page.goto(base+"/",wait_until="load")
                    wait_rendered(page)
                    ranges=[parse_qs(urlsplit(path).query) for verb,path in server.calls
                            if urlsplit(path).path=="/api/v1/history/range"]
                    common=[q for q in ranges if q.get("net")==["1"]]
                    # The API wrapper may repeat a failed GET once, so only the order matters:
                    # minute requests first, then exactly one cached five-minute request.
                    grids=[q["grid"] for q in common]
                    assert len(grids)>=2 and grids[-1]==["utc5"] and all(g==["utc1"] for g in grids[:-1]),common
                    # Minute chunks stay inside the window; the cached five-minute request covers all of it.
                    # Chunks are fetched in parallel, so their arrival order is not fixed: compare against the earliest start.
                    assert common[-1]["start"]==min(q["start"] for q in common) and all(q["end"]<=common[-1]["end"] for q in common),common
                    assert page.locator(".rv7-echarts").evaluate("""el=>{const o=echarts.getInstanceByDom(el).getOption(),lines=o.series.filter(s=>['pv1','pv2','load','soc'].includes(s.id));return lines.length>=3&&lines.every(s=>s.data.length>200&&s.data.length<400&&s.data.some(p=>p[1]!==null));}""")
                    assert page.locator(".rv7-grid-warn").is_visible() and "крок 5 хв" in page.locator(".rv7-grid-warn").inner_text()
                    print("RAKURS_OVERVIEW_MINUTE_GRID_FALLBACK_TO_FIVE_MINUTES=PASS")
                finally:
                    server.minute_grid_down=False
                    fallback.close()
                # A three-minute outage on the minute grid is named (caption + band) and the last two minutes are a dashed tail.
                server.minute_gap=True
                gap_context=browser.new_context(viewport={"width":1366,"height":768})
                try:
                    gap_page=gap_context.new_page()
                    gap_page.add_init_script("""localStorage.setItem(\'rakurs.overview.preferences\',JSON.stringify({series:[\'pv1\',\'pv2\',\'load\',\'soc\'],seriesVersion:2}));""")
                    gap_page.goto(base+"/",wait_until="load")
                    wait_rendered(gap_page)
                    gap_page.wait_for_function("()=>document.querySelector('.rv7-echarts')?.dataset.gapCount>='1'",timeout=20000)
                    caption=gap_page.locator(".rv7-gap-note:not(.rv7-grid-warn)")
                    assert caption.is_visible()
                    assert gap_page.locator(".rv7-grid-warn").is_hidden(),"no fallback warning while the minute grid works"
                    text=caption.inner_text()
                    assert "Прогалини зв’язку" in text and re.search(r"\d\d:\d\d–\d\d:\d\d",text),text
                    assert "Пунктир у кінці ліній" in text,text
                    assert gap_page.locator(".rv7-echarts").get_attribute("data-tail-count")!="0"
                    assert gap_page.evaluate("""()=>echarts.getInstanceByDom(document.querySelector(".rv7-echarts")).getOption().series.some(s=>/-tail$/.test(s.id)&&s.lineStyle.type==="dashed"&&s.data.length>1)""")
                    gap_page.wait_for_function("()=>document.querySelector('.rv7-echarts .rv7-gap-pill')",timeout=10000)
                    pill=gap_page.locator(".rv7-echarts .rv7-gap-pill").first
                    assert "обрив зв’язку" in pill.inner_text() and re.search(r"\d\d:\d\d–\d\d:\d\d",pill.inner_text())
                    box,chart_box=pill.bounding_box(),gap_page.locator(".rv7-echarts").bounding_box()
                    assert chart_box["x"]<=box["x"] and box["x"]+box["width"]<=chart_box["x"]+chart_box["width"]+1 and chart_box["y"]<=box["y"]<chart_box["y"]+60,(box,chart_box)
                    gap_page.locator(".rv7-chart-card").screenshot(path=str(OUT/"minute_gap_caption.png"))
                    print("RAKURS_OVERVIEW_SHORT_GAP_CAPTION_AND_PRELIMINARY_TAIL=PASS")
                finally:
                    server.minute_gap=False
                    gap_context.close()
                for width, height, theme in [(360, 780, "light"), (390, 844, "light"),
                                             (412, 915, "dark"), (430, 932, "light"), (768, 1024, "light"),
                                             (1366, 768, "dark"), (1920, 1080, "light")]:
                    server.scenario = "normal"
                    server.calls = []
                    context = browser.new_context(
                        viewport={"width": width, "height": height},
                        color_scheme=theme, locale="uk-UA", reduced_motion="reduce")
                    # The real app deliberately persists its own theme preference.
                    # Color-scheme emulation alone does not activate the dark UI.
                    preferred_device = D2 if width in (390, 430, 1366) else D1
                    context.add_init_script(
                        script=f"localStorage.setItem('rakurs_theme','{theme}');localStorage.setItem('rakurs.selectedDeye','{preferred_device}')")
                    page = context.new_page()
                    page_errors = []
                    page.on("pageerror", lambda error: page_errors.append(str(error)))
                    page.goto(base + "/", wait_until="load")
                    wait_rendered(page)
                    assert page.locator("body").get_attribute("data-theme") == theme
                    css_paths=page.locator('link[rel="stylesheet"]').evaluate_all("els=>els.map(e=>new URL(e.href).pathname)")
                    assert css_paths==["/static/rakurs-overview.bundle.css"],css_paths
                    assert page.evaluate("Array.from(document.styleSheets).filter(s=>s.href&&new URL(s.href).pathname==='/static/rakurs-overview.bundle.css').length")==1
                    legacy_css={"style.css","clarity-ui-20261124.css","events-ui-20261124.css","parallel-twin-20261125.css","rakurs-color-20261125.css","rakurs-mobile-nav-20261126.css","rakurs-v7.css"}
                    requested_css=page.evaluate("performance.getEntriesByType('resource').map(e=>new URL(e.name).pathname.split('/').pop())")
                    assert not legacy_css.intersection(requested_css),requested_css
                    assert not {"rakurs-register-routes.js","rakurs-event-routes.js","rakurs-system-routes.js","rakurs-archive-routes.js","rakurs-equipment-routes.js","rakurs-trend-routes.js","rakurs-parallel-routes.js"}.intersection(requested_css),"Lazy modules must not load on overview"
                    assert not page_errors, page_errors
                    assert "5,100 кВт" in page.locator(
                        ".rv7 [data-node='pv1'] .rv7-node-value").first.text_content()
                    assert "5,432 кВт" in page.locator(
                        ".rv7 [data-node='pv2'] .rv7-node-value").first.text_content()
                    assert not has_real_ssr(page), "Trusted SSR should be replaced only by verified twin response"
                    assert page.locator(".rv7-chart-stat").count() == 6
                    page.locator(".overview-weather").scroll_into_view_if_needed()
                    page.wait_for_selector(".overview-weather[data-state=available]")
                    assert "Погода та сонячна генерація" in page.locator(".overview-weather").inner_text()
                    assert page.locator(".overview-weather-day").count()==2
                    assert page.locator(".overview-weather-metric").count()==12
                    assert page.locator(".overview-forecast-value").count()==6
                    assert page.locator(".overview-weather").evaluate("(el)=>Boolean(document.querySelector(\".v7-host\").compareDocumentPosition(el)&Node.DOCUMENT_POSITION_FOLLOWING)")
                    assert page.locator(".overview-weather-link").get_attribute("href")=="#/pv"
                    assert "40,0 %" in page.locator(".overview-weather").inner_text()
                    assert "NOAA GFS" in page.locator(".overview-weather").inner_text()
                    assert "DC-потенціал" in page.locator(".overview-weather").inner_text()
                    assert page.locator(".overview-section-nav").count()==0 and page.locator(".rv7-workspace-nav").count()==0
                    # Redesign: engineering mode is the last, collapsed block; the header shows data age instead of tabs.
                    assert page.locator("#rv7-engineering").count()==1 and page.locator("#rv7-engineering").get_attribute("open") is None
                    assert page.evaluate("()=>{const e=document.querySelector('#rv7-engineering');const host=e.closest('.overview-engineering-host')||e;let n=host;while(n&&n.parentElement&&n.parentElement.tagName!=='MAIN')n=n.parentElement;return !!n&&!n.nextElementSibling}")
                    assert page.locator(".rv7-tab").count()==0 and page.locator(".rv7-shortcuts").count()==0
                    fresh_text=page.locator(".rv7-freshness").inner_text()
                    assert "оновлено" in fresh_text and "Опитування активне" in fresh_text
                    assert page.locator(".rv7-freshness-state").inner_text() in ("Дані свіжі","Дані застаріли")
                    assert page.locator(".rv7-chart-gear").count()==1
                    page.wait_for_function("document.querySelector('[data-gap-count]')!==null")
                    page.wait_for_function("document.querySelectorAll('.rv7-series-key').length>=2")
                    assert page.locator(".rv7-series-key[data-key=gap]").first.inner_text()=="прогалина зв’язку"
                    assert page.locator(".rv7-series-key[data-key=tail]").first.inner_text()=="попередній хвіст (поточна хвилина)"
                    assert page.locator(".rv7-autonomy-heading strong").inner_text()=="Автономність АКБ"
                    assert page.locator(".overview-weather-day[data-day-role=tomorrow]").count()==1
                    assert page.locator(".overview-forecast-peak").count()==2
                    assert page.locator(".overview-forecast-updated").count()==1
                    assert page.locator(".rv7-autonomy").count()==1
                    assert page.locator(".rv7-board-fullscreen").count()==1
                    if width>=1200 and theme=="light":
                        compare=page.locator(".overview-forecast-comparison")
                        compare.locator("summary").click()
                        assert compare.get_by_label("Доба звірки прогнозу (Київ)",exact=True).count()==1
                        compare.get_by_role("button",name="Порівняти",exact=True).click()
                        compare.locator(".overview-forecast-compare-row").first.wait_for(timeout=15000)
                        assert "PV №1" in compare.inner_text() and "WAPE" in compare.inner_text()
                        compare.locator(".overview-forecast-archive-table tbody tr").first.wait_for(timeout=15000)
                        assert compare.locator(".overview-forecast-archive-table tbody tr").count()==24
                        assert "обрив зв’язку або живлення" in compare.inner_text() and "хмарність 80" in compare.inner_text()
                        assert compare.locator(".settings-field select").input_value()=="3" and "Прогноз, виданий щонайменше за" in compare.inner_text()
                        assert page.locator(".rv7-diagnostic-links a").count()==3 and page.locator(".rv7-diagnostic-links a",has_text="Автономність АКБ").count()==0
                        grid_report=page.locator(".overview-grid-report")
                        grid_report.locator("summary").click()
                        assert grid_report.get_by_label("Доба доступності мережі (Київ)",exact=True).count()==1
                        grid_report.get_by_role("button",name="Перевірити доступність",exact=True).click()
                        grid_report.locator(".overview-grid-stats").wait_for(timeout=15000)
                        assert "Невідомо" in grid_report.inner_text() and "не підтверджений журнал" in grid_report.inner_text()
                        assert grid_report.locator(".overview-grid-stats [data-grid-state]").count()==6
                        bar=grid_report.locator(".overview-grid-distribution")
                        assert bar.count()==1 and "Невідомо" in bar.get_attribute("aria-label")
                        assert bar.locator("span").evaluate_all("els=>els.every(e=>Number(e.style.flexGrow)>0)")
                        link=grid_report.locator("a[data-connection-events]")
                        assert link.count()==1 and link.inner_text()=="Події зв’язку →"
                        assert re.fullmatch(r"#/events\?day=\d{4}-\d{2}-\d{2}&channels=1",link.get_attribute("href")),link.get_attribute("href")
                        grid_report.locator("summary").click()
                        compare.locator("summary").click()

                    assert page.locator(".overview-forecast-value[data-forecast-series=total] strong").first.inner_text()!="—" or page.locator(".overview-forecast-value[data-forecast-series=total] strong").last.inner_text()!="—"
                    startup_paths=[urlsplit(path).path for verb,path in server.calls]
                    assert startup_paths.count("/api/v1/parallel/snapshot")==1,startup_paths
                    assert startup_paths.count("/api/v1/parallel")==1,startup_paths
                    assert "/api/v1/parallel/latest" not in startup_paths,startup_paths
                    assert page.locator(".rv7-echarts").evaluate("""el=>{const o=echarts.getInstanceByDom(el).getOption();return o.grid.length===2&&o.series.filter(s=>s.id.startsWith("cursor-")&&s.markLine.data.length===1).length===2}""")
                    assert page.locator(".rv7-chart-card").bounding_box()["y"] >= page.locator(".rv7-diagram-card").bounding_box()["y"] + page.locator(".rv7-diagram-card").bounding_box()["height"]
                    if width>=1200:
                        diagram=page.locator(".rv7-desktop.rv7-monitor")
                        bounds=diagram.bounding_box()
                        card_bounds=page.locator(".rv7-diagram-card").bounding_box()
                        assert bounds["width"]<=1361,bounds
                        assert bounds["x"]>=card_bounds["x"]-1,(bounds,card_bounds)
                        assert bounds["x"]+bounds["width"]<=card_bounds["x"]+card_bounds["width"]+1,(bounds,card_bounds)
                        assert diagram.evaluate("""el=>{
                            const parent=el.parentElement,style=getComputedStyle(parent);
                            const content=parent.clientWidth-parseFloat(style.paddingLeft)-parseFloat(style.paddingRight);
                            return Math.abs(el.getBoundingClientRect().width-Math.min(1360,content))<=2;
                        }"""),"Diagram must use available content width up to the cap"
                    assert page.locator(".rv7-chart-card").bounding_box()["width"] >= page.locator(".rv7-shell").bounding_box()["width"] - 2
                    assert page.get_by_role("button", name="Останній запис").count() == 1
                    assert page.get_by_label("Кінцева дата архіву").input_value()=="2026-11-25"
                    ranges=[parse_qs(urlsplit(path).query) for verb,path in server.calls if urlsplit(path).path=="/api/v1/history/range"]
                    common=[q for q in ranges if q.get("net")==["1"]]
                    raw=[q for q in ranges if q.get("net")!=["1"]]
                    # The 24 h minute window arrives as contiguous chunks of at most six hours.
                    assert len(common)==4 and all("device" not in q for q in common),common
                    spans=sorted((datetime.fromisoformat(q["start"][0]),datetime.fromisoformat(q["end"][0])) for q in common)
                    assert spans[-1][1]-spans[0][0]==timedelta(hours=24),common
                    assert all(spans[i][1]==spans[i+1][0] for i in range(3)),common
                    assert all(b-a<=timedelta(hours=6,minutes=1) for a,b in spans),common
                    assert any(q["end"]==["2026-11-25T00:16:18.000Z"] for q in common),common
                    assert not raw,raw
                    assert all(q["method"]==["aligned-v1"] for q in common)
                    assert page.locator(".rv7-echarts").evaluate("""el=>{const o=echarts.getInstanceByDom(el).getOption(),lines=o.series.filter(s=>['pv1','pv2','load','battery','grid','soc'].includes(s.id)).map(s=>{const t=o.series.find(x=>x.id===s.id+"-tail");return {data:t?s.data.concat(t.data.slice(1)):s.data};});return lines.length===6&&lines.every(s=>s.data.length===1441)&&lines.every(s=>s.data.map(p=>p[0]).join(',')===lines[0].data.map(p=>p[0]).join(','));}""")
                    assert page.locator(".rv7-echarts").evaluate("""el=>{const s=echarts.getInstanceByDom(el).getOption().series.find(s=>s.id===\'grid\');return s&&[-1.25,0,2.5].every(v=>s.data.some(p=>p[1]===v));}""")
                    assert page.locator(".rv7-series-button[data-series=grid]").get_attribute("aria-pressed")=="true"
                    assert page.locator(".rv7-series-button[data-series=battery]").get_attribute("aria-pressed")=="true"
                    # V157: actual downloaded overview PNG must include a contextual
                    # filename and a rendered header, not just the chart canvas.
                    chartbox=page.locator(".rv7-chart-box")
                    original_height=page.locator(".rv7-echarts").evaluate(
                        "el=>echarts.getInstanceByDom(el).getHeight()*2")
                    chartbox.locator(".rakurs-chart-export summary").click()
                    with page.expect_download() as overview_export:
                        chartbox.get_by_role("button",name="PNG",exact=True).click()
                    exported=overview_export.value
                    assert exported.suggested_filename.startswith("rakurs-overview-")
                    assert "2026-11-24" in exported.suggested_filename
                    import struct
                    png_data=Path(exported.path()).read_bytes()
                    assert png_data[:8]==bytes.fromhex("89504e470d0a1a0a")
                    assert png_data[12:16]==b"IHDR"
                    png_w,png_h=struct.unpack(">II",png_data[16:24])
                    assert png_w>=360 and png_h>=original_height+60
                    assert page.locator(".rv7-chart-stat").filter(has_text="PV · Deye №1").count()==1
                    assert page.locator(".rv7-chart-stat").filter(has_text="PV · Deye №2").count()==1
                    assert "Сонячний масив 1" not in page.locator(".rv7:not(.overview-engineering-host)").inner_text()
                    assert "Сонячний масив 2" not in page.locator(".rv7:not(.overview-engineering-host)").inner_text()
                    print("RAKURS_V158_OVERVIEW_PV_IDENTITY=PASS")
                    print("RAKURS_V157_OVERVIEW_PNG=PASS")
                    print("RAKURS_DAILY_SHARED_AXIS_ALL_SERIES=PASS")
                    assert "5,100 кВт" in page.locator(".rv7-chart-stat").first.text_content()
                    picker = page.get_by_label("Обраний інвертор")
                    assert picker.is_hidden()
                    assert page.locator("#device-context").is_hidden()
                    for phrase in ["сума звітів","парний звіт","без анімації","сума парного пакета","напрямки за звітами"]:
                        assert phrase not in page.locator(".rv7-diagram-card").inner_text().lower(), phrase
                    assert picker.input_value()==preferred_device
                    # The overview must be system-wide regardless of the persisted
                    # preference; all viewport cases above assert the same pair data.
                    assert not any(word in page.locator(".rv7:not(.overview-engineering-host)").inner_text().lower() for word in ["тестові дані", "демонстраційний стан"])
                    if width < 600:
                        assert page.locator("body.rakurs-v7-overview").count() == 1
                        for label in ["Deye №1", "Deye №2"]:
                            assert page.get_by_role("button", name=label, exact=True).is_visible()
                        assert not page.locator(".topbar .mobile-heading-row").is_visible()
                        first_screen = page.evaluate("""() => ({
                          navTop: document.querySelector(".mobile-tabs").getBoundingClientRect().top,
                          chartTop: document.querySelector(".rv7-chart-card").getBoundingClientRect().top,
                          gridBottom: document.querySelector(
                            ".rv7-mobile [data-node='grid']").getBoundingClientRect().bottom,
                          batteryBottom: document.querySelector(
                            ".rv7-mobile [data-node='battery']").getBoundingClientRect().bottom
                        })""")
                        assert max(first_screen["gridBottom"], first_screen["batteryBottom"]) <                             first_screen["navTop"] - 6,                             "V7 critical energy nodes must be fully above the mobile bottom nav: " + str(first_screen)
                        assert first_screen["chartTop"] < first_screen["navTop"], "Chart header must be visible on first mobile viewport: "+str(first_screen)
                    assert not page.locator(".rv7 .rv7-pill.is-live").count()
                    assert "Архів" in page.locator(".rv7-pill").first.inner_text()
                    assert page.locator(".rv7 .rv7-warnings").count() == 0
                    assert "Покази вузла" not in page.locator(".rv7:not(.overview-engineering-host)").inner_text()
                    assert page.evaluate(
                        "document.documentElement.scrollWidth <= window.innerWidth + 2"
                    ), "Live template introduced horizontal page overflow"
                    assert all(method == "GET" for method, _target in server.calls)
                    assert not any(path.startswith("/api/v1/latest") for _verb, path in server.calls), \
                        "V7 must not depend on legacy single-device /latest"
                    png = OUT / f"integrated_{width}_{theme}.png"
                    page.screenshot(path=str(png), full_page=True, animations="disabled")
                    if width < 600:
                        page.locator(".rv7-mobile [data-node='pv2']").click()
                        assert "Deye №2" in page.locator(".rv7-panel").text_content()
                        page.keyboard.press("Escape")
                        assert page.locator(".rv7-panel").count() == 0
                        page.locator("#rv7-engineering > summary").click()
                        # The counter-energy diagnostics live in the same block now; only the inverter table counts here.
                        assert page.locator(".rv7-engineer > :not(.overview-energy-diagnostics) tbody tr").count() == 5
                        assert page.locator(".overview-section-nav").count()==0 and page.locator(".rv7-tabs").count()==0
                        assert page.locator(".rv7-diagram-card").is_visible()
                        page.locator(".rv7-mobile [data-node='inv1']").click()
                        page.locator(".rv7-panel a[href='#/parallel']").click()
                        page.wait_for_function("location.hash === '#/parallel'")
                        page.wait_for_function(
                            "!document.body.classList.contains('rakurs-v7-overview')")
                        page.wait_for_function("document.querySelector('#content')?.textContent.includes('Паралельна система Deye')")
                        page.go_back()
                        wait_rendered(page)
                    report.append({"width": width, "theme": theme, "result": "PASS"})
                    context.close()
                    print("V7_INTEGRATED_TEMPLATE_%s=PASS" % width)

                # Verify actual rendered branches, not only the pure flow model.
                server.scenario="coherent"
                context=browser.new_context(viewport={"width":1440,"height":900},locale="uk-UA",reduced_motion="reduce")
                page=context.new_page();page.goto(base+"/",wait_until="load");wait_rendered(page)
                for node in ("inv1","inv2"):
                    assert page.locator(f".rv7-desktop [data-motion={node}]").count()==0
                    assert not any("AC:" in v for v in page.locator(f".rv7-desktop [data-node={node}] .rv7-monitor-sub").all_text_contents())
                    assert page.locator(f".rv7-desktop [data-flow={node}]").get_attribute("data-flow-kw") is None
                assert page.locator(".rv7-desktop [data-motion=battery][data-direction=forward]").count()==1
                assert page.locator(".rv7-desktop [data-motion=grid]").count()==0
                frame_balance=page.locator(".rv7-frame-balance")
                assert frame_balance.get_attribute("data-state")=="available"
                assert frame_balance.locator(".rv7-frame-value").count()==3
                assert frame_balance.get_attribute("data-review")=="false"
                page.locator(".rv7-desktop.rv7-monitor").screenshot(path=str(OUT/"coherent_inverter_flows.png"))
                context.close();server.scenario="normal"
                print("RAKURS_COHERENT_ARCHIVE_BRANCH_RENDER=PASS")

                # The live overview must consume the server's one-batch estimate,
                # not its independently sampled (deliberately different) values.
                server.scenario="paired-live"
                context=browser.new_context(viewport={"width":1440,"height":900},locale="uk-UA",reduced_motion="reduce")
                page=context.new_page();page.goto(base+"/",wait_until="load")
                page.locator('.rv7-frame-balance[data-state="available"][data-estimated="true"]').wait_for(timeout=20000)
                frame_balance=page.locator(".rv7-frame-balance")
                assert "Потрібна перевірка" in frame_balance.inner_text()
                assert "Узгоджена сума звітів" in frame_balance.locator(".rv7-frame-summary .rv7-frame-note").get_attribute("title")
                assert "Узгоджена сума звітів" not in frame_balance.inner_text()
                assert frame_balance.get_attribute("data-batch-id")=="v100p_"+"a"*32
                assert "1,304 кВт" in frame_balance.inner_text()
                # pretty() uses maximumFractionDigits, not fixed decimals.
                assert "Генератор: 1 кВт" in frame_balance.get_attribute("title")
                for node in ("battery","load","grid"):
                    target=page.locator(f".rv7-desktop [data-node={node}]")
                    assert target.get_attribute("data-report-issue")=="report_only"
                    assert target.locator(".rv7-node-estimate text").count()==0
                    assert "Сума звітів · оцінка" in target.get_attribute("aria-label")
                    assert "Сума звітів · оцінка" in target.locator(":scope > title").all_text_contents()
                    assert target.locator(".rv7-node-conflict").count()==0
                assert page.locator(".rv7-desktop [data-node=load] .rv7-monitor-label").text_content()=="Офіс"
                print("RAKURS_V166_OFFICE_AND_ESTIMATE_INDICATORS=PASS")
                gen=page.locator(".rv7-desktop [data-flow=generator]")
                assert gen.get_attribute("data-flow-kw")=="1"
                assert page.locator(".rv7-desktop [data-motion=generator][data-direction=forward]").count()==1
                assert page.locator(".rv7-desktop [data-node=generator] .rv7-node-value").text_content()=="1,000 кВт"
                assert frame_balance.locator(".rv7-frame-value").count()==3
                assert frame_balance.get_attribute("data-review")=="true"
                assert frame_balance.get_attribute("data-severity")=="danger"
                assert frame_balance.locator(".rv7-frame-group").count()==2
                assert frame_balance.locator(".rv7-frame-part").count()==8
                assert frame_balance.locator(".rv7-frame-residual strong").inner_text().startswith("+") or frame_balance.locator(".rv7-frame-residual strong").inner_text().startswith("-")
                assert page.evaluate("""()=>{const M=RakursV7Model;return M.uiMetric(0,'кВт')==='0,000 кВт'&&M.uiMetric(null,'кВт')==='—'&&M.uiTime('2026-12-14T12:30:15.447387Z')==='14.12.2026 · 14:30:15'&&M.uiBalanceReview({state:'available',incoming:.1,residual:.03},null).severity==='normal'&&M.uiBalanceReview({state:'available',incoming:3,residual:.12},null).severity==='warning'&&M.uiBalanceReview({state:'available',incoming:3,residual:.36},null).severity==='danger';}""")
                assert any(urlsplit(path).path=="/api/v1/parallel/snapshot" and
                           parse_qs(urlsplit(path).query).get("paired")==["1"] for verb,path in server.calls)
                # Verify in-place refresh using the actual route and a shortened
                # route-local timer, without accelerating archive timers.
                live_context=browser.new_context(viewport={"width":1440,"height":900},locale="uk-UA",reduced_motion="reduce")
                live_context.add_init_script("""(()=>{const native=window.setTimeout.bind(window);
                    window.__routeLiveTimers=0;
                    window.setTimeout=(fn,ms,...args)=>{
                        if(fn?.name==='liveTick'&&ms===30000){
                            window.__routeLiveTimers++;
                            return native(fn,500,...args);
                        }
                        return native(fn,ms,...args);
                    };
                })();""")
                # Resolve the initial registration only after a hash navigation.
                # No timer or second metadata read can rescue the first render.
                startup=browser.new_context(viewport={"width":1440,"height":900},locale="uk-UA")
                try:
                    tab=startup.new_page()
                    tab.add_init_script("""(()=>{
                        const read=window.fetch.bind(window);
                        window.fetch=(url,opts)=>{
                            if(url!=="/api/v1/parallel"||window.bootHeld)return read(url,opts);
                            window.bootHeld=true;
                            return new Promise((resolve,reject)=>{
                                window.addEventListener("hashchange",()=>{
                                    window.bootAborted=opts.signal.aborted;
                                    read(url,opts).then(resolve,reject);
                                },{once:true});
                            });
                        };
                    })()""")
                    tab.goto(base+"/",wait_until="load")
                    tab.wait_for_function("()=>window.bootHeld")
                    tab.evaluate("location.hash='#/battery'")
                    tab.locator('.product-battery-estimate[data-batch^="v100p_"]').wait_for(state="attached",timeout=12000)
                    assert tab.evaluate("window.bootAborted===false")
                    print("RAKURS_V166_LOGIN_EARLY_BATTERY=PASS")
                finally:
                    startup.close()
                live_page=live_context.new_page()
                live_page.goto(base+"/#/parallel",wait_until="load")
                live_page.locator(".pair-live-balance").wait_for(timeout=20000)
                live_page.bring_to_front()
                assert live_page.evaluate("typeof window.__routeLiveTimers === 'number' && !document.hidden")
                live_page.wait_for_function("window.__routeLiveTimers > 0",timeout=20000)
                assert "2,874 кВт" in live_page.locator(".pair-shared").filter(has_text="Офіс").inner_text()
                live_page.locator(".pair-field-freshness summary").click()
                live_page.evaluate("""()=>{window.savedComparison=document.querySelector('.pair-comparison');window.savedEvidence=document.querySelector('.pair-field-freshness');}""")
                server.scenario="paired-invalid"
                live_page.wait_for_function("""()=>{const values=[...document.querySelectorAll('.pair-shared > strong')];return values.length===4&&values.every(v=>v.textContent==='—');}""",timeout=20000)
                assert live_page.evaluate("""()=>savedComparison===document.querySelector('.pair-comparison')&&savedEvidence===document.querySelector('.pair-field-freshness')&&savedEvidence.open""")
                server.scenario="paired-live"
                live_page.wait_for_function("""()=>document.querySelector('.pair-live-balance')?.textContent.includes('1,304 кВт')""",timeout=20000)
                server.load_phase_fixture=True
                live_page.goto(base+"/#/load",wait_until="load")
                live_page.wait_for_function("""()=>[...document.querySelectorAll('.product-metric-highlight')].some(el=>el.textContent.includes('2,874 кВт'))""",timeout=20000)
                live_page.locator(".product-metric-catalog").wait_for(timeout=20000)
                live_page.evaluate("""()=>{window.savedCatalog=document.querySelector('.product-metric-catalog');}""")
                shared_row=live_page.locator('.product-metric-catalog [data-signal-key=load_power]')
                assert shared_row.get_attribute("data-source-policy")=="system_pair"
                shared_row.get_by_text("2,874",exact=True).wait_for(timeout=20000)
                # A12: source reconciliation is collapsed under «Звірка джерел».
                live_page.locator(".phase-reconciliation > summary",has_text="Звірка джерел").click()
                local_diag=live_page.locator('.phase-diagnostics[data-phase-residual-state="available"]')
                local_diag.wait_for(timeout=20000)
                office=local_diag.locator('[data-site-metric="office"]')
                assert "L1 1 кВт · L2 0,5 кВт · L3 1,374 кВт" in office.inner_text()
                assert "звіт 1,5 кВт" in local_diag.inner_text()
                canonical=local_diag.locator('[data-phase-branch="1"][data-phase-group="load_consumption"]')
                assert canonical.get_attribute("data-phase-state")=="available"
                assert abs(float(canonical.get_attribute("data-phase-total"))-1.4)<1e-9
                assert "не доказ спільного кадру" in local_diag.inner_text()
                counter_row=live_page.locator('.product-metric-catalog [data-signal-key=load_energy_today]')
                assert counter_row.get_attribute("data-source-policy")=="sum_counters"
                counter_tile=live_page.locator('.product-metric-highlight[data-source-policy="sum_counters"]')
                counter_tile.wait_for(timeout=20000)
                assert "30" in counter_tile.inner_text() and "Deye №1 + №2" in counter_tile.inner_text()
                assert "Приріст лічильників" in counter_tile.inner_text() and "12,6" not in counter_tile.inner_text()
                assert "Лічильники обох Deye" in live_page.locator('.product-metric-catalog [data-signal-key=load_energy_today]').inner_text()
                assert "1 000" not in counter_tile.inner_text() and "12,5" not in counter_tile.inner_text()
                print("RAKURS_AUDIT_A01_LOAD_COUNTERS_SUM=PASS")
                # A12: four KPI, one short quality badge each, voltage shown against 230 V.
                kpi=live_page.locator(".product-metric-summary .product-metric-highlight")
                kpi_keys=live_page.evaluate("""()=>[...document.querySelectorAll('.product-metric-catalog [data-signal-key]')].map(x=>x.dataset.signalKey)""")
                expected_kpi=[k for k in ("load_power","load_energy_today","load_frequency","load_energy_total") if k in kpi_keys]
                assert kpi.count()==len(expected_kpi)>=2, (kpi.count(), expected_kpi)
                assert live_page.locator(".product-metric-summary .quality-badge").count()==kpi.count()
                voltages=live_page.evaluate("""()=>[...document.querySelectorAll('.phase-summary .product-phase-row')].filter(r=>r.firstChild?.textContent==='Напруга'&&!/^—/.test(r.querySelector('strong')?.textContent||'—')).length""")
                assert live_page.locator(".phase-summary .voltage-delta").count()==voltages
                if voltages:
                    assert "від 230" in live_page.locator(".phase-summary .voltage-delta").first.inner_text()
                if voltages==3:
                    assert "207–253 В" in live_page.locator(".phase-summary").inner_text()
                print("RAKURS_AUDIT_A12_LOAD_PAGE=PASS")
                server.scenario="paired-invalid"
                live_page.wait_for_function("""()=>[...document.querySelectorAll('.product-metric-highlight')].some(el=>el.textContent.includes('Немає узгодженого пакета'))""",timeout=20000)
                assert live_page.evaluate("""()=>savedCatalog!==null&&savedCatalog===document.querySelector('.product-metric-catalog')""")
                shared_row.get_by_text("—",exact=True).wait_for(timeout=20000)
                assert office.count()==0 and local_diag.get_attribute("data-batch")==""
                assert "Немає узгодженого пакета" in shared_row.inner_text()
                assert "звіт 1,5 кВт" in local_diag.inner_text()
                assert canonical.get_attribute("data-phase-state")=="incomplete"
                assert canonical.get_attribute("data-phase-total") is None
                server.load_phase_fixture=False
                print("RAKURS_V166_LOCAL_LOAD_TOTAL_SOURCE=PASS")
                history=live_page.locator(".product-equipment-history")
                assert history.locator("select").first.locator("option").evaluate_all("els=>els.map(e=>e.value)")==["load_power",*[f"load_consumption_l{n}_power" for n in (1,2,3)]]
                history.locator("summary").click()
                assert history.locator("option[value=load_consumption_l1_power]").text_content().endswith(" · Deye №1")
                with live_page.expect_response(lambda r: urlsplit(r.url).path in {"/api/v1/history","/api/v1/history/range"} and parse_qs(urlsplit(r.url).query).get("key")==["load_consumption_l1_power"],timeout=20000) as local_response:
                    history.get_by_label("Показник обладнання").select_option("load_consumption_l1_power")
                local_args=parse_qs(urlsplit(local_response.value.url).query)
                assert local_response.value.ok and local_args.get("device")==[D1] and "net" not in local_args
                print("RAKURS_V166_LOAD_PHASE_HISTORY_SOURCE=PASS")
                print("RAKURS_V166_SHARED_CATALOG_SOURCE_POLICY=PASS")
                # BMS current cards must expire and recover in place. Archived
                # module records and user inputs must not be rebuilt.
                saved_projected=server.projected_reports
                try:
                    server.scenario="normal";server.projected_reports=True
                    live_page.goto(base+"/#/battery",wait_until="load")
                    live_page.locator(".battery-tabs").get_by_role("button",name="BMS",exact=True).click()
                    temp=live_page.locator(".bms-summary .product-phase-card").filter(has=live_page.get_by_text("Температура BMS",exact=True))
                    temp.get_by_text("22 °C",exact=True).wait_for(timeout=20000)
                    live_page.locator(".product-bms-records > summary").click()
                    live_page.evaluate("""()=>{window.savedModules=document.querySelector('.product-bms-records');window.savedBmsSummary=document.querySelector('.bms-summary');window.savedEstimate=document.querySelector('.product-battery-estimate');}""")
                    server.projected_reports=False
                    temp.get_by_text("—",exact=True).wait_for(timeout=20000)
                    assert "Немає актуального звіту" in temp.inner_text()
                    assert live_page.evaluate("""()=>savedModules===document.querySelector('.product-bms-records')&&savedModules.open&&savedBmsSummary===document.querySelector('.bms-summary')&&savedEstimate===document.querySelector('.product-battery-estimate')""")
                    server.projected_reports=True
                    temp.get_by_text("22 °C",exact=True).wait_for(timeout=20000)
                    limit=live_page.locator(".bms-summary .product-phase-card").filter(has=live_page.get_by_text("Ліміт заряджання BMS",exact=True))
                    assert "0 А" in limit.inner_text()
                    print("RAKURS_V166_BMS_LIVE_FRESHNESS=PASS")
                    server.scenario="battery-discharge"
                    live_page.locator(".battery-tabs").get_by_role("button",name="Планування заряду",exact=True).click()
                    estimate=live_page.locator(".product-battery-estimate")
                    estimate.locator("summary").click()
                    inputs=estimate.locator("input")
                    inputs.nth(0).fill("20")
                    inputs.nth(1).fill("20")
                    estimate.get_by_text("6 год",exact=True).wait_for(timeout=20000)
                    assert "12 кВт·год" in estimate.inner_text()
                    assert live_page.locator(".battery-night-plan input[type=number]").nth(2).input_value()=="20"
                    assert live_page.locator(".battery-energy-analytics input[type=number]").input_value()=="20"
                    server.scenario="paired-live"
                    estimate.get_by_text("Триває заряд",exact=True).wait_for(timeout=20000)
                    server.scenario="paired-invalid"
                    estimate.get_by_text("Немає свіжого парного пакета",exact=True).wait_for(timeout=20000)
                    assert inputs.nth(0).input_value()=="20" and inputs.nth(1).input_value()=="20"
                    server.scenario="normal"
                    print("RAKURS_V166_BATTERY_RUNTIME=PASS")
                    server.scenario="paired-live"
                    live_page.goto(base+"/#/grid",wait_until="load")
                    live_page.locator(".phase-reconciliation > summary").click()
                    ratios=live_page.locator('[data-site-metric="balance"]')
                    assert "1,304 кВт" in ratios.inner_text() and "1,106 кВт" in ratios.inner_text()
                    print("RAKURS_V166_GRID_CT_BALANCES=PASS")
                    server.scenario="normal"
                    live_page.goto(base+"/#/grid",wait_until="load")
                    phase=live_page.locator(".phase-summary .product-phase-card").first
                    phase.get_by_text("230,0 В",exact=True).wait_for(timeout=20000)
                    catalog=live_page.locator(".product-metric-catalog")
                    catalog.wait_for(timeout=20000)
                    live_page.get_by_label("Пошук показника",exact=True).fill("grid_l1_voltage")
                    row=catalog.locator(".metric:visible")
                    assert row.count()==1
                    live_page.evaluate("""()=>{window.savedPhase=document.querySelector('.phase-summary');window.savedGridCatalog=document.querySelector('.product-metric-catalog');window.savedGridRow=[...savedGridCatalog.querySelectorAll('.metric')].find(e=>!e.hidden);}""")
                    server.scenario="phase-live"
                    phase.get_by_text("237,0 В",exact=True).wait_for(timeout=20000)
                    row.get_by_text("237,0",exact=True).wait_for(timeout=20000)
                    assert live_page.evaluate("""()=>savedPhase===document.querySelector('.phase-summary')&&savedGridCatalog===document.querySelector('.product-metric-catalog')&&savedGridRow===[...savedGridCatalog.querySelectorAll('.metric')].find(e=>!e.hidden)""")
                    assert live_page.get_by_label("Пошук показника",exact=True).input_value()=="grid_l1_voltage"
                    print("RAKURS_V166_VISIBLE_CATALOG_PHASE_REFRESH=PASS")
                    assert live_page.locator(".phase-summary").get_by_text("Потужність внутрішнього CT",exact=True).count()==3
                    assert live_page.locator(".phase-summary").get_by_text("Потужність зовнішнього CT",exact=True).count()==3
                    assert live_page.locator(".phase-diagnostics").get_attribute("data-phase-residual-state")=="incomplete"
                    assert live_page.evaluate("""()=>{
                        const {phaseEvidence,phaseResidual}=window.RakursEquipmentRoutes;
                        const now=Date.now(),at=new Date(now-1000).toISOString();
                        const row=(v,t=at)=>({value_decimal:v,unit:'кВт',quality:'good',register_verified:true,ingest_source:'rakurs_verified_decoder',observed_at_utc:t});
                        const values={l1:row(1.2),l2:row(0),l3:row(-0.2),total:row(1.1)};
                        const good=phaseResidual(values,['l1','l2','l3'],'total',now);
                        const wrong=phaseResidual({...values,l3:row(-.2,new Date(now-2000).toISOString())},['l1','l2','l3'],'total',now);
                        const missing=phaseEvidence({...values,l3:{...values.l3,register_verified:false}},['l1','l2','l3'],'кВт',now);
                        const stale=phaseEvidence(values,['l1','l2','l3'],'кВт',now+121000);
                        return good.state==='available'&&Math.abs(good.sum-1)<1e-9&&Math.abs(good.residual+.1)<1e-9&&good.values[1]===0&&good.values[2]===-.2&&wrong.state==='unaligned'&&missing.state==='incomplete'&&stale.state==='stale';
                    }""")
                    assert any(urlsplit(path).path=="/api/v1/parallel/snapshot" and parse_qs(urlsplit(path).query).get("site")==["1"] for verb,path in server.calls)
                    assert live_page.evaluate("""()=>{
                        const {sitePhaseEvidence,siteCurrentEvidence,phaseMagnitudeDeviation}=window.RakursEquipmentRoutes;
                        const now=Date.now(),at=new Date(now-1000).toISOString();
                        const row=(value,unit='W',frame_id=4)=>({value,unit,frame_id,observed_at_utc:at});
                        const group=(values,total)=>({phases:values.map(v=>row(v)),total:row(total),same_frame:true});
                        const d={slot:1,groups:{grid:group([1200,0,-200],1000),external_ct:group([300,500,0],800),ups:group([100,200,300],600)},
                            internal_ct_current:[row(2,'A'),row(0,'A'),row(4,'A')],external_ct_current:[row(1,'A'),row(2,'A'),row(3,'A')]};
                        const site={state:'available',contract_version:1,batch_id:'fixture',devices:[d]};
                        const grid=sitePhaseEvidence(site,1,'grid',now),ct=sitePhaseEvidence(site,1,'external_ct',now),ups=sitePhaseEvidence(site,1,'ups',now);
                        const current=siteCurrentEvidence(site,1,'internal_ct_current',now);
                        const bad=structuredClone(site);bad.devices[0].groups.grid.total.frame_id=8;
                        const invalid=structuredClone(site);invalid.devices[0].external_ct_current[1].value=null;
                        return grid.state==='available'&&Math.abs(grid.total-1)<1e-9&&Math.abs(grid.residual)<1e-9&&grid.values[1]===0&&grid.values[2]===-.2
                            &&ct.total===.8&&ups.total===.6&&current.state==='available'&&current.values[1]===0
                            &&sitePhaseEvidence(bad,1,'grid',now).state==='unaligned'
                            &&sitePhaseEvidence(site,2,'grid',now).state==='incomplete'
                            &&sitePhaseEvidence(site,1,'grid',now+121000).state==='stale'
                            &&siteCurrentEvidence(invalid,1,'external_ct_current',now).state==='incomplete'
                            &&phaseMagnitudeDeviation([1,2,3])===50&&phaseMagnitudeDeviation([0,0,0])===null
                            &&phaseMagnitudeDeviation([1,-1,1])===0;
                    }""")
                    print("RAKURS_V166_SEPARATE_PHASE_GROUPS_AND_CT_CURRENT=PASS")
                    grid_history=live_page.locator(".product-equipment-history")
                    grid_options=grid_history.locator("select").first.locator("option").evaluate_all("els=>els.map(e=>e.value)")
                    assert all(k in grid_options for k in [*[f"grid_l{n}_power" for n in (1,2,3)],*[f"ct{n}_power" for n in (1,2,3)],*[f"external_ct{n}_power" for n in (1,2,3)]])
                    grid_history.locator("summary").click()
                    assert grid_history.locator("option[value=external_ct3_power]").text_content().endswith(" · Deye №1")
                    with live_page.expect_response(lambda r: urlsplit(r.url).path in {"/api/v1/history","/api/v1/history/range"} and parse_qs(urlsplit(r.url).query).get("key")==["external_ct3_power"],timeout=20000) as ct_response:
                        grid_history.get_by_label("Показник обладнання").select_option("external_ct3_power")
                    ct_args=parse_qs(urlsplit(ct_response.value.url).query)
                    assert ct_response.value.ok and ct_args.get("device")==[D1] and "net" not in ct_args
                    print("RAKURS_V166_GRID_CT_HISTORY_SOURCE=PASS")
                    print("RAKURS_V166_PHASE_CT_EVIDENCE=PASS")
                finally:
                    server.projected_reports=saved_projected
                    live_context.close();server.scenario="paired-live"
                print("RAKURS_V166_ROUTE_LIVE_REFRESH_WITHOUT_ARCHIVE_REBUILD=PASS")
                # Route changes must abort obsolete read requests, not merely
                # discard their eventual result. Hold one GET until aborted.
                cancel_context=browser.new_context(viewport={"width":1440,"height":900},locale="uk-UA",reduced_motion="reduce")
                cancel_page=cancel_context.new_page()
                cancel_page.goto(base+"/",wait_until="load");wait_rendered(cancel_page)
                # G5 #229: prove the real overview dispatches two bounded
                # chunks concurrently, before either HTTP response completes.
                cancel_page.evaluate("""()=>{const original=window.fetch.bind(window);
                    window.__historyBatch={active:0,peak:0,count:0,release:null};
                    const state=window.__historyBatch,gate=new Promise(resolve=>state.release=resolve);
                    window.__restoreHistoryFetch=()=>{window.fetch=original;};
                    window.fetch=async(url,opts)=>{
                        if(!String(url).includes('/history/range?net=1&method=aligned-v1'))return original(url,opts);
                        const n=++state.count;state.active++;state.peak=Math.max(state.peak,state.active);
                        try{if(n<=2)await gate;return await original(url,opts);}
                        finally{state.active--;}
                    };}""")
                cancel_page.locator(".rv7-chart-card .rv7-ranges").get_by_role("button",name="7 днів",exact=True).click()
                cancel_page.wait_for_function("window.__historyBatch.count===2 && window.__historyBatch.active===2",timeout=5000).dispose()
                cancel_page.evaluate("window.__historyBatch.release()")
                wait_rendered(cancel_page)
                assert cancel_page.evaluate("window.__historyBatch.count===7 && window.__historyBatch.peak===2 && window.__historyBatch.active===0")
                cancel_page.evaluate("window.__restoreHistoryFetch()")
                print("RAKURS_V166_OVERVIEW_HISTORY_BOUNDED_CONCURRENCY=PASS")
                cancel_page.evaluate("""()=>{const original=window.fetch.bind(window);
                    window.__heldHistory=false;window.__abortedHistory=false;
                    window.fetch=(url,opts)=>{if(!window.__heldHistory&&String(url).includes('/history/range?net=1&method=aligned-v1')){
                        window.__heldHistory=true;
                        return new Promise((resolve,reject)=>{opts.signal.addEventListener('abort',()=>{window.__abortedHistory=true;reject(new DOMException('Aborted','AbortError'));},{once:true});});
                    }return original(url,opts);};}""")
                cancel_page.evaluate("location.hash='#/trends'")
                cancel_page.wait_for_function("window.__heldHistory",timeout=20000)
                cancel_page.evaluate("location.hash='#/events'")
                cancel_page.wait_for_function("window.__abortedHistory",timeout=5000)
                # Both event endpoints deliberately return empty arrays in this fixture.
                # Verify successful completion of the new route, not merely its skeleton.
                cancel_page.get_by_text("Подій обладнання поки немає",exact=True).wait_for(timeout=20000)
                cancel_page.get_by_text("Завантаження не зафіксовані",exact=True).wait_for(timeout=20000)
                assert cancel_page.locator(".event-summary .event-count-card strong").all_text_contents()==["0","0"]
                assert cancel_page.locator(".full-trends").count()==0
                assert cancel_page.locator("body").get_attribute("data-route")=="events"
                cancel_context.close()
                print("RAKURS_V166_OBSOLETE_ROUTE_READ_ABORT=PASS")
                page.goto(base+"/#/events?day=2026-11-25&channels=1",wait_until="load")
                page.locator(".channel-journal[open]").wait_for(timeout=20000)
                page.locator(".channel-incident").first.wait_for(timeout=20000)
                assert page.locator(".channel-journal input[type=date]").input_value()=="2026-11-25"
                assert "Архів за 2026-11-25" in page.locator(".channel-detail").inner_text()
                print("RAKURS_OVERVIEW_CONNECTION_EVENTS_DEEP_LINK=PASS")
                # Same commissioned pair on the parallel route, not independent latest.
                page.goto(base+"/#/parallel",wait_until="load")
                page.locator(".pair-live-balance").wait_for(timeout=20000)
                assert "1,304 кВт" in page.locator(".pair-live-balance").inner_text()
                assert "Генератор" in page.locator(".pair-live-balance").inner_text()
                assert "2,874 кВт" in page.locator(".pair-shared").filter(has_text="Офіс").inner_text()
                assert "80 %" in page.locator(".pair-shared").filter(has_text="Заряд АКБ").inner_text()
                freshness=page.locator(".pair-field-freshness")
                freshness.locator("summary").click()
                assert freshness.locator("tbody tr").count()==9
                assert "Генератор" in freshness.inner_text()
                assert freshness.locator("tbody tr").filter(has_text="Генератор").get_attribute("data-freshness")=="fresh"
                rollup=page.locator(".parallel-energy-balance")
                rollup.locator("summary").first.click()
                rollup.get_by_label("Джерело енергобалансу").select_option("native_branch_sum")
                rollup.locator("input[type=date]").first.fill("2026-11-25")
                import csv as csv_probe
                from manual_rakurs_v173_controls import ROLLUP, rollup_parity
                with page.expect_response(lambda r:urlsplit(r.url).path==ROLLUP) as probe:
                    rollup.get_by_role("button",name="Розрахувати баланс").click()
                export=rollup.get_by_role("button",name="CSV · баланс V2")
                export.wait_for()
                with page.expect_download() as downloaded:export.click()
                assert "generator.positive_kwh" in downloaded.value.path().read_text(encoding="utf-8-sig")
                with downloaded.value.path().open(encoding="utf-8-sig",newline="") as f:
                    checked=rollup_parity(probe.value.json(),"native_branch_sum",list(csv_probe.DictReader(f)),
                                          rollup.locator(".weather-stat strong").all_text_contents())
                assert checked["metrics"]==11
                rollup.get_by_text("Порівняння періодів V2 · Генератор",exact=True).click()
                rollup.get_by_label("Дата порівняння V2").fill("2026-11-24")
                rollup.get_by_role("button",name="Порівняти V2").click()
                rollup.get_by_text("Порівнювані завершені періоди",exact=False).wait_for()
                assert rollup.locator(".v2-period-comparison tbody tr").count()==11
                assert rollup.locator(".v2-period-comparison tbody tr").filter(has_text="Генератор · вхід").locator("td").nth(3).inner_text()=="-1"
                # Physical profile is read only when inverter analytics is opened.
                server.pv_profile_override=(200,{"topology":{"state":"configured","inverters":[{"slot":1,"kwp":20},{"slot":2,"kwp":5}],"trackers":[{"slot":slot,"mppt":n,"strings":int(n==1),"kwp":(20 if slot==1 else 5) if n==1 else 0,"plane":slot if n==1 else None} for slot in (1,2) for n in (1,2)]},"geometry_scenario":{"basis":"geometry_plane","parameters":{"tilt1":60,"tilt2":95,"azimuth1":220,"azimuth2":130,"kwp1":20,"kwp2":5,"pr1":.8,"pr2":.8}}})
                try:
                    analytics=page.locator(".parallel-inverter-analytics")
                    analytics.locator("summary").first.click()
                    resource=analytics.locator(".parallel-pv-resource")
                    resource.locator("summary").click()
                    resource.get_by_role("button",name="Розрахувати питомий виробіток").click()
                    resource.locator("tbody tr").first.wait_for()
                    assert resource.locator("tbody tr").count()==2
                    assert "0,2" in resource.inner_text() and "80" in resource.inner_text()
                    assert "майбутні: 20" in resource.inner_text()
                finally:
                    server.pv_profile_override=None
                server.scenario="paired-invalid"
                page.reload(wait_until="load")
                page.locator(".pair-live-balance").wait_for(timeout=20000)
                assert all(v=="—" for v in page.locator(".pair-shared > strong").all_text_contents())
                assert "немає повного пакета" in page.locator(".pair-provenance").inner_text()
                server.scenario="paired-gen-missing"
                page.goto(base+"/",wait_until="load")
                page.locator('.rv7-frame-balance[data-state="missing"]').wait_for(timeout=20000)
                assert page.locator(".rv7-frame-value").count()==0
                assert page.locator(".rv7-frame-balance .rv7-frame-explanation").inner_text()=="Без узгоджених показів баланс і нев’язку визначити не можна."
                assert "генератор" in page.locator(".rv7-frame-balance").inner_text().lower()
                assert page.locator(".rv7-desktop [data-flow=generator]").get_attribute("data-flow-kw") is None
                assert page.locator(".rv7-desktop [data-motion=generator]").count()==0
                server.scenario="paired-invalid"
                page.reload(wait_until="load")
                page.locator('.rv7-frame-balance[data-state="missing"]').wait_for(timeout=20000)
                assert page.locator(".rv7-frame-value").count()==0
                assert page.locator(".rv7-frame-balance .rv7-frame-explanation").inner_text()=="Без узгоджених показів баланс і нев’язку визначити не можна."
                assert "Недостатньо даних для балансу з генератором" in page.locator(".rv7-frame-balance").inner_text()
                context.close();server.scenario="normal"
                print("RAKURS_V96_6_LIVE_PAIRED_RENDER_AND_NO_FALLBACK=PASS")

                # A historical day selection updates energy profile, not just the power chart.
                server.scenario="normal"
                context=browser.new_context(viewport={"width":1440,"height":900},locale="uk-UA",reduced_motion="reduce")
                page=context.new_page();page.goto(base+"/",wait_until="load");wait_rendered(page)
                assert page.locator(".nav-search,.nav-search-toggle,.nav-empty").count()==0
                assert page.locator(".nav a").count()==15
                assert page.locator("#device-context").is_hidden()
                assert page.locator(".nav > :first-child").text_content()=="МОНІТОРИНГ"
                section=counters_section(page)
                section.locator(".rakurs-energy-coverage").wait_for()
                assert page.locator(".overview-counter-summary-row").count()==1 and page.locator(".overview-method-row").count()==1
                assert "Підсумок і контроль за лічильниками" in page.locator(".overview-counter-summary-row > summary").text_content()
                slider=page.locator(".rv7-time-control input[type=range]");slider.fill("0")
                page.wait_for_function("""()=>{const label=document.querySelector('.rv7-status-date')?.textContent||'';const d=label.match(/(\\d{2})\\.(\\d{2})\\.(\\d{4})/);return d&&document.querySelector('.rakurs-energy-section input[type=date]')?.value===d[3]+'-'+d[2]+'-'+d[1];}""")
                page.get_by_role("button",name="Останній запис",exact=True).click()
                page.wait_for_function("document.querySelector('.rakurs-energy-section input[type=date]')?.value==='2026-11-25'")
                minute=page.get_by_label("Архівна дата й час за Києвом");assert minute.is_visible()
                server.scenario="minute-prior"
                minute.fill("2026-11-24T12:00");page.locator("#archive-minute-form button").click()
                page.wait_for_function("document.querySelector('.rv7-status-date').textContent.includes('24.11.2026 · 12:00:00')")
                page.wait_for_function("document.querySelector('.rakurs-energy-section input[type=date]')?.value==='2026-11-24'")
                assert section.locator("input[type=date]").input_value()=="2026-11-24"
                page.wait_for_function("document.querySelector('.rakurs-energy-selected strong')?.textContent.startsWith('12:00')")
                minute.fill("2026-11-24T12:15");page.locator("#archive-minute-form button").click()
                page.wait_for_function("document.querySelector('#archive-minute-result').textContent.includes('найближчий попередній')")
                assert "12:00" in page.locator("#archive-minute-result").text_content()

                # Regression: a resolved typed minute survives real SPA navigation.
                # Inject one transient failure into both snapshot and exact frame
                # reads on re-entry; no reload or fabricated archive data allowed.
                cursor=page.evaluate("RakursProductCharts.getCursor()")
                assert cursor and "2026-11-24T10:00" in cursor,cursor
                time_origin=page.evaluate("performance.timeOrigin")
                page.locator('.nav a[href="#/events"]').click()
                page.get_by_text("Подій обладнання поки немає",exact=True).wait_for(timeout=20000)
                attempts={"snapshot":0,"frame":0}
                def transient_read(route):
                    path=urlsplit(route.request.url).path
                    key="snapshot" if path.endswith("/snapshot") else "frame"
                    attempts[key]+=1
                    if attempts[key]==1:
                        route.fulfill(status=503,content_type="application/json",body='{"error":"temporary fixture failure"}')
                    else:
                        route.continue_()
                page.route("**/api/v1/parallel/snapshot?*",transient_read)
                page.route("**/api/v1/parallel/frame?*",transient_read)
                with page.expect_response(lambda r:urlsplit(r.url).path=="/api/v1/parallel/frame" and r.status==200,timeout=20000) as recovered_frame:
                    page.locator('.nav a[href="#/overview"]').click()
                assert parse_qs(urlsplit(recovered_frame.value.url).query).get("at")==[cursor]
                page.wait_for_function("document.querySelector('.rv7-status-date')?.title==='Вибрана координата UTC: '+RakursProductCharts.getCursor()",timeout=20000)
                page.wait_for_function("document.querySelector('.rv7-card-meta')?.textContent.startsWith('Архів · ')",timeout=20000)
                assert page.evaluate("RakursProductCharts.getCursor()")==cursor
                assert attempts["snapshot"]>=2,attempts
                # The selected cursor is painted provisionally before the exact
                # read finishes; wait explicitly for its successful retry.
                for _ in range(100):
                    if attempts["frame"]>=2: break
                    page.wait_for_timeout(100)
                assert attempts["frame"]>=2,attempts
                assert page.evaluate("performance.timeOrigin")==time_origin
                assert page.locator(".v7-host").count()==1
                # Visibility restoration must not replace an explicit archive
                # cursor with the newest live frame.
                snapshot_count=attempts["snapshot"]
                page.evaluate("document.dispatchEvent(new Event('visibilitychange'))")
                page.wait_for_timeout(200)
                assert attempts["snapshot"]==snapshot_count,attempts
                assert page.evaluate("RakursProductCharts.getCursor()")==cursor
                print("RAKURS_SPA_ARCHIVE_CURSOR_AND_TRANSIENT_RETRY=PASS")
                # Reproduce production minute selection when the newest decoded
                # field is earlier than completion of the same four-frame batch.
                page.unroute("**/api/v1/parallel/snapshot?*",transient_read)
                page.unroute("**/api/v1/parallel/frame?*",transient_read)
                server.scenario="minute-pair-boundary"
                completed="2026-11-24T10:30:59.526284Z"
                # Hold the exact completed-frame response while chart history
                # and physical-pair evidence arrive. Inspect the interim DOM,
                # not only the final available state.
                held_frames=[]
                def delay_completed_frame(route):
                    at=parse_qs(urlsplit(route.request.url).query).get("at")
                    if at==[completed]:
                        held_frames.append(route)
                    else:
                        route.continue_()
                page.route("**/api/v1/parallel/frame?*",delay_completed_frame)
                minute.fill("2026-11-24T12:30")
                page.locator("#archive-minute-form button").click()
                page.locator('.rv7-diagram-card[data-frame-state="loading"]').wait_for(timeout=20000)
                for _ in range(200):
                    if held_frames:break
                    page.wait_for_timeout(100)
                assert len(held_frames)==1,held_frames
                for selector in (".rv7-monitor-kpis",".rv7-schema-wrap",".rv7-frame-balance",".rv7-history-time",".rv7-status-date"):
                    assert not page.locator(selector).is_visible(),selector
                assert page.locator(".rv7-diagram-card").get_attribute("aria-busy")=="true"
                page.wait_for_timeout(300)
                assert page.locator(".rv7-diagram-card").get_attribute("data-frame-state")=="loading"
                held_frames[0].continue_()
                page.unroute("**/api/v1/parallel/frame?*",delay_completed_frame)
                def assert_completed_packet():
                    page.wait_for_function("t=>RakursProductCharts.getCursor()===t && document.querySelector('.rv7-status-date')?.title==='Вибрана координата UTC: '+t && document.querySelector('.rv7-frame-balance')?.dataset.state==='available'",arg=completed,timeout=20000)
                    page.locator('.rv7-diagram-card[data-frame-state="ready"][aria-busy="false"]').wait_for(timeout=20000)
                    assert page.locator(".rv7-frame-balance").get_attribute("data-batch-id") is None
                    for selector in (".rv7-monitor-kpis",".rv7-schema-wrap",".rv7-frame-balance",".rv7-history-time",".rv7-status-date"):
                        assert page.locator(selector).is_visible(),selector
                    kpis=page.locator(".rv7-monitor-kpi strong").all_text_contents()
                    assert len(kpis)==5 and all(v!="—" for v in kpis),kpis
                    assert page.locator(".rv7-desktop [data-flow=load]").get_attribute("data-flow-kw")=="4.794"
                    assert page.locator(".rv7-desktop [data-flow=battery]").get_attribute("data-flow-kw")=="3.633"
                    assert page.locator(".rv7-desktop [data-flow=grid]").get_attribute("data-flow-kw")=="0"
                    assert page.locator(".rv7-desktop [data-flow=generator]").get_attribute("data-flow-kw")=="0"
                    assert page.evaluate("performance.timeOrigin")==time_origin
                assert_completed_packet()
                for _ in range(2):
                    page.locator('.nav a[href="#/events"]').click()
                    page.get_by_text("Подій обладнання поки немає",exact=True).wait_for(timeout=20000)
                    page.locator('.nav a[href="#/overview"]').click()
                    assert_completed_packet()
                print("RAKURS_ARCHIVE_ATOMIC_PUBLICATION_DELAYED_FRAME=PASS")
                print("RAKURS_ARCHIVE_COMPLETED_PACKET_BOUNDARY_AND_SPA=PASS")
                context.close();server.scenario="normal";print("RAKURS_ARCHIVE_DAY_ENERGY_PROFILE_SYNC=PASS")

                # Regression: animated page ancestors used to capture fixed modal coordinates.
                server.scenario = "normal"
                motion_context=browser.new_context(viewport={"width":360,"height":680},locale="uk-UA",reduced_motion="no-preference",is_mobile=True,has_touch=True)
                motion_page=motion_context.new_page()
                motion_page.goto(base+"/",wait_until="load")
                wait_rendered(motion_page)
                motion_page.wait_for_timeout(400)
                grid=motion_page.locator(".rv7-mobile [data-node=grid]")
                # Locator.tap() may scroll its target again to avoid a fixed
                # mobile navigation bar. Position the actual visible node first,
                # hit-test it, then use a hardware-like touchscreen coordinate.
                # No scrolling is permitted once the operator's tap begins.
                grid.evaluate("el=>el.scrollIntoView({block:'center',inline:'nearest',behavior:'instant'})")
                motion_page.wait_for_timeout(100)
                point=grid.evaluate("""el=>{
                  const r=el.getBoundingClientRect();
                  for(const fy of [.5,.32,.68,.16,.84])for(const fx of [.5,.32,.68]){
                    const x=r.left+r.width*fx,y=r.top+r.height*fy;
                    if(x>=0&&x<innerWidth&&y>=0&&y<innerHeight&&document.elementFromPoint(x,y)?.closest('[data-node=grid]')===el)return [x,y];
                  }
                  return null;
                }""")
                assert point is not None,"Grid node must have a directly tappable visible point"
                scroll_before=motion_page.evaluate("window.scrollY")
                motion_page.evaluate("""()=>{window.inspectorScrollEvents=[];for(const type of ['pointerdown','mousedown','click','focusin'])document.addEventListener(type,e=>window.inspectorScrollEvents.push([type,scrollY,e.target?.getAttribute?.('data-node')||e.target?.tagName]),{capture:true});}""")
                motion_page.touchscreen.tap(*point)
                assert motion_page.locator('[data-profile="load"]').get_attribute("aria-pressed")=="true"
                assert motion_page.locator(".rv7-series-button[data-series=grid]").get_attribute("aria-pressed")=="true"
                assert motion_page.locator(".rv7-series-button[data-series=battery]").get_attribute("aria-pressed")=="true"
                sheet=motion_page.locator(".rv7-panel")
                sheet.wait_for(state="visible")
                motion_page.wait_for_timeout(250)
                bounds=sheet.bounding_box()
                assert bounds and bounds["y"]>=-1 and bounds["y"]+bounds["height"]<=681,bounds
                assert motion_page.locator("body > .rv7-dialog-root").count()==1
                assert motion_page.evaluate("window.scrollY")==scroll_before,(scroll_before,motion_page.evaluate("window.scrollY"),motion_page.evaluate("window.inspectorScrollEvents"))
                close=sheet.get_by_role("button",name="Закрити деталі")
                assert close.is_visible()
                assert close.bounding_box()["y"]>=0
                bounds=close.bounding_box()
                assert bounds is not None
                motion_page.touchscreen.tap(bounds["x"]+bounds["width"]/2,bounds["y"]+bounds["height"]/2)
                assert motion_page.locator(".rv7-dialog-root").count()==0
                assert motion_page.evaluate("window.scrollY")==scroll_before,(scroll_before,motion_page.evaluate("window.scrollY"),motion_page.evaluate("window.inspectorScrollEvents"))
                motion_context.close()
                print("RAKURS_MOBILE_INSPECTOR_VIEWPORT_NO_PAGE_SCROLL=PASS")

                # Every existing internal route, both representative viewports and themes.
                route_targets = {
                    "pv": ".solar-tabs .solar-tab",
                    "battery": ".battery-history .battery-plots .product-timeseries",
                    "grid": ".product-metric-catalog .metric",
                    "load": ".product-metric-catalog .metric",
                    "inverter": ".equipment-catalog-details",
                    "parallel": ".pair-comparison .product-timeseries",
                    "trends": ".trend-card .product-timeseries",
                    "history": ".history-workspace .product-timeseries",
                    "archive": ".history-workspace .product-timeseries",
                    "events": ".events-list",
                    "modbus": ".modbus-table tbody tr",
                    "registers": ".register-row",
                    "system": ".kv",
                    "settings": ".settings-panel"
                }
                # Exercise actual hash navigation on one document. The
                # independent layout matrix below intentionally reloads each
                # route and cannot detect SPA re-entry regressions.
                spa=browser.new_context(viewport={"width":1440,"height":900},locale="uk-UA",timezone_id="Europe/Kyiv",reduced_motion="reduce")
                tab=spa.new_page()
                spa_errors=[]
                tab.on("pageerror",lambda error:spa_errors.append(str(error)))
                tab.goto(base+"/",wait_until="load")
                wait_rendered(tab)
                origin=tab.evaluate("performance.timeOrigin")
                def navigate_spa(route,selector):
                    tab.evaluate("(route)=>{location.hash='#/'+route;}",route)
                    tab.wait_for_function("route=>document.body.dataset.route===route",arg=route,timeout=20000).dispose()
                    if selector:
                        tab.wait_for_function("selector=>!!document.querySelector('#content '+selector)",arg=selector,timeout=20000).dispose()
                    else:
                        wait_rendered(tab)
                    assert tab.evaluate("performance.timeOrigin")==origin
                for route,selector in route_targets.items():
                    server.projected_reports=route in {"battery","inverter"}
                    navigate_spa(route,selector)
                server.projected_reports=False
                navigate_spa("overview",None)
                assert tab.locator(".v7-host").count()==1
                # Archive and History deliberately share their selected range
                # with Overview. Do not assume that visiting them leaves the
                # view in live mode. Explicitly restore the latest record.
                tab.get_by_role("button",name="Останній запис",exact=True).click()
                tab.wait_for_function("RakursProductCharts.getCursor()===null && RakursV7.canAutoRefresh()",timeout=20000).dispose()
                # Verify a live visibility refresh without document reload.
                with tab.expect_request(lambda req:urlsplit(req.url).path=="/api/v1/parallel/snapshot",timeout=10000):
                    tab.evaluate("document.dispatchEvent(new Event('visibilitychange'))")
                assert tab.evaluate("performance.timeOrigin")==origin
                # 100 real route changes in a single document. Use cheap
                # non-mutating routes to avoid inflating the browser CI budget.
                for i in range(100):
                    route="events" if i%2==0 else "system"
                    navigate_spa(route,route_targets[route])
                navigate_spa("overview",None)
                assert tab.locator(".v7-host").count()==1
                assert not spa_errors,spa_errors
                spa.close()
                print("RAKURS_SPA_ALL_15_ROUTES_100_TRANSITIONS_WITHOUT_RELOAD=PASS")
                for width,height,theme in [(390,844,"light"),(390,844,"dark"),(1440,900,"light"),(1440,900,"dark")]:
                    server.scenario = "normal"
                    context = browser.new_context(viewport={"width":width,"height":height},locale="uk-UA",timezone_id="America/New_York",reduced_motion="reduce")
                    context.add_init_script(script=f"localStorage.setItem('rakurs_theme','{theme}')")
                    page = context.new_page()
                    errors = []
                    page.on("pageerror",lambda error:errors.append(str(error)))
                    for route,selector in route_targets.items():
                        # Current BMS fixtures must not move the deterministic archive clock
                        # of the independent historical graph regression to today.
                        server.projected_reports = route in {"battery","inverter"}
                        page.goto(base + "/#/" + route, wait_until="load")
                        page.reload(wait_until="load")
                        page.wait_for_function("(route) => document.body.dataset.route === route", arg=route)
                        page.wait_for_selector("#content " + selector,timeout=20000)
                        if route=="inverter":
                            # Two blocks (one per Deye) are covered by the dedicated inverter test; the generic checks below read the first block.
                            page.wait_for_function("document.querySelectorAll('.product-metric-catalog').length===2")
                            assert page.locator("#device-context").is_hidden()
                            page.evaluate("""()=>{const head=[...document.querySelectorAll('#content .section-header')].find(h=>/Deye №2/.test(h.textContent));
                              if(!head)throw Error('second inverter block missing');
                              while(head.nextSibling)head.nextSibling.remove();head.remove();}""")
                        module_requests=page.evaluate("performance.getEntriesByType('resource').map(e=>new URL(e.name).pathname).filter(p=>/^\\/static\\/rakurs-(register|event|system|archive|equipment|trend|parallel)-routes\\.js$/.test(p))")
                        expected_module={"modbus":"register","registers":"register","events":"event","system":"system","settings":"system","history":"archive","archive":"archive","pv":"equipment","battery":"equipment","grid":"equipment","load":"equipment","inverter":"equipment","trends":"trend","parallel":"parallel"}.get(route)
                        assert module_requests==([f"/static/rakurs-{expected_module}-routes.js"] if expected_module else []),(route,module_requests)
                        assert page.locator("body").get_attribute("data-route") == route
                        assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth + 2"), f"Overflow: {route}/{width}"
                        assert not errors,(route,errors)
                        if width < 761:
                            assert page.locator(".topbar").bounding_box()["height"] <= 110, f"Oversized header: {route}"
                            if route=="trends":
                                page.locator("#mobile-more").click()
                                sheet=page.locator("#mobile-pages")
                                assert sheet.is_visible()
                                assert sheet.locator("input, [role=searchbox]").count()==0
                                assert sheet.locator("a[data-route]:visible").count()==15
                                assert sheet.locator(".mobile-menu-group:visible").count()==3
                                assert page.locator("#mobile-pages-close").evaluate("el=>document.activeElement===el")
                                page.keyboard.press("Escape")
                                assert not sheet.is_visible()
                                assert page.locator("#mobile-more").evaluate("el=>document.activeElement===el")
                                print("RAKURS_V76_MOBILE_SECTIONS_NO_SEARCH=PASS")
                        nav_icon = page.locator(".mobile-tabs a[data-route=overview] .mobile-tab-symbol" if width < 761 else '.nav a[href="#/overview"] .symbol').first
                        assert nav_icon.evaluate("(el)=>getComputedStyle(el, '::before').maskImage") != "none"
                        if route in {"trends","history","archive"} and width>=951:
                            buttons=page.locator(".settings-fields>.settings-save:visible").filter(has_text="Застосувати період")
                            for button in buttons.all():
                                bounds=button.bounding_box()
                                assert bounds and bounds["width"]<=240,(route,bounds)
                        if route=="trends":
                            picker=page.get_by_label("Вибір графіків енергосистеми")
                            picker.select_option("battery")
                            assert page.locator(".trend-card:visible").count()==2
                            picker.select_option("solar")
                            assert page.locator(".trend-card:visible").count()==1
                            assert page.locator(".trend-card.trend-solar").is_visible()
                            picker.select_option("all")
                            assert page.locator(".trend-card:visible").count()==5
                            hourly=page.locator(".hourly-balance")
                            hourly.get_by_label("Порівняти з попередньою добою").check()
                            hourly.get_by_role("button",name="Енергобаланс 05:00–06:00").click()
                            hourly.locator("summary").click()
                            assert "Лічильник зменшився" in hourly.locator("details").inner_text()
                            assert hourly.locator(".balance-compare tr").count()==7
                            assert "Лічильник зменшився" in hourly.locator(".balance-values > div").first.inner_text()
                            hourly.get_by_role("button",name="Енергобаланс 06:00–07:00").click()
                            assert "Неповний інтервал" in hourly.locator(".balance-values > div").first.inner_text()
                            assert "Різниця недоступна" in hourly.locator(".balance-info").inner_text()
                            hourly.get_by_role("button",name="Енергобаланс 07:00–08:00").click()
                            assert "Некоректний показ" in hourly.locator(".balance-values > div").first.inner_text()
                            assert "—" in hourly.locator(".balance-values > div").first.inner_text()
                            hourly.get_by_role("button",name="Енергобаланс 13:00–14:00").click()
                            assert "3 кВт·год" in hourly.locator(".balance-values").inner_text()
                            assert "оцінені межі" not in hourly.locator(".balance-values").inner_text()
                            assert "Повна година" in hourly.locator(".balance-values").inner_text()
                            assert "Енергія за лічильниками обох Deye" in hourly.inner_text()
                            assert hourly.locator(".balance-chart-scroll").bounding_box()["width"] <= hourly.bounding_box()["width"]
                            if width<=760:
                                assert hourly.locator(".balance-hour").first.bounding_box()["width"]>=44
                                assert hourly.locator(".balance-chart-scroll").evaluate("el=>el.scrollWidth>el.clientWidth")
                            else:
                                assert hourly.locator(".balance-frame").bounding_box()["width"] <= hourly.bounding_box()["width"]
                            hourly.screenshot(path=str(OUT/f"hourly-balance-{width}-{theme}.png"))

                            page.wait_for_selector(".product-comparison-card .product-echarts[data-engine=echarts]")
                            comparison=page.locator(".product-device-comparison")
                            assert comparison.locator("[data-history-mode=common_bucket_mean]").count()==1
                            same_axis="""el=>{const lines=echarts.getInstanceByDom(el).getOption().series.filter(s=>s.id.startsWith('line-'));return lines.length===2&&lines.every(s=>s.data.length>0)&&lines[0].data.map(p=>p[0]).join(',')===lines[1].data.map(p=>p[0]).join(',');}"""
                            assert comparison.locator(".product-echarts-canvas").evaluate(same_axis)
                            soc_calls=len(server.calls)
                            page.get_by_label("Показник порівняння").select_option("battery_soc")
                            page.wait_for_function("""()=>{const e=document.querySelector('.product-device-comparison .product-echarts-canvas');return e&&echarts.getInstanceByDom(e)?.getOption().series.filter(s=>s.id.startsWith('line-')).length===2;}""")
                            assert comparison.locator("[data-history-mode=common_bucket_mean]").count()==1
                            assert comparison.locator(".product-echarts-canvas").evaluate(same_axis)
                            requests=[parse_qs(urlsplit(p).query) for _,p in server.calls[soc_calls:] if urlsplit(p).path=="/api/v1/history/range"]
                            assert not any(q.get("device") and q.get("key")==["battery_soc"] for q in requests)
                            assert not any(q.get("method")==["aligned-v1"] for q in requests),requests
                            page.wait_for_selector(".product-energy-row")
                            assert page.locator(".product-energy-row").count()==12
                            assert page.evaluate("""()=>{const sections=['.full-trends','.product-device-comparison','.hourly-balance','.rakurs-energy-section','.product-counter-report'].map(s=>document.querySelector('#content '+s));return sections.every(Boolean)&&sections.slice(1).every((node,i)=>!!(sections[i].compareDocumentPosition(node)&Node.DOCUMENT_POSITION_FOLLOWING));}""")
                            assert page.locator(".product-counter-report .product-comparison-grid > article").first.get_by_role("heading",name="Зведення енергосистеми").count()==1
                            summary=page.locator(".product-counter-report .product-balance")
                            assert summary.get_attribute("data-energy-method")=="site_v2"
                            assert summary.get_attribute("data-grid-scope")=="native_branch_sum"
                            assert "V1 · історична модель рівності звітів" not in summary.inner_text()
                            assert page.locator(".period-column").count()==2
                            assert "Зменшення лічильника" not in page.locator(".product-energy-row").first.inner_text()
                            # The three additional power channels now share
                            # one UTC axis, preserving distinct signed means.
                            for key in ("load_power","battery_power","grid_power"):
                                comparison_calls=len(server.calls)
                                page.get_by_label("Показник порівняння").select_option(key)
                                page.wait_for_function("(()=>{const e=document.querySelector('.product-device-comparison .product-echarts-canvas');return e&&echarts.getInstanceByDom(e)?.getOption().series.filter(s=>s.id.startsWith('line-')).length===2})()")
                                assert comparison.locator("[data-history-mode=common_bucket_mean]").count()==1
                                assert comparison.locator(".product-echarts-canvas").evaluate(same_axis)
                                requests=[parse_qs(urlsplit(p).query) for _,p in server.calls[comparison_calls:] if urlsplit(p).path=="/api/v1/history/range"]
                                assert not any(q.get("device") and q.get("key")==[key] for q in requests)
                                assert not any(q.get("method")==["aligned-v1"] for q in requests),requests
                            # Engineering-only measurements retain original timestamps.
                            comparison_calls=len(server.calls)
                            page.get_by_label("Показник порівняння").select_option("output_power")
                            comparison.locator("[data-history-mode=independent_archive]").wait_for()
                            requests=[parse_qs(urlsplit(p).query) for _,p in server.calls[comparison_calls:] if urlsplit(p).path=="/api/v1/history/range"]
                            assert {q["device"][0] for q in requests if q.get("key")==["output_power"] and q.get("device")}=={D1,D2}
                            comparison_calls=len(server.calls)
                            page.get_by_label("Показник порівняння").select_option("output_l1_voltage")
                            comparison.locator("[data-history-mode=independent_archive]").wait_for()
                            requests=[parse_qs(urlsplit(p).query) for _,p in server.calls[comparison_calls:] if urlsplit(p).path=="/api/v1/history/range"]
                            assert {q["device"][0] for q in requests if q.get("key")==["output_l1_voltage"] and q.get("device")}=={D1,D2}
                            solar=page.locator(".trend-card.trend-solar")
                            series=solar.locator(".product-timeseries")
                            series.focus()
                            page.keyboard.press("Home")
                            assert "Навантаження" in page.locator(".period-tooltip").inner_text()
                            assert "середнє за інтервал" not in page.locator(".period-tooltip").inner_text()
                            assert "кВт" in page.locator(".period-tooltip").inner_text()
                            assert solar.get_by_role("button",name="Відкрити в архіві").is_disabled()
                            soc=page.locator(".trend-card").filter(has=page.get_by_role("heading",name="Заряд акумулятора",exact=True))
                            series=soc.locator(".product-timeseries")
                            series.focus()
                            page.keyboard.press("Home")
                            assert soc.get_by_role("button",name="Відкрити в архіві").is_disabled()
                            assert "середнє за інтервал" not in page.locator(".period-tooltip").inner_text()
                            assert "%" in page.locator(".period-tooltip").inner_text()
                            assert page.locator(".full-trends .product-echarts-canvas").evaluate_all("""els=>{const sets=els.map(el=>echarts.getInstanceByDom(el).getOption().series.find(s=>s.id.startsWith('line-'))?.data.map(p=>p[0]).join(','));return sets.length===5&&sets.every(s=>s&&s===sets[0]);}""")
                            assert page.locator(".full-trends .trend-network .product-echarts-canvas").evaluate("""el=>{const s=echarts.getInstanceByDom(el).getOption().series.find(s=>s.id.startsWith(\'line-\'));return s&&[-1.25,0,2.5].every(v=>s.data.some(p=>p[1]===v));}""")
                            print("RAKURS_TREND_SHARED_AXIS_ALL_SERIES=PASS")
                            page.get_by_label("Період енергетичного звіту").select_option("month")
                            page.wait_for_selector(".product-energy-row")
                            months=[parse_qs(urlsplit(p).query) for _,p in server.calls if urlsplit(p).path in ("/api/v1/energy","/api/v1/parallel/site-rollup") and "period=month" in p]
                            assert len(months)>=3 and len({q["date"][0] for q in months[-3:]})==1,months
                            chart=page.locator(".trend-card .product-chart-interactive").first
                            full_window=chart.locator(":scope > .subtle").inner_text()
                            reset_window=chart.get_by_role("button",name="Відновити весь часовий проміжок",exact=True)
                            assert reset_window.count()==1
                            assert chart.get_by_role("button",name="Скинути масштаб",exact=True).count()<=1
                            assert chart.get_by_role("button",name="Збільшити масштаб",exact=True).count()==1
                            assert chart.get_by_role("button",name="Зменшити масштаб",exact=True).count()==1
                            chart.get_by_role("button",name="Збільшити масштаб",exact=True).click()
                            reset_window.click()
                            assert chart.locator(":scope > .subtle").inner_text()==full_window
                            if width==1440 and theme=="dark":
                                server.utc_history_grid=True
                                try:
                                    page.locator(".full-trends .range-control button").first.click()
                                    source=page.get_by_label("Джерело історії потужності")
                                    source.wait_for()
                                    assert source.input_value()=="legacy"
                                    # The legacy graph view now also loads a V2 summary.
                                    # Finish that independent render cycle before counting the
                                    # next one. Do not count requests already issued by it.
                                    legacy_summary=page.locator(".product-counter-report .product-balance[data-energy-method=site_v2]")
                                    legacy_summary.get_by_text("Генератор · вхід",exact=True).wait_for(timeout=20000)
                                    assert legacy_summary.get_attribute("data-grid-scope")=="native_branch_sum"
                                    assert "V2 ·" in legacy_summary.inner_text()
                                    call_start=len(server.calls)
                                    from manual_rakurs_v173_controls import HISTORY, verify_history
                                    captured=[]
                                    def capture_site(response):
                                        if urlsplit(response.url).path==HISTORY:
                                            captured.append(response)
                                    page.on("response",capture_site)
                                    page.get_by_label("Джерело історії потужності").select_option("native_branch_sum")
                                    page.locator(".trend-card.trend-generator .product-timeseries").wait_for(timeout=20000)
                                    page.wait_for_function("()=>!document.querySelector('.full-trends button[disabled]') || [...document.querySelectorAll('.full-trends button')].some(b=>b.textContent==='CSV потужностей V2'&&!b.disabled)")
                                    page.locator(".hourly-balance .balance-hour").first.wait_for()
                                    page.locator(".product-counter-report .product-balance").get_by_text("Генератор · вхід",exact=True).wait_for()
                                    req=[parse_qs(urlsplit(p).query) for _,p in server.calls[call_start:] if urlsplit(p).path=="/api/v1/parallel/site-history"]
                                    assert 2<=len(req)<=3 and len({(q["start"][0],q["end"][0]) for q in req})==len(req),req
                                    assert all(0 < (datetime.fromisoformat(q["end"][0].replace("Z","+00:00"))-datetime.fromisoformat(q["start"][0].replace("Z","+00:00"))).total_seconds() <= 12*3600 for q in req),req
                                    assert page.get_by_role("button",name="CSV потужностей V2").is_enabled()
                                    assert "0 кВт" in page.locator(".trend-card.trend-generator").inner_text()
                                    from manual_rakurs_v166_hourly import verify_hourly
                                    ledger=verify_hourly(page,captured,"native_branch_sum")
                                    assert ledger["hours"] in (24,25) and ledger["gen_in"]==ledger["gen_reverse"]==0
                                    from manual_rakurs_v166_grid_calendar import verify_grid
                                    grid=verify_grid(page,captured)
                                    assert grid["matched"]==grid["buckets"] and grid["grid_delta"]==grid["residual_delta"]==0
                                    page.remove_listener("response",capture_site)
                                    parity=verify_history(page,captured,"native_branch_sum")
                                    assert parity["rows"]>0 and parity["zeros"]>0
                                    from manual_rakurs_v173_controls import ALIGNED, verify_windows, plot_timing
                                    aligned=[]
                                    def capture_aligned(response):
                                        u=urlsplit(response.url)
                                        if u.path==ALIGNED and parse_qs(u.query).get("method")==["aligned-v1"]:
                                            aligned.append(response)
                                    page.on("response",capture_aligned)
                                    page.get_by_label("Джерело історії потужності").select_option("legacy")
                                    page.locator(".trend-card.trend-solar .product-timeseries").wait_for()
                                    verify_windows(page,aligned,24,lambda k,v:print(k,v))
                                    from manual_rakurs_v173_comparison import compare
                                    compare(page,aligned[0].json(),{1:D1,2:D2},lambda k,v:print(k,v))
                                    assert len(aligned)==1
                                    aligned.clear()
                                    mark=page.evaluate("performance.now()")
                                    page.locator(".full-trends .range-control button").last.click()
                                    plot_timing(page,168,mark,lambda k,v:print(k,v))
                                    page.remove_listener("response",capture_aligned)
                                    verify_windows(page,aligned,168,lambda k,v:print(k,v))
                                    print("RAKURS_V172_2_V2_GRAPH_LEDGER_SUMMARY_SHARED_READ=PASS")
                                finally:server.utc_history_grid=False
                        if route in {"grid","load","inverter"}:
                            assert page.locator(".product-phase-grid .product-phase-card").count()==3
                        if route=="battery":
                            await_logo=page.locator(".brand img")
                            assert await_logo.evaluate("(img)=>img.complete && img.naturalWidth===200")
                            page.get_by_role("button",name="Найбільший розкид за добу").click()
                            page.wait_for_function("document.querySelector('.battery-module strong')?.textContent==='Група BMS 2'")
                            assert "60 мВ" in page.locator(".battery-module").first.inner_text()
                            assert page.locator(".battery-module-matrix").count()==1
                            assert page.locator(".battery-module").first.get_attribute("open") is not None
                            assert page.locator(".battery-plots .product-echarts").count()==2
                            assert page.locator(".battery-plots").evaluate("""el=>{const charts=[...el.querySelectorAll('.product-echarts-canvas')].map(n=>echarts.getInstanceByDom(n)?.getOption().series.find(s=>s.id==='line-0')?.data);return charts.length===2&&charts.every(a=>a?.length>0)&&charts[0].map(p=>p[0]).join(',')===charts[1].map(p=>p[0]).join(',');}"""),"Battery SOC and power must share interval coordinates"
                            assert page.locator(".battery-cell").count()==2
                            page.locator(".battery-history").screenshot(path=str(OUT/f"battery-history-{width}-{theme}.png"))
                            assert page.locator(".battery-pane:visible").count()==1
                            page.locator(".battery-tabs").get_by_role("button",name="Енергетика",exact=True).click()
                            if (width,theme) in ((1440,"dark"),(390,"light")):
                                from manual_rakurs_v166_battery_stats import exercise as paired_stats
                                paired_stats(page,"2026-11-25")
                            battery_analytics=page.locator(".battery-energy-analytics")
                            battery_analytics.locator("summary").first.click()
                            battery_analytics.locator(".battery-period-table").wait_for()
                            assert battery_analytics.locator("[data-period-metric=turnover] strong").inner_text()=="3 кВт·год"
                            assert battery_analytics.locator(".battery-period-table tr[data-day='2026-12-02'] td").nth(1).inner_text()=="—"
                            assert battery_analytics.locator(".product-energy-profile [data-energy-series]").count()==2
                            battery_analytics.get_by_label("Джерело періодного звіту").select_option("detail")
                            battery_analytics.get_by_role("button",name="Розрахувати оборот АКБ").click()
                            battery_analytics.get_by_text("Умовний еквівалент валового обороту",exact=True).wait_for()
                            assert "валова сума приростів обох гілок" in battery_analytics.inner_text()
                            assert "Фізична агрегація та ККД не підтверджені" in battery_analytics.inner_text()
                            assert "Deye №2: заряд 3" in battery_analytics.inner_text()
                            assert "розряд 1" in battery_analytics.inner_text()
                            assert "7 кВт·год" in battery_analytics.inner_text()
                            assert "10 кВт·год" in battery_analytics.inner_text()
                            assert any(urlsplit(path).path=="/api/v1/battery/analytics" and
                                       parse_qs(urlsplit(path).query).get("compare")==["1"] and
                                       parse_qs(urlsplit(path).query).get("method")==["branch-calendar-v1"] for verb,path in server.calls)
                            assert "Потрібна корисна ємність" in battery_analytics.inner_text()
                            assert "1 / 24" in battery_analytics.inner_text()
                            assert "Режими роботи АКБ за лічильниками" in battery_analytics.inner_text()
                            assert "Середня інтенсивність обороту" in battery_analytics.inner_text()
                            assert "Напруга · В" in battery_analytics.inner_text()
                            assert "Струм · А" in battery_analytics.inner_text()
                            picker=battery_analytics.get_by_label("Графік статистики АКБ")
                            assert picker.count()==1
                            picker.select_option("1")
                            assert battery_analytics.locator(".battery-stat-plot h3").inner_text()=="Діапазон SOC · Deye №1"
                            battery_analytics.screenshot(path=str(OUT/f"battery-analytics-{width}-{theme}.png"))
                            battery_analytics.get_by_role("button",name="Використати номінальну ємність").click()
                            assert battery_analytics.locator("input[type=number]").input_value()=="30.72"
                            assert "30,72 кВт·год номінально" in battery_analytics.inner_text()
                            assert "Паспортна оцінка" in battery_analytics.inner_text()
                            battery_analytics.get_by_label("Період АКБ").select_option("day")
                            battery_analytics.get_by_role("button",name="Розрахувати оборот АКБ").click()
                            battery_analytics.get_by_text("Оцінка спільної АКБ за покритими ділянками",exact=False).wait_for()
                            assert "21,226" in battery_analytics.inner_text()
                            assert "28,466" in battery_analytics.inner_text()
                            assert "97,31%" in battery_analytics.inner_text()
                            assert "не виміряні втрати" in battery_analytics.inner_text()
                            assert "1,976" in battery_analytics.inner_text()
                            assert "1,448 кВт" in battery_analytics.inner_text()
                            assert battery_analytics.locator(".battery-common-hours [data-turnover] strong").all_text_contents()==[
                                "10 кВт·год","10,3 кВт·год","8,3 кВт·год","-0,3 кВт·год","2 кВт·год"]
                            assert any(urlsplit(path).path=="/api/v1/battery/analytics" and
                                       parse_qs(urlsplit(path).query).get("net")==["battery-v1"] for verb,path in server.calls)
                            for period in ("month","year"):
                                battery_analytics.get_by_label("Період АКБ").select_option(period)
                                battery_analytics.get_by_role("button",name="Розрахувати оборот АКБ").click()
                                battery_analytics.get_by_text("Збережені добові підсумки: 2 із 6 діб",exact=False).wait_for()
                                assert "без підсумку 4 діб" in battery_analytics.inner_text()
                                assert any(urlsplit(path).path=="/api/v1/battery/analytics" and
                                           parse_qs(urlsplit(path).query).get("period")==[period] and
                                           parse_qs(urlsplit(path).query).get("net")==["1"] for verb,path in server.calls)
                            page.locator(".battery-tabs").get_by_role("button",name="Планування заряду",exact=True).click()
                            night=page.locator(".battery-night-plan")
                            night.locator("summary").first.click()
                            if width==1440 and theme=="dark":
                                settings=night.get_by_text("Time of Use та налаштування АКБ · архів",exact=True)
                                settings.click()
                                night.get_by_text("0x8005 · встановлені біти 0, 2, 15",exact=False).wait_for()
                                assert "немає підтвердженого запису" in night.inner_text()
                                from manual_rakurs_v166_trace import check_settings
                                check_settings(page,page.request.get(base+"/api/v1/battery/tou-settings").json())
                                reserve=night.locator("input[type=number]").nth(2)
                                prev=reserve.input_value()
                                use=night.get_by_role("button",name="Підставити Low SOC 20% як резерв сценарію",exact=True)
                                use.evaluate("""b=>{const old=Date.now;try{Date.now=()=>old()+601000;b.click();}finally{Date.now=old;}}""")
                                assert night.get_by_text("Оновіть застарілі дані Low SOC",exact=True).is_disabled() and reserve.input_value()==prev
                                night.get_by_role("button",name="Зчитати налаштування",exact=True).click()
                                use.click()
                                assert reserve.input_value()=="20"
                                settings.click()
                            night.get_by_role("button",name="Використати номінальну ємність").click()
                            assert night.locator("input[type=number]").first.input_value()=="30.72"
                            assert night.locator("input[type=number]").nth(1).input_value()==""
                            for i,value in enumerate(["10","20","20","2","3"]):
                                night.locator("input[type=number]").nth(i).fill(value)
                            night.get_by_label("Ліміт заряду АКБ (DC), кВт",exact=True).fill("2")
                            night.get_by_label("Ліміт розряду АКБ (DC), кВт",exact=True).fill("3")
                            night.get_by_label("Горизонт сценарію, год",exact=True).fill("12")
                            night.get_by_label("Глибина історії, діб",exact=True).select_option("14")
                            night.get_by_role("button",name="Розрахувати план заряджання").click()
                            night.get_by_text("Сценарій енергетично можливий",exact=True).wait_for()
                            assert "Історія навантаження: 12 / 12 год" in night.inner_text()
                            assert "Генерація сценарію · AC-еквівалент" in night.inner_text()
                            assert "ліміт розряду — достатній" in night.inner_text()
                            assert any(parse_qs(urlsplit(p).query).get("method")==["site-plan-v1"] and parse_qs(urlsplit(p).query).get("history_days")==["14"] and parse_qs(urlsplit(p).query).get("horizon_hours")==["12"] for _,p in server.calls if urlsplit(p).path=="/api/v1/battery/night-plan")
                            assert "Не команда керування" in night.inner_text()
                            night.screenshot(path=str(OUT/f"battery-night-plan-{width}-{theme}.png"))
                            night.get_by_label("Джерело профілю споживання",exact=True).select_option("common_rollup")
                            night.get_by_role("button",name="Розрахувати план заряджання").click()
                            night.get_by_text("Сценарій енергетично можливий",exact=True).wait_for()
                            assert "Історія навантаження: 12 / 12 год" in night.inner_text()
                            assert "Джерело: спільний профіль потужності" in night.inner_text()
                            assert any(parse_qs(urlsplit(p).query).get("load_history_mode")==["common_rollup"] for _,p in server.calls if urlsplit(p).path=="/api/v1/battery/night-plan")
                            night.get_by_label("Джерело профілю споживання",exact=True).select_option("counter")
                            print("RAKURS_V170_COMMON_PROFILE_UI=PASS")
                            night.get_by_label("SOC на початку заряджання, %",exact=True).fill("21")
                            assert night.get_by_text("Параметри змінено. Повторіть розрахунок.",exact=True).is_visible(),night.inner_text()
                            assert night.get_by_text("Сценарій енергетично можливий",exact=True).count()==0
                            with page.expect_response(lambda r:urlsplit(r.url).path=="/api/v1/battery/night-plan" and parse_qs(urlsplit(r.url).query).get("initial_soc")==["21"],timeout=15000) as missing_response:
                                night.get_by_role("button",name="Розрахувати план заряджання").click()
                            response=missing_response.value
                            assert response.ok,(response.status,response.text())
                            missing_report=response.json()
                            assert missing_report["state"]=="insufficient_data" and missing_report["summary"] is None and missing_report["input_coverage"]["missing_load_hours"]==1,missing_report
                            night.get_by_text("Недостатньо даних",exact=True).wait_for(timeout=5000)
                            assert "пропуски навантаження: 1" in night.inner_text()
                            assert night.get_by_text("Сценарій енергетично можливий",exact=True).count()==0
                            print("RAKURS_V166_SITE_PLAN_UI_NO_MISSING_FALLBACK=PASS")
                            night.get_by_label("SOC на початку заряджання, %",exact=True).fill("20")
                            night.get_by_label("Сонячний сценарій",exact=True).select_option("hourly")
                            night.get_by_label("Вікна мережі (години від початку: 0-3:5,12-16:4)",exact=True).fill("0-3:5,8-10:4")
                            night.get_by_label("Ручне навантаження, год:кВт·год (0:2,1:0)",exact=True).fill("0:0,1:2")
                            night.get_by_label("PV AC, год:кВт·год (0:0,1:2, …)",exact=True).fill(",".join(f"{i}:0" for i in range(12)))
                            night.get_by_role("button",name="Розрахувати план заряджання").click()
                            night.get_by_text("Сценарій енергетично можливий",exact=True).wait_for()
                            assert "ручні години: 2" in night.inner_text()
                            print("RAKURS_V170_MULTI_WINDOW_MANUAL_UI=PASS")
                            page.locator(".battery-tabs").get_by_role("button",name="BMS",exact=True).click()
                            assert page.locator(".bms-summary").count()==1
                            temp=page.locator(".bms-summary .product-phase-card").filter(has=page.get_by_text("Температура BMS",exact=True))
                            assert "22 °C" in temp.inner_text()
                            limit=page.locator(".bms-summary .product-phase-card").filter(has=page.get_by_text("Ліміт заряджання BMS",exact=True))
                            assert "0 А" in limit.inner_text()
                            assert "За фото: 6 модулів" in page.locator(".bms-summary").inner_text()
                            assert page.locator(".product-bms-gauge").count()==1
                            assert "Немає актуального звіту" in page.locator(".bms-summary").inner_text()
                            assert "Архівні записи" in page.locator(".bms-summary").inner_text()
                            page.locator(".product-bms-records > summary").click()
                            module=page.locator(".product-bms-module").first
                            module.locator("summary").click()
                            assert "Група BMS 1" in module.inner_text()
                            assert module.locator('[data-metric="cycles"] strong').inner_text().strip()=="0"
                            assert "99 %" in module.locator('[data-metric="soh"]').inner_text()
                            assert "40 мВ" in module.locator(".product-bms-delta").text_content()
                            assert module.locator(".product-technical-bars").count()==1
                            cells=page.locator(".bms-temperature-cell")
                            assert cells.count()==1
                            assert "BMS 1" in cells.first.inner_text()
                            assert "29,5 °C" in cells.first.inner_text()
                            assert "25.11.2026" in cells.first.inner_text()
                            page.locator(".battery-tabs").get_by_role("button",name="Планування заряду",exact=True).click()
                            page.locator(".product-battery-estimate summary").click()
                            inputs=page.locator(".product-battery-estimate input")
                            page.locator(".product-battery-estimate").get_by_role("button",name="Використати номінальну ємність").click()
                            assert inputs.nth(0).input_value()=="30.72"
                            inputs.nth(0).fill("20");inputs.nth(1).fill("20")
                            assert "10,4 кВт·год" in page.locator(".product-battery-estimate").inner_text()
                        if route=="modbus":
                            page.get_by_label("Стан декодування").select_option("reason:extended_battery_unavailable")
                            assert page.locator(".modbus-table tbody tr").count()==1
                            assert "Модуль 1 · Напруга" in page.locator(".modbus-table tbody").inner_text()
                            assert "Розширений батарейний протокол недоступний" in page.locator(".modbus-table tbody").inner_text()
                            page.get_by_label("Стан декодування").select_option("")
                            assert "Дозвіл увімкнення інвертора" in page.locator(".modbus-table tbody").inner_text()
                            policy=page.locator(".register-policy")
                            assert policy.locator("[data-policy-class]").count()==4
                            assert policy.locator("[data-policy-field]").count()==1
                            page.get_by_label("Стан декодування").select_option("policy:within_budget")
                            assert page.locator(".modbus-table tbody tr").count()==1
                            page.get_by_label("Стан декодування").select_option("")
                            if (width,theme) in ((1440,"dark"),(390,"light")):
                                from manual_rakurs_v166_registers import exercise as extended
                                from manual_rakurs_v166_trace import pages
                                fields=page.request.get(base+"/api/v1/modbus-fields").json()["fields"]
                                assert pages(page,{f["field_key"]:f for f in fields})==([],1)
                                slot=int(page.locator(".register-inventory").get_attribute("data-slot"))
                                extended(page,slot,D1 if slot==1 else D2,"2025-01-03")
                                assert "немає назви в P3" in page.locator(".register-state").text_content()
                            # One real Chromium interaction scenario for the new
                            # opt-in panel, without duplicating it in four modes.
                            if width==1440 and theme=="light":
                                review=page.locator(".wide-cycle-review")
                                assert not review.get_attribute("open")
                                review.locator("summary").first.click()
                                uid=review.get_by_label("UID архівного циклу")
                                latest_button=review.get_by_role("button",name="Останній завершений",exact=True)
                                exact_button=review.get_by_role("button",name="Перевірити UID",exact=True)
                                uid.fill("invalid")
                                exact_button.click()
                                assert "Введіть точний UID" in review.inner_text()
                                with page.expect_response(lambda r:urlsplit(r.url).path=="/api/v1/parallel/wide-review" and not urlsplit(r.url).query) as recent:
                                    latest_button.click()
                                assert recent.value.status==200
                                table=review.locator("table")
                                table.wait_for(state="visible")
                                assert table.locator("tbody tr").count()==3
                                assert uid.input_value()=="v100p_"+"a"*32+"_04"
                                assert "0 W" in table.inner_text()
                                device=review.get_by_label("Інвертор інженерної звірки")
                                result=review.get_by_label("Результат інженерної звірки")
                                device.select_option("2")
                                assert table.locator("tbody tr").count()==2
                                result.select_option("FAIL")
                                assert table.locator("tbody tr").count()==1
                                assert "decoded_field_mismatch" in table.inner_text()
                                result.select_option("PARTIAL")
                                assert table.locator("tbody tr").count()==1
                                assert "exact_sample_or_evidence_missing" in table.inner_text()
                                device.select_option("")
                                result.select_option("outside")
                                assert "p3_9999" in table.inner_text()
                                result.select_option("")
                                with page.expect_response(lambda r:urlsplit(r.url).path=="/api/v1/parallel/wide-review" and "cycle=" in r.url) as exact:
                                    exact_button.click()
                                assert exact.value.status==200
                                review.get_by_text("Цикл: ",exact=False).filter(has_text="archive").wait_for()
                                uid.fill("v100p_"+"b"*32+"_04")
                                with page.expect_response(lambda r:urlsplit(r.url).path=="/api/v1/parallel/wide-review" and "cycle=" in r.url):
                                    exact_button.click()
                                review.get_by_text("Результат: PARTIAL · archive_cycle_not_found_or_incomplete",exact=True).wait_for()
                                assert review.locator("table").count()==0
                                review.locator("summary").first.click()
                                print("RAKURS_WIDE_REVIEW_BROWSER_CONTROLS=PASS")
                        if route=="inverter":
                            page.locator(".equipment-catalog-details > summary").click()
                            page.locator(".equipment-evidence-toggle").click()
                            options=page.get_by_label("Показник обладнання").locator("option").evaluate_all("els=>els.map(e=>e.value)")
                            assert all(k in options for k in ["output_l1_voltage","output_l2_voltage","output_l3_voltage","output_frequency"])
                            hours=page.locator(".product-metric-catalog .metric").filter(has_text="generator_total_hours")
                            assert hours.count()==1 and "5162,3год" in "".join(hours.inner_text().split())
                            assert "Сума лічильників Deye №1 + №2" in hours.inner_text()
                        if route=="load":
                            panel=page.locator(".load-profile")
                            peak=panel.get_by_role("button",name="Макс. 5-хв середнє",exact=False)
                            peak.click()
                            assert "9 кВт" in peak.inner_text()
                            assert panel.locator(".load-phase").count()==0
                            assert "середня потужність" in panel.inner_text() and "фази не підтверджені" not in panel.inner_text()
                            assert panel.get_by_role("button",name="Відкрити в архіві",exact=True).count()==0
                            assert panel.locator(".load-hour:enabled").count()==1
                            assert panel.locator(".load-hour").count()==168
                            panel.locator(".load-hour:enabled").click()
                            panel.get_by_role("button",name="Уся доба",exact=False).click()
                            panel.get_by_text("середня потужність").first.wait_for()
                            assert "Шкала 0–" in panel.inner_text() and "за піком тижня" in panel.inner_text()
                            assert "Повні години тижня: 1 / 168" in panel.inner_text()
                            assert "Нічне базове навантаження" in panel.inner_text()
                            grid_state_panel=panel.locator(".load-grid-state")
                            grid_state_panel.get_by_text("Усі фази ≤30 В",exact=False).first.wait_for()
                            assert "Споживання Офісу за станом мережі" in grid_state_panel.inner_text()
                            assert "Разом за повністю покритими інтервалами" in grid_state_panel.inner_text()
                            assert "Усі фази ≤30 В" in grid_state_panel.inner_text() and "1 кВт·год" in grid_state_panel.inner_text()
                            assert "Частина фаз ≤30 В" in grid_state_panel.inner_text() and "споживання —" in grid_state_panel.inner_text()
                            assert "Не є підтвердженим журналом відключень" in grid_state_panel.inner_text()
                            raw=panel.get_by_role("button",name="Первинні записи · обидва Deye")
                            assert raw.is_enabled()
                            panel.get_by_role("button",name="Зіставити Output / UPS / Load Consumption").click()
                            comparison=panel.locator(".load-phase-comparison")
                            comparison.get_by_text("Deye №2",exact=True).wait_for()
                            assert "Output − UPS" in comparison.inner_text()
                            assert "не середнє значення" in comparison.inner_text()
                            comparison.get_by_text("Первинні слова signed32 · Deye №1",exact=True).click()
                            assert "low 633=65534 · high 691=65535" in comparison.inner_text()
                            comparison.get_by_text("Первинні фазні U/I · Deye №1",exact=True).click()
                            assert "Струм Офісу окремим вимірюванням не підтверджено" in comparison.inner_text()
                            panel.get_by_role("button",name="Пофазна історія вибраної години").click()
                            phase_history=panel.locator(".load-phase-history")
                            phase_history.get_by_text("Пофазна історія · Load Consumption",exact=True).wait_for()
                            assert "1 / 12" in phase_history.inner_text()
                            assert "50 %" in phase_history.inner_text()
                            assert "не коефіцієнт несиметрії струму" in phase_history.inner_text()
                            panel.screenshot(path=str(OUT/f"load-profile-{width}-{theme}.png"))
                        if route=="grid":
                            grid=page.locator(".grid-day")
                            assert "Графік — архів Deye за вибрану добу" in grid.locator(".grid-day-scope").inner_text()
                            assert grid.locator(".grid-day-counts").get_attribute("open") is None
                            grid.get_by_role("button",name="Найбільша різниця між фазами").click()
                            assert "209 В" in grid.locator(".grid-voltage").nth(1).inner_text()
                            phasor=grid.locator(".grid-phasor")
                            selected=phasor.locator(".grid-phasor-body[data-state=available][data-frame='11']")
                            selected.wait_for()
                            assert selected.locator("svg [data-vector='U']").count()==3
                            assert selected.locator("svg [data-vector='I']").count()==3
                            def assert_phasor_labels(panel, expected):
                                labels=panel.locator("svg [data-phasor-label]")
                                assert labels.count()==expected
                                overlaps=panel.locator("svg").evaluate("""svg=>{
                                    const all=q=>[...svg.querySelectorAll(q)];
                                    const labels=all('[data-phasor-label]');
                                    const ticks=all('text').filter(n=>/^\\d+°$/.test(n.textContent));
                                    const box=n=>{const r=n.getBBox();return [r.x,r.y,r.x+r.width,r.y+r.height]};
                                    const hits=(a,b)=>a[0]<b[2]&&a[2]>b[0]&&a[1]<b[3]&&a[3]>b[1];
                                    return labels.flatMap((a,i)=>[...labels.slice(i+1),...ticks]
                                        .filter(b=>hits(box(a),box(b))).map(b=>[a.textContent,b.textContent]));
                                }""")
                                assert not overlaps, overlaps
                            assert_phasor_labels(selected,6)
                            assert selected.locator(".grid-phasor-phase").count()==3
                            assert "209 В" in selected.locator(".grid-phasor-phase").nth(1).inner_text()
                            assert len(set(selected.locator("svg [data-vector='I']").evaluate_all("(nodes)=>nodes.map(n=>n.dataset.length)")))==3
                            assert "ΣQ" in selected.inner_text()
                            assert "розрахункова" in selected.locator("svg").get_attribute("aria-label")
                            assert "22 В" in " ".join(grid.locator(".grid-selected").all_text_contents())
                            assert grid.locator(".grid-inspect tr").count()==(9 if width<=760 else 4)
                            grid.locator(".grid-gap").click()
                            assert "Перший після" in grid.locator(".grid-day-coverage").inner_text()
                            phasor.locator(".grid-phasor-body[data-state=available][data-frame='13']").wait_for()
                            timeline=grid.locator(".grid-timeline[data-grid-timeline=available]")
                            assert timeline.locator("[data-grid-hour-start]").count()==24
                            assert timeline.locator(".weather-stats [data-timeline-state=unknown]").get_attribute("data-seconds")=="86400"
                            grid.get_by_role("button",name="Найбільша різниця між фазами").click()
                            grid.screenshot(path=str(OUT/f"grid-day-{width}-{theme}.png"))
                            assert "230,0 В" in page.locator(".product-phase-grid").inner_text()
                            assert page.locator(".product-technical-bars").count()>=1
                            if (width,theme) in ((1440,"dark"),(390,"light")):
                                from manual_rakurs_v166_grid_frames import observe
                                source=grid.locator(".grid-day-head select")
                                phasor.locator(".grid-phasor-header select").select_option("output-1")
                                output=phasor.locator(".grid-phasor-body[data-state=available][data-frame='11']")
                                output.locator("svg [data-vector='I?']").first.wait_for()
                                assert output.locator("svg [data-vector='I']").count()==0
                                assert output.locator("svg [data-vector='I?']").count()==6
                                assert_phasor_labels(output,9)
                                assert "масштаб не підтверджено" in output.inner_text()
                                phasor.locator(".grid-phasor-header select").select_option("grid-1")
                                output.locator("svg [data-vector='I']").first.wait_for()
                                selected_day=grid.locator(".grid-day-head input[type=date]").input_value()
                                observe(page,2,selected_day,lambda:source.select_option("2"))
                                assert "0 В" in grid.locator(".grid-voltage").first.inner_text()
                                assert "—" in grid.locator(".grid-inspect").inner_text()
                                assert "Поточна мережа" in page.locator(".grid-live-window").inner_text()
                                observe(page,1,selected_day,lambda:source.select_option("1"))
                            ct=grid.locator(".grid-ct-evidence")
                            ct.locator("summary").click()
                            ct.get_by_role("button",name="Читати історію External CT").click()
                            ct.get_by_text("Знакова потужність External CT · Deye №1",exact=True).wait_for()
                            assert "Deye №1: 20 Вт" in ct.inner_text()
                            assert "Deye №2: 20 Вт" in ct.inner_text() and "архівний" in ct.inner_text()
                            assert "Фізичний імпорт / експорт" in ct.inner_text()
                        if route=="pv":
                            panel=page.locator(".solar-analysis")
                            if width<761:
                                panel.locator(".solar-calendar > summary").click()
                            chosen=panel.get_by_role("button",name="2026-11-24 · 18 кВт·год · неповне погодинне покриття")
                            chosen.click()
                            page.locator(".solar-tabs").get_by_role("button",name="MPPT і параметри",exact=True).click()
                            page.get_by_text("Паспорт підключень недоступний. Непідтверджені MPPT не відображаються.",exact=True).wait_for()
                            page.wait_for_selector(".solar-pane-technical .product-metric-catalog .metric")
                            assert page.locator(".solar-tracker-row").count()==0
                            page.locator(".solar-tabs").get_by_role("button",name="Огляд",exact=True).click()
                            panel.locator(".product-echarts[data-engine=echarts]").first.wait_for()
                            assert panel.locator(".product-echarts-canvas").first.evaluate("""el=>{const lines=echarts.getInstanceByDom(el).getOption().series.filter(s=>s.id.startsWith('line-'));return lines.length===2&&lines.every(s=>s.data.length>0)&&lines[0].data.map(p=>p[0]).join(',')===lines[1].data.map(p=>p[0]).join(',');}"""),"PV branches must share interval coordinates"
                            panel.locator(".product-timeseries").first.focus()
                            page.keyboard.press("Home")
                            page.wait_for_function("document.querySelector('.solar-frame-time')?.textContent.includes('00:02:30')")
                            panel.screenshot(path=str(OUT/f"solar-analysis-{width}-{theme}.png"))
                            heatmap=page.locator(".energy-month-heatmap")
                            heatmap.locator("summary").first.click()
                            heatmap.locator('input[type="month"]').fill("2026-01")
                            heatmap.get_by_role("button",name="Побудувати карту").click()
                            heatmap.locator(".energy-heat-cell.zero").wait_for()
                            assert heatmap.locator(".energy-heat-cell.partial").count()==1
                            assert heatmap.locator(".energy-heat-cell.missing").count()==1
                            assert heatmap.locator(".energy-heat-cell.full").count()==2
                            assert heatmap.locator(".energy-heat-cell.full").all_inner_texts()==["0","2"]
                            assert heatmap.locator(".energy-heat-cell.partial").inner_text()=="2"
                            assert "≈" not in " ".join(heatmap.locator(".energy-heat-cell").all_inner_texts())
                            assert "1 точних · 1 оцінених · 1 часткових" in heatmap.inner_text()
                            assert heatmap.locator(".energy-heat-table thead th").first.inner_text()=="Дата"
                            assert heatmap.locator(".energy-heat-table thead th").last.inner_text()=="23"
                            assert heatmap.locator(".energy-heat-table thead th").last.evaluate("(el)=>getComputedStyle(el).position==='static'")
                            if width>=1200:
                                assert heatmap.locator(".energy-heat-table").evaluate("(el)=>el.getBoundingClientRect().width>=el.parentElement.clientWidth-3")
                            heatmap.locator(".energy-heat-cell.zero").click()
                            assert "0 кВт·год" in heatmap.locator(".energy-heat-detail").inner_text()
                            assert heatmap.locator(".energy-heat-cell[tabindex='0']").count()==1
                            heatmap.locator(".energy-heat-cell.zero").press("ArrowRight")
                            assert heatmap.locator(".energy-heat-cell.partial").get_attribute("aria-pressed")=="true"
                            heatmap.locator(".energy-heat-cell.partial").press("End")
                            assert heatmap.locator(".energy-heat-cell.missing").get_attribute("aria-pressed")=="true"
                            heatmap.locator(".energy-heat-cell.missing").press("Home")
                            assert heatmap.locator(".energy-heat-cell.zero").get_attribute("aria-pressed")=="true"
                            assert heatmap.locator(".energy-heat-cell[tabindex='0']").count()==1
                            heatmap.screenshot(path=str(OUT/f"energy-heatmap-{width}-{theme}.png"))
                            heatmap.get_by_label("Показник теплової карти").select_option("load")
                            heatmap.get_by_role("button",name="Побудувати карту").click()
                            heatmap.get_by_text("Офіс · 1 точних",exact=False).wait_for()
                            heatmap.locator(".energy-heat-cell.full[title*=\"Оцінені межі\"]").click()
                            assert "4 кВт·год" in heatmap.locator(".energy-heat-detail").inner_text()
                            assert "Deye №1" in heatmap.locator(".energy-heat-detail").inner_text()
                            assert "Deye №2" in heatmap.locator(".energy-heat-detail").inner_text()
                            assert page.locator(".product-mppt").count()==1
                            assert page.locator(".product-mppt .product-phase-card").count()==0
                            assert "Непідтверджені MPPT не відображаються." in page.locator(".product-mppt").inner_text()
                            assert page.locator(".solar-pane:visible").count()==1
                            assert panel.locator(".product-chart-legend").count()==0
                            page.locator(".solar-tabs").get_by_role("button",name="Погода",exact=True).click()
                            page.locator(".product-forecast summary").click()
                            page.wait_for_selector(".product-forecast .product-echarts[data-engine=echarts]")
                            assert page.locator(".product-forecast .weather-stat").count()==7
                            pv=page.locator(".solar-independent-forecast")
                            pv.locator("summary").click()
                            pv.locator(".weather-stat").first.wait_for()
                            assert "DC потужність не задана" in pv.inner_text()
                            assert "часткове покриття" in pv.inner_text()
                            pv.screenshot(path=str(OUT/f"solar-independent-forecast-{width}-{theme}.png"))
                            page.route("**/api/v1/weather/pv-forecast",lambda route:route.fulfill(json={"state":"not_configured","arrays":[],"readiness":{"site_state":"configured","profile_state":"configured","forecast_state":"not_configured","ready_to_configure":False,"slots":[{"slot":1,"missing_fields":["kwp"]},{"slot":2,"missing_fields":["tilt","kwp"]}]}}))
                            pv.get_by_role("button",name="Оновити прогноз PV").click()
                            pv.get_by_text("Потрібно підтвердити: DC-потужність",exact=True).wait_for()
                            assert "Потрібно підтвердити: нахил, DC-потужність" in pv.inner_text()
                            page.unroute("**/api/v1/weather/pv-forecast")
                            pv.locator("summary").click()
                            status=page.locator(".weather-source-status")
                            status.locator("summary").first.click()
                            status.locator("tbody tr").first.wait_for()
                            assert "Часткове покриття" in status.inner_text()
                            assert "Частковий імпорт" in status.inner_text()
                            assert "Помилка" in status.inner_text()
                            assert "GHI" in status.inner_text()
                            assert "мітки часу" in status.inner_text()
                            assert status.locator(".weather-source-warning").count()>=1 and "немає 12 год" in status.locator(".weather-source-warning").first.inner_text()
                            status.locator("details summary").click()
                            assert "2025-01-01" in status.inner_text()
                            status.screenshot(path=str(OUT/f"weather-status-{width}-{theme}.png"))
                            status.locator("summary").first.click()
                            assert page.locator(".weather-hourly tbody tr").count()==3
                            page.locator(".product-weather-history summary").click()
                            page.wait_for_selector(".product-weather-history .weather-stat")
                            assert page.locator(".product-weather-history .weather-stat").count()>=6
                            assert "NASA POWER" in page.locator(".product-weather-history").inner_text()
                            assert page.locator(".product-weather-history .weather-hourly tbody tr").count()==2
                            assert page.locator(".product-weather-history [data-calendar-state]").count()==2
                            assert page.locator(".product-weather-history [data-weather-calendar]").get_attribute("data-expected-hours")=="2"
                            assert page.locator(".product-weather-history [data-weather-risk=month]").count()==1
                            weather=page.locator(".product-weather-history")
                            weather.locator("[data-weather-chart='wind_ms'] .product-echarts[data-engine='echarts']").wait_for()
                            weather.locator("[data-weather-chart='precipitation_mm'] .product-echarts[data-engine='echarts']").wait_for()
                            assert weather.locator("[data-weather-chart]").count()>=5
                            assert weather.locator("[data-weather-chart='wind_ms'] .product-echarts-canvas").evaluate("el=>{const o=echarts.getInstanceByDom(el).getOption();return o.series.find(s=>s.id==='line-0').data.every(p=>p[1]===null)&&o.xAxis[0].max===7200000000;}")
                            wind=weather.locator("[data-weather-chart='wind_ms'] .product-echarts")
                            wind.press("Home")
                            stamp=wind.get_attribute("data-stamp")
                            assert stamp.startswith("2026-11-24T22:00:00")
                            assert weather.locator("[data-weather-chart='ghi_wh_m2'] .product-echarts").get_attribute("data-stamp")==stamp
                            wind.press("End")
                            assert weather.locator("[data-weather-chart='precipitation_mm'] .product-echarts").get_attribute("data-stamp")==wind.get_attribute("data-stamp")
                            import csv as weather_csv
                            with page.expect_download() as nasa_export:
                                page.locator(".product-weather-history").get_by_role("button",name="Експорт CSV",exact=True).click()
                            with nasa_export.value.path().open(encoding="utf-8-sig",newline="") as stream:
                                nasa_rows=list(weather_csv.DictReader(stream))
                            assert len(nasa_rows)==12
                            assert all(r["source"]=="NASA POWER" for r in nasa_rows)
                            assert all(r["complete_value"]=="0" and r["available_value"]=="0" for r in nasa_rows if r["field"]=="ghi_wh_m2")
                            assert all(r["complete_value"]=="" and r["available_value"]=="" for r in nasa_rows if r["field"]=="wind_ms")
                            weather.locator("select").first.select_option("day")
                            weather.locator("[data-weather-risk=day]").wait_for()
                            assert weather.locator("[data-risk-kind=ice]").get_attribute("data-risk-known")=="1"
                            assert weather.locator("[data-risk-kind=ice]").get_attribute("data-risk-flagged")=="1"
                            assert weather.locator("[data-risk-kind=cold]").get_attribute("data-risk-known")=="1"
                            assert weather.locator("[data-risk-kind=cold]").get_attribute("data-risk-flagged")=="1"
                            assert weather.locator("[data-risk-start][data-risk-ice=unknown][data-risk-cold=unknown]").count()==1
                            assert weather.locator("[data-risk-start][data-risk-ice=possible][data-risk-cold=possible]").count()==1
                            page.locator(".solar-tabs").get_by_role("button",name="Сонячний ресурс",exact=True).click()
                            assert page.locator(".product-cams-history select").first.input_value()=="day"
                            assert page.locator(".product-cams-history input[type=date]").input_value()==weather.locator("input[type=date]").first.input_value()
                            assert page.locator(".product-cams-history input[type=date]").input_value().startswith("2026-11-")
                            page.locator(".product-cams-history > summary").click()
                            page.wait_for_selector(".product-cams-history .weather-stat")
                            assert "Доповнений ряд" in page.locator(".product-cams-history").inner_text()
                            assert page.locator(".product-cams-history .weather-hourly tbody tr").count()==1
                            coverage=page.locator(".product-cams-history [data-weather-coverage]")
                            assert coverage.all_text_contents()==["1","1","1","0"]
                            assert page.locator(".product-cams-history [data-weather-calendar]").get_attribute("data-expected-hours")=="1"
                            with page.expect_download() as cams_export:
                                page.locator(".product-cams-history").get_by_role("button",name="Експорт CSV",exact=True).click()
                            with cams_export.value.path().open(encoding="utf-8-sig",newline="") as stream:
                                cams_rows=list(weather_csv.DictReader(stream))
                            assert {r["source"] for r in cams_rows}=={"NASA POWER","CAMS","NASA+CAMS (NASA priority)"}
                            assert len(cams_rows)==17
                            assert len({(r["start_utc"],r["source"],r["field"]) for r in cams_rows})==17
                            cams_fields={r["field"]:r for r in cams_rows if r["source"]=="CAMS"}
                            assert set(cams_fields)=={"toa_wh_m2","clear_wh_m2","clear_bhi_wh_m2","clear_dhi_wh_m2","clear_bni_wh_m2","ghi_wh_m2","bhi_wh_m2","dhi_wh_m2","bni_wh_m2","reliability_mean","reliability_below_one"}
                            assert cams_fields["ghi_wh_m2"]["complete_value"]=="100"
                            assert cams_fields["clear_wh_m2"]["complete_value"]=="200"
                            assert next(r for r in cams_rows if r["source"]=="CAMS" and r["field"]=="bhi_wh_m2")["complete_value"]=="70"
                            assert next(r for r in cams_rows if r["field"]=="source_hours_cams")["available_value"]=="0"
                            page.locator(".solar-tabs").get_by_role("button",name="Оптимізація",exact=True).click()
                            page.locator(".product-poa-history > summary").click()
                            page.locator(".solar-scenario-charts > summary").click()
                            page.wait_for_selector(".product-poa-history .weather-stat")
                            assert page.locator(".product-poa-history .weather-stat").count()==7
                            assert "Потрібна DC потужність" in page.locator(".product-poa-history").inner_text()
                            poa=page.locator(".product-poa-history")
                            assert poa.locator("input[type=number]").count()==19
                            geometry=poa.locator(".solar-array-geometry")
                            assert geometry.locator("svg").count()==2
                            tilt=poa.get_by_label("Deye 1 · нахил, °")
                            azimuth=poa.get_by_label("Deye 1 · азимут, °")
                            original_tilt,original_azimuth=tilt.input_value(),azimuth.input_value()
                            tilt.fill("0")
                            azimuth.fill("360")
                            assert geometry.locator("svg").first.get_attribute("aria-label")=="PV1 · нахил 0°, азимут 0°"
                            tilt.fill("90")
                            assert geometry.locator("svg").first.get_attribute("aria-label")=="PV1 · нахил 90°, азимут 0°"
                            tilt.fill("")
                            assert "некоректна геометрія" in geometry.locator("svg").first.get_attribute("aria-label")
                            tilt.fill(original_tilt)
                            azimuth.fill(original_azimuth)
                            tilt2=poa.get_by_label("Deye 2 · нахил, °")
                            azimuth2=poa.get_by_label("Deye 2 · азимут, °")
                            previous2=(tilt2.input_value(),azimuth2.input_value())
                            tilt2.fill("95")
                            azimuth2.fill("130")
                            assert geometry.locator("svg").last.get_attribute("aria-label")=="PV2 · нахил 95°, азимут 130°"
                            assert tilt2.evaluate("el=>el.validity.valid")
                            tilt2.fill(previous2[0])
                            azimuth2.fill(previous2[1])
                            geometry.screenshot(path=str(OUT/f"poa-array-geometry-{width}-{theme}.png"))
                            poa.get_by_label("PV2 · NOCT, °C").fill("55")
                            poa.get_by_label("PV1 · пропускання прямого, 0–1").fill("0.8")
                            poa.get_by_label("PV1 · горизонт, 12 кутів (°)").fill("30,0,0,0,0,0,0,0,0,0,0,0")
                            assert poa.locator(".solar-horizon-preview").count()==0
                            with page.expect_request(lambda r:"/weather/poa/optimize?" in r.url and "noct2=55" in r.url and "noct1=45" in r.url and "beam_transmission1=0.8" in r.url and "beam_transmission2=1" in r.url and "horizon1=30%2C0" in r.url and "horizon2=0%2C0" in r.url):
                                poa.get_by_role("button",name="Порівняти 19 кутів").click()
                            poa.locator(".solar-candidate-details summary").first.wait_for()
                            assert poa.locator(".solar-candidate-details[open]").count()==0
                            for summary in poa.locator(".solar-candidate-details summary").all():
                                summary.click()
                            poa.locator("tbody tr").first.wait_for()
                            assert poa.locator("tbody tr").count()==38
                            assert poa.locator(".solar-tilt-chart svg").count()==1
                            assert poa.get_by_text("найкращий серед перевірених: 35°",exact=False).count()==2
                            assert "8758 / 8760 спільних годин" in poa.inner_text()
                            assert poa.locator("tbody tr").filter(has_text="35° ★").count()==2
                            poa.screenshot(path=str(OUT/f"poa-optimizer-{width}-{theme}.png"))
                            # POA results are invalidated by edits; explicitly recalculate before export.
                            poa.get_by_role("button",name="Розрахувати",exact=True).click()
                            poa.locator(".solar-scenario-charts .weather-stat").first.wait_for()
                            assert poa.get_by_role("button",name="Експорт JSON").count()==2
                            assert poa.get_by_role("button",name="Експорт Excel").count()==2
                            assert poa.get_by_role("button",name="Друк / PDF").count()==2
                            # Complete annual server fixture, then a deliberately incomplete month.
                            annual_months=[{"month":m,"hours":720,"expected_hours":720,"arrays":[{"slot":slot,"candidates":[{"tilt":t,"specific_kwh_kwp":float(100-abs(t-30))} for t in range(0,91,5)]} for slot in (1,2)]} for m in range(1,13)]
                            annual_candidates=[{"tilt":t,"poa_wh_m2":1000.0,"specific_kwh_kwp":float(12*(100-abs(t-30))),"scenario_kwh":None} for t in range(0,91,5)]
                            annual_plans=[{"max_changes":0,"tilts":[30]*12,"changes":0,"specific_kwh_kwp":1200.0,"gain_pct":42.8571},{"max_changes":2,"tilts":[45]*3+[15]*5+[45]*4,"changes":2,"specific_kwh_kwp":1020.0,"gain_pct":21.4286}]
                            annual={"state":"available","hours":8640,"expected_hours":8640,"complete":True,"annual_eligible":True,"monthly":annual_months,"scenario":{"arrays":[{"slot":1,"kwp":19.6},{"slot":2,"kwp":None}]},"strategies":[{"slot":slot,"plans":annual_plans} for slot in (1,2)],"arrays":[{"slot":slot,"candidates":annual_candidates,"baseline":annual_candidates[12],"best_tilts":[30],"best_available":annual_candidates[6],"gain_pct":42.8571} for slot in (1,2)]}
                            annual_url="**/api/v1/weather/poa/optimize?*"
                            page.route(annual_url,lambda route:route.fulfill(json=annual))
                            poa.get_by_label("Оптимізація",exact=True).select_option("year")
                            poa.get_by_role("button",name="Порівняти 19 кутів").click()
                            calendars=poa.locator(".solar-season-calendar")
                            calendars.last.wait_for()
                            assert calendars.count()==2
                            assert calendars.first.locator("svg rect").count()==12
                            assert calendars.first.locator("svg circle").count()==2
                            assert calendars.first.get_by_text("Сценарний виробіток",exact=True).count()==1
                            assert calendars.last.get_by_text("Сценарний виробіток",exact=True).count()==0
                            calendars.first.get_by_label("PV1 · стратегія").select_option("0")
                            assert calendars.first.locator("svg circle").count()==0
                            assert calendars.last.locator("svg circle").count()==2
                            heat=poa.locator(".solar-tilt-heatmap").first
                            heat.locator("summary").click()
                            heat.get_by_label("PV1 · шкала карти").select_option("relative")
                            assert heat.locator("tbody tr").nth(6).locator("td").first.inner_text()=="100%"
                            calendars.first.screenshot(path=str(OUT/f"solar-season-calendar-{width}-{theme}.png"))
                            annual["monthly"][0]["hours"]=700
                            annual["hours"]=8620
                            annual["complete"]=False
                            annual["annual_eligible"]=False
                            annual["strategies"]=[]
                            poa.get_by_role("button",name="Порівняти 19 кутів").click()
                            poa.get_by_text("Річні графіки регулювання доступні лише",exact=False).wait_for()
                            assert calendars.count()==0
                            heat=poa.locator(".solar-tilt-heatmap").first
                            heat.locator("summary").click()
                            assert "*" in heat.locator("tbody tr").nth(6).locator("td").first.inner_text()
                            heat.get_by_label("PV1 · шкала карти").select_option("relative")
                            assert heat.locator("tbody tr").nth(6).locator("td").first.inner_text()=="—"
                            assert heat.locator("tbody tr").nth(6).locator("td").nth(1).inner_text()=="100%"
                            # A geometry result may include over-vertical candidates and unequal grids.
                            annual["monthly"][0]["hours"]=720
                            annual["hours"]=8640
                            annual["complete"]=True
                            annual["annual_eligible"]=True
                            ninety_five={"tilt":95,"poa_wh_m2":1000.0,"specific_kwh_kwp":100.0,"scenario_kwh":None}
                            annual["arrays"][1]["candidates"]=[ninety_five]
                            annual["arrays"][1]["baseline"]=ninety_five
                            annual["arrays"][1]["best_tilts"]=[95]
                            annual["arrays"][1]["best_available"]=ninety_five
                            annual["scenario"]["arrays"][1]["tilt_bounds"]={"min":95,"max":95,"verified":False}
                            for m in annual["monthly"]:
                                m["arrays"][1]["candidates"]=[{"tilt":95,"specific_kwh_kwp":100.0}]
                            annual["strategies"]=[{"slot":1,"plans":annual_plans},{"slot":2,"plans":[{"max_changes":0,"tilts":[95]*12,"changes":0,"specific_kwh_kwp":1200.0,"gain_pct":0}]}]
                            poa.get_by_role("button",name="Порівняти 19 кутів").click()
                            calendars.last.locator("svg rect").last.wait_for()
                            assert calendars.last.locator("svg rect").count()==12
                            assert "95°" in calendars.last.inner_text()
                            heat=poa.locator(".solar-tilt-heatmap").last
                            heat.locator("summary").click()
                            assert heat.locator("tbody tr").count()==1
                            assert heat.locator("tbody tr th").inner_text()=="95°"
                            assert poa.locator(".solar-tilt-chart svg").evaluate("svg=>Array.from(svg.querySelectorAll('circle')).every(c=>Number(c.getAttribute('cx'))<=617)")
                            page.unroute(annual_url)
                            print("RAKURS_V79_SEASON_CALENDAR_AND_RELATIVE_HEATMAP=PASS")
                            comparison=page.locator(".solar-year-comparison")
                            comparison.locator("summary").click()
                            comparison.get_by_role("button",name="Порівняти роки").click()
                            comparison.locator("tbody tr").first.wait_for()
                            assert comparison.locator("tbody tr").count()==12
                            assert "100 / 8760 спільних годин" in comparison.inner_text()
                            assert comparison.get_by_role("button",name="Експорт JSON").count()==1
                            comparison.screenshot(path=str(OUT/f"solar-year-comparison-{width}-{theme}.png"))
                            if width>=1366:
                                import zipfile
                                from xml.etree import ElementTree as ET
                                with page.expect_download() as dl:
                                    comparison.get_by_role("button",name="Експорт Excel").click()
                                downloaded=dl.value
                                assert downloaded.suggested_filename.endswith(".xlsx")
                                target=OUT/f"solar-year-comparison-{width}.xlsx"
                                downloaded.save_as(str(target))
                                ns={"s":"http://schemas.openxmlformats.org/spreadsheetml/2006/main"}
                                with zipfile.ZipFile(target) as z:
                                    assert z.testzip() is None
                                    for filename in z.namelist():
                                        if filename.endswith((".xml",".rels")):ET.fromstring(z.read(filename))
                                    book=ET.fromstring(z.read("xl/workbook.xml"))
                                    assert len(book.findall(".//s:sheet",ns))>=3
                                    sheets=[ET.fromstring(z.read(n)) for n in z.namelist() if n.startswith("xl/worksheets/sheet")]
                                    assert book.find(".//s:sheet",ns).get("name")=="Паспорт"
                                    assert any(c.find("s:v",ns) is not None and c.get("t") is None for s in sheets for c in s.findall(".//s:c",ns))
                                    assert all(not s.findall(".//s:f",ns) for s in sheets)
                                    assert any("Години" in (t.text or "") for s in sheets for t in s.findall(".//s:t",ns))
                                page.evaluate("window.__rakursOriginalPrint=window.print;window.print=()=>{}")
                                comparison.get_by_role("button",name="Друк / PDF").click()
                                print_report=page.locator("body > .solar-print-report")
                                assert print_report.count()==1
                                assert "Міжрічне порівняння" in print_report.text_content()
                                page.emulate_media(media="print")
                                assert print_report.is_visible() and not page.locator(".layout").is_visible()
                                pdf=page.pdf(path=str(OUT/f"solar-year-comparison-{width}.pdf"),prefer_css_page_size=True,print_background=True)
                                assert pdf.startswith(b"%PDF-") and len(pdf)>5000
                                page.evaluate("window.dispatchEvent(new Event('afterprint'));window.print=window.__rakursOriginalPrint")
                                page.emulate_media(media="screen")
                                assert print_report.count()==0 and page.locator(".layout").is_visible()
                                print("RAKURS_V61_NATIVE_XLSX_AND_PRINT_PDF=PASS")
                            multi=page.locator(".solar-multiyear")
                            multi.locator("summary").click()
                            multi.get_by_role("button",name="Оптимізувати за роками").click()
                            multi.locator("tbody tr").first.wait_for()
                            assert multi.locator("tbody tr").count()==12
                            assert "Недостатнє покриття" in multi.inner_text()
                            assert "15°" in multi.inner_text()
                            multi.screenshot(path=str(OUT/f"solar-multiyear-{width}-{theme}.png"))
                            pvcomp=page.locator(".solar-pv-comparison")
                            pvcomp.locator("summary").first.click()
                            pvcomp.get_by_role("button",name="Порівняти виробіток").click()
                            pvcomp.locator(".weather-stat").first.wait_for()
                            assert "Абсолютний сценарій недоступний" in pvcomp.inner_text()
                            assert "1 / 24 год" in pvcomp.inner_text()
                            assert pvcomp.locator(".solar-export-actions button").count()==3
                            pvcomp.screenshot(path=str(OUT/f"solar-pv-comparison-{width}-{theme}.png"))
                            accuracy=page.locator(".solar-forecast-accuracy")
                            accuracy.locator("summary").click()
                            accuracy.get_by_role("button",name="Перевірити прогноз").click()
                            accuracy.get_by_text("WAPE",exact=True).first.wait_for()
                            assert "1 зіставлених / 1 прогнозованих / 24 завершених годин" in accuracy.inner_text()
                            assert "0 зіставлених / 0 прогнозованих / 24 завершених годин" in accuracy.inner_text()
                            assert accuracy.locator(".weather-stat").count()==15
                            assert "Збережені випуски" in accuracy.inner_text()
                            assert "1 / 2" in accuracy.inner_text()
                            assert "1 завершених / 2 майбутніх годин" in accuracy.inner_text()
                            accuracy.get_by_label("Горизонт прогнозу").select_option("12-24")
                            with page.expect_request(lambda r:"/weather/pv-forecast/accuracy?" in r.url and "lead_band=12-24" in r.url):
                                accuracy.get_by_role("button",name="Перевірити прогноз").click()
                            accuracy.get_by_text("WAPE",exact=True).first.wait_for()
                            accuracy.screenshot(path=str(OUT/f"solar-forecast-accuracy-{width}-{theme}.png"))

                            page.locator(".solar-tabs").get_by_role("button",name="Погода",exact=True).click()
                            assert page.locator(".product-forecast .product-echarts-canvas").first.evaluate("(el)=>echarts.getInstanceByDom(el).getOption().series.filter(s=>s.id.startsWith('line-')).length")==2
                        if route=="events":
                            page.wait_for_function("""()=>document.querySelector('select[aria-label="Інвертор"]')!==null || document.querySelector(".events-list")!==null""").dispose()
                            page.wait_for_function("""()=>performance.getEntriesByType('resource').some(e=>new URL(e.name).pathname==='/api/v1/batches')""").dispose()
                            assert page.evaluate("""()=>performance.getEntriesByType('resource').filter(e=>new URL(e.name).pathname==='/api/v1/parallel').length""")==1
                            if width==1440 and theme=="dark":
                                from manual_rakurs_v173_controls import event_controls
                                page.wait_for_function("()=>document.querySelectorAll('.event-filter select:nth-child(2) option').length===3")
                                event_controls(page,lambda k,v:print(k,v))
                                bar=page.locator(".event-filter")
                                search=bar.get_by_label("Пошук подій")
                                search.fill("%_!")
                                bar.get_by_role("button",name="Знайти").click()
                                page.wait_for_function("document.querySelectorAll('.events-list [data-event-id]').length===50")
                                first=page.locator(".events-list [data-event-id]").evaluate_all("els=>els.map(e=>e.dataset.eventId)")
                                assert len(set(first))==50
                                bar.get_by_role("button",name="Далі",exact=True).click()
                                page.wait_for_function("document.querySelectorAll('.events-list [data-event-id]').length===1")
                                assert page.locator(".events-list [data-event-id]").get_attribute("data-event-id") not in first
                                bar.get_by_role("button",name="Назад",exact=True).click()
                                page.wait_for_function("document.querySelectorAll('.events-list [data-event-id]').length===50")
                                assert page.locator(".events-list [data-event-id]").evaluate_all("els=>els.map(e=>e.dataset.eventId)")==first
                                search.fill("")
                                bar.get_by_role("button",name="Знайти").click()
                                page.wait_for_function("document.querySelectorAll('.events-list [data-event-id]').length===0")
                            if (width,theme) in ((1440,"dark"),(390,"light")):
                                from manual_rakurs_v166_channels import exercise
                                exercise(page,"2026-11-25")
                                page.locator(".channel-journal summary").click()
                            tl=page.locator(".state-timeline")
                            assert tl.locator(".state-key-observed").inner_text()=="Є архівні записи"
                            assert tl.get_by_label("Період історії станів").locator('option[value="168"]').count()==1
                            assert page.get_by_label("Пошук подій").count()==1
                            assert "Проміжки без вимірювань" in tl.locator(".state-provenance").inner_text()
                            tl.locator(".state-active").first.click()
                            assert "81 %" in tl.locator(".state-detail > strong").inner_text()
                            assert "Запис не з обладнання" in tl.locator(".state-detail > strong").inner_text()
                            assert "Межа відновлення 73 %" in tl.locator(".state-detail").inner_text()
                            assert tl.locator(".state-row").count()==3
                            assert tl.locator(".state-unknown").count()>0
                            tl.screenshot(path=str(OUT/f"events-states-{width}-{theme}.png"))
                            page.wait_for_selector(".product-alert-center .product-energy-row")
                            assert "Монітор працює" in page.locator(".product-alert-center").inner_text()
                            if width==1440 and theme=="dark":
                                journal=page.locator(".operational-incident-journal")
                                journal.locator("summary").click()
                                journal.locator('[data-incident-id="1"]').wait_for()
                                groups=page.locator(".operational-telemetry-groups")
                                groups.locator("summary").first.click()
                                group=groups.locator(".telemetry-group")
                                group.locator("summary").click()
                                assert group.get_attribute("data-freshness")=="normal"
                                assert group.get_attribute("data-cadence")=="active"
                                assert "Офіс" in group.locator("tbody").inner_text()
                            page.get_by_label("Важливість подій").select_option("critical")
                            page.wait_for_function("document.querySelector(\".event-count-card strong\").textContent !== \"…\"")
                        if route=="system":
                            assert page.locator(".product-health").count()==1
                            cards=page.locator(".system-service-grid .product-phase-card")
                            assert cards.count()==5
                            live=cards.filter(has_text="Телеметрія в реальному часі")
                            assert live.count()==1
                            assert live.locator("strong").inner_text()=="Очікування вимірювань"
                            assert "Архів вимірювань" in page.locator("main").inner_text()
                            assert page.locator(".system-device-grid .product-phase-card").count()==2
                            assert page.evaluate("""()=>performance.getEntriesByType('resource').filter(e=>new URL(e.name).pathname==='/api/v1/status').length""")==1
                            assert "Немає доступних циклів" in page.locator(".capture-review").inner_text()
                        if route=="archive":
                            assert page.locator("input[type=datetime-local]").last.input_value()=="2026-11-25T02:16"
                            wb=page.locator(".archive-workbench")
                            if width<=760:
                                wb.get_by_text("Показники й період",exact=True).click()
                            original_inputs=wb.locator("input[type=datetime-local]").evaluate_all("els=>els.map(e=>e.value)")
                            wb.get_by_role("button",name="Попередній період").click()
                            assert wb.locator("input[type=datetime-local]").evaluate_all("els=>els.map(e=>e.value)")!=original_inputs
                            wb.get_by_role("button",name="Наступний період").click()
                            assert wb.locator("input[type=datetime-local]").evaluate_all("els=>els.map(e=>e.value)")==original_inputs
                            wb.locator(".archive-series-summary > div").first.wait_for()
                            wb.get_by_label("Джерело",exact=True).select_option(D2)
                            wb.get_by_role("button",name="Додати показник поруч").click()
                            wb.get_by_label("Показник",exact=True).select_option("battery_soc")
                            wb.get_by_role("button",name="Додати показник поруч").click()
                            page.wait_for_function("document.querySelectorAll('.archive-plots .product-timeseries').length === 2")
                            wb.get_by_role("button",name="Попередній запис").click()
                            assert len(set(wb.locator(".product-chart-label").all_text_contents()))==1
                            assert wb.locator(".archive-series-summary > div").count()==3
                            assert wb.locator(".archive-point-quality").count()==3
                            assert any("Запис не з обладнання" in t for t in wb.locator(".archive-point-quality").all_text_contents())
                            with page.expect_download() as exported:
                                wb.get_by_role("button",name="Експорт CSV").click()
                            csv=Path(exported.value.path()).read_text(encoding="utf-8-sig")
                            assert "observed_at_utc" in csv and "[%]" in csv and ".000786Z" in csv and ".000785Z" in csv
                            context.grant_permissions(["clipboard-read","clipboard-write"])
                            wb.get_by_role("button",name="Скопіювати посилання").click()
                            link=page.evaluate("navigator.clipboard.readText()")
                            chosen=wb.locator(".period-reading").inner_text()
                            assert link.count("s=")==3
                            page.goto(link)
                            page.wait_for_function("document.querySelectorAll('.archive-plots .product-timeseries').length === 2")
                            assert wb.locator(".period-reading").inner_text()==chosen
                            wb.screenshot(path=str(OUT/f"archive-multi-{width}-{theme}.png"))
                        if route in {"history","archive","trends","parallel"}:
                            chart=page.locator("#content .product-timeseries").first
                            label=chart.locator(".product-chart-label")
                            # Earlier interactions may already have selected Home.
                            # Verify both endpoints on the same actual chart rather
                            # than assuming an initial cursor position or DOM order.
                            chart.focus()
                            page.keyboard.press("End")
                            end_stamp=chart.get_attribute("data-stamp")
                            end_label=label.text_content()
                            page.keyboard.press("Home")
                            start_stamp=chart.get_attribute("data-stamp")
                            assert start_stamp and end_stamp and start_stamp<end_stamp, (route,start_stamp,end_stamp)
                            assert label.text_content()!=end_label,route
                            page.keyboard.press("End")
                            assert chart.get_attribute("data-stamp")==end_stamp,route
                        if route in {"pv","battery","grid","load","inverter"}:
                            if route=="pv":
                                page.locator(".solar-tabs").get_by_role("button",name="MPPT і параметри",exact=True).click()
                            if route=="battery":
                                page.locator(".battery-tabs").get_by_role("button",name="Усі параметри",exact=True).click()
                            search=page.locator(".catalog-controls input")
                            if route in {"pv","grid","load","inverter"}:
                                assert page.locator(".equipment-metric-graph:visible").count()>0
                            search.fill("неможливий_ключ")
                            assert page.locator(".product-metric-catalog .metric:visible").count() == 0
                            search.fill("")
                            assert 0 < page.locator(".product-metric-catalog .metric:visible").count() <= 40
                            if route=="battery":
                                inventory=page.locator(".battery-catalog-coverage")
                                assert int(inventory.get_attribute("data-total"))==page.locator(".product-metric-catalog .metric").count()
                                states=("recorded","stale","missing","excluded","not_checked")
                                assert sum(int(inventory.get_attribute("data-"+k.replace("_","-")) or inventory.evaluate("(e,k)=>e.dataset[k]",k)) for k in states)==int(inventory.get_attribute("data-total"))
                                availability=page.get_by_label("Доступність параметрів АКБ")
                                availability.select_option("not_checked")
                                assert page.locator(".product-metric-catalog .metric:visible:not([data-availability='not_checked'])").count()==0
                                availability.select_option("")
                                mode=page.get_by_label("Режим каталогу АКБ")
                                mode.select_option("operational")
                                assert page.locator(".product-metric-catalog .metric:visible:not([data-availability='recorded'])").count()==0
                                mode.select_option("all")
                                group=page.get_by_label("Група показників обладнання")
                                group.select_option("bms_module_1")
                                assert page.locator(".product-metric-catalog .metric:visible").count()==3
                                assert "Модуль 1" in page.locator(".product-metric-catalog").inner_text()
                                group.select_option("")
                            if route=="pv":
                                page.locator(".solar-tabs").get_by_role("button",name="Огляд",exact=True).click()
                            if route=="battery":
                                page.locator(".battery-tabs").get_by_role("button",name="Огляд і комірки",exact=True).click()
                                assert page.locator(".battery-pane:visible").count()==1
                        if route=="settings":
                            cards=page.locator(".settings-inverter-card")
                            assert cards.count()>=2
                            assert cards.first.locator(".settings-fields").is_hidden()
                            cards.first.locator("summary").click()
                            assert cards.first.locator(".settings-fields").is_visible()
                            cards.first.locator("summary").click()
                            assert cards.first.locator(".settings-fields").is_hidden()
                            guide=page.locator(".settings-instructions")
                            assert guide.locator(".shared-bus-rules").is_hidden()
                            guide.locator("summary").click()
                            assert guide.locator(".shared-bus-rules").is_visible()
                        if route=="parallel":
                            assert page.locator(".parallel-device").count()==2
                            assert page.locator(".parallel-devices").evaluate("(el)=>Boolean(el.compareDocumentPosition(document.querySelector('.pair-comparison')) & Node.DOCUMENT_POSITION_FOLLOWING)")
                            assert page.locator(".pair-shared").count()==4
                            assert page.locator(".pair-report").count()==4
                            assert page.locator(".parallel-reading").count()==6
                            balance=page.locator(".parallel-energy-balance")
                            balance.locator("summary").first.click()
                            balance.get_by_text("Нев'язка",exact=True).wait_for()
                            assert "11 кВт·год" in balance.inner_text()
                            assert "1 / 24" in balance.inner_text()
                            assert "не дорівнює виміряним втратам" in balance.inner_text()
                            flow=balance.locator(".product-balance-flow")
                            flow.locator("svg").wait_for()
                            assert flow.locator("button[data-flow]").count()==8
                            assert flow.locator("svg text[data-flow-value]").count()==8
                            assert flow.locator("svg text[data-flow-value=residual]").text_content()=="2 кВт·год"
                            flow.locator("button[data-flow=residual]").click()
                            assert flow.locator("button[data-flow=residual]").get_attribute("aria-pressed")=="true"
                            assert "2 кВт·год" in flow.locator("[role=status]").inner_text()
                            flow.locator("button[data-flow=residual]").click()
                            assert flow.locator("button[data-flow=residual]").get_attribute("aria-pressed")=="false"
                            balance.get_by_text("Порівняння періодів · Доба",exact=True).click()
                            balance.get_by_label("Дата періоду порівняння").fill("2026-11-24")
                            balance.get_by_role("button",name="Порівняти",exact=True).click()
                            balance.get_by_text("Неповне покриття: зміна не розраховується.",exact=False).wait_for()
                            comparison=balance.locator("details").filter(has_text="Порівняння періодів").first
                            assert comparison.locator("tbody tr").count()==7
                            assert all(row.locator("td").nth(3).inner_text()=="—" and row.locator("td").nth(4).inner_text()=="—" for row in comparison.locator("tbody tr").all())
                            flow.screenshot(path=str(OUT/f"balance-flow-{width}-{theme}.png"))
                            assert "Профіль споживання" in balance.inner_text()
                            assert "Сальдо мережі" in balance.inner_text()
                            assert "валова сума гілок" in balance.inner_text()
                            assert "1 оцінених" in balance.inner_text()
                            balance.screenshot(path=str(OUT/f"energy-balance-{width}-{theme}.png"))
                            inv=page.locator(".parallel-inverter-analytics")
                            inv.locator("summary").first.click()
                            inv.get_by_text("Чотири MPPT",exact=True).wait_for()
                            assert inv.locator("table").nth(1).locator("tbody tr").count()==4
                            assert "не дають ККД" in inv.inner_text()
                            assert inv.get_by_text("Порівняння за узгодженими часовими парами",exact=True).is_visible()
                            pairs=inv.locator("table").nth(2).locator("tbody tr")
                            assert pairs.count()==5
                            assert all(r.locator("td").nth(1).inner_text()=="1" for r in pairs.all())
                            assert "не доказ одночасного фізичного вимірювання" in inv.inner_text()
                            inv.screenshot(path=str(OUT/f"inverter-analytics-{width}-{theme}.png"))
                            anomalies=page.locator(".parallel-anomalies")
                            from manual_rakurs_v173_pv_screen import actions as verify_pv_screen
                            verify_pv_screen(page,lambda name,details:print(name,details.get("day")))
                            anomalies.locator(".anomaly-events").get_by_text("MPPT: P − UI",exact=True).wait_for()
                            assert "майбутні: 13 (не пропуски)" in anomalies.locator(".anomaly-coverage").inner_text()
                            assert "Є сирий кадр, немає свіжого декодування" in anomalies.locator(".anomaly-telemetry").inner_text()
                            assert "0,25 кВт/кВтₚ" in anomalies.locator(".anomaly-pv-context").inner_text()
                            anomalies.get_by_label("Категорія аномалій").select_option("observation")
                            assert "нуль перевірок не підтверджує норму" in anomalies.inner_text()
                            assert "на межі години виключено: 1" in anomalies.inner_text()
                            anomalies.get_by_label("Категорія аномалій").select_option("all")
                            anomalies.screenshot(path=str(OUT/f"anomalies-{width}-{theme}.png"))
                            assert page.locator(".parallel-reading").filter(has_text="Вихід AC").count()==2
                            panel=page.locator(".pair-comparison")
                            assert panel.get_by_label("Період порівняння інверторів").input_value()=="latest"
                            assert page.locator(".equipment-open-inverter").count()==2
                            assert panel.locator(".equipment-pair-stats .product-phase-card").count()==4
                            panel.get_by_role("button",name="Найбільша різниця температур").click()
                            assert "4 °C" in panel.locator(".pair-detail > strong").inner_text()
                            rows=panel.locator(".pair-detail-row")
                            assert "34 °C" in rows.nth(0).inner_text()
                            assert "38 °C" in rows.nth(1).inner_text()
                            assert panel.locator(".pair-temperature-evidence").count()==0
                            page_text=panel.inner_text()
                            assert "000115" not in page_text
                            assert len(set(panel.locator(".product-chart-label").all_text_contents()))==1
                            panel.get_by_label("Показник потужності").select_option("4")
                            assert "5 кВт" in panel.locator(".pair-detail-row").first.inner_text()
                            panel.get_by_role("button",name="Година навколо точки").click()
                            page.wait_for_function("""()=>{const graphs=[...document.querySelectorAll('.pair-comparison .product-echarts')];return graphs.length===2&&graphs.every(g=>g.dataset.engine==='echarts'&&g.chartInstance()?.getOption().series.some(s=>s.id.startsWith('line-')&&s.data.some(p=>p[1]!=null)))}""")
                            page.evaluate("""()=>{for(const graph of document.querySelectorAll('.pair-comparison .product-echarts')){const series=graph.chartInstance().getOption().series.filter(s=>s.id.startsWith('line-'));const xs=series.map(s=>s.data.filter(p=>p[1]!=null).map(p=>p[0]));if(xs.length!==2||JSON.stringify(xs[0])!==JSON.stringify(xs[1]))throw Error('inverter chart timestamps are not paired');}}""")
                            # Screenshots are taken only after the newly mounted chart paints.
                            page.evaluate("()=>new Promise(r=>requestAnimationFrame(()=>requestAnimationFrame(r)))")
                            panel.screenshot(path=str(OUT/f"pair-{width}-{theme}.png"))
                            assert not page.locator("details.parallel-raw-viewer").first.get_attribute("open")
                            page.locator("details.parallel-raw-viewer summary").first.click()
                            assert page.locator("details.parallel-raw-viewer").first.get_attribute("open") is not None
                            all_regs=page.locator("details.parallel-register-coverage").first
                            all_regs.locator("summary").click()
                            all_regs.get_by_role("button",name="Завантажити всі доступні адреси").click()
                            all_regs.locator(".parallel-raw-row").first.wait_for()
                            assert all_regs.locator(".parallel-raw-row").count()==2
                            assert "2 із 1280" in all_regs.inner_text()
                        if route in {"trends","history","archive","parallel","pv","battery","grid","load"}:
                            page.wait_for_selector("#content .product-echarts[data-engine=echarts]",timeout=20000)
                            assert page.locator("#content .product-echarts[data-engine=error]").count()==0
                            assert page.locator("#content svg.product-timeseries:visible").count()==0
                        page.screenshot(path=str(OUT / f"route_{route}_{width}_{theme}.png"),full_page=True,animations="disabled")
                        # Navigation leaves the load route; run after all its catalog and chart checks.
                        if route=="load":
                            raw=page.locator(".load-profile").get_by_role("button",name="Первинні записи · обидва Deye")
                            with page.expect_request(lambda r: urlsplit(r.url).path=="/api/v1/history/range" and parse_qs(urlsplit(r.url).query).get("key")==["load_power"],timeout=20000):
                                raw.click()
                            params=parse_qs(urlsplit(page.url).fragment.partition("?")[2])
                            assert params["s"]==[D1+"/load_power",D2+"/load_power"] and "t" not in params
                            assert timedelta(minutes=4,seconds=59)<datetime.fromisoformat(params["b"][0].replace("Z","+00:00"))-datetime.fromisoformat(params["a"][0].replace("Z","+00:00"))<timedelta(minutes=5)
                            print("RAKURS_V166_LOAD_SOURCE_INTERVAL_ARCHIVE=PASS")
                        report.append({"route":route,"width":width,"theme":theme,"result":"PASS"})
                        print(f"PRODUCT_ROUTE_{route}_{width}_{theme}=PASS")
                    context.close()
                # Undated BMS samples are not a synchronized measurement.
                server.projected_reports=False
                server.scenario="bms-undated"
                context=browser.new_context(viewport={"width":1440,"height":900},locale="uk-UA",reduced_motion="reduce")
                page=context.new_page()
                page.goto(base+"/#/battery",wait_until="load")
                page.locator(".battery-tabs").get_by_role("button",name="BMS",exact=True).click()
                page.locator(".product-bms-records > summary").click()
                modules=page.locator(".product-bms-modules")
                assert modules.get_attribute("data-state")=="excluded"
                assert modules.locator(".product-bms-module").count()==0
                assert modules.locator(".product-bms-delta,.product-technical-bars").count()==0
                assert "Немає придатних записів" in modules.inner_text()
                context.close()
                server.scenario="normal"
                print("RAKURS_BMS_UNDATED_SAMPLES_NOT_SYNCHRONIZED=PASS")
                # Missing PV daily energy must not be converted into zero.
                server.scenario="calendar-invalid"
                context=browser.new_context(viewport={"width":1440,"height":900},locale="uk-UA",reduced_motion="reduce")
                page=context.new_page()
                page.goto(base+"/#/pv",wait_until="load")
                missing=page.locator(".solar-day[aria-label^='2026-11-25']")
                missing.wait_for()
                assert "—" in missing.get_attribute("aria-label")
                assert "incomplete" in missing.get_attribute("class")
                assert missing.evaluate("el=>el.style.getPropertyValue('--heat')")=="" 
                zero=page.locator(".solar-day[aria-label^='2026-11-26']")
                assert "0 кВт·год" in zero.get_attribute("aria-label")
                assert "incomplete" not in zero.get_attribute("class")
                missing.click()
                assert "Deye №1 · —" in page.locator(".solar-detail").inner_text()
                assert "Deye №2 · 0 кВт·год" in page.locator(".solar-detail").inner_text()
                context.close()
                server.scenario="normal"
                print("RAKURS_SOLAR_CALENDAR_MISSING_IS_NOT_ZERO=PASS")
                # Invalid timestamp/value must not become a selectable false reading.
                context=browser.new_context(viewport={"width":1440,"height":900},locale="uk-UA",reduced_motion="reduce")
                page=context.new_page()
                corrupt=True
                def archive_invalid_fixture(route):
                    points=[reading("0","кВт","2026-11-24T10:00:00.000001Z"),
                            reading("   ","кВт","2026-11-24T11:00:00.000002Z"),
                            reading(" =1+1","кВт","2026-11-24T12:00:00.000003Z"),
                            reading("-1.25e-3","кВт","2026-11-24T13:00:00.000004Z")]
                    if corrupt:points.append(reading(42,"кВт","bad-stamp"))
                    route.fulfill(json={"points":points,"truncated":False,"resolution":"raw"})
                page.route("**/api/v1/history/range?*",archive_invalid_fixture)
                page.goto(base+"/#/archive",wait_until="load")
                wb=page.locator(".archive-workbench")
                wb.locator(".period-reading").wait_for()
                assert "Записи з некоректним часом виключено" in wb.inner_text()
                wb.get_by_role("button",name="Попередній запис").click()
                assert "Некоректне числове значення" in wb.locator(".archive-point-quality").inner_text()
                assert wb.locator(".archive-inspect-values strong").inner_text()=="—"
                wb.get_by_role("button",name="Попередній запис").click()
                assert wb.locator(".archive-inspect-values strong").inner_text()=="—"
                wb.get_by_role("button",name="Попередній запис").click()
                assert wb.locator(".archive-inspect-values strong").inner_text()=="0 кВт"
                assert wb.get_by_role("button",name="Попередній запис").is_disabled()
                assert not wb.locator(".archive-plots").evaluate("el=>el.innerHTML.includes('NaN')")
                wb.get_by_role("button",name="Експорт CSV").click()
                wb.get_by_text("Некоректна часова мітка експорту.",exact=True).wait_for()
                corrupt=False
                with page.expect_download() as exported:
                    wb.get_by_role("button",name="Експорт CSV").click()
                csv=Path(exported.value.path()).read_text(encoding="utf-8-sig")
                assert "' =1+1" in csv
                assert '"-1.25e-3"' in csv
                assert ".000001Z" in csv
                # Graph export is distinct from the original raw archive export.
                with page.expect_download() as graph:
                    wb.get_by_role("button",name="CSV точок графіка",exact=True).click()
                import csv as csv_module
                with Path(graph.value.path()).open(encoding="utf-8-sig",newline="") as stream:
                    graph_rows=list(csv_module.DictReader(stream))
                assert len(graph_rows)==4
                assert [r["value_decimal"] for r in graph_rows]==["0","","","-1.25e-3"]
                assert all(r["resolution"]=="raw" and r["signal_key"]=="pv_power" for r in graph_rows)
                assert graph_rows[0]["observed_at_utc"].endswith(".000001Z")
                # Simulate a pending export GET, then verify its own signal aborts.
                page.evaluate("""()=>{
                    const original=window.fetch;
                    window.__archiveExportProbe={started:0,aborted:0};
                    window.fetch=(url,opts)=>{
                        if(String(url).startsWith('/api/v1/history/range?')&&!String(url).includes('resolution=auto')&&!String(url).includes('around=')){
                            window.__archiveExportProbe.started++;
                            return new Promise((resolve,reject)=>{
                                opts.signal.addEventListener('abort',()=>{
                                    window.__archiveExportProbe.aborted++;
                                    reject(new DOMException('Aborted','AbortError'));
                                },{once:true});
                            });
                        }
                        return original(url,opts);
                    };
                    window.__restoreArchiveFetch=()=>{window.fetch=original;};
                }""")
                wb.get_by_role("button",name="Експорт CSV",exact=True).click()
                page.wait_for_function("window.__archiveExportProbe.started===1")
                assert wb.get_by_role("button",name="CSV точок графіка",exact=True).is_disabled()
                wb.get_by_role("button",name="Скасувати експорт",exact=True).click()
                page.wait_for_function("window.__archiveExportProbe.aborted===1")
                assert "Експорт скасовано. Файл не створено." in wb.inner_text()
                assert wb.get_by_role("button",name="Експорт CSV",exact=True).is_enabled()
                assert wb.get_by_role("button",name="Скасувати експорт",exact=True).is_disabled()
                page.evaluate("window.__restoreArchiveFetch()")
                # Deep links cannot bypass the selection cap; graph reads are batched.
                page.evaluate("""()=>{
                    const original=window.fetch;
                    window.__archiveReadProbe={active:0,peak:0,total:0};
                    window.fetch=async(url,opts)=>{
                        if(!String(url).startsWith('/api/v1/history/range?')||!String(url).includes('resolution=auto'))return original(url,opts);
                        const p=window.__archiveReadProbe;p.total++;p.active++;p.peak=Math.max(p.peak,p.active);
                        try{await new Promise(r=>setTimeout(r,30));return await original(url,opts);}
                        finally{p.active--;}
                    };
                }""")
                from urllib.parse import urlencode
                pairs=[(d,k) for d in (D1,D2) for k in ("pv_power","load_power","grid_power","battery_power","battery_soc")]
                link=urlencode([("a","2026-11-24T00:00:00.000Z"),("b","2026-11-25T00:00:00.000Z")]+[("s",d+"/"+k) for d,k in pairs])
                page.evaluate("link=>{location.hash='#/archive?'+link}",link)
                page.wait_for_function("document.querySelectorAll('.archive-series-summary > div').length===8")
                assert wb.get_by_role("button",name="Додати показник поруч").is_disabled()
                assert "Посилання обмежено першими 8 серіями" in wb.inner_text()
                assert page.evaluate("window.__archiveReadProbe.peak")<=2
                assert page.evaluate("window.__archiveReadProbe.total")==8
                context.close()
                print("RAKURS_ARCHIVE_INVALID_POINTS_AND_CSV_GUARD=PASS")
                print("RAKURS_V166_ARCHIVE_BOUNDED_READS=PASS")
                print("RAKURS_V166_ARCHIVE_GRAPH_CSV_CANCEL=PASS")
                # One integrated system/local archive session: source scope,
                # coverage, shared URL, ECharts and SVG selection semantics.
                context=browser.new_context(viewport={"width":1440,"height":900},locale="uk-UA",reduced_motion="reduce")
                context.grant_permissions(["clipboard-read","clipboard-write"])
                page=context.new_page()
                system_link=urlencode({"mode":"system","scope":"native_branch_sum","a":"2026-11-24T10:00:00.000Z","b":"2026-11-24T12:00:00.000Z"})
                page.goto(base+"/#/archive?"+system_link,wait_until="load")
                wb=page.locator(".archive-workbench")
                wb.locator(".period-reading").wait_for()
                assert "24 повних / 24 інтервалів" in wb.inner_text()
                assert wb.locator(".archive-inspect-values strong").count()==5
                assert wb.get_by_role("button",name="Інженерний CSV",exact=True).count()==0
                wb.get_by_label("Джерело системних інтервалів").select_option("master_external_ct")
                page.wait_for_function("document.querySelector('.archive-series-summary')?.textContent.includes('master_external_ct')")
                wb.locator(".period-reading").wait_for()
                chart=wb.locator(".product-echarts").first
                page.wait_for_function("document.querySelector('.archive-workbench .product-echarts')?.chartInstance?.() != null")
                chart.evaluate("e=>e.chartInstance().dispatchAction({type:'dataZoom',start:25,end:75})")
                wb.get_by_role("button",name="Застосувати масштаб",exact=True).click()
                page.wait_for_function("document.querySelector('.archive-series-summary')?.textContent.includes('12 повних / 12 інтервалів')")
                wb.locator(".period-reading").wait_for()
                wb.get_by_role("button",name="Скопіювати посилання").click()
                link=page.evaluate("navigator.clipboard.readText()")
                args=parse_qs(urlsplit(link).fragment.split("?",1)[1])
                assert args["mode"]==["system"] and args["scope"]==["master_external_ct"]
                assert args["a"]==["2026-11-24T10:30:00.000Z"] and args["b"]==["2026-11-24T11:30:00.000Z"]
                assert args["wa"]==["2026-11-24T10:00:00.000Z"] and args["wb"]==["2026-11-24T12:00:00.000Z"]
                with page.expect_download() as exported:
                    wb.get_by_role("button",name="CSV системних інтервалів",exact=True).click()
                with Path(exported.value.path()).open(encoding="utf-8-sig",newline="") as stream:
                    intervals=list(csv_module.DictReader(stream))
                assert len(intervals)==12*5 and all(r["grid_scope"]=="master_external_ct" for r in intervals)
                page.goto(link,wait_until="load")
                wb.locator(".period-reading").wait_for()
                wb.get_by_role("button",name="Увесь період",exact=True).click()
                page.wait_for_function("document.querySelector('.archive-series-summary')?.textContent.includes('24 повних / 24 інтервалів')")
                wb.locator(".period-reading").wait_for()
                # Local mode must never make a coverage query automatically.
                probe=[]
                def coverage_fixture(route):
                    probe.append(route.request.url)
                    route.fulfill(json={"state":"available","method":"stored_timestamp_gaps_v1","record_count":4,"finite_count":3,
                        "quality_counts":{"good":3,"bad":1},"first_at":"2026-11-24T10:00:00.000001Z","last_at":"2026-11-24T11:59:00.000002Z",
                        "leading_unobserved_us":1,"trailing_unobserved_us":60000000,"interior_gap_count":1,"longest_interior_gap_us":121000001,
                        "largest_gaps":[{"after_utc":"2026-11-24T10:30:00.000001Z","before_utc":"2026-11-24T10:32:01.000002Z","duration_us":121000001}]})
                page.route("**/api/v1/archive/series-coverage?*",coverage_fixture)
                wb.get_by_role("button",name="Локальні записи",exact=True).click()
                wb.get_by_role("button",name="Системні інтервали",exact=True).wait_for()
                wb.locator(".period-reading").wait_for()
                assert not probe
                wb.get_by_text("Покриття первинних записів",exact=True).click()
                wb.get_by_role("button",name="Перевірити первинні прогалини",exact=True).click()
                wb.get_by_text("Записів: 4 · числових: 3",exact=True).wait_for()
                assert len(probe)==1
                assert ".000001" in wb.locator(".archive-coverage-details").inner_text() and ".000002" in wb.locator(".archive-coverage-details").inner_text()
                context.close()
                # Fallback uses the same explicit apply/reset operation.
                context=browser.new_context(viewport={"width":1440,"height":900},locale="uk-UA",reduced_motion="reduce")
                page=context.new_page()
                page.route("**/static/vendor/echarts-6.1.0.common.min.js*",lambda route:route.abort())
                page.goto(base+"/#/archive?"+system_link,wait_until="load")
                wb=page.locator(".archive-workbench")
                wb.locator(".period-reading").wait_for()
                svg=wb.locator("svg.product-timeseries").first
                svg.wait_for()
                svg.scroll_into_view_if_needed()
                # Use transformed SVG coordinates rather than assuming CSS width.
                coords=svg.evaluate("""s=>[193,481].map(x=>{const p=s.createSVGPoint();p.x=x;p.y=85;const q=p.matrixTransform(s.getScreenCTM());return [q.x,q.y];})""")
                page.mouse.move(*coords[0]);page.mouse.down();page.mouse.move(*coords[1],steps=8);page.mouse.up()
                wb.get_by_role("button",name="Застосувати масштаб",exact=True).click()
                page.wait_for_function("""()=>{const s=document.querySelector('.archive-series-summary')?.textContent||'';return /1[234] повних \/ 1[234] інтервалів/.test(s)}""")
                wb.locator(".period-reading").wait_for()
                wb.get_by_role("button",name="Увесь період",exact=True).click()
                page.wait_for_function("document.querySelector('.archive-series-summary')?.textContent.includes('24 повних / 24 інтервалів')")
                context.close()
                print("RAKURS_V166_ARCHIVE_SYSTEM_COVERAGE_ZOOM=PASS")
                # V82: responsive geometry audit in normal-motion Chromium.
                # Full functional tests above remain separate from this layout matrix.
                viewport_matrix = [(360,680),(390,844),(414,896),(768,1024),
                                   (1024,768),(1366,768),(1440,900),(1920,1080),
                                   (2560,1440),(3840,2160)]
                geometry_report = []
                geometry_failures = []
                for theme in ("light","dark"):
                    server.scenario = "normal"
                    context = browser.new_context(viewport={"width":1440,"height":900},
                        locale="uk-UA",timezone_id="Europe/Kyiv",reduced_motion="no-preference")
                    context.add_init_script(script=f"localStorage.setItem('rakurs_theme','{theme}')")
                    page = context.new_page()
                    matrix_errors = []
                    page.on("pageerror",lambda error:matrix_errors.append(str(error)))
                    for route,selector in {"overview":None, **route_targets}.items():
                        page.set_viewport_size({"width":1440,"height":900})
                        page.goto(base+"/#/"+route,wait_until="load")
                        page.reload(wait_until="load")
                        page.wait_for_function("(route)=>document.body.dataset.route===route",arg=route)
                        if selector:
                            page.wait_for_selector("#content "+selector,timeout=20000)
                        else:
                            wait_rendered(page)
                        for width,height in viewport_matrix:
                            page.set_viewport_size({"width":width,"height":height})
                            page.evaluate("()=>new Promise(resolve=>requestAnimationFrame(()=>requestAnimationFrame(resolve)))")
                            metrics = page.evaluate("""()=>{
                                const root=document.documentElement;
                                const compact='.solar-tab,.rv7-tab,.rv7-range,.rv7-arrange,.rakurs-chart-action,.product-zoom-controls button,.engineering-pagination .more-button,.settings-save,.settings-inverter-card>summary';
                                const controls=[...document.querySelectorAll('button,select,input:not([type=hidden]),summary,a[role=button]')].filter(el=>{
                                    const r=el.getBoundingClientRect(),s=getComputedStyle(el);
                                    return r.width>0&&r.height>0&&s.visibility==='visible'&&el.checkVisibility();
                                }).map(el=>{
                                    const r=el.getBoundingClientRect(),s=getComputedStyle(el);
                                    return {tag:el.tagName,classes:el.getAttribute('class')||'',label:(el.getAttribute('aria-label')||el.innerText||el.title||'').trim().slice(0,120),width:Math.round(r.width*10)/10,height:Math.round(r.height*10)/10,compact:el.matches(compact),denseOverview:el.matches('.rv7 .rv7-workspace-nav .rv7-tab,.rv7 .rv7-scene-picker .rv7-range,.rv7 .rv7-status .rv7-arrange'),minHeight:parseFloat(s.minHeight)||0};
                                });
                                const overflow=root.scrollWidth>innerWidth+2?[...document.querySelectorAll('body *')].filter(el=>{
                                    const r=el.getBoundingClientRect();return r.width>0&&r.height>0&&r.right>innerWidth+2&&el.checkVisibility();
                                }).slice(0,30).map(el=>({tag:el.tagName,classes:el.getAttribute('class')||'',text:(el.innerText||'').trim().slice(0,100),right:Math.round(el.getBoundingClientRect().right*10)/10})): [];
                                return {viewport:innerWidth,scrollWidth:root.scrollWidth,controls,overflow,
                                    theme:document.body.dataset.theme,fine:matchMedia('(pointer:fine)').matches};
                            }""")
                            geometry_report.append({"route":route,"width":width,"height":height,"theme":theme,**metrics})
                            (OUT/"v82-control-geometry.json").write_text(json.dumps(geometry_report,ensure_ascii=False,indent=2),encoding="utf-8")
                            case_failures=[]
                            if metrics["theme"]!=theme:
                                case_failures.append({"error":"theme mismatch","actual":metrics["theme"]})
                            if metrics["scrollWidth"]>width+2:
                                case_failures.append({"error":"document overflow","actual":metrics["scrollWidth"],"elements":metrics["overflow"]})
                            if matrix_errors:
                                case_failures.append({"error":"pageerror","messages":list(matrix_errors)})
                                matrix_errors.clear()
                            for control in metrics["controls"]:
                                if control["compact"] and width>=951 and metrics["fine"]:
                                    if control["minHeight"]>36:
                                        case_failures.append({"error":"desktop control minimum","control":control})
                                if control["compact"] and width<=760:
                                    min_target=43
                                    if width<=600 and control["denseOverview"]:
                                        min_target=33 if "rv7-arrange" in control["classes"] else 31 if "rv7-tab" in control["classes"] else 27
                                    if control["height"]<min_target:
                                        case_failures.append({"error":"touch control height","minimum":min_target,"control":control})
                            if case_failures:
                                geometry_failures.append({"route":route,"width":width,"height":height,"theme":theme,"failures":case_failures})
                                (OUT/"v82-geometry-failures.json").write_text(json.dumps(geometry_failures,ensure_ascii=False,indent=2),encoding="utf-8")
                                page.screenshot(path=str(OUT/f"v82-failure-{route}-{width}x{height}-{theme}.png"),animations="disabled")
                            if route in {"overview","pv"}:
                                page.screenshot(path=str(OUT/f"v82-density-{route}-{width}x{height}-{theme}.png"),animations="disabled")
                        route_failed=any(x["route"]==route and x["theme"]==theme for x in geometry_failures)
                        print(f"RAKURS_V82_GEOMETRY_{route}_{theme}={'FAIL' if route_failed else 'PASS'}")
                    context.close()
                assert len(geometry_report)==300,len(geometry_report)
                assert not geometry_failures, json.dumps(geometry_failures,ensure_ascii=False)[:16000]
                print("RAKURS_V82_RESPONSIVE_GEOMETRY=PASS")
                # V77: hold the independent counter report while the energy
                # profile mounts and loads on scroll; no wall-clock speed gate.
                for width,height in [(390,844),(1440,900)]:
                    context=browser.new_context(viewport={"width":width,"height":height},locale="uk-UA",reduced_motion="reduce")
                    page=context.new_page();server.scenario="normal"
                    server.counter_report_gate.clear()
                    try:
                        page.goto(base+"/#/trends",wait_until="load")
                        page.wait_for_selector(".product-counter-report")
                        assert "Розрахунок за лічильниками" in page.locator(".product-counter-report").inner_text()
                        profile=page.locator(".rakurs-energy-section")
                        profile.scroll_into_view_if_needed()
                        profile.locator(".rakurs-energy-coverage").wait_for(timeout=20000)
                        assert page.locator(".product-counter-report .product-energy-row").count()==0
                        assert page.locator(".product-counter-report").is_visible()
                        if width==390:
                            profile.locator(".rakurs-chart-action").first.wait_for()
                            assert all(v>=44 for v in profile.locator(".rakurs-chart-action:visible").evaluate_all("els=>els.map(e=>e.getBoundingClientRect().height)"))
                    finally:
                        server.counter_report_gate.set()
                    try:
                        page.wait_for_selector(".product-counter-report .product-energy-row",timeout=20000)
                        assert page.locator(".product-counter-report .product-energy-row").count()==12
                    finally:
                        context.close()
                print("RAKURS_V77_INDEPENDENT_TREND_SECTIONS_AND_TOUCH_TARGETS=PASS")
                # Local-only layout options persist and never remove the physical diagram.
                context=browser.new_context(viewport={"width":1440,"height":900},locale="uk-UA",reduced_motion="reduce")
                page=context.new_page();server.scenario="normal"
                page.goto(base+"/",wait_until="load");wait_rendered(page)
                page.locator("#rv7-engineering > summary").click()
                page.locator(".rv7-layout-settings summary").click()
                page.get_by_label("Висота графіків").select_option("large")
                page.get_by_label("Швидкість відтворення").select_option("600")
                page.get_by_label("Показувати картку Сонячна генерація").uncheck()
                page.get_by_role("button",name="Перемістити Мережа вище").click()
                assert page.locator(".rv7-monitor-kpi[data-kpi=pv]").is_hidden()
                assert page.locator(".rv7-monitor-kpi").evaluate_all("els=>els.map(e=>e.dataset.kpi)")==["pv","load","grid","battery","generator"]
                assert page.locator(".rv7-chart-card").get_attribute("data-density")=="large"
                assert page.locator(".rv7 [data-node='pv1']").count()==2
                page.reload(wait_until="load");wait_rendered(page)
                assert page.locator(".rv7-monitor-kpi[data-kpi=pv]").is_hidden()
                assert page.locator(".rv7-monitor-kpi").evaluate_all("els=>els.map(e=>e.dataset.kpi)")==["pv","load","grid","battery","generator"]
                assert page.locator(".rv7-chart-card").get_attribute("data-density")=="large"
                page.locator("#rv7-engineering > summary").click()
                page.locator(".rv7-layout-settings summary").click()
                assert page.get_by_label("Швидкість відтворення").input_value()=="600"
                page.get_by_role("button",name="Відновити розташування").click()
                assert page.locator(".rv7-monitor-kpi[data-kpi=pv]").is_visible()
                assert page.locator(".rv7-chart-card").get_attribute("data-density")=="normal"
                assert page.locator(".rv7-monitor-kpi").evaluate_all("els=>els.map(e=>e.dataset.kpi)")==["pv","load","battery","grid","generator"]
                assert page.locator(".rv7-monitor-kpi[data-kpi=generator]").is_visible()
                assert page.locator(".rv7-monitor-kpi[data-kpi=generator] strong").count()==1
                assert page.get_by_label("Швидкість відтворення").input_value()=="1200"
                assert page.locator(".rv7-shortcuts").count()==0 and page.locator(".rv7-tabs").count()==0
                context.close()
                print("RAKURS_OVERVIEW_PERSONALIZATION_PERSIST_RESET=PASS")
                for width,height in [(390,844),(1440,900)]:
                    context=browser.new_context(viewport={"width":width,"height":height},locale="uk-UA",reduced_motion="reduce")
                    page=context.new_page();page.goto(base+"/",wait_until="load");wait_rendered(page)
                    page.locator("#rv7-engineering > summary").click()
                    controls=page.locator(".overview-module-settings")
                    controls.locator("summary").click()
                    page.get_by_label("Порядок додаткових блоків").select_option("weather-first")
                    page.get_by_label("Показувати енергопрофіль").uncheck()
                    assert page.locator(".rakurs-energy-section").is_hidden()
                    assert page.locator(".rv7 [data-node='pv1']").count()==2
                    page.reload(wait_until="load");wait_rendered(page)
                    page.locator("#rv7-engineering > summary").click()
                    controls=page.locator(".overview-module-settings")
                    controls.locator("summary").click()
                    assert page.get_by_label("Порядок додаткових блоків").input_value()=="weather-first"
                    assert not page.get_by_label("Показувати енергопрофіль").is_checked()
                    assert page.locator(".rakurs-energy-section").is_hidden()
                    assert page.evaluate("()=>!!(document.querySelector('.overview-weather-host').compareDocumentPosition(document.querySelector('.rakurs-energy-section'))&Node.DOCUMENT_POSITION_FOLLOWING)")
                    page.get_by_label("Показувати енергопрофіль").check()
                    counters_section(page)
                    page.locator(".product-energy-profile[data-engine=echarts]").wait_for()
                    controls.get_by_role("button",name="Відновити додаткові блоки").click()
                    assert page.get_by_label("Порядок додаткових блоків").input_value()=="energy-first"
                    assert page.get_by_label("Показувати енергопрофіль").is_checked()
                    assert page.get_by_label("Показувати блок погоди").is_checked()
                    assert page.evaluate("document.documentElement.scrollWidth<=innerWidth+2")
                    context.close()
                print("RAKURS_V73_OVERVIEW_MODULE_PERSIST_REORDER_RESET=PASS")
                context=browser.new_context(viewport={"width":390,"height":844},locale="uk-UA",reduced_motion="reduce")
                page=context.new_page();page.goto(base+"/",wait_until="load");wait_rendered(page)
                assert page.locator(".rv7-monitor-kpis").is_hidden()
                page.locator("#rv7-engineering > summary").click()
                page.locator(".rv7-layout-settings summary").click()
                page.get_by_label("Картки показників на телефоні").check()
                assert page.locator(".rv7-monitor-kpis").is_visible()
                page.get_by_label("Показувати картку Сонячна генерація").uncheck()
                assert page.locator(".rv7-monitor-kpi[data-kpi=pv]").is_hidden()
                page.get_by_role("button",name="Перемістити Мережа вище").click()
                assert page.locator(".rv7-monitor-kpi").evaluate_all("els=>els.map(e=>e.dataset.kpi)")==["pv","load","grid","battery","generator"]
                page.reload(wait_until="load");wait_rendered(page)
                assert page.locator(".rv7-monitor-kpis").is_visible()
                assert page.locator(".rv7-monitor-kpi[data-kpi=pv]").is_hidden()
                page.locator("#rv7-engineering > summary").click()
                page.locator(".rv7-layout-settings summary").click()
                assert page.get_by_label("Картки показників на телефоні").is_checked()
                page.get_by_role("button",name="Відновити розташування").click()
                assert page.locator(".rv7-monitor-kpis").is_hidden()
                assert page.locator(".rv7 [data-node='pv1']").count()==2
                assert page.evaluate("document.documentElement.scrollWidth<=innerWidth+2")
                context.close()
                print("RAKURS_V74_MOBILE_KPI_OPT_IN_PERSIST_RESET=PASS")
                # Profile: real ECharts signed stacks, compatible coverage, month selection,
                # combined SOC axes, native local export and layout preference.
                for width,height in [(390,844),(1440,900)]:
                    context=browser.new_context(viewport={"width":width,"height":height},locale="uk-UA",reduced_motion="reduce",accept_downloads=True)
                    page=context.new_page();server.scenario="normal"
                    page.goto(base+"/",wait_until="load");wait_rendered(page)
                    page.get_by_role("button",name="Суміщений графік потужності та SOC").click()
                    page.wait_for_selector(".rv7-echarts[data-soc-layout=overlay]")
                    assert page.locator(".rv7-echarts").evaluate("(el)=>{const o=echarts.getInstanceByDom(el).getOption();return o.grid.length===1&&o.yAxis.length===2&&o.yAxis[1].max===100&&o.yAxis[1].position==='right';}")
                    page.get_by_role("button",name="Порядок блоків огляду").click()
                    assert page.locator(".rv7-shell").evaluate("(el)=>el.firstElementChild.classList.contains('rv7-chart-card')")
                    section=counters_section(page)
                    section.locator(".product-energy-profile[data-engine=echarts]").wait_for()
                    assert section.locator(".product-echarts-canvas").evaluate("(el)=>{const s=echarts.getInstanceByDom(el).getOption().series;return s.length===6&&s.every(x=>x.stack==='energy'&&x.stackStrategy==='samesign')&&s.filter(x=>['load_energy_total','battery_charge_total','grid_export_total'].includes(x.id)).every(x=>x.data.some(v=>v.value<0))&&s.find(x=>x.id==='grid_export_total').data[1].value===null;}")
                    assert section.locator(".rakurs-energy-legend button").count()==6
                    assert section.locator(".overview-v1-coverage").count()==1
                    assert section.locator(".overview-v1-coverage [data-segment]").count()>=4
                    axis_sizes=section.locator(".product-echarts-canvas").evaluate("""el=>{
                      const o=echarts.getInstanceByDom(el).getOption(),expected=el.clientWidth<520?12:13;
                      return {expected,x:o.xAxis[0].axisLabel.fontSize,y:o.yAxis[0].axisLabel.fontSize};
                    }""")
                    assert axis_sizes["x"]==axis_sizes["y"]==axis_sizes["expected"],axis_sizes
                    # A resize must also update the responsive axis typography,
                    # not merely resize the canvas using the previous options.
                    if width==1440:
                        page.set_viewport_size({"width":390,"height":844})
                        page.wait_for_function("""()=>{const el=document.querySelector('.product-energy-profile .product-echarts-canvas'),o=el&&echarts.getInstanceByDom(el)?.getOption();return el&&el.clientWidth<520&&o?.xAxis[0].axisLabel.fontSize===12&&o?.yAxis[0].axisLabel.fontSize===12}""")
                        page.set_viewport_size({"width":width,"height":height})
                        page.wait_for_function("""()=>{const el=document.querySelector('.product-energy-profile .product-echarts-canvas'),o=el&&echarts.getInstanceByDom(el)?.getOption();return el&&el.clientWidth>=520&&o?.xAxis[0].axisLabel.fontSize===13&&o?.yAxis[0].axisLabel.fontSize===13}""")
                    toggle=section.locator(".rakurs-energy-legend button[data-energy-series=pv]")
                    toggle.click()
                    assert toggle.get_attribute("aria-pressed")=="false"
                    assert section.locator(".product-echarts-canvas").evaluate("""el=>{const c=echarts.getInstanceByDom(el);const tip=c.getOption().tooltip[0].formatter([{dataIndex:0}]);return !tip.includes('Сонячна генерація:')&&tip.includes('Споживання:');}""")
                    section.get_by_role("button",name="Збільшити масштаб",exact=True).click()
                    assert section.locator(".product-echarts-canvas").evaluate("el=>{const z=echarts.getInstanceByDom(el).getOption().dataZoom[0];return z.end-z.start<100}")
                    section.get_by_role("button",name="Зменшити масштаб",exact=True).click()
                    assert section.locator(".product-echarts-canvas").evaluate("el=>{const z=echarts.getInstanceByDom(el).getOption().dataZoom[0];return z.start===0&&z.end===100}")
                    assert section.locator(".product-echarts-canvas").evaluate("(el)=>echarts.getInstanceByDom(el).getOption().legend[0].selected['Сонячна генерація']===false")
                    # The preference survives a full reload, not just one ECharts instance.
                    page.reload(wait_until="load");wait_rendered(page)
                    section=counters_section(page)
                    section.locator(".product-energy-profile[data-engine=echarts]").wait_for()
                    toggle=section.locator(".rakurs-energy-legend button[data-energy-series=pv]")
                    assert toggle.get_attribute("aria-pressed")=="false"
                    section.get_by_role("button",name="Показати всі серії графіка",exact=True).click()
                    assert toggle.get_attribute("aria-pressed")=="true"
                    energy_chart=section.locator(".product-energy-profile")
                    before_interval=energy_chart.get_attribute("data-energy-interval")
                    toggle.focus()
                    page.keyboard.press("Home")
                    assert energy_chart.get_attribute("data-energy-interval")==before_interval
                    section.locator(".product-echarts-canvas").evaluate("(el)=>echarts.getInstanceByDom(el).dispatchAction({type:'dataZoom',start:25,end:75})")
                    section.get_by_role("button",name="Скинути масштаб",exact=True).click()
                    assert section.locator(".product-echarts-canvas").evaluate("(el)=>{const z=echarts.getInstanceByDom(el).getOption().dataZoom[0];return z.start===0&&z.end===100}")
                    page.get_by_label("Період профілю енергії").select_option("month")
                    page.wait_for_function("document.querySelector('.product-energy-profile[data-engine=echarts]')&&echarts.getInstanceByDom(document.querySelector('.product-energy-profile .product-echarts-canvas')).getOption().xAxis[0].data.length===30")
                    page.get_by_label("Порівняти попередній період").check()
                    section.get_by_text("Порівняння з попереднім періодом",exact=True).wait_for()
                    assert section.locator(".rakurs-energy-comparison:not(.rakurs-energy-comparison-head)").count()==6
                    section.locator(".product-energy-profile .rakurs-chart-export summary").click()
                    with page.expect_download() as download:
                        section.get_by_role("button",name="PNG",exact=True).click()
                    assert download.value.suggested_filename.endswith(".png")
                    section.locator(".product-energy-profile .rakurs-chart-export:not([open]) summary").click()
                    with page.expect_download() as csv_download:
                        section.get_by_role("button",name="CSV · завантажені дані графіка",exact=True).click()
                    import csv as csv_module
                    with open(csv_download.value.path(),encoding="utf-8-sig",newline="") as f:
                        records=list(csv_module.DictReader(f))
                    assert len(records)==30*6 and all(row["start_utc"].endswith("Z") for row in records)
                    assert {row["signal_key"] for row in records}=={"pv","battery_discharge_total","grid_import_total","load_energy_total","battery_charge_total","grid_export_total"}
                    section.locator(".product-energy-profile").focus()
                    page.keyboard.press("Home")
                    assert section.locator(".rakurs-energy-value").count()==6
                    assert page.evaluate("document.documentElement.scrollWidth<=innerWidth+2")
                    section.screenshot(path=str(OUT/f"energy_profile_{width}.png"))
                    page.get_by_label("Період профілю енергії").select_option("year")
                    page.wait_for_function("document.querySelector('.product-energy-profile[data-engine=echarts]')&&echarts.getInstanceByDom(document.querySelector('.product-energy-profile .product-echarts-canvas')).getOption().xAxis[0].data.length===12")
                    section.get_by_text("Нев’язка енергобалансу",exact=True).wait_for()
                    section.get_by_text("Порівняння з попереднім періодом",exact=True).wait_for()
                    assert section.locator(".rakurs-energy-comparison:not(.rakurs-energy-comparison-head)").count()==6
                    assert page.evaluate("document.documentElement.scrollWidth<=innerWidth+2")
                    section.screenshot(path=str(OUT/f"energy_year_{width}.png"))
                    # Reproduce the real-server failure: keep BOTH tables open,
                    # enter/exit fullscreen at desktop width, then resize without
                    # reloading. Assert scroll containment, not hidden overflow.
                    if width==1440:
                        eng=open_engineering(page)
                        quality=eng.locator(".overview-energy-quality")
                        if quality.get_attribute("open") is None:
                            quality.locator("summary").click()
                        table=eng.locator("details.rakurs-energy-table")
                        if table.get_attribute("open") is None:
                            table.locator("summary").click()
                        table.get_by_role("button",name="Повноекранна таблиця").click()
                        page.wait_for_function("document.fullscreenElement!==null")
                        table.locator(".overview-table-exit").click()
                        page.wait_for_function("document.fullscreenElement===null")
                        page.set_viewport_size({"width":1440,"height":1000})
                        table.locator(".rakurs-energy-records").screenshot(path=str(OUT/"overview_counters_table_1440.png"))
                        for w,h in [(768,1024),(390,844)]:
                            page.set_viewport_size({"width":w,"height":h})
                            for theme in ("light","dark"):
                                if page.locator("body").get_attribute("data-theme")!=theme:
                                    page.locator("#theme-toggle").click()
                                page.wait_for_function("t=>document.body.dataset.theme===t",arg=theme)
                                assert page.evaluate("document.documentElement.scrollWidth<=innerWidth+2"),(w,theme)
                                for box in (quality.locator(".balance-scroll"),table.locator(".rakurs-energy-records")):
                                    assert box.is_visible()
                                    assert box.evaluate("""el=>{
                                      const r=el.getBoundingClientRect(),s=getComputedStyle(el);
                                      return r.left>=-1&&r.right<=innerWidth+1&&
                                        el.scrollWidth>el.clientWidth&&
                                        ['auto','scroll'].includes(s.overflowX);
                                    }"""),(w,theme,box.get_attribute("class"),box.evaluate("el=>{const r=el.getBoundingClientRect();return [r.left,r.right,innerWidth,el.scrollWidth,el.clientWidth,getComputedStyle(el).overflowX]}"))
                                records=table.locator(".rakurs-energy-records")
                                sticky_geometry=records.evaluate("""el=>{
                                  el.scrollLeft=el.scrollWidth;
                                  el.scrollTop=el.scrollHeight;
                                  const view=el.getBoundingClientRect(),first=el.querySelector('thead th[rowspan]'),second=el.querySelector('thead tr:nth-child(2) th');
                                  const a=first.getBoundingClientRect(),b=second.getBoundingClientRect();
                                  const row=Array.from(el.querySelectorAll('tbody tr>th:first-child')).find(x=>{
                                    const r=x.getBoundingClientRect();return r.top>=b.bottom&&r.bottom<=view.bottom-32;
                                  });
                                  const stable=Math.abs(a.left-view.left)<=3&&Math.abs(a.top-view.top)<=3&&b.top>=view.top+35&&b.top<=view.top+45;
                                  const rowLeft=row?row.getBoundingClientRect().left-view.left:null,visible=rowLeft!==null&&Math.abs(rowLeft)<=3;
                                  el.scrollLeft=0;el.scrollTop=0;
                                  return {stable,visible:!!visible,position:getComputedStyle(first).position,
                                    headerLeft:a.left-view.left,headerTop:a.top-view.top,secondTop:b.top-view.top,
                                    rowLeft,
                                    width:el.clientWidth,height:el.clientHeight};
                                }""")
                                assert sticky_geometry["stable"] and sticky_geometry["visible"] and sticky_geometry["position"]=="sticky",(w,theme,sticky_geometry)
                        page.set_viewport_size({"width":width,"height":height})
                        quality.locator("summary").click()
                        table.locator("summary").click()
                        page.wait_for_function("localStorage.getItem('rakurs.overview.energy-quality.open')==='0'")
                        print("RAKURS_OVERVIEW_OPEN_TABLE_RESIZE_CONTAINMENT=PASS")
                    section.locator(".product-energy-profile").focus()
                    page.keyboard.press("Home")
                    section.get_by_role("button",name="Деталізація вибраного місяця").click()
                    assert page.get_by_label("Період профілю енергії").input_value()=="month"
                    assert page.get_by_label("Дата за Києвом").input_value().endswith("-01-01")
                    server.scenario="energy-empty"
                    page.get_by_label("Дата за Києвом").fill("2026-11-26")
                    section.locator(".rakurs-energy-empty").wait_for()
                    section.locator(".product-energy-profile[data-empty=true][data-engine=echarts]").wait_for()
                    assert section.locator(".product-echarts-canvas").evaluate("""el=>{
                      const o=echarts.getInstanceByDom(el).getOption();return o.xAxis[0].data.length===30&&o.series.length===6&&o.series.every(s=>s.data.every(v=>v.value===null));
                    }""")
                    assert section.locator(".rakurs-energy-share-bar").count()==0
                    assert section.locator(".rakurs-energy-comparison:not(.rakurs-energy-comparison-head)").count()==0
                    eng=open_engineering(page)
                    assert eng.locator(".rakurs-energy-table summary").is_visible()
                    assert "Інтервали з придатними даними: 0" in section.locator(".rakurs-energy-coverage").inner_text()
                    assert eng.locator(".overview-energy-quality").count()==1
                    boundary=eng.locator(".overview-hour-boundaries")
                    assert boundary.count()==1 and boundary.get_attribute("open") is None
                    boundary.locator("summary").click()
                    assert boundary.get_by_role("button",name="Перевірити записи").is_disabled()
                    boundary.locator("summary").click()
                    assert eng.locator(".overview-energy-quality").get_attribute("open") is None
                    eng.locator(".overview-energy-quality summary").click()
                    assert eng.locator(".rakurs-energy-coverage-table tr").count()==8
                    assert eng.locator(".rakurs-energy-coverage-table td[data-quality-status]").count()==42
                    assert eng.locator(".rakurs-energy-records thead th[rowspan='2']").count()==1
                    assert eng.locator(".rakurs-energy-records tfoot").count()==1
                    assert eng.locator(".rakurs-energy-records .overview-table-exit").count()==1
                    assert eng.locator(".rakurs-energy-coverage-table").get_by_text("Майбутні",exact=True).count()==1
                    eng.locator(".overview-energy-quality summary").click()
                    section.screenshot(path=str(OUT/f"energy_empty_{width}.png"))
                    server.scenario="normal"
                    section.get_by_role("button",name="Попередній місяць",exact=True).click()
                    assert page.get_by_label("Дата за Києвом").input_value()=="2026-10-01"
                    section.locator(".product-energy-profile[data-engine=echarts]").wait_for()
                    assert section.locator(".rakurs-energy-empty").count()==0
                    server.scenario="energy-empty"
                    page.get_by_label("Період профілю енергії").select_option("day")
                    page.get_by_label("Дата за Києвом").fill("2026-11-26")
                    section.locator(".product-energy-profile[data-empty=true][data-engine=echarts]").wait_for()
                    assert section.locator(".product-echarts-canvas").evaluate("""el=>{
                      const o=echarts.getInstanceByDom(el).getOption();return o.xAxis[0].data.length===24&&o.series.every(s=>s.data.every(v=>v.value===null));
                    }""")
                    server.scenario="normal"
                    page.get_by_label("Дата за Києвом").fill("2026-11-25")
                    section.locator(".product-energy-profile[data-empty=false][data-engine=echarts]").wait_for()
                    keys=("pv_energy_total","load_energy_total","grid_import_total","grid_export_total",
                          "battery_charge_total","battery_discharge_total","generator_energy_total")
                    deltas=("7.6","2.6","0","0","4.9","0","0")
                    common=dict(supported_hours=1,elapsed_hours=10,conditional_hours=0,
                                blocked_hours=0,missing_elapsed_hours=9,unallocated_hours=0,
                                supported_balance=dict(channels=dict(zip(keys,deltas)),
                                    incoming_kwh="7.6",outgoing_kwh="7.5",
                                    residual_kwh="0.1",residual_pct="1.315789"))
                    fixture=dict(method="hour_boundary_counter_ledger_v1",date="2026-11-25",
                        state="available",accepted_boundaries=[dict(devices=[
                            dict(device_id=i,read_at="2026-11-25T08:00:02Z",
                                 counters_kwh=dict.fromkeys(keys,"100")) for i in (1,2)])],
                        rejected_boundaries=[],streams=[],common_balance=dict(
                            method="common_hour_boundary_counter_v1",summary=common))
                    page.route("**/api/v1/energy/hour-boundaries?*",lambda route:route.fulfill(json=fixture))
                    boundary.locator("summary").click()
                    boundary.get_by_role("button",name="Перевірити записи").click()
                    summary=boundary.locator(".overview-hour-common")
                    summary.wait_for()
                    assert "Придатні години: 1 / 10" in summary.inner_text()
                    assert "7,600" in summary.inner_text() and "7,500" in summary.inner_text()
                    assert "0,100" in summary.inner_text()
                    assert boundary.locator("tbody tr").count()==7
                    assert boundary.locator("tbody tr").first.locator("td").last.inner_text()=="7,600 кВт·год"
                    assert "Фізичний облік спільних потоків ще не підтверджено" in summary.inner_text()
                    context.close()
                print("RAKURS_SIGNED_ENERGY_PROFILE_OVERLAY_SOC_EXPORT_LAYOUT=PASS")
                # Direct History navigation must establish the API's entire query
                # window even when the available samples cover only two hours.
                context=browser.new_context(viewport={"width":1440,"height":900},locale="uk-UA",reduced_motion="reduce")
                page=context.new_page();page.goto(base+"/#/history",wait_until="load")
                page.wait_for_function("""()=>{const r=RakursProductCharts.getRange();return r?.start===Date.parse('2026-11-21T12:00:00Z')&&r?.end===Date.parse('2026-11-24T12:00:00Z')}""")
                assert page.get_by_label("Період історії").input_value()=="72"
                assert page.locator("#device-context").is_visible()
                assert page.locator("#device-select").is_visible()
                picker=page.locator("#device-select")
                for device,slot in [(D2,2),(D1,1)]:
                    picker.select_option(device)
                    page.get_by_text(f"Історія показників · Deye №{slot}",exact=True).wait_for()
                    page.wait_for_selector(".history-workspace")
                    assert page.evaluate("localStorage.getItem('rakurs.selectedDeye')")==device
                assert page.get_by_role("button",name="Застосувати період",exact=True).count()==1
                page.get_by_label("Період історії").select_option("6")
                page.wait_for_function("""()=>{const r=RakursProductCharts.getRange();return r?.start===Date.parse('2026-11-24T06:00:00Z')&&r?.end===Date.parse('2026-11-24T12:00:00Z')}""")
                page.evaluate("""()=>{location.hash='#/archive?a=2026-11-24T09%3A00%3A00Z&b=2026-11-24T13%3A00%3A00Z'}""")
                page.wait_for_function("""()=>{const r=RakursProductCharts.getRange();return r?.start===Date.parse('2026-11-24T09:00:00Z')&&r?.end===Date.parse('2026-11-24T13:00:00Z')}""")
                assert page.locator("#device-context").is_hidden()
                page.get_by_label("Джерело",exact=True).wait_for(state="visible")
                page.evaluate("location.hash='#/history'")
                page.wait_for_selector(".history-workspace")
                assert page.evaluate("RakursProductCharts.getRange().start")==int(datetime(2026,11,24,9,tzinfo=timezone.utc).timestamp()*1000)
                assert page.get_by_label("Період історії").input_value()=="custom"
                context.close()
                print("RAKURS_DIRECT_HISTORY_AND_ARCHIVE_QUERY_CONTEXT=PASS")
                # One cursor and period must follow the operator across workspaces.
                context=browser.new_context(viewport={"width":1440,"height":900},locale="uk-UA",reduced_motion="reduce")
                page=context.new_page();page.goto(base+"/#/trends",wait_until="load")
                graph=page.locator(".trend-card .product-echarts[data-engine=echarts]").first
                graph.wait_for();graph.focus();page.keyboard.press("Home")
                selected=graph.get_attribute("data-stamp")
                assert selected and page.evaluate("RakursProductCharts.getCursor()")==selected
                assert len(set(page.locator(".trend-card .product-echarts").evaluate_all("els=>els.map(el=>el.dataset.stamp)")))==1
                initial_range=page.evaluate("RakursProductCharts.getRange()")
                zooms=page.evaluate("""()=>{const graphs=[...document.querySelectorAll('.trend-card .product-echarts')].filter(g=>g.chartInstance());if(graphs.length<2)return [];graphs[0].chartInstance().dispatchAction({type:'dataZoom',start:25,end:75});return graphs.map(g=>{const o=g.chartInstance().getOption();return {start:o.dataZoom[0].start,end:o.dataZoom[0].end,min:o.xAxis[0].min,max:o.xAxis[0].max};});}""")
                assert len(zooms)>=2 and all(abs(z["start"]-25)<1e-7 and abs(z["end"]-75)<1e-7 and z["max"]==zooms[0]["max"] for z in zooms),zooms
                graph.get_by_role("button",name="Скинути масштаб",exact=True).click()
                assert graph.evaluate("(el)=>{const z=el.chartInstance().getOption().dataZoom[0];return z.start===0&&z.end===100}")
                # V81 moves the archive-window buttons into the chart toolbar.
                # They remain distinct from native ECharts dataZoom controls.
                toolbar=graph.locator(".rakurs-chart-actions")
                assert toolbar.count()==1
                window_controls=toolbar.locator(".product-zoom-controls")
                assert window_controls.count()==1
                for label in ("Збільшити масштаб","Зменшити масштаб","Відновити весь часовий проміжок"):
                    assert toolbar.get_by_role("button",name=label,exact=True).count()==1
                    assert window_controls.get_by_role("button",name=label,exact=True).count()==1
                assert toolbar.get_by_role("button",name="Скинути масштаб",exact=True).count()==1
                assert graph.get_by_role("button",name="Збільшити масштаб",exact=True).count()==1
                assert graph.get_by_role("button",name="Зменшити масштаб",exact=True).count()==1
                print("RAKURS_LINKED_PRODUCT_ZOOM=PASS")
                # An isolated sample (scatter overlay) must disappear with its line.
                page.evaluate("""()=>{const stamp='2026-11-24T10:00:00.000123Z';const g=RakursProductCharts.create({sync:false,zoom:true,unit:'кВт',start:Date.parse(stamp)-3600000,end:Date.parse(stamp)+3600000,lines:[{label:'V72 A',points:[{observed_at_utc:stamp,value_decimal:'1'}]},{label:'V72 B',points:[{observed_at_utc:stamp,value_decimal:'2'}]}]});g.id='v72-legend-check';document.querySelector('#content').append(g);}""")
                isolated=page.locator("#v72-legend-check[data-engine=echarts]")
                isolated.wait_for()
                isolated.get_by_role("button",name="Збільшити масштаб",exact=True).click()
                assert isolated.evaluate("(el)=>{const z=el.chartInstance().getOption().dataZoom[0];return Math.abs(z.start-25)<1e-7&&Math.abs(z.end-75)<1e-7}")
                isolated.get_by_role("button",name="Зменшити масштаб",exact=True).click()
                assert isolated.evaluate("(el)=>{const z=el.chartInstance().getOption().dataZoom[0];return z.start===0&&z.end===100}")
                assert isolated.evaluate("""el=>{const chart=el.chartInstance();const all=chart.getOption().series;const line=all.find(s=>s.id==='line-0'),point=all.find(s=>s.id==='single-0');if(!line||!point||line.name!==point.name)return false;chart.dispatchAction({type:'legendUnSelect',name:line.name});const model=chart.getModel();const group=model.getSeriesByName(line.name);return group.length===2&&group.every(s=>model.isSeriesFiltered(s));}""")
                assert isolated.evaluate("""el=>{const chart=el.chartInstance(),options=chart.getOption();const x=options.series.find(s=>s.id==='line-1').data[0][0];const tip=options.tooltip[0].formatter([{axisValue:x}]);return !tip.includes('V72 A:')&&tip.includes('V72 B:');}""")
                isolated.get_by_role("button",name="Показати всі серії графіка",exact=True).click()
                assert isolated.evaluate("""el=>{const o=el.chartInstance().getOption();return o.tooltip[0].formatter([{axisValue:o.series.find(s=>s.id==='line-1').data[0][0]}]).includes('V72 A:');}""")
                full=isolated.get_by_role("button",name="Повноекранний графік",exact=True)
                assert full.get_attribute("aria-pressed")=="false"
                if page.evaluate("document.fullscreenEnabled"):
                    full.click()
                    page.wait_for_function("document.fullscreenElement?.id==='v72-legend-check'")
                    exit_full=isolated.get_by_role("button",name="Вийти з повноекранного графіка",exact=True)
                    assert exit_full.get_attribute("aria-pressed")=="true"
                    exit_full.click()
                    page.wait_for_function("!document.fullscreenElement")
                    assert full.get_attribute("aria-pressed")=="false"
                isolated.evaluate("el=>el.remove()")
                print("RAKURS_V75_CHART_CONTROLS_AND_TOOLTIP=PASS")
                print("RAKURS_V72_LEGEND_ISOLATED_POINTS=PASS")
                page.evaluate("location.hash='#/history'")
                page.wait_for_selector(".history-workspace .product-echarts[data-engine=echarts]")
                assert page.evaluate("RakursProductCharts.getCursor()")==selected
                assert page.evaluate("RakursProductCharts.getRange()")==initial_range
                duration=(initial_range["end"]-initial_range["start"])/3600000
                preset=next((str(h) for h in (1,6,12,24,72,168) if abs(h-duration)<1/3600),"custom")
                assert page.get_by_label("Період історії").input_value()==preset
                assert page.locator(".history-workspace .product-echarts").first.get_attribute("data-stamp")==selected
                review_id="v64g_"+"a"*32
                def health_fixture(route):
                    route.fulfill(json={"devices":[
                        {"device_key":D1,"slot_no":1,"member_verified":True,
                         "transport_verified":True,"raw_capture":{"state":"cycle_partial","cycle_id":review_id}},
                        {"device_key":D2,"slot_no":2,"member_verified":True,
                         "transport_verified":True,"raw_capture":{"state":"not_observed","cycle_id":None}}]})
                def review_fixture(route):
                    args=parse_qs(urlsplit(route.request.url).query)
                    assert args["device"]==[D1] and args["cycle_id"]==[review_id]
                    route.fulfill(json={"device_key":D1,"cycle_id":review_id,
                        "capture_state":"partial","profile_verified":False,
                        "live_ingest_allowed":False,"database_writes":0,
                        "received_groups":1,"expected_groups":11,"candidate_count":1,
                        "fields":[{"field_key":"battery_soc","addresses":[588],"state":"candidate",
                            "value_decimal":"0","unit":"%","raw_words":[0],"scale":"1","offset":"0",
                            "source_poll_uid":review_id+"_01","source_payload_sha256":"b"*64}]+
                            [{"field_key":f"missing_{i}","addresses":[i],"state":"missing",
                              "value_decimal":None} for i in range(40)]})
                page.route("**/api/v1/parallel/health",health_fixture)
                page.route("**/api/v1/parallel/candidate-review?*",review_fixture)
                page.evaluate("location.hash='#/system'")
                page.wait_for_selector(".product-health")
                page.wait_for_function("RakursProductCharts.diagnostics().instances===0")
                review=page.locator(".capture-review")
                review.get_by_role("button",name="Перевірити архівний цикл").click()
                review.locator("tbody tr").first.wait_for()
                assert review.locator("tbody tr").count()==41
                assert "0 %" in review.locator("tbody tr").first.inner_text()
                review.get_by_label("Статус параметрів").select_option("candidate")
                assert review.locator("tbody tr").count()==1
                review.get_by_text("SHA-256",exact=True).click()
                assert "b"*64 in review.locator("tbody").inner_text()
                review.get_by_label("Інвертор для приймання").select_option(D2)
                assert review.locator("tbody tr").count()==0
                assert review.get_by_label("Ідентифікатор циклу Modbus").input_value()==""
                review.get_by_role("button",name="Перевірити архівний цикл").click()
                assert "Вкажіть точний ідентифікатор" in review.inner_text()
                print("RAKURS_V65_CAPTURE_REVIEW_EVIDENCE_AND_DEVICE_ISOLATION=PASS")
                context.close()
                print("RAKURS_UNIFIED_PRODUCT_CURSOR_RANGE_AND_CHART_DISPOSAL=PASS")
                # Repeated route churn, hidden theme change and abandoned chart ownership.
                server.scenario="normal"
                context=browser.new_context(viewport={"width":1440,"height":900},locale="uk-UA",reduced_motion="reduce")
                page=context.new_page();errors=[]
                page.on("pageerror",lambda error:errors.append(str(error)))
                page.goto(base+"/#/trends",wait_until="load")
                page.wait_for_selector(".trend-card .product-echarts[data-engine=echarts]")
                page.evaluate("""()=>{const holder=document.createElement('div');holder.id='v68-chart-test';document.body.append(holder);const host=RakursProductCharts.bars({label:'test',unit:'kW',entries:[{name:'x',value:1}]});holder.append(host);}""")
                page.wait_for_selector("#v68-chart-test [data-engine=echarts]")
                initial_color=page.evaluate("""()=>echarts.getInstanceByDom(document.querySelector('#v68-chart-test .product-echarts-canvas')).getOption().xAxis[0].axisLabel.color""")
                page.evaluate("""()=>{document.querySelector('#v68-chart-test').hidden=true;document.body.dataset.theme=document.body.dataset.theme==='dark'?'light':'dark';}""")
                page.wait_for_timeout(150)
                page.evaluate("document.querySelector('#v68-chart-test').hidden=false")
                page.wait_for_function("""color=>echarts.getInstanceByDom(document.querySelector('#v68-chart-test .product-echarts-canvas')).getOption().xAxis[0].axisLabel.color!==color""",arg=initial_color)
                page.evaluate("document.querySelector('#v68-chart-test').remove()")
                page.evaluate("location.hash='#/system'")
                page.wait_for_selector(".product-health")
                page.wait_for_function("RakursProductCharts.diagnostics().instances===0 && RakursProductCharts.diagnostics().pending===0")
                page.evaluate("""()=>{RakursProductCharts.bars({label:'abandoned',unit:'kW',entries:[{name:'x',value:1}]});}""")
                page.wait_for_function("RakursProductCharts.diagnostics().pending===0",timeout=10000)
                for _ in range(8):
                    page.evaluate("location.hash='#/trends'")
                    page.wait_for_selector(".trend-card .product-echarts[data-engine=echarts]")
                    page.evaluate("location.hash='#/system'")
                    page.wait_for_selector(".product-health")
                    page.wait_for_function("RakursProductCharts.diagnostics().instances===0 && RakursProductCharts.diagnostics().pending===0 && RakursV7.diagnostics().scopes===0 && RakursV7.diagnostics().flowFrames===0")
                    assert page.locator(".product-echarts-canvas").count()==0
                assert not errors,errors
                context.close()
                print("RAKURS_V68_REPEATED_ROUTE_DISPOSAL_AND_HIDDEN_THEME=PASS")
                # Overview controls must not be destroyed by a periodic refresh.
                context=browser.new_context(viewport={"width":1440,"height":900},locale="uk-UA",reduced_motion="reduce")
                page=context.new_page()
                page.goto(base+"/",wait_until="load");wait_rendered(page)
                page.wait_for_function("RakursV7.canAutoRefresh()")
                page.locator("#rv7-engineering > summary").click()
                settings=page.locator(".rv7-layout-settings")
                assert not settings.locator(".rv7-layout-options").is_visible()
                settings.locator("summary").click()
                assert settings.locator(".rv7-layout-options").is_visible()
                assert not page.evaluate("RakursV7.canAutoRefresh()")
                assert page.evaluate("RakursV7.updateDevices(document.querySelector('.v7-host'),[],null)===false")
                assert settings.get_attribute("open") is not None
                settings.locator("summary").click()
                page.wait_for_function("RakursV7.canAutoRefresh()")
                date=page.get_by_label("Кінцева дата архіву")
                date.focus()
                assert not page.evaluate("RakursV7.canAutoRefresh()")
                date.evaluate("el=>el.blur()")
                page.wait_for_function("RakursV7.canAutoRefresh()")
                assert page.evaluate("RakursV7.diagnostics().flowFrames===0")
                context.close()
                print("RAKURS_V68_OVERVIEW_REFRESH_INTERACTION_GUARD=PASS")
                # Real standalone server-rendered templates, both themes on desktop and phone.
                for width,height in [(390,844),(1440,900)]:
                    context=browser.new_context(viewport={"width":width,"height":height},locale="uk-UA",reduced_motion="reduce")
                    page=context.new_page();errors=[]
                    page.on("pageerror",lambda error:errors.append(str(error)))
                    for route in ["/login","/deye","/deye/modbus"]:
                        page.goto(base+route,wait_until="load")
                        page.locator("#page-theme-toggle").wait_for()
                        for theme in ("light","dark"):
                            if page.locator("body").get_attribute("data-theme")!=theme:
                                page.locator("#page-theme-toggle").click()
                            assert page.locator("body").get_attribute("data-theme")==theme
                            assert page.evaluate("document.documentElement.scrollWidth<=window.innerWidth+2"),(route,width,theme)
                            canvas=page.evaluate("""()=>({root:getComputedStyle(document.documentElement).backgroundColor,body:getComputedStyle(document.body).minHeight,height:document.body.getBoundingClientRect().height,viewport:innerHeight})""")
                            assert canvas["root"]==("rgb(243, 247, 253)" if theme=="light" else "rgb(11, 23, 40)"),(route,width,theme,canvas)
                            assert canvas["height"]>=canvas["viewport"]-1,(route,width,theme,canvas)
                            if route=="/login":
                                assert page.locator("form[action='/login'][method='post']").is_visible()
                            else:
                                assert page.locator("table tbody tr").count()==1
                                assert page.locator("nav a[aria-current=page]").get_attribute("href")==route
                            assert not errors,errors
                            name=route.strip("/").replace("/","-")
                            page.screenshot(path=str(OUT/f"server_{name}_{width}_{theme}.png"),full_page=True,animations="disabled")
                            report.append({"route":route,"width":width,"theme":theme,"result":"PASS"})
                            print(f"SERVER_PAGE_{name}_{width}_{theme}=PASS")
                    context.close()
                for scenario in ["twin-down", "both-down"]:
                    server.scenario = scenario
                    context = browser.new_context(viewport={"width": 390, "height": 844})
                    page = context.new_page()
                    page.goto(base + "/", wait_until="load")
                    page.wait_for_function(
                        "() => !!document.querySelector('.banner.warning')", timeout=20000)
                    assert has_real_ssr(page), scenario + ": trusted SSR was erased"
                    assert page.locator(".rakurs-server-fallback").is_visible()
                    assert page.locator(".rakurs-startup").count()==0
                    assert not page.locator(".v7-host").count()
                    assert "Огляд тимчасово недоступний" in page.locator("#content").text_content()
                    page.screenshot(path=str(OUT / ("integrated_" + scenario + ".png")),
                                    full_page=True)
                    context.close()
                    print("V7_INTEGRATED_SSR_" + scenario.upper() + "=PASS")

                server.scenario="dense"
                dense=browser.new_context(viewport={"width":390,"height":844})
                page=dense.new_page();page.goto(base+"/",wait_until="load");wait_rendered(page)
                slider=page.locator(".rv7-time-control input[type=range]");slider.wait_for()
                with page.expect_response(lambda r:urlsplit(r.url).path=="/api/v1/parallel/frame" and parse_qs(urlsplit(r.url).query).get("mode")==["prior"]) as received:
                    slider.fill("0")
                response=received.value
                assert response.status==200
                payload=response.json()
                assert payload["frame_mode"]=="prior" and payload["aggregate_verified"] is False
                assert payload["devices"][1]["values"]["pv_power"]["cursor_lag_us"]==7000000
                # The raw prior frame remains available for diagnostics, but
                # an empty paired report must not populate the shared diagram.
                page.wait_for_function("""()=>document.querySelector(".rv7-pill.is-archive")&&[1,2].every(i=>document.querySelector('.rv7-mobile [data-node=pv'+i+'] .rv7-node-value')?.textContent.trim()==="—")""")
                assert page.locator(".rv7-mobile [data-node=pv1] .rv7-node-value").text_content().strip()=="—"
                assert page.locator(".rv7-mobile [data-node=pv2] .rv7-node-value").text_content().strip()=="—"
                page.wait_for_function("""()=>document.querySelector('.rv7-mobile [data-flow=inv1]')?.dataset.flowKw==='3'""")
                assert page.locator(".rv7-mobile [data-flow=inv2]").get_attribute("data-flow-kw") is None
                assert page.locator(".rv7-mobile [data-motion=inv1]").count()==0
                assert page.locator(".rv7-chart-stat").filter(has_text="PV · Deye №2").locator("strong").text_content()=="—"
                load=page.locator(".rv7-chart-stat").filter(has_text="Офіс")
                assert load.locator("strong").text_content()=="—"
                assert page.locator(".rv7-chart-date").text_content().startswith("Архівний кадр · ")
                assert page.locator(".rv7-card-meta").text_content().replace("Архів · ","")==page.locator(".rv7-chart-date").text_content().replace("Архівний кадр · ","")
                assert page.locator(".rv7-frame-value").count()==0
                assert page.locator(".rv7-frame-balance .rv7-frame-explanation").inner_text()=="Без узгоджених показів баланс і нев’язку визначити не можна."
                dense.close();print("RAKURS_ADAPTIVE_CHART_PRIOR_FRAME_LAG_AND_MISSING=PASS")
                print("RAKURS_V133_UNPAIRED_PRIOR_FRAME_NOT_PUBLISHED=PASS")
                for scenario in ["d2-down", "empty", "legacy-down"]:
                    server.scenario = scenario
                    context = browser.new_context(viewport={"width": 390, "height": 844})
                    page = context.new_page()
                    page.goto(base + "/", wait_until="load")
                    page.wait_for_selector(".rv7-mobile [data-node='pv2']", timeout=20000)
                    if scenario == "d2-down":
                        assert "—" in page.locator(
                            ".rv7-mobile [data-node='pv2'] .rv7-node-value").text_content()
                        assert "5,100 кВт" in page.locator(
                            ".rv7-mobile [data-node='pv1'] .rv7-node-value").text_content()
                        assert page.locator(".rv7-warnings").count() == 1
                        page.locator("#rv7-engineering > summary").click()
                        assert "—" in page.locator(".rv7-engineer").text_content()
                    elif scenario == "empty":
                        assert "Немає даних" in page.locator(".rv7-top").text_content()
                        assert "—" in page.locator(
                            ".rv7-mobile [data-node='pv1'] .rv7-node-value").text_content()
                    else:
                        assert "5,100 кВт" in page.locator(
                            ".rv7-mobile [data-node='pv1'] .rv7-node-value").text_content()
                    context.close()
                    print("V7_INTEGRATED_" + scenario.upper() + "=PASS")
            finally:
                browser.close()
    finally:
        server.shutdown()
        server.server_close()

    (OUT / "integrated-report.json").write_text(
        json.dumps({"case_count": len(report), "result": "PASS", "cases": report,
                    "scope": "full real template with mocked local read-only API; no MySQL or Modbus"},
                   ensure_ascii=False, indent=2), encoding="utf-8")
    print("RAKURS_V7_REAL_TEMPLATE_CHROMIUM=PASS")


if __name__ == "__main__":
    run()
