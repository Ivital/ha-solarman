import sys
from pathlib import Path
import tempfile
import json
import unittest

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT/"deploy/rakurs"))
from audit_profile_inventory import inventory, classify, CATALOG


class V65ProfileInventoryTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.report=inventory()

    def test_complete_catalog_identity_and_no_live_authorization(self):
        r=self.report
        self.assertEqual((r["field_count"],r["register_count"]),(624,815))
        self.assertEqual(r["pack_field_count"],380)
        self.assertEqual(sum(r["classification_counts"].values()),624)
        self.assertFalse(r["profile_verified"])
        self.assertFalse(r["live_ingest_allowed"])
        self.assertEqual(len({f["key"] for f in r["fields"]}),624)
        self.assertTrue(all(not f["profile_verified"] and not f["live_ingest_allowed"]
                            for f in r["fields"]))
        self.assertEqual(r["classification_counts"]["derived"],5)
        self.assertGreater(r["classification_counts"]["composite"],0)
        self.assertTrue(all(f["classification"]!="scalar_reference"
                            for f in r["fields"] if f["pack"] is not None))
        fields={f["key"]:f for f in r["fields"]}
        self.assertEqual(fields["p3_0004"]["definition"]["registers"],[3,4,5,6,7])
        self.assertEqual(fields["p3_0016"]["classification"],"restricted_numeric")
        self.assertIn("control_reference_only",fields["p3_0016"]["review_reasons"])

    def test_reject_catalog_drift(self):
        j=json.loads(CATALOG.read_text())
        j["field_definitions"][0]["registers"]=[999]
        with tempfile.TemporaryDirectory() as d:
            path=Path(d)/"catalog.json"
            path.write_text(json.dumps(j))
            with self.assertRaisesRegex(ValueError,"register mismatch"):
                inventory(catalog_path=path)

    def test_nested_register_layouts_preserve_all_model_alternatives(self):
        from audit_profile_inventory import register_sets
        self.assertEqual(register_sets({"sensors":[{"registers":[[],[536]]},
                                                    {"registers":[527,528]}]}),
                         [[536],[527,528]])
        with self.assertRaises(ValueError):
            register_sets({"registers":[1,[2]]})

    def test_numeric_reference_conversion_is_explicit_and_never_falls_back(self):
        from audit_profile_inventory import decode_scalar_reference
        def decode(item,words,**kwargs):
            state,_=classify(item,{})
            return decode_scalar_reference({"definition":item,"classification":state},
                                           words,**kwargs)
        base={"rule":3,"registers":[516,517],"scale":.1}
        result=decode(base,[2,1])
        self.assertEqual(result["value"],"6553.8")
        self.assertFalse(result["live_ingest_allowed"])
        self.assertEqual(decode({"rule":2,"registers":[591],"scale":.01},[65535])["value"],"-0.01")
        self.assertEqual(decode({"rule":1,"registers":[100],"offset":1000,"scale":.1},[1250])["value"],"25.0")
        variants={"rule":1,"registers":[100],"scale":[.01,.1]}
        self.assertEqual(decode(variants,[5123])["state"],"variant_required")
        self.assertEqual(decode(variants,[5123],variant=0)["value"],"51.23")
        self.assertEqual(decode(variants,[5123],variant=1)["value"],"512.3")
        self.assertEqual(decode(dict(base,range={"min":1,"default":99}),[0,0])["state"],"raw_out_of_range")
        self.assertEqual(decode(dict(base,validation={"max":1,"default":99}),[2,1])["state"],"physical_out_of_range")
        self.assertEqual(decode(dict(base,lookup=[]),[2,1])["state"],"unsupported_reference")
        with self.assertRaises(ValueError):
            decode(base,[True,1])

    def test_formatted_reference_ascii_versions_and_clock(self):
        from audit_profile_inventory import decode_formatted_reference
        fields={f["key"]:f for f in self.report["fields"]}
        def decode(item,words):
            return decode_formatted_reference({"definition":item},words)
        self.assertEqual(decode({"rule":5,"registers":[3,4]},[0x4142,0x4300])["value"],"ABC")
        self.assertEqual(decode({"rule":5,"registers":[3,4],"reverse_bytes":None},
                                [0x4241,0x0043])["value"],"ABC")
        self.assertEqual(decode({"rule":5,"registers":[3]},[0xffff])["state"],"invalid_ascii")
        self.assertEqual(decode({"rule":7,"registers":[2,3],"delimiter":"","hex":None},
                                [0x12ab,0x3456])["value"],"12AB-3456")
        self.assertEqual(decode({"rule":7,"registers":[2],"remove":"0."},
                                [0x0123])["value"],"1.2.3")
        self.assertEqual(decode({"rule":9,"registers":[148]},[2359])["value"],"23:59")
        self.assertEqual(decode({"rule":9,"registers":[148]},[1260])["state"],"invalid_time")
        date=decode({"rule":8,"registers":[62,63,64]},[0x1a0c,0x0115,0x3200])
        self.assertEqual(date["value"],"26/12/01 21:50:00")
        self.assertFalse(date["timezone_confirmed"])
        self.assertFalse(date["century_confirmed"])
        self.assertFalse(date["live_ingest_allowed"])
        self.assertEqual(decode_formatted_reference(fields["p3_0011"],[0x0203])["value"],2)
        self.assertEqual(decode_formatted_reference(fields["p3_0012"],[0x0203])["value"],3)

    def test_enum_and_bit_reference_never_invent_states(self):
        from audit_profile_inventory import decode_formatted_reference
        fields={f["key"]:f for f in self.report["fields"]}
        state=fields["p3_0146"]
        self.assertEqual(decode_formatted_reference(state,[2])["value"],"Normal")
        self.assertEqual(decode_formatted_reference(state,[5])["state"],"unknown_enum")
        self.assertEqual(decode_formatted_reference(state,[65535])["state"],"raw_out_of_range")
        self.assertEqual(decode_formatted_reference(fields["p3_0149"],[4])["value"],1)
        self.assertEqual(decode_formatted_reference(fields["p3_0149"],[0])["value"],0)
        enum={"definition":{"rule":1,"registers":[1],"lookup":[
              {"key":[1,2],"value":"active"},{"key":"default","value":"fallback"}]}}
        self.assertEqual(decode_formatted_reference(enum,[2])["value"],"active")
        self.assertEqual(decode_formatted_reference(enum,[3])["state"],"unknown_enum")
        with self.assertRaises(ValueError):
            decode_formatted_reference(enum,[True])

    def test_composite_reference_wire_evidence_and_model_context(self):
        import struct
        from audit_profile_inventory import decode_composite_reference
        fields={f["name"]:f for f in self.report["fields"] if f["classification"]=="composite"}
        self.assertEqual(len(fields),29)
        def frame(address,words,seq,stamp="2026-12-01T10:00:00Z"):
            request=struct.pack(">HHHBBHH",seq,0,6,1,3,address,len(words))
            pdu=bytes([3,2*len(words)])+struct.pack(">"+"H"*len(words),*words)
            reply=struct.pack(">HHHB",seq,0,len(pdu)+1,1)+pdu
            return dict(sequence_no=seq,function_code=3,start_address=address,
                        requested_count=len(words),status="ok",words=words,
                        request_hex=request.hex(),response_hex=reply.hex(),
                        captured_at_utc=stamp)
        def payload(*frames):
            return dict(device_key="deye_inverter_1",poll_uid="reference_test_1",
                        quality="good",transport="modbus-tcp",slave_id=1,
                        ingest_source="decoder_fixture",
                        observed_at_utc="2026-12-01T10:00:00Z",frames=list(frames))
        pv=fields["PV Power"]
        p=payload(frame(672,[100,200,300,400],1))
        self.assertEqual(decode_composite_reference(pv,p,variant=0)["state"],"context_required")
        self.assertEqual(decode_composite_reference(pv,p,mppt_count=4)["state"],"variant_required")
        r=decode_composite_reference(pv,p,variant=0,mppt_count=4)
        self.assertEqual(r["value"],"1000")
        self.assertEqual(r["skipped_terms"],[4,5,6,7])
        self.assertFalse(r["live_ingest_allowed"])
        self.assertEqual(len(r["payload_sha256"]),64)
        self.assertEqual(decode_composite_reference(pv,p,variant=1,mppt_count=4)["value"],"10000")
        self.assertEqual(decode_composite_reference(pv,p,variant=0,mppt_count=5)["state"],"incomplete_term")
        self.assertEqual(decode_composite_reference(pv,payload(frame(672,[100,200,300,400],1),
                         frame(672,[999],2)),variant=0,mppt_count=4)["state"],"conflicting_registers")
        pack=fields["Battery 1 Imbalance"]
        p=payload(frame(0x2746,[3400,3350],1))
        self.assertEqual(decode_composite_reference(pack,p)["state"],"context_required")
        self.assertEqual(decode_composite_reference(pack,p,pack_count=1)["value"],"0.050")
        current=fields["Battery Current"]
        p=payload(frame(591,[65526],1),frame(594,[30],2))
        self.assertEqual(decode_composite_reference(current,p)["value"],"0.20")
        p=payload(frame(591,[65526],1),frame(594,[30],2,"2026-12-01T10:01:01Z"))
        self.assertEqual(decode_composite_reference(current,p)["state"],"capture_span_exceeded")
        load=fields["Load L1 Power"]
        p=payload(frame(633,[1],1),frame(691,[0],2),frame(616,[2],3),frame(705,[0],4))
        self.assertEqual(decode_composite_reference(load,p,phase_count=3)["state"],"incomplete_term")
        p["frames"][0]["words"]=[2]
        with self.assertRaises(ValueError):
            decode_composite_reference(load,p,phase_count=3)

    def test_unified_profile_review_all_fields_and_provenance(self):
        import struct
        from audit_profile_inventory import decode_profile_capture
        def frame(address,words,seq,stamp="2026-12-01T10:00:00Z"):
            request=struct.pack(">HHHBBHH",seq,0,6,1,3,address,len(words))
            pdu=bytes([3,len(words)*2])+struct.pack(">"+"H"*len(words),*words)
            reply=struct.pack(">HHHB",seq,0,len(pdu)+1,1)+pdu
            return dict(sequence_no=seq,function_code=3,start_address=address,
                        requested_count=len(words),status="ok",words=words,
                        request_hex=request.hex(),response_hex=reply.hex(),
                        captured_at_utc=stamp)
        p=dict(device_key="deye_inverter_1",poll_uid="unified_test_1",
               quality="good",transport="modbus-tcp",slave_id=1,
               ingest_source="decoder_fixture",observed_at_utc="2026-12-01T10:00:00Z",
               frames=[frame(0,[5,1],1),frame(22,[0x0203],2),
                       frame(672,[100,200,300,400],3)])
        result=decode_profile_capture(p,report=self.report,variant=0,
                                      mppt_count=4,pack_count=0,phase_count=3)
        self.assertEqual(len(result["fields"]),624)
        self.assertEqual(sum(result["state_counts"].values()),624)
        self.assertEqual(result["state_counts"]["derived_dependency_required"],5)
        self.assertEqual(result["candidate_count"],result["state_counts"]["candidate"])
        self.assertEqual(len(result["payload_sha256"]),64)
        self.assertEqual(result["profile_sha256"],self.report["profile_sha256"])
        self.assertFalse(result["live_ingest_allowed"])
        self.assertEqual(result["database_writes"],0)
        fields={f["field_key"]:f for f in result["fields"]}
        self.assertEqual(fields["p3_0001"]["value"],"LV 3-Phase Hybrid Inverter")
        self.assertEqual(fields["p3_0001"]["sequence_no"],1)
        self.assertEqual(fields["p3_0011"]["value"],2)
        self.assertEqual(fields["p3_0012"]["value"],3)
        self.assertTrue(all(f["state"]=="not_applicable"
                            for f in result["fields"] if f["group"].startswith("Battery ")))
        pv=next(f for f in result["fields"] if f["name"]=="PV Power"
                and f["classification"]=="composite")
        self.assertEqual(pv["value"],"1000")
        self.assertTrue(all(f["value"] is None for f in result["fields"]
                            if f["state"]!="candidate"))
        p["frames"].append(frame(0,[6],4))
        r=decode_profile_capture(p,report=self.report,pack_count=0)
        self.assertEqual(r["fields"][0]["state"],"conflicting_registers")
        p["frames"].append(frame(500,[2],5,"2026-12-01T10:01:01Z"))
        with self.assertRaisesRegex(ValueError,"time span"):
            decode_profile_capture(p,report=self.report)
        with self.assertRaises(ValueError):
            decode_profile_capture(p,report=self.report,pack_count=-1)

    def test_battery_derived_reference_no_guessed_capacity_or_polarity(self):
        from audit_profile_inventory import battery_derived_review
        review=dict(device_key="deye_inverter_1",poll_uid="review_test_01",
                    payload_sha256="a"*64,profile_sha256="b"*64,
                    fields=[dict(field_key=k,state="candidate",value=v) for k,v in
                            [("p3_0021","200"),("p3_0161","202"),
                             ("p3_0126","10.1"),("p3_0128","1010"),
                             ("p3_0156","0")]])
        def decoded(**kw):
            r=battery_derived_review(review,**kw)
            self.assertFalse(r["live_ingest_allowed"])
            self.assertEqual(r["database_writes"],0)
            return {x["field_key"]:x for x in r["fields"]}
        fields=decoded()
        self.assertEqual(fields["p3_0130"]["state"],"derived_dependency_required")
        self.assertEqual(fields["p3_0159"]["state"],"derived_dependency_required")
        fields=decoded(nominal_voltage=50,cycle_rating=6000,power_direction_confirmed=True)
        self.assertEqual(float(fields["p3_0130"]["value"]),1.0)
        self.assertEqual(float(fields["p3_0131"]["value"]),100.0)
        self.assertFalse(fields["p3_0157"]["bms_measured"])
        self.assertEqual(fields["p3_0158"]["state"],"historical_series_required")
        self.assertEqual(fields["p3_0159"]["value"],"idle")
        review["fields"][-1]["value"]="-51"
        self.assertEqual(decoded(power_direction_confirmed=True)["p3_0159"]["value"],"charging")
        review["fields"][1]["value"]="300"
        self.assertEqual(decoded(nominal_voltage=50)["p3_0130"]["nominal_kwh"],"10")
        review["fields"][2]["value"]="0"
        self.assertEqual(decoded(nominal_voltage=50)["p3_0130"]["value"],"0")
        review["fields"][2]["state"]="missing_registers"
        self.assertEqual(decoded(nominal_voltage=50)["p3_0130"]["state"],"derived_dependency_required")
        with self.assertRaises(ValueError):
            decoded(nominal_voltage=0)

    def test_capacity_history_uses_disjoint_monotonic_windows(self):
        from datetime import datetime, timedelta, timezone
        from audit_profile_inventory import battery_capacity_history
        base=datetime(2026,12,1,tzinfo=timezone.utc)
        reviews=[]
        for i in range(44):
            step=i%4
            # Eleven nonoverlapping 6% SOC windows with 2.4 kWh
            # throughput: exactly 40 kWh per window.
            reviews.append(dict(device_key="deye_inverter_1",slave_id=1,
                context={"variant":0},profile_sha256="b"*64,
                poll_uid=f"history_{i:04d}",payload_sha256=f"{i:064x}",
                observed_at_utc=(base+timedelta(minutes=i)).isoformat(),
                fields=[dict(field_key=k,state="candidate",value=v) for k,v in
                  [("p3_0156","-1000"),("p3_0155",str(20+2*step)),
                   ("p3_0128",str(1000+4*(i//4)+0.8*step))]]))
        r=battery_capacity_history(reviews,power_direction_confirmed=True)
        self.assertEqual(r["state"],"candidate")
        self.assertAlmostEqual(float(r["value"]),40)
        self.assertEqual(len(r["windows"]),11)
        self.assertEqual(r["retained_windows"],1)
        self.assertFalse(r["bms_measured"])
        self.assertFalse(r["live_ingest_allowed"])
        self.assertEqual(battery_capacity_history(reviews[:-1],
                         power_direction_confirmed=True)["state"],"insufficient_history")
        self.assertEqual(battery_capacity_history(reviews)["state"],"derived_dependency_required")
        self.assertEqual(battery_capacity_history(reviews,
                         power_direction_confirmed=True,maximum_gap_seconds=30)["state"],
                         "insufficient_history")
        with self.assertRaisesRegex(ValueError,"Duplicate poll"):
            battery_capacity_history(reviews[:1]+reviews[:1],power_direction_confirmed=True)
        reviews[-1]["device_key"]="deye_inverter_2"
        with self.assertRaisesRegex(ValueError,"Mixed device"):
            battery_capacity_history(reviews,power_direction_confirmed=True)

    def test_classification_preserves_model_and_expression_limits(self):
        self.assertEqual(classify({"rule":1,"registers":[12],"scale":[.1,1]}, {})[0],
                         "model_dependent")
        self.assertEqual(classify({"rule":1,"registers":[12],"lookup":[]}, {})[0],
                         "transformed")
        self.assertEqual(classify({"rule":1,"sensors":[]}, {})[0],"composite")
        self.assertEqual(classify({"rule":5,"registers":[12]}, {})[0],"formatted")
        self.assertEqual(classify({"rule":2,"registers":[12]}, {"pack":1})[0],
                         "restricted_numeric")
        self.assertEqual(classify({"rule":1,"registers":[12],"scale":.1}, {})[0],
                         "scalar_reference")


if __name__=="__main__":
    unittest.main()
