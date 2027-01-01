"""Standalone RAKURS MySQL-only authentication and telemetry behavior tests."""
import json
from datetime import datetime, timedelta
from decimal import Decimal
import os
from pathlib import Path
import re
import sys
import tempfile
import time
import unittest
from unittest.mock import MagicMock, patch

REPO = Path(__file__).resolve().parents[1]
RAKURS = REPO / "deploy" / "rakurs"
sys.path.insert(0, str(RAKURS))
from standalone import app as module, parallel_blueprint as parallel_routes, grid_load_blueprint as grid_load_routes


AUTH_ACCOUNT = {"id": 123, "username": "admin", "role": "admin",
                "is_active": 1, "session_version": 1}


class StandaloneMySqlTests(unittest.TestCase):
    def setUp(self):
        # The audit can run on a provisioned host as an unprivileged user.
        # Never let API unit tests inherit or open the real root-owned PV
        # profile. Exercise the actual missing-file path, not a mocked loader.
        from standalone import pv_profile
        profile_dir=tempfile.TemporaryDirectory(prefix="rakurs-test-pv-")
        self.addCleanup(profile_dir.cleanup)
        profile_path=Path(profile_dir.name)/"pv-profile.json"
        profile_patch=patch.object(pv_profile,"CONFIG",profile_path)
        profile_patch.start()
        self.addCleanup(profile_patch.stop)
        module.app.config.update(
            TESTING=True, SECRET_KEY="testing-only-secret-key-not-used-in-real-app",
            AUTH_READY=True, SESSION_COOKIE_SECURE=False,
        )
        self.client = module.app.test_client()
        self.data_one = lambda _sql, _params=(): None
        self.data_rows = lambda _sql, _params=(): []
        self.data_calls = []
        self.one_patch = patch.object(module, "one", side_effect=self.fake_one)
        self.rows_patch = patch.object(module, "rows", side_effect=self.fake_rows)
        self.one_patch.start()
        self.rows_patch.start()
        self.addCleanup(self.one_patch.stop)
        self.addCleanup(self.rows_patch.stop)
        with self.client.session_transaction() as sess:
            sess["uid"] = AUTH_ACCOUNT["id"]
            sess["ver"] = AUTH_ACCOUNT["session_version"]
            sess["at"] = int(time.time())
            sess["csrf"] = "csrf-for-tests"

    def fake_one(self, sql, params=()):
        if "FROM rakurs_users WHERE id=%s" in sql:
            return AUTH_ACCOUNT
        self.data_calls.append(("one", sql, params))
        return self.data_one(sql, params)

    def fake_rows(self, sql, params=()):
        self.data_calls.append(("rows", sql, params))
        return self.data_rows(sql, params)

    def test_gateway_ipv4_public_and_private_validation(self):
        from standalone.config_api import validate_ip,valid_device
        for ip in ("192.168.5.20","10.12.34.56","172.16.0.10","100.64.0.12","8.8.8.8"):
            self.assertEqual(validate_ip(ip),ip)
        self.assertEqual(validate_ip(" 8.8.8.8 "),"8.8.8.8")
        for ip in ("127.0.0.1","169.254.169.254","224.0.0.1","255.255.255.255",
                   "0.0.0.0","192.0.2.1","198.51.100.1","203.0.113.1","::1",
                   "example.com","8.8.8.8:502", True, 134744072):
            with self.subTest(ip=ip),self.assertRaises(ValueError):
                validate_ip(ip)
        config=valid_device({"display_name":"Deye","transport":"modbus_tcp",
                            "gateway_ip":"8.8.8.8","gateway_port":502,"slave_id":1})
        self.assertEqual(config["gateway_ip"],"8.8.8.8")
        self.assertFalse(config["enabled"])

    def test_public_gateway_not_allowlisted_never_connects(self):
        from standalone import poll_worker
        with patch.dict(os.environ,{"RAKURS_ALLOWED_GATEWAY_IPS":"192.168.5.20"}), \
                patch.object(poll_worker.socket,"create_connection") as connect:
            with self.assertRaises(PermissionError):
                poll_worker.poll_probe({"gateway_ip":"8.8.8.8"})
            connect.assert_not_called()

    def test_v64_read_plan_preserves_word_boundaries_and_functions(self):
        from standalone.register_decoder import Field,candidate_fields,plan_candidate_reads
        fields=candidate_fields()
        plan=plan_candidate_reads(fields)
        self.assertFalse(plan["profile_verified"])
        self.assertFalse(plan["live_ingest_allowed"])
        self.assertEqual(len(plan["requests"]),11)
        for field in fields:
            self.assertTrue(any(
                r["function_code"]==field.function_code and
                field.key in r["field_keys"] and
                all(r["start_address"]<=a<r["start_address"]+r["register_count"]
                    for a in field.addresses) for r in plan["requests"]))
        for r in plan["requests"]:
            self.assertLessEqual(r["register_count"],8)
            known={a for f in fields if f.function_code==r["function_code"] for a in f.addresses}
            self.assertTrue(set(range(r["start_address"],r["start_address"]+r["register_count"]))<=known)
        overlap=[Field("a","V",(1,2)),Field("b","V",(2,3)),
                 Field("c","V",(9,),function_code=4)]
        requests=plan_candidate_reads(overlap,maximum_words=2)["requests"]
        self.assertEqual([(r["function_code"],r["start_address"],r["register_count"])
                          for r in requests],[(3,1,2),(3,2,2),(4,9,1)])
        with self.assertRaises(ValueError):
            plan_candidate_reads([Field("gap","V",(1,3))])
        with self.assertRaises(ValueError):
            plan_candidate_reads(overlap,maximum_words=1)

    def test_v64_v1053_documented_energy_and_signed_ct_fields(self):
        from standalone.register_decoder import candidate_fields
        fields={f.key:f for f in candidate_fields()}
        for name,low in (("battery_charge",516),("battery_discharge",518),
                         ("grid_import",522),("grid_export",524),("load_energy",527)):
            f=fields[name+"_total"]
            self.assertEqual(f.addresses,(low+1,low))
            self.assertEqual(f.decode([1,2]),(Decimal("6553.8"),"candidate"))
            self.assertFalse(f.signed)
        self.assertFalse(any(534 in f.addresses or 535 in f.addresses for f in fields.values()))
        self.assertEqual(fields["battery1_current"].decode([65535]),(Decimal("-.01"),"candidate"))
        self.assertEqual(fields["grid_l2_voltage"].addresses,(599,))
        self.assertEqual(fields["external_ct3_current"].addresses,(615,))
        self.assertEqual(fields["internal_ct1_current"].decode([65534]),(Decimal("-.02"),"candidate"))

    def test_v64_reference_profiles_are_separate_and_explicit(self):
        from standalone.register_decoder import (
            candidate_fields, plan_candidate_reads, split_power_reference_fields,
            lv_reference_fields, battery_pack_reference_fields)
        base={f.key for f in candidate_fields()}
        powers={f.key:f for f in split_power_reference_fields()}
        self.assertEqual(len(powers),16)
        self.assertEqual(powers["grid_internal_l1_power"].addresses,(700,604))
        self.assertEqual(powers["grid_external_total_power"].addresses,(708,619))
        self.assertEqual(powers["output_total_power"].addresses,(694,636))
        self.assertEqual(powers["load_total_power"].addresses,(659,653))
        self.assertEqual(powers["output_total_power"].decode([65535,65534]),
                         (Decimal(-2),"candidate"))
        with self.assertRaises(ValueError):
            plan_candidate_reads(tuple(powers.values()))
        lv={f.key:f for f in lv_reference_fields()}
        self.assertEqual(len(lv),6)
        self.assertEqual(lv["battery1_voltage"].decode([5123]),(Decimal("51.23"),"candidate"))
        self.assertEqual(lv["pv4_power"].addresses,(675,))
        pack={f.key:f for f in battery_pack_reference_fields()}
        self.assertEqual(len(pack),22)
        self.assertEqual(pack["module1_soc"].decode([875]),(Decimal("87.5"),"candidate"))
        self.assertEqual(pack["module1_soc"].decode([1001]),(None,"out_of_range"))
        self.assertEqual(pack["module1_max_cell_voltage"].decode([335]),(Decimal("3.35"),"candidate"))
        self.assertTrue(all(a>=10000 for f in pack.values() for a in f.addresses))
        self.assertFalse(base.intersection(powers.keys() | lv.keys() | pack.keys()))
        self.assertTrue(all(r["start_address"]<10000 for r in plan_candidate_reads()["requests"]))

    def test_v64_socket_deadline_does_not_reset_per_fragment(self):
        from unittest.mock import MagicMock,patch
        from standalone import poll_worker as w
        sock=MagicMock()
        sock.recv.side_effect=[b"a",b"b",b"c"]
        with patch.object(w.time,"monotonic",side_effect=[10,10.8,11.1]):
            with self.assertRaises(w.socket.timeout):
                w.recv_exact(sock,3,deadline=11)
        self.assertEqual(sock.recv.call_count,2)
        self.assertEqual(sock.settimeout.call_count,2)
        self.assertAlmostEqual(sock.settimeout.call_args_list[0].args[0],1)
        self.assertAlmostEqual(sock.settimeout.call_args_list[1].args[0],.2)
        sock.reset_mock()
        sock.recv.side_effect=[b"ab",b"c"]
        with patch.object(w.time,"monotonic",side_effect=[10,10.1]):
            self.assertEqual(w.recv_exact(sock,3,deadline=11),b"abc")

    def test_v64_reconnect_only_transient_mysql_errors_without_payload_replay(self):
        from unittest.mock import MagicMock,patch,call
        from standalone import poll_worker as w
        first=MagicMock()
        second=MagicMock()
        with patch.object(w,"connect",side_effect=[
                w.pymysql.err.OperationalError(2003,"unreachable"),first,second]) as connect, \
             patch.object(w,"run_connected",side_effect=[
                w.pymysql.err.OperationalError(2013,"connection lost"),KeyboardInterrupt]) as run, \
             patch.object(w.time,"sleep") as sleep:
            with self.assertRaises(KeyboardInterrupt):
                w.run_with_reconnect(None)
            self.assertEqual(connect.call_count,3)
            self.assertEqual(run.call_args_list,[call(first,None),call(second,None)])
            self.assertEqual(sleep.call_args_list,[call(2),call(4)])
            first.close.assert_called_once()
            second.close.assert_called_once()
        for code in (1045,1054,1142,2026):
            with self.subTest(code=code),patch.object(w,"connect",side_effect=
                    w.pymysql.err.OperationalError(code,"fixture")) as connect, \
                 patch.object(w.time,"sleep") as sleep:
                with self.assertRaises(w.pymysql.err.OperationalError):
                    w.run_with_reconnect(None)
                connect.assert_called_once()
                sleep.assert_not_called()

    def test_v64_worker_opt_in_group_mode_and_strict_mysql_tls(self):
        from unittest.mock import MagicMock, patch
        from standalone import poll_worker as w, candidate_capture as c
        device=dict(id=1,device_key="deye_inverter_1")
        db=MagicMock()
        cur=db.cursor.return_value.__enter__.return_value
        def reply():
            sql=cur.execute.call_args.args[0]
            if "FROM rakurs_poll_manual" in sql:
                return {"state":"idle"}
            return {"enabled":1,"interval_seconds":15}
        cur.fetchone.side_effect=reply
        approved={"RAKURS_POLL_COMMISSIONED":"YES",
                  "RAKURS_RAW_GROUP_CAPTURE_APPROVED":"YES",
                  "RAKURS_ALLOWED_GATEWAY_IPS":"192.168.5.21"}
        with patch.dict(w.os.environ,approved), \
             patch("sys.argv",["poll_worker","--run","--raw-groups"]), \
             patch.object(w,"connect",return_value=db), \
             patch.object(w,"ready_devices",return_value=[device]), \
             patch.object(w,"runtime") as runtime, \
             patch.object(w,"poll_probe") as single, \
             patch.object(c,"capture_candidate_groups",return_value={"state":"complete"}) as group, \
             patch.object(w.time,"monotonic",return_value=100), \
             patch.object(w.time,"sleep",side_effect=KeyboardInterrupt):
            with self.assertRaises(KeyboardInterrupt):
                w.main()
            group.assert_called_once()
            self.assertEqual(group.call_args.args,(db,device))
            single.assert_not_called()
            runtime.assert_any_call(db,"active")
            db.close.assert_called_once()
        with patch.dict(w.os.environ,dict(approved,RAKURS_RAW_GROUP_CAPTURE_APPROVED="NO")), \
             patch("sys.argv",["poll_worker","--run","--raw-groups"]), \
             patch.object(w,"connect") as connection:
            with self.assertRaises(PermissionError):
                w.main()
            connection.assert_not_called()
        with patch.dict(w.os.environ,{"RAKURS_INGEST_DB_USER":"test_ingest"}), \
             patch.object(w,"mysql_tls_options",return_value={"ssl_ca":"fixture-ca","ssl_verify_cert":True,"ssl_verify_identity":True}) as policy, \
             patch.object(w,"secret",return_value="fixture"), \
             patch.object(w,"VerifiedTLSConnection") as strict, \
             patch.object(w.pymysql,"connect") as fallback:
            self.assertIs(w.connect(),strict.return_value)
            policy.assert_called_once_with(require_verified=True)
            self.assertTrue(strict.call_args.kwargs["ssl_verify_identity"])
            fallback.assert_not_called()

    def test_v64_raw_capture_health_does_not_mix_cycles_or_claim_telemetry(self):
        from unittest.mock import patch
        from standalone import app as m
        from standalone.register_decoder import plan_candidate_reads
        device=dict(id=1,member_verified=1,transport_verified=1,modbus_address=1)
        prefix="v64g_"+"a"*32
        plan=plan_candidate_reads()["requests"]
        last=dict(poll_uid=prefix+"_01",ingest_source="rakurs_poll_worker",
                  transport="modbus-tcp",slave_id=1,status="complete",
                  quality="good",request_count=1,response_count=1,exception_count=0)
        captures=[dict(poll_uid=f"{prefix}_{i:02d}",poll_status="complete",
                    quality="good",transport="modbus-tcp",slave_id=1,
                    request_count=1,response_count=1,exception_count=0,
                    function_code=g["function_code"],start_address=g["start_address"],
                    requested_count=g["register_count"],frame_status="ok")
                    for i,g in enumerate(plan,1)]
        with patch.object(m,"rows",return_value=captures) as query:
            result=m.raw_capture_health(device,last)
            self.assertEqual(result["state"],"cycle_complete")
            self.assertEqual(result["successful_groups"],len(plan))
            self.assertFalse(result["telemetry_verified"])
            self.assertIn(prefix+"_01",query.call_args.args[1])
            query.return_value=captures[:-1]
            result=m.raw_capture_health(device,last)
            self.assertEqual(result["state"],"cycle_partial")
            self.assertEqual(result["missing_groups"],[len(plan)])
            query.return_value=[dict(captures[0],slave_id=2)]
            self.assertEqual(m.raw_capture_health(device,last)["state"],"invalid_cycle")
            query.reset_mock()
            self.assertEqual(m.raw_capture_health(device,dict(last,ingest_source="generated"))["state"],"not_observed")
            self.assertEqual(m.raw_capture_health(dict(device,member_verified=0),last)["state"],"not_observed")
            self.assertEqual(m.raw_capture_health(device,dict(last,poll_uid="poll_12345678"))["state"],"probe_success")
            query.assert_not_called()

    def test_v64_archive_review_reconstructs_verified_fingerprint(self):
        import struct
        from datetime import datetime
        from unittest.mock import patch
        from standalone import app as m
        from standalone.register_decoder import plan_candidate_reads
        from standalone.modbus_archive import normalize,payload_fingerprint
        cycle="v64g_"+"d"*32
        group=plan_candidate_reads()["requests"][0]
        fc,start,count=group["function_code"],group["start_address"],group["register_count"]
        req=struct.pack(">HHHBBHH",1,0,6,1,fc,start,count)
        pdu=bytes([fc,count*2])+struct.pack(">H",1)*count
        reply=struct.pack(">HHHB",1,0,len(pdu)+1,1)+pdu
        stamp=datetime(2026,12,1,10)
        frame=dict(sequence_no=1,function_code=fc,start_address=start,requested_count=count,
                   status="ok",request_hex=req.hex(),response_hex=reply.hex(),
                   words=[1]*count,captured_at_utc=m.serialize(stamp))
        payload=dict(device_key="deye_inverter_1",poll_uid=cycle+"_01",
                     transport="modbus-tcp",slave_id=1,quality="good",
                     ingest_source="rakurs_poll_worker",observed_at_utc=m.serialize(stamp),
                     frames=[frame])
        dbframe=dict(frame,poll_id=42,frame_id=99,poll_uid=payload["poll_uid"],
                     transport=payload["transport"],slave_id=1,quality="good",
                     ingest_source=payload["ingest_source"],request_count=1,
                     observed_at_utc=stamp,captured_at_utc=stamp,
                     exception_code=None,error_code=None,
                     payload_sha256=payload_fingerprint(normalize(payload)))
        raw=[dict(frame_id=99,poll_id=42,function_code=fc,register_address=start+i,
                  raw_uint16=1) for i in range(count)]
        device=dict(id=7,device_key=payload["device_key"],member_verified=1,
                    transport_verified=1,modbus_address=1)
        with patch.object(m,"rows",side_effect=[[dbframe],raw]) as query:
            review=m.archived_candidate_review(device,cycle)
            self.assertEqual(review["capture_state"],"partial_capture")
            self.assertGreater(review["candidate_count"],0)
            self.assertFalse(review["live_ingest_allowed"])
            self.assertEqual(query.call_count,2)
        with patch.object(m,"rows",side_effect=[[dict(dbframe,payload_sha256="0"*64)],raw]):
            with self.assertRaisesRegex(ValueError,"fingerprint mismatch"):
                m.archived_candidate_review(device,cycle)
        with patch.object(m,"rows",return_value=[]) as query:
            with self.assertRaises(ValueError):
                m.archived_candidate_review(device,"invalid")
            query.assert_not_called()
            self.assertIsNone(m.archived_candidate_review(device,cycle))

    def test_v64_candidate_review_preserves_wire_evidence_and_cycle_identity(self):
        import struct
        from standalone.register_decoder import candidate_cycle_review, plan_candidate_reads
        from standalone.modbus_archive import normalize,payload_fingerprint
        prefix="v64g_"+"b"*32
        plan=plan_candidate_reads()["requests"]
        polls=[]
        for i,g in enumerate(plan,1):
            fc,start,count=g["function_code"],g["start_address"],g["register_count"]
            request=struct.pack(">HHHBBHH",i,0,6,1,fc,start,count)
            pdu=bytes([fc,count*2])+struct.pack(">H",1)*count
            reply=struct.pack(">HHHB",i,0,len(pdu)+1,1)+pdu
            polls.append(dict(device_key="deye_inverter_1",poll_uid=f"{prefix}_{i:02d}",
                         quality="good",transport="modbus-tcp",ingest_source="rakurs_poll_worker",
                         slave_id=1,observed_at_utc="2026-12-01T10:00:00Z",
                         frames=[dict(sequence_no=1,function_code=fc,start_address=start,
                                      requested_count=count,status="ok",words=[1]*count,
                                      request_hex=request.hex(),response_hex=reply.hex())]))
        review=candidate_cycle_review(reversed(polls))
        self.assertEqual(review["capture_state"],"complete_capture")
        self.assertEqual(review["candidate_count"],41)
        self.assertFalse(review["live_ingest_allowed"])
        self.assertEqual(review["database_writes"],0)
        for field in review["fields"]:
            poll=polls[field["source_cycle_ordinal"]-1]
            self.assertEqual(field["source_poll_uid"],poll["poll_uid"])
            self.assertEqual(field["source_payload_sha256"],payload_fingerprint(normalize(poll)))
            self.assertEqual(field["source_frame_sequence"],1)
        partial=candidate_cycle_review(polls[:-1])
        self.assertEqual(partial["capture_state"],"partial_capture")
        self.assertLess(partial["candidate_count"],41)
        with self.assertRaises(ValueError):
            candidate_cycle_review([polls[0],dict(polls[1],poll_uid="v64g_"+"c"*32+"_02")])
        with self.assertRaises(ValueError):
            candidate_cycle_review([dict(polls[0],poll_uid=prefix+"_02")])
        with self.assertRaises(ValueError):
            candidate_cycle_review([dict(polls[0],ingest_source="generated")])

    def test_v64_gated_raw_group_capture(self):
        import struct
        from unittest.mock import MagicMock,patch
        from standalone import candidate_capture as c
        from standalone.register_decoder import plan_candidate_reads
        device=dict(id=1,device_key="deye_inverter_1",gateway_ip="192.168.5.21",
                    gateway_port=502,transport="modbus_tcp",slave_id=1,timeout_ms=1500)
        db=MagicMock()
        cur=db.cursor.return_value.__enter__.return_value
        cur.fetchone.return_value={"enabled":1}
        def probe(config):
            fc=config["function_code"]
            addr=config["register_address"]
            count=config["register_count"]
            req=struct.pack(">HHHBBHH",1,0,6,1,fc,addr,count)
            pdu=bytes([fc,count*2])+struct.pack(">H",1)*count
            reply=struct.pack(">HHHB",1,0,len(pdu)+1,1)+pdu
            return dict(device_key=config["device_key"],poll_uid=f"group_{addr:05d}",
                        slave_id=1,transport="modbus-tcp",ingest_source="rakurs_poll_worker",
                        observed_at_utc="2026-12-01T10:00:00Z",quality="good",
                        frames=[dict(function_code=fc,start_address=addr,requested_count=count,
                                     words=[1]*count,status="ok",request_hex=req.hex(),
                                     response_hex=reply.hex())])
        groups=plan_candidate_reads()["requests"]
        with patch.dict(c.os.environ,{"RAKURS_POLL_COMMISSIONED":"YES",
                                       "RAKURS_RAW_GROUP_CAPTURE_APPROVED":"YES"}), \
             patch.object(c,"ready_devices",return_value=[device]) as ready, \
             patch.object(c,"poll_probe",side_effect=probe) as read, \
             patch.object(c,"persist",return_value={"status":"saved","poll_id":1}) as save:
            r=c.capture_candidate_groups(db,device)
            self.assertEqual(r["state"],"complete")
            self.assertEqual(r["archived_groups"],len(groups))
            self.assertRegex(r["cycle_id"],r"^v64g_[0-9a-f]{32}$")
            self.assertEqual([x.args[1]["poll_uid"] for x in save.call_args_list],
                             [f'{r["cycle_id"]}_{i:02d}' for i in range(1,len(groups)+1)])
            self.assertEqual(ready.call_count,len(groups))
            self.assertEqual(read.call_count,len(groups))
            self.assertFalse(r["live_ingest_allowed"])
            for args in save.call_args_list:
                self.assertFalse(args.args[1].get("fields"))
                self.assertFalse(args.args[1].get("signals"))
            read.reset_mock()
            save.reset_mock()
            cur.fetchone.side_effect=[{"enabled":1},{"enabled":0}]
            r=c.capture_candidate_groups(db,device)
            self.assertEqual(r["state"],"disabled")
            self.assertEqual(read.call_count,1)
            self.assertEqual(save.call_count,1)
            cur.fetchone.side_effect=None
            read.reset_mock()
            ready.return_value=[dict(device,slave_id=2)]
            self.assertEqual(c.capture_candidate_groups(db,device)["state"],"configuration_changed")
            read.assert_not_called()
            with patch.dict(c.os.environ,{"RAKURS_RAW_GROUP_CAPTURE_APPROVED":"NO"}):
                with self.assertRaises(PermissionError):
                    c.capture_candidate_groups(db,device)
                read.assert_not_called()

    def test_v64_candidate_decoder_numeric_formats(self):
        from standalone.register_decoder import Field,candidate_fields
        field=Field("test","kWh",(11,10),Decimal(".1"))
        self.assertEqual(field.decode([1,2]),(Decimal("6553.8"),"candidate"))
        signed=Field("test","A",(10,),Decimal(".01"),signed=True)
        self.assertEqual(signed.decode([65535]),(Decimal("-.01"),"candidate"))
        signed32=Field("test","W",(11,10),signed=True)
        self.assertEqual(signed32.decode([65535,65534]),(Decimal(-2),"candidate"))
        wide=Field("test","Wh",(3,2,1,0))
        self.assertEqual(wide.decode([1,0,0,2]),(Decimal(281474976710658),"candidate"))
        check=Field("test","%",(10,),invalid_words=((65535,),),minimum=Decimal(0),maximum=Decimal(100))
        self.assertEqual(check.decode([65535]),(None,"sentinel"))
        self.assertEqual(check.decode([101]),(None,"out_of_range"))
        self.assertEqual(check.decode([0]),(Decimal(0),"candidate"))
        self.assertEqual(len(candidate_fields()),41)
        with self.assertRaises(ValueError):Field("bad","V",(1,1))
        with self.assertRaises(ValueError):check.decode([True])

    def test_v64_candidate_decoder_wire_conflicts_and_incomplete_frames(self):
        import struct
        from standalone.register_decoder import Field,decode_candidate
        from standalone.modbus_archive import PayloadError
        def frame(seq,start,words,fc=3):
            request=struct.pack(">HHHBBHH",seq,0,6,1,fc,start,len(words))
            pdu=bytes([fc,len(words)*2])+struct.pack(">"+"H"*len(words),*words)
            response=struct.pack(">HHHB",seq,0,1+len(pdu),1)+pdu
            return {"sequence_no":seq,"function_code":fc,"start_address":start,
                    "requested_count":len(words),"words":words,"status":"ok",
                    "request_hex":request.hex(),"response_hex":response.hex()}
        def payload(frames):
            return {"device_key":"deye_inverter_1","poll_uid":"offline_test_123",
                    "quality":"good","ingest_source":"decoder_fixture",
                    "transport":"modbus-tcp","slave_id":1,
                    "observed_at_utc":"2026-12-01T10:00:00Z","frames":frames}
        field=Field("counter","kWh",(11,10),Decimal(".1"))
        p=payload([frame(1,10,[2,1])])
        decoded=decode_candidate(p,[field])
        self.assertFalse(decoded["profile_verified"])
        self.assertFalse(decoded["live_ingest_allowed"])
        self.assertEqual(decoded["fields"][0]["value_decimal"],Decimal("6553.8"))
        self.assertEqual(decoded["fields"][0]["raw_words"],[1,2])
        self.assertEqual(decode_candidate(payload([frame(1,10,[2]),frame(2,11,[1])]),[field])["fields"][0]["state"],"incomplete_frame")
        self.assertEqual(decode_candidate(payload([frame(1,10,[2,1]),frame(2,10,[3])]),[field])["fields"][0]["state"],"conflicting")
        self.assertEqual(decode_candidate(payload([frame(1,10,[2,1],4)]),[field])["fields"][0]["state"],"missing")
        p["frames"][0]["words"]=[3,1]
        with self.assertRaises(PayloadError):decode_candidate(p,[field])
        p=payload([frame(1,10,[2,1])])
        p["signals"]=[{"signal_key":"counter","value_decimal":1}]
        with self.assertRaises(PayloadError):decode_candidate(p,[field])

        from standalone.register_decoder import assemble_candidate_cycle
        fields=[Field("counter","kWh",(11,10),Decimal(".1")),
                Field("soc","%",(20,),minimum=Decimal(0),maximum=Decimal(100))]
        first=payload([frame(1,10,[2,1])])
        second=payload([frame(1,20,[65])])
        second["poll_uid"]="offline_test_456"
        second["observed_at_utc"]="2026-12-01T10:00:02Z"
        result=assemble_candidate_cycle([first,second],fields=fields)
        self.assertEqual(result["state"],"complete_capture")
        self.assertEqual(result["duration_seconds"],2)
        self.assertFalse(result["profile_verified"])
        self.assertFalse(result["live_ingest_allowed"])
        self.assertEqual(result["captures"],[first,second])
        self.assertEqual([r["value_decimal"] for r in result["candidate_values"]],
                         [Decimal("6553.8"),Decimal(65)])
        partial=assemble_candidate_cycle([first],fields=fields)
        self.assertEqual(partial["state"],"partial_capture")
        self.assertEqual(partial["missing_groups"],[(3,20,1)])
        self.assertIsNone(partial["candidate_values"][1]["value_decimal"])
        with self.assertRaises(ValueError):
            assemble_candidate_cycle([first,first],fields=fields)
        with self.assertRaises(ValueError):
            assemble_candidate_cycle([first,second],fields=fields,maximum_span_seconds=1)
        with self.assertRaises(ValueError):
            assemble_candidate_cycle([first,dict(second,device_key="deye_inverter_2")],fields=fields)
        second["frames"][0]["words"]=[66]
        with self.assertRaises(PayloadError):
            assemble_candidate_cycle([first,second],fields=fields)


    def test_live_mysql_preflight_stages_importable_package(self):
        # Exercise the exact module allowlist used by the production preflight
        # without connecting to MySQL or using any service credentials.
        import shutil
        import subprocess
        source=RAKURS/"standalone"
        script=(source/"audit_unified_mysql_readonly.sh").read_text()
        match=re.search(r"^for file in (__init__\.py [^\n]+); do$",script,re.M)
        self.assertIsNotNone(match)
        with tempfile.TemporaryDirectory() as directory:
            root=Path(directory)
            package=root/"standalone"
            package.mkdir()
            for name in match.group(1).split():
                shutil.copyfile(source/name,package/name)
            shutil.copyfile(RAKURS/"signal_catalog.json",root/"signal_catalog.json")
            env={k:v for k,v in os.environ.items() if not k.startswith("RAKURS_")}
            env.update(PYTHONPATH=str(root),PYTHONDONTWRITEBYTECODE="1")
            proc=subprocess.run([sys.executable,"-c",
                "from standalone import app,mfa,solar_forecast,weather_history,solar_resource,alert_monitor,jsonl_intake,import_job_api; assert {'/api/v1/jsonl-intake','/api/v1/import-jobs'} <= {r.rule for r in app.app.url_map.iter_rules()}"],
                cwd=root,env=env,capture_output=True,text=True,timeout=20)
            self.assertEqual(proc.returncode,0,proc.stderr)

    def test_protected_index_and_assets_exist(self):
        self.assertEqual(self.client.get("/").status_code, 200)
        self.assertIn("RAKURS", self.client.get("/").get_data(as_text=True))
        for path in ("/static/style.css", "/static/app.js"):
            response = self.client.get(path)
            try:
                self.assertEqual(response.status_code, 200)
            finally:
                response.close()
        js = (RAKURS / "standalone/static/app.js").read_text()
        self.assertIn('"/api/v1"', js)
        self.assertNotIn("/api/states", js)

    def test_experimental_overview_redirects_to_canonical(self):
        result = self.client.get("/?ux=v7&utm_source=chatgpt.com")
        self.assertEqual(result.status_code, 302)
        self.assertEqual(result.headers["Location"], "/")
        html = self.client.get("/").get_data(as_text=True)
        self.assertIn("rakurs-server-fallback", html)
        self.assertNotIn("/static/rakurs-energy-board-20261126", html)
        self.assertNotIn("dashboard-toolbar-ssr", html)

    def test_alert_monitor_transition_delay_and_unknown(self):
        from standalone.alert_monitor import transition,empty_state
        from datetime import timezone,timedelta
        s=empty_state();t=datetime(2026,11,25,tzinfo=timezone.utc)
        for seconds,condition in [(0,True),(60,True),(60,True),(120,True),(180,"hold"),(240,False)]:
            transition(s,"test","Test",condition,t+timedelta(seconds=seconds),120,180,"test-v1")
        self.assertEqual([x["kind"] for x in s["events"]],["active","recovered"])
        transition(s,"test","Test",True,t+timedelta(seconds=300),0,180,"test-v1")
        transition(s,"test","Test",None,t+timedelta(seconds=360),0,180,"test-v1")
        self.assertEqual(s["events"][-1]["kind"],"unknown")
        self.assertEqual(s["rules"]["test"]["phase"],"unknown")
        with patch("standalone.alert_monitor.read_state",return_value=s):
            self.assertEqual(self.client.get("/api/v1/alerts").status_code,200)

    def test_alert_rules_require_units_and_fresh_values(self):
        from standalone.alert_monitor import rules_from_config,condition_for
        from datetime import timezone,timedelta
        rule={"id":"soc","slot":1,"signal":"battery_soc","unit":"%","direction":"below",
              "threshold":20,"hysteresis":3,"delay_seconds":120,"max_gap_seconds":180}
        r=rules_from_config({"rules":[rule]})["soc"]
        t=datetime(2026,11,25,tzinfo=timezone.utc)
        reading=dict(unit="%",signal_key="battery_soc",quality="good",value_decimal=19,
                     observed_at_utc=t,ingest_source="rakurs_verified_decoder",register_verified=True)
        self.assertEqual(condition_for(r,reading,t)[0],True)
        self.assertEqual(condition_for(r,dict(reading,value_decimal=22),t)[0],"hold")
        self.assertIsNone(condition_for(r,reading,t+timedelta(hours=1))[0])
        with self.assertRaises(ValueError):
            rules_from_config({"rules":[rule,rule]})

    def test_per_device_poll_health_and_cell_query(self):
        from standalone.alert_monitor import poll_is_fresh
        from datetime import timezone,timedelta
        now=datetime(2026,11,25,tzinfo=timezone.utc)
        poll={"quality":"good","status":"complete","response_count":1,"exception_count":0,"observed_at_utc":now}
        self.assertTrue(poll_is_fresh(poll,now,60))
        self.assertFalse(poll_is_fresh({**poll,"status":"partial"},now,60))
        self.assertFalse(poll_is_fresh({**poll,"observed_at_utc":now-timedelta(hours=1)},now,60))
        def cell_rows(sql,params):
            if "REGEXP_LIKE" in sql:
                self.assertIn("s.signal_key LIKE %s ESCAPE '!'",sql)
                self.assertEqual(params[0],"bms!_%")
                return [dict(id=42,signal_key="bms_1_cell_1_voltage",unit="В")]
            self.assertEqual(params,(2,42))
            self.assertIn("FORCE INDEX (PRIMARY)",sql)
            self.assertIn("ORDER BY mx.observed_at_utc DESC LIMIT 1",sql)
            return [dict(device_id=2,signal_id=42,value_decimal=Decimal("3.31"),quality="good",observed_at_utc=now)]
        self.data_rows=cell_rows
        with patch.object(module,"selected_overview_device_id",return_value=2):
            result=self.client.get("/api/v1/bms/cells")
        self.assertEqual(result.status_code,200)
        self.assertEqual(result.get_json()["values"]["bms_1_cell_1_voltage"]["value_decimal"],"3.31")

    def test_bms_groups_master_only_and_invalid_latest_is_not_zero(self):
        devices=[dict(id=n,device_key=f"d{n}",kind="inverter",slot_no=n,serial_number=f"s{n}",
                      member_verified=1,transport_verified=1,modbus_address=n) for n in (2,1)]
        url="/api/v1/bms/cells?scope=modules-v1&device=d1"
        def groups(sql,params):
            def reading(key,unit="",value="0",quality="good",stamp=datetime(2026,12,5)):
                return dict(signal_key="bms_"+key,value_decimal=Decimal(value),quality=quality,unit=unit,
                            observed_at_utc=stamp)
            records=[reading("20_cycles"),reading("1_soh","%","100"),reading("1_cell_64_voltage","mV","3300"),
                    reading("2_soh","%","101"),reading("3_cycles","","3.5"),reading("4_voltage","W"),
                    reading("5_temperature","°C",quality="generated"),reading("6_voltage","В",stamp=None),
                    reading("7_cell_65_voltage","В")]
            if "REGEXP_LIKE" in sql:
                return [dict(r,id=i) for i,r in enumerate(records,1)]
            self.assertEqual(params,tuple(v for i in range(1,10) for v in (1,i)))
            self.assertEqual(sql.count("ORDER BY mx.observed_at_utc DESC LIMIT 1"),9)
            return [dict(r,signal_id=i,device_id=1) for i,r in enumerate(records,1)]
        self.data_rows=groups
        with patch.object(module,"parallel_registered_devices",return_value=devices):
            data=self.client.get(url).get_json()
            self.assertEqual(data["groups"],[1,20])
            self.assertEqual(data["observed"],9)
            self.assertFalse(data["module_identity_verified"])
            self.assertEqual(data["values"]["bms_20_cycles"]["value_decimal"],"0")
            self.assertEqual(data["excluded"],dict(key=1,quality=1,unit=1,timestamp=1,range=2))
            self.assertEqual(self.client.get(url.replace("d1","d2")).status_code,400)
            self.assertEqual(self.client.get(url+"&device=d2").status_code,400)
            self.assertEqual(self.client.get("/api/v1/bms/history?device=d2").status_code,400)
            self.data_rows=lambda sql,params: []
            data=self.client.get("/api/v1/bms/history?at=2026-12-05T02:00:00.000001Z").get_json()
            self.assertEqual((data["device_key"],data["at"],data["modules"]),("d1","2026-12-05T02:00:00.000001Z",{}))
            self.assertEqual(self.client.get(url).get_json()["observed"],0)
        with patch.object(module,"parallel_registered_devices",return_value=devices[:1]):
            for path in (url,"/api/v1/bms/history?at=2026-12-05T02:00:00Z"):
                self.assertEqual(self.client.get(path).status_code,409)


    def test_bms_empty_signals_batched_and_failure_never_empty(self):
        import pymysql
        catalog=[dict(id=i,signal_key=f"bms_1_cell_{i}_voltage",unit="В") for i in range(1,34)]
        def read(sql,params):
            if "REGEXP_LIKE" in sql:
                return catalog
            n=len(params)//2
            self.assertEqual(sql.count("FORCE INDEX (PRIMARY)"),n)
            self.assertEqual(sql.count(" UNION ALL "),n-1)
            self.assertNotIn("quality=",sql)
            self.assertEqual(params[::2],(1,)*n)
            return [] if n==32 else [dict(device_id=1,signal_id=33,quality="good",
                                          observed_at_utc=datetime(2026,12,13),value_decimal=Decimal("0"))]
        self.data_rows=read
        url="/api/v1/bms/cells?scope=modules-v1"
        with patch.object(module,"bms_archive_master",return_value=dict(id=1,device_key="d1")):
            response=self.client.get(url)
            data=response.get_json()
            self.assertEqual((data["catalog_count"],data["without_sample"],data["observed"]),(33,32,1))
            self.assertIn("bms_latest",response.headers["Server-Timing"])
            for field,value in (("device_id",2),("signal_id",1)):
                def invalid(sql,params):
                    result=read(sql,params)
                    if len(params)==2:
                        result[0][field]=value
                    return result
                self.data_rows=invalid
                self.assertEqual(self.client.get(url).status_code,409)
            def fail(sql,params):
                if len(params)==2:
                    raise pymysql.OperationalError(3024,"test")
                return read(sql,params)
            self.data_rows=fail
            response=self.client.get(url)
            self.assertEqual(response.status_code,503)
            self.assertNotIn("values",response.get_json())

    def test_poa_scenario_local_only(self):
        with patch("standalone.solar_resource.scenario_report",return_value={"state":"not_imported","buckets":[]}) as report:
            response=self.client.get("/api/v1/weather/poa?date=2025-01-01&period=month&tilt1=45")
            self.assertEqual(response.status_code,200)
            self.assertEqual(response.get_json()["state"],"not_imported")
            self.assertEqual(report.call_args.args[2]["arrays"][0]["tilt"],45)
            self.assertIsNone(report.call_args.args[2]["arrays"][0]["kwp"])
            for query in ("tilt1=nan","kwp1=-1","albedo=3","azimuth2=361"):
                self.assertEqual(self.client.get("/api/v1/weather/poa?date=2025-01-01&"+query).status_code,400)
            self.assertEqual(report.call_count,1)

    def test_counter_boundary_coverage_is_not_sampling_continuity(self):
        from datetime import timedelta
        lo=datetime(2026,1,1); hi=lo+timedelta(hours=1)
        raw={"unit":"kWh","n":2,"valid_n":2,"first_at":lo,"last_at":hi,
             "opening":Decimal(10),"closing":Decimal(11),"decreases":0,"max_gap_us":3600000000}
        reading=module.profile_reading(raw,lo,hi)
        self.assertEqual(reading["status"],"full")
        self.assertEqual(reading["max_gap_seconds"],3600)
        channels={k:dict(reading) for k in module.BALANCE_CHANNELS}
        channels["pv2"]["max_gap_seconds"]=1800
        profile={"period":"day","date":"2026-01-01","sources":{},"buckets":[
            {"start":lo,"end":hi,"label":"02:00","local_key":"02:00+0200","channels":channels}]}
        result=module.balance_report(profile)
        self.assertEqual(result["summary"]["coverage_pct"],100)
        self.assertFalse(result["sampling"]["continuity_verified"])
        self.assertEqual(result["sampling"]["channels"]["pv1"]["max_gap_seconds"],3600)
        self.assertEqual(result["sampling"]["channels"]["pv2"]["max_gap_seconds"],1800)
        self.assertEqual(result["sampling"]["channels"]["pv1"]["windows_with_gap"],1)
        channels["pv2"]["status"]="reset"
        self.assertIsNone(module.balance_report(profile)["sampling"]["channels"]["pv1"]["max_gap_seconds"])

    def test_v76_signals_catalog_scalar_probe(self):
        with patch.object(module,"rows",return_value=[{"signal_key":"pv_power","label_uk":"PV","unit":"kW"}]) as read:
            r=self.client.get("/api/v1/signals")
            self.assertEqual(r.status_code,200)
            self.assertEqual(r.get_json()["signals"][0]["signal_key"],"pv_power")
            sql=read.call_args.args[0]
            self.assertIn("WHERE (SELECT 1 FROM rakurs_samples AS m WHERE m.signal_id=s.id LIMIT 1)=1",sql)
            module.signal_catalog_rows(legacy=True)
            self.assertIn("WHERE EXISTS (SELECT 1 FROM rakurs_samples",read.call_args.args[0])
            self.assertIn("LIMIT 500",sql)
            self.assertNotIn("JOIN rakurs_samples",sql)

    def test_aligned_energy_balance_and_shared_disagreement(self):
        from datetime import timedelta
        lo=datetime(2026,1,1); hi=lo+timedelta(hours=1)
        def reading(v,first=lo,last=hi,status="full"):
            return {"value":Decimal(str(v)),"first_at":first,"last_at":last,"status":status}
        values=dict(zip(module.BALANCE_CHANNELS,[3,4,5,2,1,3,2]))
        channels={k:reading(v) for k,v in values.items()}
        secondary={k:reading(values[k]) for k in module.ENERGY_COUNTERS[1:]}
        secondary["load_energy_total"]=reading(6)
        b={"start":lo,"end":hi,"label":"02:00","local_key":"02:00+0200","channels":channels,"secondary_shared":secondary}
        base={"period":"day","date":"2026-01-01","sources":{},"buckets":[b]}
        result=module.balance_report(base)
        self.assertEqual(result["summary"]["incoming_kwh"],11)
        self.assertEqual(result["summary"]["outgoing_kwh"],9)
        self.assertEqual(result["summary"]["residual_kwh"],2)
        self.assertEqual(result["consumption"]["mean_load_kw"],Decimal(5))
        self.assertEqual(result["consumption"]["peak_interval_load"]["average_kw"],Decimal(5))
        self.assertEqual(result["consumption"]["net_grid_import_kwh"],Decimal(1))
        self.assertEqual(result["consumption"]["pv_to_load_energy_ratio_pct"],Decimal(140))
        self.assertEqual(result["shared_comparison"]["load_energy_total"]["different"],1)
        self.assertEqual(result["buckets"][0]["shared_comparison"]["load_energy_total"]["delta"],1)
        self.assertFalse(result["physical_loss_verified"])
        channels["pv2"]=reading(4,lo+timedelta(minutes=10),hi,"partial")
        self.assertEqual(module.balance_report(base)["state"],"no_matched_intervals")
        for k,v in values.items():channels[k]=reading(v,lo+timedelta(minutes=10),hi,"partial")
        result=module.balance_report(base)
        self.assertEqual(result["summary"]["matched_seconds"],3000)
        self.assertEqual(result["consumption"]["mean_load_kw"],Decimal(6))
        self.assertEqual(result["summary"]["full_buckets"],0)
        self.assertEqual(result["summary"]["residual_kwh"],2)
        channels["pv1"]=reading(3,status="reset")
        self.assertIsNone(module.balance_report(base)["summary"]["residual_kwh"])
        self.assertIsNone(module.balance_report(base)["consumption"]["mean_load_kw"])

    def test_inverter_analytics_exact_frames_and_units(self):
        from datetime import timedelta
        lo=datetime(2026,1,1); hi=lo+timedelta(hours=1); later=lo+timedelta(minutes=1)
        devices=[{"id":1,"slot_no":1,"device_key":"a"},{"id":2,"slot_no":2,"device_key":"b"}]
        samples=[]
        def put(slot,key,value,unit="kW",at=lo):
            samples.append({"device_id":slot,"signal_key":key,"v":value,"unit":unit,"t":at})
        put(1,"pv_power",5);put(2,"pv_power",7)
        put(1,"pv_power",100,at=later)
        put(1,"pv1_power",3);put(1,"pv1_voltage",300,"V");put(1,"pv1_current",10,"A")
        put(1,"pv2_power",2);put(1,"pv2_voltage",200,"V");put(1,"pv2_current",9,"A")
        put(2,"pv1_power",4);put(2,"pv1_voltage",400,"V");put(2,"pv1_current",10,"A",later)
        put(1,"pv1_current",999,"mA",later)
        put(2,"pv2_power",0);put(2,"pv2_voltage",0,"V");put(2,"pv2_current",0,"A")
        put(1,"output_power",-1)
        report=module.inverter_analytics_report(samples,devices,lo,hi)
        self.assertEqual(report["comparisons"]["pv_power"]["slot1"]["mean"],5)
        self.assertEqual(report["comparisons"]["pv_power"]["absolute_difference"]["max"],2)
        self.assertEqual(report["inverters"][0]["pv"]["max"],100)
        self.assertEqual(report["inverters"][0]["pv_minus_mppt_sum_kw"]["mean"],0)
        self.assertEqual(report["inverters"][0]["trackers"][0]["active_absolute_residual_kw"]["max"],0)
        self.assertEqual(report["inverters"][0]["trackers"][1]["active_absolute_residual_kw"]["max"],Decimal("0.2"))
        self.assertEqual(report["inverters"][1]["trackers"][0]["aligned_triplets"],0)
        self.assertEqual(report["inverters"][1]["trackers"][1]["active_triplets"],0)
        self.assertEqual(report["inverters"][0]["ac_output"]["min"],-1)
        self.assertFalse(report["efficiency_verified"])

    def test_inverter_analytics_conflicts_and_half_open_day(self):
        from datetime import timedelta
        lo=datetime(2026,1,1); hi=lo+timedelta(hours=1)
        devices=[{"id":1,"slot_no":1,"device_key":"a"},{"id":2,"slot_no":2,"device_key":"b"}]
        def sample(slot,value,stamp=lo,unit="kW"):
            return {"device_id":slot,"signal_key":"pv_power","v":value,"unit":unit,"t":stamp}
        samples=[sample(1,5),sample(1,5),sample(1,6),sample(1,5),sample(2,7),
                 sample(2,999,hi),sample(2,999,lo-timedelta(seconds=1)),
                 sample(2,-1,lo+timedelta(minutes=1))]
        for sequence in (samples,list(reversed(samples))):
            report=module.inverter_analytics_report(sequence,devices,lo,hi)
            self.assertEqual(report["conflicting_samples"],1)
            self.assertEqual(report["invalid_samples"],1)
            self.assertEqual(report["frame_count"],1)
            self.assertEqual(report["inverters"][0]["pv"]["count"],0)
            self.assertEqual(report["inverters"][1]["pv"]["count"],1)
            self.assertEqual(report["inverters"][1]["pv"]["max"],7)
            self.assertEqual(report["comparisons"]["pv_power"]["slot1"]["count"],0)
        profile={"period":"day","date":"2026-01-01","sources":{},
                 "buckets":[{"start":lo,"end":hi,"label":"02:00","local_key":"02:00+0200","channels":{}}]}
        for sequence in (samples,list(reversed(samples))):
            report=module.anomaly_report(profile,devices,sequence,[])
            self.assertEqual(report["conflicting_samples"],1)
            self.assertEqual(report["invalid_samples"],1)
            self.assertNotIn("pv_pair_difference",report["evaluated"])
            self.assertEqual([e["count"] for e in report["events"] if e["rule"]=="sample_conflict"],[1])

    def test_daily_handler_retries_transient_read_only(self):
        from pymysql.err import OperationalError
        from standalone import daily_report_cache as cache
        calls=[]
        def handler():
            calls.append(module.g._get_current_object())
            if len(calls)==1:
                raise OperationalError(2013,"read timeout")
            return module.jsonify({"state":"available"})
        self.assertEqual(cache.read_daily_handler(module,"/test",handler,{}),{"state":"available"})
        self.assertEqual(len(calls),2)
        self.assertIsNot(calls[0],calls[1])
        with patch.object(parallel_routes,"inverter_analytics",side_effect=ValueError("bad data")) as bad:
            with self.assertRaises(ValueError):
                cache.read_daily_handler(module,"/test",bad,{})
            bad.assert_called_once()

    def test_daily_refresh_keeps_independent_reports_on_exhausted_retry(self):
        from datetime import date
        from pymysql.err import OperationalError
        from standalone import daily_report_cache as cache
        devices=[{"id":1,"slot_no":1,"device_key":"a"},{"id":2,"slot_no":2,"device_key":"b"}]
        prior={"state":"available","report_cache":{"generated_utc":"2026-12-15T10:00:00+00:00"}}
        with patch.object(module,"parallel_registered_devices",return_value=devices), \
             patch.object(parallel_routes,"inverter_analytics",side_effect=OperationalError(2013,"read timeout")) as inv, \
             patch.object(grid_load_routes,"energy_profile",side_effect=lambda:module.jsonify({"state":"available"})) as energy, \
             patch.object(cache,"valid_report",return_value=True), \
             patch.object(cache,"publish_calendar_day",return_value=True), \
             patch.object(cache,"refresh_site_day",return_value=True) as site, \
             patch.object(cache,"read_report",return_value=prior), \
             patch.object(cache,"publish") as publish:
            with self.assertRaisesRegex(RuntimeError,"failed after retry"):
                cache.refresh(Path("unused.json"),[date(2026,1,1)])
            self.assertEqual(inv.call_count,2)
            energy.assert_called_once()
            site.assert_called_once()
            publish.assert_called_once()
            reports=publish.call_args.args[2]["2026-01-01"]
            self.assertEqual(reports["inverter"]["generated_utc"],"2026-12-15T10:00:00+00:00")
            self.assertNotIn("report_cache",reports["inverter"]["report"])
            self.assertEqual(reports["energy"]["report"]["state"],"available")

    def test_inverter_analytics_api_uses_indexed_v74(self):
        devices=[{"id":1,"slot_no":1,"device_key":"a"},{"id":2,"slot_no":2,"device_key":"b"}]
        with patch.object(module,"parallel_registered_devices",return_value=devices),patch.object(module,"analytics_sample_rows",return_value=[]) as read:
            r=self.client.get("/api/v1/parallel/inverter-analytics?date=2026-12-15&alignment=bounded-v1")
            self.assertEqual(r.status_code,200)
            read.assert_called_once()
            self.assertEqual(read.call_args.args[-3:],(False,True,False))

    def test_inverter_analytics_date_and_sample_limit(self):
        with patch.object(module,"parallel_registered_devices",return_value=[{"id":1,"slot_no":1,"device_key":"a"}]),patch.object(module,"INVERTER_ANALYTICS_LIMIT",1):
            self.data_rows=lambda sql,params: [{"t":datetime(2026,1,1)}]*2 if "m.device_id=%s" in sql and "rakurs_samples m" in sql else []
            self.assertEqual(self.client.get("/api/v1/parallel/inverter-analytics?date=2026-01-01").get_json()["state"],"sample_limit")
            self.assertEqual(self.client.get("/api/v1/parallel/inverter-analytics?date=bad").status_code,400)

    def test_pv_comparison_exact_full_coverage(self):
        from datetime import timedelta,timezone
        from standalone.solar_resource import optimization_parameters
        lo=datetime(2026,1,1); hi=lo+timedelta(hours=1)
        buckets=[(lo,hi,"02:00","02:00+0200"),(hi,hi+timedelta(hours=1),"03:00","03:00+0200")]
        devices=[{"id":1,"slot_no":1},{"id":2,"slot_no":2}]
        def counter(v,start=lo,end=hi):
            return {"unit":"kWh","n":2,"valid_n":2,"opening":Decimal(10),"closing":Decimal(10+v),"first_at":start,"last_at":end,"decreases":0}
        counters={(1,0):counter(2),(2,0):counter(3),(1,1):counter(0,hi,hi+timedelta(hours=1))}
        t=int(lo.replace(tzinfo=timezone.utc).timestamp())
        params=optimization_parameters({"kwp2":"10"})
        potential={t:{1:{"poa_wh_m2":500,"specific_kwh_kwp":.4,"scenario_kwh":None},2:{"poa_wh_m2":500,"specific_kwh_kwp":.4,"scenario_kwh":4}}}
        r=module.pv_resource_comparison(buckets,devices,counters,potential,params)
        self.assertEqual(r["expected_hours"],2)
        self.assertEqual(r["arrays"][0]["matched"]["archive_kwh"],2)
        self.assertIsNone(r["arrays"][0]["matched"]["scenario_kwh"])
        self.assertEqual(r["arrays"][1]["common"]["archive_to_scenario_pct"],75)
        self.assertEqual(r["arrays"][1]["common"]["difference_kwh"],-1)
        self.assertEqual(r["buckets"][1]["arrays"][0]["state"],"resource_incomplete")
        self.assertIsNone(r["buckets"][1]["arrays"][0]["archive_kwh"])
        counters[(2,0)]=counter(3,lo+timedelta(minutes=1),hi)
        r=module.pv_resource_comparison(buckets,devices,counters,potential,params)
        self.assertEqual(r["arrays"][0]["common"]["hours"],0)
        self.assertEqual(r["arrays"][0]["matched"]["hours"],1)
        # Counter-only coverage survives missing CAMS and excludes future
        # measurements even when a counter row happens to be present.
        counters[(2,0)]=counter(3)
        counters[(2,1)]=counter(1,hi,hi+timedelta(hours=1))
        r=module.pv_resource_comparison(buckets,devices,counters,{},params,cutoff=hi)
        self.assertEqual((r["completed_hours"],r["ongoing_interval_hours"],r["future_interval_hours"]),(1,0,1))
        self.assertEqual(r["arrays"][1]["counter_only"]["archive_kwh"],Decimal(3))
        self.assertEqual(r["arrays"][1]["common_counter_only"]["archive_specific_kwh_kwp"],Decimal("0.3"))
        self.assertEqual(r["arrays"][0]["common_counter_only"]["hours"],1)
        self.assertIsNone(r["arrays"][0]["common_counter_only"]["archive_specific_kwh_kwp"])
        self.assertIsNone(r["arrays"][1]["matched"]["archive_kwh"])
        self.assertEqual(r["buckets"][1]["calendar_state"],"future")
        self.assertIsNone(r["buckets"][1]["counter_archive_kwh"]["2"])
        r=module.pv_resource_comparison(buckets,devices,counters,potential,params,cutoff=hi+timedelta(minutes=30))
        self.assertEqual((r["completed_hours"],r["ongoing_interval_hours"],r["future_interval_hours"]),(1,1,0))
        self.assertEqual(r["arrays"][1]["common"]["completed_coverage_pct"],100)
        self.assertEqual(r["buckets"][1]["calendar_state"],"ongoing")
        r=module.pv_resource_comparison(buckets,devices,counters,potential,params,cutoff=lo-timedelta(seconds=1))
        self.assertEqual(r["completed_hours"],0)
        self.assertIsNone(r["arrays"][1]["counter_only"]["archive_kwh"])
        self.assertIsNone(r["arrays"][1]["counter_only"]["completed_coverage_pct"])

    def test_pv_comparison_api_no_network(self):
        with patch("standalone.solar_resource.hourly_potential",return_value={}) as model,patch.object(module,"parallel_registered_devices",return_value=[]):
            r=self.client.get("/api/v1/weather/pv-comparison?date=2026-01-01&period=day")
            self.assertEqual(r.status_code,200)
            self.assertEqual(r.get_json()["state"],"no_matched_intervals")
            self.assertEqual(r.get_json()["expected_hours"],24)
            model.assert_called_once()
            self.assertEqual(self.client.get("/api/v1/weather/pv-comparison?date=bad").status_code,400)

    def test_battery_analytics_matched_energy_and_sample_statistics(self):
        from datetime import timedelta
        lo=datetime(2026,1,1); hi=lo+timedelta(hours=1); end=hi+timedelta(hours=1)
        buckets=[(lo,hi,"02:00","02:00+0200"),(hi,end,"03:00","03:00+0200")]
        def row(value,a=lo,b=hi):
            return {"unit":"kWh","n":2,"valid_n":2,"opening":Decimal(10),"closing":Decimal(10+value),"first_at":a,"last_at":b,"decreases":0}
        counters={(0,"battery_charge_total"):row(4),(0,"battery_discharge_total"):row(2),
                  (1,"battery_charge_total"):row(1,hi,end),(1,"battery_discharge_total"):row(0,hi+timedelta(minutes=1),end)}
        samples={(0,"battery_soc"):{"n":3,"valid_n":2,"total":Decimal(100),"minimum":Decimal(40),"maximum":Decimal(60)},
                 (1,"battery_soc"):{"n":1,"valid_n":1,"total":Decimal(80),"minimum":Decimal(80),"maximum":Decimal(80)}}
        r=module.battery_analytics_report(buckets,counters,samples,Decimal(10),"primary")
        s=r["summary"]
        self.assertEqual(s["charge_kwh"],4)
        self.assertEqual(s["discharge_kwh"],2)
        self.assertEqual(s["throughput_kwh"],6)
        self.assertEqual(r["operation"]["interval_counts"],{"charge_only":0,"discharge_only":0,"both":1,"idle":0})
        self.assertEqual(r["operation"]["excluded"],{"missing_or_invalid":0,"unaligned":1})
        self.assertEqual(r["operation"]["mean_charge_kw"],4)
        self.assertEqual(r["operation"]["mean_discharge_kw"],2)
        self.assertEqual(s["equivalent_full_cycles"],Decimal(".3"))
        self.assertEqual(s["coverage_pct"],50)
        self.assertEqual(s["statistics"]["battery_soc"]["mean"],60)
        self.assertEqual(s["statistics"]["battery_soc"]["invalid_samples"],1)
        self.assertEqual(r["buckets"][1]["state"],"unaligned")
        self.assertIsNone(module.battery_analytics_report(buckets,counters,samples)["summary"]["equivalent_full_cycles"])
        counters[(0,"battery_charge_total")]["decreases"]=1
        self.assertIsNone(module.battery_analytics_report(buckets,counters,samples)["summary"]["throughput_kwh"])
        self.assertIsNone(module.battery_analytics_report(buckets,counters,samples)["operation"]["mean_charge_kw"])

    def test_anomaly_screening_grouped_exact_frames(self):
        from datetime import timedelta
        lo=datetime(2026,1,1);hi=lo+timedelta(hours=1)
        devices=[{"id":1,"slot_no":1,"device_key":"a"},{"id":2,"slot_no":2,"device_key":"b"}]
        def reading(v):
            return {"status":"full","first_at":lo,"last_at":hi,"value":Decimal(str(v))}
        channels={k:reading(v) for k,v in zip(module.BALANCE_CHANNELS,[5,1,8,0,0,0,0])}
        secondary={k:reading(0) for k in module.ENERGY_COUNTERS[1:]}
        secondary["load_energy_total"]=reading(7)
        profile={"period":"day","date":"2026-01-01","sources":{},"buckets":[{"start":lo,"end":hi,"label":"02:00","local_key":"02:00+0200","channels":channels,"secondary_shared":secondary}]}
        samples=[]
        def put(slot,key,value,unit="kW",at=lo):
            samples.append({"device_id":slot,"signal_key":key,"v":value,"unit":unit,"t":at})
        for stamp,p in [(lo,5),(lo+timedelta(minutes=1),6)]:
            put(1,"pv1_power",p,at=stamp);put(1,"pv1_voltage",300,"V",stamp);put(1,"pv1_current",10,"A",stamp)
        put(1,"pv_power",5);put(2,"pv_power",0)
        put(1,"battery_soc",60,"%");put(2,"battery_soc",40,"%")
        put(2,"battery_soc",120,"%",lo+timedelta(minutes=1))
        put(1,"pv2_power",7,at=lo+timedelta(minutes=2))
        put(1,"pv2_voltage",300,"V",lo+timedelta(minutes=3))
        put(1,"pv2_current",10,"A",lo+timedelta(minutes=3))
        r=module.anomaly_report(profile,devices,samples,[{"start":lo,"load_kwh":2}])
        events={e["rule"]:e for e in r["events"]}
        self.assertEqual(events["mppt_power_residual"]["count"],2)
        self.assertEqual(events["mppt_power_residual"]["value"],3)
        self.assertEqual(events["mppt_power_residual"]["peak_at"],lo+timedelta(minutes=1))
        self.assertEqual(events["soc_pair_difference"]["value"],-20)
        self.assertEqual(events["sample_invalid"]["count"],1)
        self.assertIn("balance_residual",events)
        self.assertIn("shared_counter_difference",events)
        self.assertIn("load_above_history",events)
        self.assertNotIn("pv_sum_residual",events)
        self.assertEqual(r["evaluated"]["mppt_power_residual"],2)
        self.assertFalse(r["physical_fault_verified"])
        r=module.anomaly_report(profile,devices,None,[])
        self.assertEqual(r["sample_state"],"sample_limit")
        self.assertNotIn("mppt_power_residual",r["evaluated"])

        topology={"state":"configured","orientation_state":"provisional",
            "trackers":[{"slot":slot,"mppt":n,"strings":int((slot,n)!=(1,1))}
                        for slot in (1,2) for n in (1,2)],
            "inverters":[{"slot":1,"kwp":20},{"slot":2,"kwp":5}],
            "planes":[{"plane":1,"azimuth":220,"tilt":60,"kwp":20},
                      {"plane":2,"azimuth":130,"tilt":95,"kwp":5}]}
        observation={"state":"partial","devices":[{"slot_no":1,"state":"raw_only"}]}
        # Cutoff falls inside the first hour; future invalid data must not
        # inflate checks, and counter comparisons require a closed hour.
        put(2,"battery_soc",150,"%",lo+timedelta(minutes=45))
        ctx=module.anomaly_diagnostic_context(topology,observation,lo+timedelta(minutes=30))
        r=module.anomaly_report(profile,devices,samples,[],aligned=True,context=ctx)
        self.assertEqual((r["calendar_hours"],r["completed_hours"],r["ongoing_hours"],r["future_hours"]),(1,0,1,0))
        self.assertEqual(r["completed_full_balance_hours"],0)
        self.assertEqual(r["invalid_samples"],1)
        self.assertNotIn("balance_residual",r["evaluated"])
        self.assertNotIn("mppt_power_residual",r["evaluated"])
        self.assertNotIn("pv_pair_difference",r["evaluated"])
        self.assertEqual(r["pv_context"]["normalized_pairs"],1)
        self.assertEqual(r["pv_context"]["mean_kw_per_kwp"],{"1":Decimal(".25"),"2":Decimal(0)})
        self.assertEqual(r["telemetry"],observation)
        self.assertFalse(r["physical_fault_verified"])
        topology["trackers"][0]["strings"]=1
        ctx=module.anomaly_diagnostic_context(topology,observation,hi)
        r=module.anomaly_report(profile,devices,samples,[],aligned=True,context=ctx)
        self.assertEqual(r["evaluated"]["mppt_power_residual"],2)
        self.assertEqual(r["completed_hours"],1)
        self.assertEqual(r["completed_full_balance_hours"],1)
        ctx=module.anomaly_diagnostic_context({},observation,lo-timedelta(seconds=1))
        r=module.anomaly_report(profile,devices,samples,[],aligned=True,context=ctx)
        self.assertEqual((r["completed_hours"],r["ongoing_hours"],r["future_hours"]),(0,0,1))
        self.assertEqual(r["evaluated"],{})
        self.assertFalse(r["pv_context"]["configured"])

    def test_anomaly_api_validation_and_read_only_limit(self):
        empty={"period":"day","date":"2026-01-01","sources":{},"buckets":[]}
        with patch.object(module,"parallel_registered_devices",return_value=[]),patch.object(module,"build_energy_profile",return_value=empty),patch.object(module,"anomaly_sample_rows",return_value=[{},{}]),patch.object(module,"INVERTER_ANALYTICS_LIMIT",1),patch.object(module,"night_history_profile",return_value=[]):
            r=self.client.get("/api/v1/parallel/anomalies?date=2026-01-01")
            self.assertEqual(r.status_code,200)
            self.assertEqual(r.get_json()["sample_state"],"sample_limit")
            self.assertEqual(r.get_json()["state"],"no_data")
            self.assertEqual(self.client.get("/api/v1/parallel/anomalies?date=2026-01-01&period=year").status_code,400)

    def test_energy_heatmap_zero_partial_reset_and_dst(self):
        from datetime import datetime,timedelta
        day=datetime(2026,10,25)
        buckets=module.profile_bounds(day,"day")
        self.assertEqual(len(buckets),25)
        devices=[{"id":1,"slot_no":1,"device_key":"a"},{"id":2,"slot_no":2,"device_key":"b"}]
        def counter(i,value,partial=False,reset=0):
            lo,hi,*_=buckets[i]
            return {"unit":"kWh","n":2,"valid_n":2,"opening":Decimal(10),"closing":Decimal(10+value),
                    "first_at":lo+timedelta(minutes=1) if partial else lo,"last_at":hi,"decreases":reset}
        found={(1,"pv_energy_total",0):counter(0,0),(2,"pv_energy_total",0):counter(0,0),
               (1,"pv_energy_total",1):counter(1,2,True),(2,"pv_energy_total",1):counter(1,1,True),
               (1,"pv_energy_total",2):counter(2,2,True),(2,"pv_energy_total",2):counter(2,1),
               (1,"pv_energy_total",3):counter(3,2,reset=1),(2,"pv_energy_total",3):counter(3,1),
               (1,"pv_energy_total",4):counter(4,3),(2,"pv_energy_total",4):counter(4,4)}
        r=module.energy_heatmap_report(buckets,"pv",devices,found)
        for compact in (False,True):
            self.assertEqual(module.energy_heatmap_report(buckets,"pv",devices,found,compact=compact),
                             module.energy_heatmap_report(buckets,"pv",devices,found,compact=compact,legacy=True))
        self.assertEqual([c["state"] for c in r["cells"][:6]],["full","partial","unaligned","reset","full","missing"])
        self.assertEqual(r["cells"][0]["value"],0)
        self.assertEqual(r["cells"][1]["value"],3)
        self.assertEqual(r["summary"]["full_total_kwh"],7)
        self.assertEqual(r["summary"]["full_hours"],2)
        self.assertEqual(r["summary"]["partial_hours"],1)
        self.assertEqual(sum(c["fold"] for c in r["cells"]),1)
        self.assertEqual(len({(c["hour"],c["fold"]) for c in r["cells"]}),25)

    def test_compact_heatmap_preserves_readings_and_dst(self):
        import json
        from datetime import timedelta
        buckets=module.profile_bounds(datetime(2026,10,25),"day")
        devices=[{"id":1,"slot_no":1,"device_key":"a"},{"id":2,"slot_no":2,"device_key":"b"}]
        lo,hi,*_=buckets[0]
        raw={"unit":"kWh","n":2,"valid_n":2,"opening":Decimal(10),"closing":Decimal(10),
             "first_at":lo,"last_at":hi,"decreases":0,"max_gap_us":3600000000}
        full=module.serialize(module.energy_heatmap_report(buckets,"pv",devices,
             {(1,"pv_energy_total",0):raw,(2,"pv_energy_total",0):raw}))
        compact=module.serialize(module.compact_heatmap_report(module.energy_heatmap_report(buckets,"pv",devices,
             {(1,"pv_energy_total",0):raw,(2,"pv_energy_total",0):raw})))
        for i,(cell,row) in enumerate(zip(full["cells"],compact["cells"])):
            self.assertEqual([cell[k] for k in ("day","hour","fold","offset","state","value")],row[:6])
            self.assertEqual(cell["start"],module.serialize(buckets[i][0]))
            for reading,member,encoded in zip(cell["readings"],compact["members"],row[6]):
                restored={**member,"status":encoded[0],"value":encoded[1]}
                if len(encoded)==6:restored.update(zip(("first_at","last_at","samples","max_gap_seconds"),encoded[2:]))
                self.assertEqual(restored,reading)
        self.assertEqual(full["summary"],compact["summary"])
        direct=module.serialize(module.energy_heatmap_report(buckets,"pv",devices,
             {(1,"pv_energy_total",0):raw,(2,"pv_energy_total",0):raw},compact=True))
        self.assertEqual(direct,compact)
        self.assertLess(len(json.dumps(compact)),len(json.dumps(full))*.5)
        self.assertEqual(sum(row[2] for row in compact["cells"]),1)

    def test_energy_heatmap_api_bounded_and_primary_only(self):
        devices=[{"id":1,"slot_no":1,"device_key":"a"},{"id":2,"slot_no":2,"device_key":"b"}]
        with patch.object(module,"parallel_registered_devices",return_value=devices),patch.object(module,"heatmap_range_rows",return_value=[]) as batch:
            r=self.client.get("/api/v1/energy/heatmap?month=2026-03&metric=load")
            self.assertEqual(r.status_code,200)
            self.assertEqual(r.get_json()["summary"]["expected_hours"],743)
            batch.assert_called_once()
            self.assertEqual(batch.call_args.args[0],[(1,["load_energy_total"])])
            self.assertEqual(len(batch.call_args.args[1]),743)
            self.assertIn("counters;dur=",r.headers["Server-Timing"])
            self.assertIn("encoding;dur=",r.headers["Server-Timing"])
            batch.reset_mock()
            r=self.client.get("/api/v1/energy/heatmap?month=2026-10&metric=pv")
            self.assertEqual(r.status_code,200)
            self.assertEqual(r.get_json()["summary"]["expected_hours"],745)
            batch.assert_called_once()
            self.assertEqual(batch.call_args.args[0],[(1,["pv_energy_total"]),(2,["pv_energy_total"])])
            self.assertEqual(len(batch.call_args.args[1]),745)
            self.assertEqual(self.client.get("/api/v1/energy/heatmap?month=2026-03&metric=bad").status_code,400)
            compact=self.client.get("/api/v1/energy/heatmap?month=2026-10&metric=pv&format=compact-v1")
            self.assertEqual(compact.status_code,200)
            self.assertEqual(compact.get_json()["format"],"compact-v1")
            self.assertEqual(len(compact.get_json()["cells"]),745)
            self.assertLess(len(compact.data),len(r.data)*.5)
            self.assertEqual(self.client.get("/api/v1/energy/heatmap?month=2026-03&format=bad").status_code,400)

    def test_v71_compact_chart_payload_lossless_and_opt_in(self):
        import json
        from datetime import timedelta
        start=datetime(2026,10,25)
        points=[{"observed_at_utc":module.serialize(start+timedelta(microseconds=i)),
                 "value_decimal":"0.000000000" if i%2 else None,
                 "raw_value":"raw" if i%2 else None,"quality":"measured","unit":"kW","bucket_id":0}
                for i in range(240)]
        report={"resolution":"extrema","points":points,"sample_count":240,"truncated":False}
        packed=module.compact_chart_points(report)
        self.assertEqual([dict(zip(packed["columns"],row)) for row in packed["points"]],points)
        self.assertEqual(packed["point_format"],"compact-v1")
        self.assertLess(len(json.dumps(packed)),len(json.dumps(report))*.55)
        with patch.object(module,"chart_points",return_value=report):
            with module.app.test_request_context("/api/v1/history/range?resolution=auto"):
                self.assertEqual(module.chart_payload(1,"pv_power",start,start),report)
            with module.app.test_request_context("/api/v1/history/range?resolution=auto&format=compact-v1"):
                self.assertEqual(module.chart_payload(1,"pv_power",start,start),packed)
        raw={"resolution":"raw","points":[{k:v for k,v in points[0].items() if k!="bucket_id"}]}
        self.assertEqual(dict(zip(module.compact_chart_points(raw)["columns"],module.compact_chart_points(raw)["points"][0])),raw["points"][0])
        self.assertEqual(module.compact_chart_points({"resolution":"raw","points":[]})["points"],[])
        with self.assertRaises(ValueError):
            module.compact_chart_points({"resolution":"raw","points":[{"unknown":1}]})

    def test_v72_heatmap_direct_json_equivalence(self):
        from datetime import timedelta
        buckets=module.heatmap_month_bounds("2026-10")
        lo,hi,*_=buckets[0]
        row={"unit":"kWh","n":2,"valid_n":2,"opening":Decimal("10.000000001"),
             "closing":Decimal("12.000000002"),"first_at":lo,"last_at":hi,"decreases":0,"max_gap_us":3600000000}
        found={(1,"pv_energy_total",0):row,(2,"pv_energy_total",0):row,
               (1,"pv_energy_total",1):{**row,"decreases":1},
               (2,"pv_energy_total",2):{**row,"valid_n":1}}
        devices=[{"id":1,"slot_no":1,"device_key":"a"},{"id":2,"slot_no":2,"device_key":"b"}]
        with module.app.test_request_context():
            for compact in (False,True):
                report=module.energy_heatmap_report(buckets,"pv",devices,found,compact=compact)
                legacy=module.jsonify(module.serialize(report))
                direct=module.exact_heatmap_json(report)
                self.assertEqual(legacy.data,direct.data)
                self.assertEqual(legacy.mimetype,direct.mimetype)
            self.assertIs(module.heatmap_calendar_labels(buckets),module.heatmap_calendar_labels(buckets))
            self.assertEqual(sum(x[2] for x in module.heatmap_calendar_labels(buckets)),1)

    def test_v74_sparse_heatmap_all_metrics(self):
        buckets=module.heatmap_month_bounds("2026-10")
        lo,hi,*_=buckets[0]
        row={"unit":"kWh","n":2,"valid_n":2,"opening":Decimal("0.0"),"closing":Decimal("0.0"),
             "first_at":lo,"last_at":hi,"decreases":0,"max_gap_us":3600000000}
        devices=[{"id":1,"slot_no":1,"device_key":"a"},{"id":2,"slot_no":2,"device_key":"b"}]
        for metric,members in module.HEATMAP_METRICS.items():
            for found in ({},{(slot,key,0):row for slot,key in members},
                          {(members[0][0],members[0][1],0):{**row,"decreases":1}}):
                for compact in (False,True):
                    with self.subTest(metric=metric,compact=compact,found=len(found)):
                        self.assertEqual(module.energy_heatmap_report(buckets,metric,devices,found,compact=compact),
                                         module.energy_heatmap_report(buckets,metric,devices,found,compact=compact,legacy=True))

    def test_v72_anomaly_counter_ranges_and_causal_fallback(self):
        from datetime import date
        day=datetime(2026,10,25)
        today=date(2026,10,26)
        buckets=module.profile_bounds(day,"day")
        devices=[{"id":7,"slot_no":1,"device_key":"a"},{"id":8,"slot_no":2,"device_key":"b"}]
        history=module.night_history_bounds(day,today)
        offset=len(history)
        with patch.object(module,"hourly_counter_segment_rows",return_value=[]) as combined:
            report,baseline=module.anomaly_counter_inputs(day,buckets,devices,today)
            combined.assert_called_once()
            segments,windows=combined.call_args.args
            self.assertEqual(segments[0],(7,["load_energy_total"],0))
            self.assertEqual(segments[1][2],offset)
            self.assertNotIn("load_energy_total",segments[1][1])
            self.assertEqual(segments[2],(8,list(module.ENERGY_COUNTERS),offset))
            self.assertEqual(len(windows),offset+25)
            self.assertTrue(all(x["load_kwh"] is None for x in baseline))
            self.assertEqual(len(report["buckets"]),25)
            with patch.object(module,"hourly_counter_batch_rows",return_value=[]),patch.object(module,"hourly_counter_rows",return_value=[]):
                self.assertEqual((report,baseline),module.anomaly_counter_inputs(day,buckets,devices,today,legacy=True))
                combined.reset_mock()
                future=datetime(2026,10,27)
                module.anomaly_counter_inputs(future,module.profile_bounds(future,"day"),devices,today)
                combined.assert_not_called()
        with patch.object(module,"rows",return_value=[]) as read:
            module.hourly_counter_segment_rows([(7,["load_energy_total"],0),(7,["pv_energy_total"],offset)],history+buckets)
            sql,args=read.call_args.args
            self.assertEqual(args[2],history[0][0])
            self.assertEqual(args[7],buckets[0][0])
            self.assertIn("UNION ALL",sql)
            with self.assertRaises(ValueError):
                module.hourly_counter_segment_rows([(7,["pv_energy_total"],0),(7,["pv_energy_total"],offset)],history+buckets)

    def test_v71_range_predecessor_and_sample_bounds(self):
        from pymysql.connections import Connection
        conn=Connection(defer_connect=True,charset="utf8mb4")
        conn.server_status=0
        cursor=conn.cursor()
        buckets=module.profile_bounds(datetime(2026,10,25),"day")
        lo,hi=buckets[0][0],buckets[-1][1]
        with patch.object(module,"rows",return_value=[]) as read:
            module.heatmap_range_rows([(7,["pv_energy_total"]),(8,["pv_energy_total"])],buckets)
            sql,args=read.call_args.args
            rendered=cursor.mogrify(sql,args)
            self.assertIn("PARTITION BY device_id,sid ORDER BY t",rendered)
            self.assertIn("prev_us>=bucket*3600000000 AND prev>v",rendered)
            self.assertIn("THEN us-prev_us END",rendered)
            # Scheduled boundary reads within 30 s after the hour close it too.
            self.assertIn("us>=3600000000 AND MOD(us,3600000000)<30000000",rendered)
            ext=hi+module.timedelta(microseconds=29999999)
            self.assertEqual(args,(lo,7,lo,ext,"pv_energy_total",lo,8,lo,ext,"pv_energy_total",25*3600000000))
            read.reset_mock()
            devices=[{"id":7},{"id":8}]
            module.analytics_sample_rows(devices,["pv_power"],lo,hi,v74=True)
            sql,args=read.call_args.args
            rendered=cursor.mogrify(sql,args)
            self.assertIn("m.device_id=7",rendered)
            self.assertIn("m.device_id=8",rendered)
            self.assertNotIn("ORDER BY",rendered)
            self.assertEqual(module.INVERTER_ANALYTICS_LIMIT,200000)
            self.assertEqual(rendered.count("LIMIT 200001"),3)
            self.assertEqual(args,(7,lo,hi,"pv_power",200001,8,lo,hi,"pv_power",200001,200001))
        with patch.object(module,"rows",return_value=[{"t":hi},{"t":lo}]):
            self.assertEqual(module.analytics_sample_rows(devices,["pv_power"],lo,hi),[{"t":lo},{"t":hi}])

    def test_v121_packed_analytics_is_lossless(self):
        lo=datetime(2026,12,7)
        hi=lo+timedelta(days=1)
        devices=[{"id":1,"slot_no":1,"device_key":"a"},{"id":2,"slot_no":2,"device_key":"b"}]
        stamp=lo+timedelta(microseconds=123456)
        other=stamp+timedelta(microseconds=1)
        payload=[
            {"device_id":1,"signal_key":"pv_power","unit":"kW","sample_count":2,
             "samples_json":json.dumps([[other.isoformat(" "),None],[stamp.isoformat(" "),"1.234567890"]])},
            {"device_id":2,"signal_key":"pv_power","unit":"kW","sample_count":1,
             "samples_json":json.dumps([[other.isoformat(" "),"2.000000000"]])}]
        expected=[{"device_id":1,"signal_key":"pv_power","unit":"kW","t":stamp,"v":Decimal("1.234567890")},
                  {"device_id":1,"signal_key":"pv_power","unit":"kW","t":other,"v":None},
                  {"device_id":2,"signal_key":"pv_power","unit":"kW","t":other,"v":Decimal("2.000000000")}]
        with patch.object(module,"rows",return_value=payload) as read:
            result=module.analytics_sample_rows(devices,["pv_power"],lo,hi,packed=True)
            self.assertEqual(result,expected)
            self.assertEqual(str(result[0]["v"]),"1.234567890")
            sql,args=read.call_args.args
            self.assertIn("CAST(v AS CHAR)",sql)
            self.assertIn("CASE WHEN m.quality='good' THEN m.value_decimal ELSE NULL END",sql)
            self.assertIn("LIMIT %s) AS bounded GROUP BY",sql)
            self.assertEqual(args,(1,2,"pv_power",lo,hi,module.INVERTER_ANALYTICS_LIMIT+1))
        r=module.inverter_analytics_report(result,devices,lo,hi,aligned=True)
        self.assertEqual(r["invalid_samples"],1)
        self.assertEqual(r["aligned_comparisons"]["pv_power"]["matched_pairs"],1)
        self.assertEqual(r["aligned_comparisons"]["pv_power"]["absolute_difference"]["max"],Decimal("0.765432110"))
        with patch.object(module,"rows",return_value=[dict(payload[0],sample_count=3)]):
            with self.assertRaises(ValueError):
                module.analytics_sample_rows(devices,["pv_power"],lo,hi,packed=True)
        with patch.object(module,"INVERTER_ANALYTICS_LIMIT",1),patch.object(module,"rows",return_value=payload):
            self.assertEqual(len(module.analytics_sample_rows(devices,["pv_power"],lo,hi,packed=True)),2)

    def test_v75_analytics_single_bounded_query(self):
        lo=datetime(2026,10,25)
        hi=lo+timedelta(days=1)
        devices=[{"id":7},{"id":8}]
        with patch.object(module,"rows",return_value=[{"t":hi},{"t":lo}]) as read:
            self.assertEqual(module.analytics_sample_rows(devices,["pv_power","battery_soc"],lo,hi),[{"t":lo},{"t":hi}])
            read.assert_called_once()
            sql,args=read.call_args.args
            self.assertIn("m.device_id IN (%s,%s)",sql)
            self.assertIn("s.signal_key IN (%s,%s)",sql)
            self.assertIn("m.observed_at_utc>=%s AND m.observed_at_utc<%s",sql)
            self.assertNotIn("UNION",sql)
            self.assertNotIn("ORDER BY",sql)
            self.assertEqual(sql.count("LIMIT"),1)
            self.assertEqual(args,(7,8,"pv_power","battery_soc",lo,hi,module.INVERTER_ANALYTICS_LIMIT+1))
        with patch.object(module,"rows",return_value=[]) as read:
            self.assertEqual(module.analytics_sample_rows([],["pv_power"],lo,hi),[])
            self.assertEqual(module.analytics_sample_rows(devices,[],lo,hi),[])
            with self.assertRaises(ValueError):
                module.analytics_sample_rows([{"id":7},{"id":7}],["pv_power"],lo,hi)
            with self.assertRaises(ValueError):
                module.analytics_sample_rows(devices+[{"id":9}],["pv_power"],lo,hi)
            read.assert_not_called()
            module.analytics_sample_rows(devices[:1],["pv_power"],lo,hi)
            self.assertEqual(read.call_args.args[1],(7,"pv_power",lo,hi,module.INVERTER_ANALYTICS_LIMIT+1))
        # Over-limit data is deliberately not sorted or interpreted as a report.
        with patch.object(module,"INVERTER_ANALYTICS_LIMIT",2),patch.object(module,"rows",return_value=[{"t":hi},{"t":lo},{"t":lo}]):
            self.assertEqual(module.analytics_sample_rows(devices,["pv_power"],lo,hi),[{"t":hi},{"t":lo},{"t":lo}])
        with patch.object(module,"INVERTER_ANALYTICS_LIMIT",2),patch.object(module,"rows",return_value=[{"t":hi},{"t":lo}]):
            self.assertEqual(module.analytics_sample_rows(devices,["pv_power"],lo,hi),[{"t":lo},{"t":hi}])

    def test_v70_batched_hourly_and_battery_sql(self):
        from pymysql.connections import Connection
        conn=Connection(defer_connect=True,charset="utf8mb4")
        conn.server_status=0
        cursor=conn.cursor()
        buckets=module.profile_bounds(datetime(2026,10,25),"day")
        with patch.object(module,"rows",return_value=[]) as read:
            module.hourly_counter_batch_rows([(7,["pv_energy_total","load_energy_total"]),(8,["pv_energy_total"])],buckets)
            sql,args=read.call_args.args
            rendered=cursor.mogrify(sql,args)
            self.assertIn("m.device_id=7",rendered)
            self.assertIn("m.device_id=8",rendered)
            self.assertIn("PARTITION BY bucket,device_id,sid",rendered)
            self.assertIn("GROUP BY device_id,bucket,signal_key,unit",rendered)
            self.assertEqual(args,(buckets[0][0],7,buckets[0][0],buckets[-1][1],"pv_energy_total","load_energy_total",
                                   buckets[0][0],8,buckets[0][0],buckets[-1][1],"pv_energy_total",25*3600000000))
            with self.assertRaises(ValueError):
                module.hourly_counter_batch_rows([(7,["x"]),(7,["y"])],buckets)
            read.reset_mock()
            module.hourly_battery_sample_rows(7,buckets)
            sql,args=read.call_args.args
            rendered=cursor.mogrify(sql,args)
            self.assertIn("s.unit='%' AND",rendered)
            self.assertIn("m.observed_at_utc<",rendered)
            self.assertIn("DIV 3600000000",rendered)
            self.assertEqual(args,(buckets[0][0],"%",7,buckets[0][0],buckets[-1][1],*module.BATTERY_STATS))

    def test_v70_calendar_cache_preserves_dst_and_no_data(self):
        for month,count in (("2026-03",743),("2026-10",745),("2024-02",696)):
            buckets=module.heatmap_month_bounds(month)
            self.assertEqual(len(buckets),count)
            self.assertIs(buckets,module.heatmap_month_bounds(month))
            self.assertEqual(module.energy_heatmap_report(buckets,"pv",[],{},compact=True),
                             module.compact_heatmap_report(module.energy_heatmap_report(buckets,"pv",[],{})))

    def test_v70_profile_batches_registered_slots_only(self):
        devices=[{"id":7,"slot_no":1,"device_key":"a"},{"id":8,"slot_no":2,"device_key":"b"}]
        with patch.object(module,"parallel_registered_devices",return_value=devices),patch.object(module,"hourly_counter_batch_rows",return_value=[]) as batch,patch.object(module,"profile_counter_rows",return_value=[]) as legacy:
            profile=module.build_energy_profile(datetime(2026,10,25),"day",compare_shared=True)
            batch.assert_called_once()
            self.assertEqual(batch.call_args.args[0],[(7,list(module.ENERGY_COUNTERS)),(8,list(module.ENERGY_COUNTERS))])
            self.assertEqual(len(profile["buckets"]),25)
            legacy.assert_not_called()
            with patch.object(module,"calendar_counter_batch_rows",return_value=[]) as month:
                module.build_energy_profile(datetime(2026,10,25),"month")
                month.assert_called_once()
                self.assertEqual(month.call_args.args[0],[(7,list(module.ENERGY_COUNTERS)),(8,["pv_energy_total"])])
                self.assertEqual(len(month.call_args.args[1]),31)
                legacy.assert_not_called()
                module.build_energy_profile(datetime(2026,10,25),"month",legacy_calendar=True)
                module.build_energy_profile(datetime(2026,10,25),"month",compare_shared=True)
                module.build_energy_profile(datetime(2026,10,25),"year")
                module.build_energy_profile(datetime(2026,10,25),"month",devices=devices[:1])
                self.assertEqual(legacy.call_count,7)
                month.assert_called_once()

    def test_v76_calendar_batch_sql_and_bounds(self):
        buckets=module.profile_bounds(datetime(2026,10,25),"month")
        self.assertIn(25*3600,[(hi-lo).total_seconds() for lo,hi,*_ in buckets])
        with patch.object(module,"rows",return_value=[]) as read:
            module.calendar_counter_batch_rows([(7,["pv_energy_total"]),(8,["pv_energy_total"])],buckets)
            read.assert_called_once()
            sql,params=read.call_args.args
            self.assertIn("PARTITION BY device_id,sid ORDER BY t",sql)
            self.assertIn("prev_at>=b.lo",sql)
            self.assertIn("t BETWEEN b.lo AND b.hi",sql)
            self.assertEqual(params[-8:],(7,buckets[0][0],buckets[-1][1],"pv_energy_total",8,buckets[0][0],buckets[-1][1],"pv_energy_total"))
            read.reset_mock()
            self.assertEqual(module.calendar_counter_batch_rows([],buckets),[])
            self.assertEqual(module.calendar_counter_batch_rows([(7,[])],buckets),[])
            with self.assertRaises(ValueError):
                module.calendar_counter_batch_rows([(7,["pv_energy_total"]),(7,["pv_energy_total"])],buckets)
            with self.assertRaises(ValueError):
                module.calendar_counter_batch_rows([(7,["pv_energy_total"])],[buckets[0],buckets[2]])
            read.assert_not_called()

    def test_heatmap_counter_range_sql_boundaries(self):
        from datetime import timedelta
        from pymysql.connections import Connection
        conn=Connection(defer_connect=True,charset="utf8mb4")
        conn.server_status=0
        cursor=conn.cursor()
        buckets=module.profile_bounds(datetime(2026,10,25),"day")
        with patch.object(module,"rows",return_value=[]) as read:
            module.heatmap_counter_rows(7,"pv_energy_total",buckets)
            sql,args=read.call_args.args
            rendered=cursor.mogrify(sql,args)
            self.assertIn("m.device_id=7",rendered)
            self.assertIn("m.observed_at_utc BETWEEN",rendered)
            self.assertIn("s.signal_key IN ('pv_energy_total')",rendered)
            self.assertIn("us<90000000000",rendered)
            self.assertIn("us>0 AND MOD(us,3600000000)=0",rendered)
            self.assertIn("LAG(v) OVER",rendered)
            self.assertIn("LAG(t) OVER",rendered)
            self.assertNotIn("%s",rendered)
            self.assertEqual(args,(buckets[0][0],7,buckets[0][0],buckets[-1][1],"pv_energy_total",25*3600000000))
            with self.assertRaises(ValueError):
                module.heatmap_counter_rows(7,"pv_energy_total",buckets[:1]+buckets[2:])
            self.assertEqual(module.heatmap_counter_rows(7,"pv_energy_total",[]),[])
            read.assert_called_once()

    def test_hourly_balance_rejects_negative_counters_and_preserves_zero(self):
        devices=[{"id":7,"slot_no":1,"device_key":"one"},{"id":8,"slot_no":2,"device_key":"two"}]
        def samples(_sql,params):
            # Jan 1 at 05:00 Kyiv is 03:00 UTC; same wall-clock hour on prior day.
            out=[]
            for day in (datetime(2025,12,31,3),datetime(2026,1,1,3)):
                values=([-1,2,2] if params[0]==7 and day.year==2026 else [10,12,12])
                for i,v in enumerate(values):
                    out.append({"signal_key":"pv_energy_total","unit":"kWh","t":day+timedelta(hours=i),"v":Decimal(v)})
            return out
        with patch.object(module,"parallel_registered_devices",return_value=devices),patch.object(module,"rows",side_effect=samples):
            response=self.client.get("/api/v1/energy/hourly?day=2026-01-01&compare=1")
        self.assertEqual(response.status_code,200)
        hours={h["label"]:h for h in response.get_json()["hours"]}
        bad=hours["05:00"]
        self.assertEqual(bad["channels"]["pv1"]["status"],"invalid")
        self.assertIsNone(bad["channels"]["pv1"]["value"])
        self.assertNotIn("pv",bad["comparison"])
        zero=hours["06:00"]
        self.assertEqual(zero["channels"]["pv1"]["status"],"full")
        self.assertEqual(Decimal(str(zero["channels"]["pv1"]["value"])),0)
        self.assertEqual(Decimal(str(zero["comparison"]["pv"]["current"])),0)

    def test_hourly_multi_counter_sql_preserves_signal_partition(self):
        from pymysql.connections import Connection
        conn=Connection(defer_connect=True,charset="utf8mb4")
        conn.server_status=0
        cursor=conn.cursor()
        buckets=module.profile_bounds(datetime(2026,10,25),"day")
        with patch.object(module,"rows",return_value=[]) as read:
            module.hourly_counter_rows(7,["pv_energy_total","load_energy_total","pv_energy_total"],buckets)
            sql,args=read.call_args.args
            rendered=cursor.mogrify(sql,args)
            self.assertIn("s.signal_key IN ('pv_energy_total','load_energy_total')",rendered)
            self.assertIn("PARTITION BY bucket,sid ORDER BY t",rendered)
            self.assertEqual(args,(buckets[0][0],7,buckets[0][0],buckets[-1][1],"pv_energy_total","load_energy_total",25*3600000000))
            read.reset_mock()
            self.assertEqual(module.hourly_counter_rows(7,[],buckets),[])
            read.assert_not_called()

    def test_night_history_bounded_dst_batches(self):
        from datetime import date,timedelta
        selected=datetime(2026,10,26)
        buckets=module.profile_bounds(selected,"day")
        def query(device,keys,chunk,tolerance=None):
            self.assertEqual(device,1)
            self.assertEqual(keys,["load_energy_total"])
            self.assertLessEqual(len(chunk),169)
            return [{"bucket":i,"unit":"kWh","n":2,"valid_n":2,"opening":Decimal(10),
                     "closing":Decimal(12),"first_at":b[0],"last_at":b[1],"decreases":0}
                    for i,b in enumerate(chunk)]
        with patch.object(module,"hourly_counter_rows",side_effect=query) as read:
            history=module.night_history_profile(selected,buckets,{"id":1},date(2026,10,26))
        self.assertEqual([len(c.args[2]) for c in read.call_args_list],[169])
        self.assertTrue(all(h["history_samples"]==7 and h["load_kwh"]==2 for h in history))

    def test_night_plan_backward_reserve_and_solar_order(self):
        p={"capacity_kwh":10.,"initial_soc":20.,"reserve_soc":20.,"charge_efficiency":1.,"discharge_efficiency":1.,
           "grid_charge_kw":2.,"charge_hours":2.,"load_factor":1.}
        hours=[{"load_kwh":4.,"pv_kwh":0.},{"load_kwh":1.,"pv_kwh":6.},{"load_kwh":3.,"pv_kwh":0.}]
        r=module.night_plan(hours,p)
        self.assertEqual(r["state"],"feasible_scenario")
        self.assertEqual(r["summary"]["minimum_start_soc"],60)
        self.assertEqual(r["summary"]["grid_charge_required_kwh"],4)
        self.assertEqual(r["summary"]["grid_support_kwh"],0)
        self.assertEqual(r["summary"]["end_soc"],40)
        limited=module.night_plan(hours,{**p,"charge_hours":1.})
        self.assertEqual(limited["state"],"grid_support_required")
        self.assertEqual(limited["summary"]["grid_support_kwh"],2)
        # Later PV cannot rescue an earlier deficit exceeding capacity.
        insufficient=module.night_plan([{"load_kwh":9.,"pv_kwh":0.},{"load_kwh":0.,"pv_kwh":20.}],p)
        self.assertFalse(insufficient["summary"]["capacity_feasible"])
        self.assertEqual(insufficient["state"],"grid_support_required")
        self.assertEqual(module.night_plan([{"load_kwh":None,"pv_kwh":0.}],p)["state"],"insufficient_data")
        self.assertEqual(module.night_plan([{"load_kwh":0.,"pv_kwh":None}],p)["state"],"insufficient_data")
        losses=module.night_plan([{"load_kwh":3.2,"pv_kwh":0.}],{**p,"charge_efficiency":.8,"discharge_efficiency":.8,"charge_hours":3.})
        self.assertAlmostEqual(losses["summary"]["grid_charge_required_kwh"],5.)

    def test_night_plan_api_no_implicit_forecast(self):
        from datetime import timedelta
        day=datetime(2026,1,1)
        url="/api/v1/battery/night-plan?date=2026-01-01&capacity_kwh=10&initial_soc=20&reserve_soc=20&grid_charge_kw=2&charge_hours=3&start_hour=23"
        with patch.object(module,"parallel_registered_devices",return_value=[]),patch.object(module,"night_history_profile",return_value=[{"start":day,"end":day+timedelta(hours=1),"load_kwh":2.,"history_samples":3}]),patch("standalone.pv_forecast.peek_forecast") as peek:
            r=self.client.get(url)
            self.assertEqual(r.status_code,200)
            self.assertEqual(r.get_json()["state"],"feasible_scenario")
            peek.assert_not_called()
            self.assertEqual(self.client.get(url+"&pv_mode=invalid").status_code,400)
            peek.return_value={"state":"not_configured"}
            r=self.client.get(url+"&pv_mode=cached")
            self.assertEqual(r.get_json()["state"],"insufficient_data")
            peek.assert_called_once()

    def test_battery_sample_sql_pymysql_binding(self):
        # Use the actual driver interpolation without opening a connection.
        # A literal percent in parameterized SQL previously caused HTTP 500.
        from pymysql.connections import Connection
        connection=Connection(defer_connect=True,charset="utf8mb4")
        connection.server_status=0
        cursor=connection.cursor()
        for period in ("day","month","year"):
            buckets=module.profile_bounds(datetime(2026,11,30),period)
            with patch.object(module,"rows",return_value=[]) as read:
                self.assertEqual(module.battery_sample_rows(7,buckets),[])
                sql,args=read.call_args.args
                rendered=cursor.mogrify(sql,args)
                self.assertIn("s.unit='%' AND",rendered)
                self.assertIn("m.device_id=7",rendered)
                self.assertIn("m.observed_at_utc<b.hi",rendered)
                self.assertNotIn("%s",rendered)
                self.assertEqual(args[-(2+len(module.BATTERY_STATS)):],("%",7,*module.BATTERY_STATS))
                self.assertIn("battery_voltage",rendered)
                self.assertIn("battery_current",rendered)
                self.assertEqual(sql.count("%s"),len(args))

    def test_battery_analytics_api_primary_only(self):
        with patch.object(module,"parallel_registered_devices",return_value=[{"id":2,"slot_no":2,"device_key":"secondary"}]),patch.object(module,"profile_counter_rows") as counters,patch.object(module,"battery_sample_rows") as samples:
            r=self.client.get("/api/v1/battery/analytics?period=day&date=2026-01-01")
            self.assertEqual(r.status_code,200)
            self.assertEqual(r.get_json()["state"],"no_data")
            counters.assert_not_called();samples.assert_not_called()
            for cap in ("NaN","0","-1","Infinity","abc"):
                self.assertEqual(self.client.get("/api/v1/battery/analytics?date=2026-01-01&capacity_kwh="+cap).status_code,400)

    def test_energy_balance_api_read_only(self):
        with patch.object(module,"build_energy_profile",return_value={"period":"day","date":"2026-01-01","sources":{},"buckets":[]}) as build:
            r=self.client.get("/api/v1/energy/balance?period=day&date=2026-01-01")
            self.assertEqual(r.status_code,200)
            self.assertEqual(r.get_json()["state"],"no_matched_intervals")
            self.assertTrue(build.call_args.kwargs["compare_shared"])
            self.assertEqual(self.client.get("/api/v1/energy/balance?period=invalid&date=2026-01-01").status_code,400)
            build.assert_called_once()

    def test_poa_optimizer_local_only(self):
        with patch("standalone.solar_resource.optimization_report",return_value={"state":"not_imported","arrays":[]}) as report:
            url="/api/v1/weather/poa/optimize?date=2025-01-01"
            result=self.client.get(url+"&period=season&thermal=1&kwp1=10&ac1=5")
            self.assertEqual(result.status_code,200)
            self.assertEqual(result.get_json()["state"],"not_imported")
            self.assertEqual(report.call_args.args[1],"season")
            self.assertEqual(report.call_args.args[2]["arrays"][0]["ac_kw"],5)
            for suffix in ("period=day","thermal=bad","ac1=5","noct=nan","gamma=1","noct2=76","gamma1=nan","beam_transmission1=2","diffuse_transmission2=nan","horizon1=0,0","horizon2="+",".join(["91"]*12)):
                self.assertEqual(self.client.get(url+"&"+suffix).status_code,400)
            self.assertEqual(report.call_count,1)

    def test_poa_year_comparison_local_only(self):
        with patch("standalone.solar_resource.matched_year_report",return_value={"state":"not_imported"}) as report:
            url="/api/v1/weather/poa/compare?year=2025&compare_year=2026"
            self.assertEqual(self.client.get(url+"&tilt1=35").status_code,200)
            self.assertEqual(report.call_args.args[:2],(2025,2026))
            self.assertEqual(report.call_args.args[2]["arrays"][0]["tilt"],35)
            for bad in ("year=2025&compare_year=2025","year=2024&compare_year=2026","year=2025&compare_year=bad"):
                self.assertEqual(self.client.get("/api/v1/weather/poa/compare?"+bad).status_code,400)
            self.assertEqual(self.client.get(url+"&ac1=5").status_code,400)
            self.assertEqual(report.call_count,1)

    def test_pv_profile_fixture_never_reads_deployed_configuration(self):
        from standalone import pv_profile
        self.assertNotEqual(pv_profile.CONFIG,Path("/etc/rakurs/pv-profile.json"))
        self.assertFalse(pv_profile.CONFIG.exists())
        self.assertIsNone(pv_profile.load())
        self.assertEqual(pv_profile.arguments({"tilt1":"45"}),{"tilt1":"45"})
        response=self.client.get("/api/v1/weather/pv-profile")
        self.assertEqual(response.status_code,200)
        self.assertEqual(response.get_json()["state"],"scenario_defaults")

    def test_pv_profile_read_only(self):
        from standalone import pv_profile
        with patch("standalone.pv_profile.load",return_value=None):
            r=self.client.get("/api/v1/weather/pv-profile")
            self.assertEqual(r.status_code,200)
            self.assertEqual(r.get_json()["state"],"scenario_defaults")
            self.assertIsNone(r.get_json()["parameters"]["kwp1"])
        self.assertNotEqual(self.client.post("/api/v1/weather/pv-profile",json={}).status_code,200)

    def test_solar_calendar_uses_confirmed_physical_capacity_without_forecast(self):
        from standalone import pv_profile
        profile=pv_profile.default_profile()
        profile["arrays"][0].update(kwp=19.6,confirmed=["kwp"])
        profile["arrays"][1].update(tilt=95.,azimuth=130.,kwp=5.6,confirmed=["tilt","azimuth","kwp"])
        profile=pv_profile.validate(profile)
        with patch.object(module,"parallel_registered_devices",return_value=[]), \
             patch("standalone.pv_profile.load",return_value=profile), \
             patch("standalone.solar_forecast.load_config",side_effect=AssertionError("calendar must not read forecast")):
            response=self.client.get("/api/v1/solar/calendar?month=2025-01")
            self.assertEqual(response.status_code,200)
            result=response.get_json()
            self.assertEqual(result["days"],{})
            self.assertEqual(result["kwp"],{"1":19.6,"2":5.6})
            self.assertEqual(result["method"],"total_counter_delta_from_midnight_v1")
            self.assertFalse(result["physical_energy_verified"])
            self.assertEqual(len(result["coverage"]),31)
            self.assertTrue(all(r["state"]=="missing" and r["completed_hours"]==r["calendar_hours"] and all(s["recorded_completed_hours"]==0 and s["missing_completed_hours"]==r["calendar_hours"] for s in r["slots"].values()) for r in result["coverage"].values()))
        for missing in (None,pv_profile.default_profile()):
            with patch.object(module,"parallel_registered_devices",return_value=[]),patch("standalone.pv_profile.load",return_value=missing):
                response=self.client.get("/api/v1/solar/calendar?month=2025-01")
                self.assertEqual(response.get_json()["kwp"],{})
        with patch.object(module,"parallel_registered_devices",return_value=[]),patch("standalone.pv_profile.load",side_effect=ValueError("unsafe profile")):
            self.assertEqual(self.client.get("/api/v1/solar/calendar?month=2025-01").get_json()["kwp"],{})

    def test_multiyear_optimizer_year_validation(self):
        with patch("standalone.solar_resource.multiyear_optimization",return_value={"state":"available","arrays":[]}) as report:
            r=self.client.get("/api/v1/weather/poa/multiyear?years=2025,2026")
            self.assertEqual(r.status_code,200)
            self.assertEqual(report.call_args.args[0],[2025,2026])
            for bad in ("2025","2025,2025","2026,2025","2024,2025","2025,2026,2027,2028","2025,x"):
                self.assertEqual(self.client.get("/api/v1/weather/poa/multiyear?years="+bad).status_code,400)
            report.assert_called_once()

    def test_solar_resource_local_only(self):
        with patch("standalone.solar_resource.report",return_value={"state":"not_imported","buckets":[]}) as report:
            response=self.client.get("/api/v1/weather/solar?date=2025-01-01&period=month")
            self.assertEqual(response.status_code,200)
            self.assertEqual(response.get_json()["state"],"not_imported")
            self.assertEqual(report.call_count,1)
            self.assertEqual(self.client.get("/api/v1/weather/solar?date=2025-02-30&period=day").status_code,400)

    def test_weather_status_local_only(self):
        with patch("standalone.weather_status.report",return_value={"nasa":{"state":"partial"}}) as report, patch("standalone.solar_forecast.forecast") as remote:
            response=self.client.get("/api/v1/weather/status")
            self.assertEqual(response.status_code,200)
            self.assertEqual(response.get_json()["nasa"]["state"],"partial")
            report.assert_called_once()
            remote.assert_not_called()

    def test_weather_history_local_only_and_bad_date(self):
        with patch("standalone.weather_history.report",return_value={"state":"not_imported","buckets":[]}) as report, patch("standalone.weather_history.fetch") as remote:
            response=self.client.get("/api/v1/weather/history?date=2025-01-01&period=month")
            self.assertEqual(response.status_code,200)
            self.assertEqual(response.get_json()["state"],"not_imported")
            self.assertEqual(report.call_count,1)
            for suffix in ["date=2025-02-30&period=day","date=2024-01-01&period=day","date=2025-01-01&period=week"]:
                self.assertEqual(self.client.get("/api/v1/weather/history?"+suffix).status_code,400)
            remote.assert_not_called()

    def test_v77_forecast_accuracy_band_and_rejection_counts(self):
        from datetime import timezone
        lo=datetime(2026,11,25)
        buckets=[(lo,lo+timedelta(hours=1),"00:00","00:00+0000"),
                 (lo+timedelta(hours=1),lo+timedelta(hours=2),"01:00","01:00+0000"),
                 (lo+timedelta(hours=2),lo+timedelta(hours=3),"02:00","02:00+0000")]
        stamp=int(lo.replace(tzinfo=timezone.utc).timestamp())
        predictions={(1,stamp):{"issued_at":stamp-21600,"forecast_kwh":3.},
                     (1,stamp+3600):{"issued_at":stamp-21600,"forecast_kwh":1.}}
        counters={(10,0):{"first_at":lo,"last_at":lo+timedelta(hours=1),"n":2,
                           "valid_n":2,"unit":"kWh","opening":Decimal("0"),"closing":Decimal("2"),"decreases":0}}
        report=module.pv_forecast_accuracy_report(buckets,[{"slot_no":1,"id":10}],counters,predictions,stamp+10800,"6-12")
        a,b=report["arrays"]
        self.assertEqual((a["matched_hours"],a["no_forecast_hours"],a["unmatched_forecast_hours"]),(1,1,1))
        self.assertEqual(a["unmatched_reasons"],{"missing":1})
        self.assertEqual(a["pairs"][0]["lead_hours"],6)
        self.assertEqual(a["wape_pct"],50)
        self.assertIsNone(b["mae_kwh"])
        self.assertFalse(report["archive_provenance_verified"])
        with patch("standalone.pv_forecast.forecast_history_details",return_value=("not_configured",{},{})) as history,patch("standalone.pv_forecast.weather.retrieve") as remote:
            url="/api/v1/weather/pv-forecast/accuracy?date=2026-11-25&period=day"
            self.assertEqual(self.client.get(url+"&lead_band=bad").status_code,400)
            history.assert_not_called()
            response=self.client.get(url+"&lead_band=24-48")
            self.assertEqual(response.status_code,200)
            self.assertEqual(response.get_json()["lead_band"],"24-48")
            self.assertEqual(history.call_args.kwargs["lead_band"],"24-48")
            remote.assert_not_called()

    def test_independent_pv_forecast_disabled_no_network(self):
        with patch("standalone.pv_forecast.load_config",return_value=None),patch("standalone.pv_forecast.weather.retrieve") as remote:
            response=self.client.get("/api/v1/weather/pv-forecast")
            self.assertEqual(response.status_code,200)
            self.assertEqual(response.get_json()["state"],"not_configured")
            remote.assert_not_called()

    def test_forecast_disabled_no_network(self):
        from unittest.mock import patch
        with patch("standalone.solar_forecast.load_config",return_value=None), patch("standalone.solar_forecast.retrieve") as remote:
            response=self.client.get("/api/v1/solar-forecast")
            self.assertEqual(response.status_code,200)
            self.assertEqual(response.get_json()["state"],"not_configured")
            remote.assert_not_called()

    def test_forecast_radiation_end_of_hour_and_ac_cap(self):
        from standalone.solar_forecast import model_array,validate
        array={"slot":1,"kwp":25,"performance_ratio":0.8,"ac_limit_kw":20,"tilt":30,"azimuth":0}
        with self.assertRaises(ValueError):
            validate({"enabled":True,"provider":"open_meteo_noncommercial"})
        cfg=validate({"enabled":True,"provider":"open_meteo_noncommercial","external_location_sharing_approved":True,
                      "latitude":0,"longitude":0,"arrays":[array,{**array,"slot":2}]})
        self.assertEqual(len(cfg["arrays"]),2)
        result=model_array({"hourly":{"time":[3600,7200,10800,14400],"global_tilted_irradiance":[500,500,1500,None]},
                            "hourly_units":{"global_tilted_irradiance":"W/m²"}},array,100)
        self.assertEqual([r["kw"] for r in result],[10,20])
        self.assertEqual(result[0]["start_utc"],"1970-01-01T01:00:00Z")

    def test_pwa_network_only_assets(self):
        with self.client.get("/static/rakurs.webmanifest") as manifest:
            self.assertEqual(manifest.status_code,200)
            self.assertEqual(json.loads(manifest.data)["display"],"standalone")
        with self.client.get("/static/rakurs-sw.js") as worker:
            self.assertEqual(worker.headers["Service-Worker-Allowed"],"/")
            self.assertEqual(worker.headers["Cache-Control"],"no-store")
            self.assertNotIn("caches.open",worker.get_data(as_text=True))

    def test_remote_clients_denied(self):
        self.assertEqual(
            self.client.get("/", environ_overrides={"REMOTE_ADDR": "192.168.5.21"}).status_code,
            403,
        )

    def test_catalog_planned_unverified(self):
        r = self.client.get("/api/v1/catalog")
        self.assertEqual(r.status_code, 200)
        data = r.get_json()
        self.assertEqual(data["all_metric_count"], 316)
        self.assertTrue(data["read_only"])

    def test_bounded_read_cache_no_stale_on_failure_or_mutation(self):
        from unittest.mock import patch
        key = ("test_cache",)
        with module._READ_CACHE_LOCK:
            module._READ_CACHE.clear()
        try:
            with module.app.test_request_context("/"):
                with patch.object(module,"monotonic",return_value=100):
                    original = module.cached_read(key,5,lambda: [{"value":Decimal("1.25")}])
                    original[0]["value"] = None
                with patch.object(module,"monotonic",return_value=103):
                    with patch.object(module,"rows",side_effect=AssertionError("cache hit should not read")):
                        result = module.cached_read(key,5,lambda: module.rows("unused"))
                    self.assertEqual(result,[{"value":Decimal("1.25")}])
                    result[0]["value"] = 99
                    self.assertEqual(module.cached_read(key,5,lambda: [])[0]["value"],Decimal("1.25"))
                with patch.object(module,"monotonic",return_value=105):
                    def fail():
                        raise RuntimeError("database unavailable")
                    with self.assertRaises(RuntimeError):
                        module.cached_read(key,5,fail)
                    self.assertEqual(module.cached_read(key,5,lambda: []),[])
                with patch.object(module,"monotonic",return_value=106):
                    self.assertEqual(module.cached_read(key,0,lambda: ["fresh"]),["fresh"])
                    for i in range(module._READ_CACHE_MAX+3):
                        module.cached_read(("test",i),5,lambda: [])
                    self.assertLessEqual(len(module._READ_CACHE),module._READ_CACHE_MAX)
        finally:
            with module._READ_CACHE_LOCK:
                module._READ_CACHE.clear()

    def test_status_inventory_cache_never_caches_collector_health(self):
        from unittest.mock import patch
        with module._READ_CACHE_LOCK:
            module._READ_CACHE.clear()
        try:
            with patch.object(module,"read_cache_ttl",return_value=5), patch.object(module,"monotonic",return_value=200):
                with patch.object(module,"status_inventory",return_value=({"n":2},{"n":3},{"n":1})) as inventory:
                    with patch.object(module,"collector_health",side_effect=[{"collector_active":True},{"collector_active":False}]) as health:
                        first=self.client.get("/api/v1/status")
                        second=self.client.get("/api/v1/status")
                        self.assertTrue(first.get_json()["collector_active"])
                        self.assertFalse(second.get_json()["collector_active"])
                        self.assertIn('readcache;desc="hit"',second.headers["Server-Timing"])
                        self.assertEqual(second.headers["Cache-Control"],"no-store")
                        self.assertEqual(inventory.call_count,1)
                        self.assertEqual(health.call_count,2)
                        self.assertEqual(module.app.test_client().get("/api/v1/status").status_code,401)
        finally:
            with module._READ_CACHE_LOCK:
                module._READ_CACHE.clear()

    def test_empty_status(self):
        self.data_one = lambda sql, _: {"n": 0} if "COUNT(*)" in sql else None
        r = self.client.get("/api/v1/status")
        self.assertEqual(r.status_code, 200)
        obj = r.get_json()
        self.assertEqual(obj["data_source"], "mysql")
        self.assertEqual(obj["registered_devices"], 0)
        self.assertFalse(obj["has_real_samples"])
        self.assertFalse(obj["has_stored_samples"])
        self.assertEqual(obj["stored_signal_count"], 0)
        self.assertFalse(obj["stored_samples_provenance_verified"])
        self.assertFalse(obj["live_telemetry_ready"])
        self.assertFalse(obj["home_assistant_dependency"])

    def test_status_counts_all_mysql_devices_without_quality_filter(self):
        def lookup(sql, params):
            if "COUNT(*) AS n FROM rakurs_devices" in sql:
                return {"n": 3}
            if "COUNT(DISTINCT signal_id)" in sql:
                return {"n": 316}
            if "SELECT 1 AS n FROM rakurs_samples LIMIT 1" in sql:
                return {"n": 1}
            if "FROM rakurs_poll_settings p" in sql:
                return None
            raise AssertionError("Unexpected SQL in status: " + sql)
        self.data_one = lookup
        for suffix in ("", "?real=1", "?demo=1"):
            status = self.client.get("/api/v1/status" + suffix).get_json()
            self.assertEqual(status["registered_devices"], 3)
            self.assertEqual(status["mode"], "real")
            self.assertEqual(status["displayed_signals"], 316)
            self.assertTrue(status["has_real_samples"])
            self.assertTrue(status["has_stored_samples"])
            self.assertEqual(status["stored_signal_count"], 316)
            self.assertFalse(status["stored_samples_provenance_verified"])
            self.assertFalse(status["live_telemetry_ready"])

    def test_poll_error_share_counts_failed_frames_per_device_index_range(self):
        seen=[]
        def fake_rows(sql,*a,**k):
            return [{"id":1},{"id":2}]
        def fake_one(sql,params=None,*a,**k):
            seen.append((sql,params))
            return {"n":100,"bad":1} if params==(1,) else {"n":50,"bad":0}
        with patch.object(module,"rows",side_effect=fake_rows),patch.object(module,"one",side_effect=fake_one):
            result=module.poll_error_share()
        self.assertEqual(result,{"requests":150,"failed":1,"share_pct":0.667})
        self.assertEqual([p for _,p in seen],[(1,),(2,)])
        self.assertTrue(all("device_id=%s AND captured_at_utc>=" in sql and "MAX_EXECUTION_TIME" in sql for sql,_ in seen))
        with patch.object(module,"rows",side_effect=fake_rows),patch.object(module,"one",return_value={"n":0,"bad":0}):
            self.assertIsNone(module.poll_error_share())
        with patch.object(module,"rows",side_effect=RuntimeError("db down")):
            self.assertIsNone(module.poll_error_share())

    def test_collector_uses_heartbeat_success_and_state_not_just_switch(self):
        from datetime import timezone, timedelta
        now = datetime.now(timezone.utc).replace(tzinfo=None)
        runtime = {"enabled":1,"interval_seconds":60,"state":"active",
                   "worker_heartbeat_utc":now,"last_success_utc":now}
        self.data_one = lambda sql, _: runtime if "FROM rakurs_poll_settings p" in sql else None
        result = self.client.get("/api/v1/status").get_json()
        self.assertTrue(result["collector_active"])
        self.assertFalse(result["live_telemetry_ready"], "Raw probe success is not decoded telemetry")
        self.assertFalse(result["collector"]["telemetry_decoder_ready"])
        self.assertFalse(result["register_semantics_verified"])
        runtime["last_success_utc"] = now-timedelta(hours=1)
        self.assertFalse(self.client.get("/api/v1/status").get_json()["collector_active"])

    def test_channel_day_errors_and_empty_are_distinct(self):
        from standalone import archive_integrity
        path="/api/v1/alerts/channels?day="
        with patch.object(module,"conn",return_value=MagicMock()), \
             patch.object(archive_integrity,"channel_day") as day:
            self.assertEqual(self.client.get(path+"2026-02-31").status_code,400)
            day.assert_not_called()
            day.return_value={"state":"empty","slots":[]}
            self.assertEqual(self.client.get(path+"2026-12-12").get_json()["state"],"empty")
            day.side_effect=TimeoutError
            self.assertEqual(self.client.get(path+"2026-12-12").get_json()["state"],"unavailable")

    def test_grid_day_verified_frames_only_and_gaps(self):
        from standalone import archive_integrity as ai
        from test_rakurs_v166_grid_frames import row
        path="/api/v1/grid/day?method=verified-v1&slot=2&day="
        with patch.object(module,"parallel_registered_devices",return_value=[dict(slot_no=2,device_key="deye2")]), \
             patch.object(module,"conn",return_value=MagicMock()),patch.object(ai,"channel_day") as reader:
            self.assertEqual(self.client.get(path+"9999-12-31").status_code,400)
            reader.assert_not_called()
            reader.return_value=ai.grid_records([row(0,l1=0,l2=0,l3=0,hz=0),row(10,frame_id=None),
                                                row(20,l1=205),row(65),row(111)])
            data=self.client.get(path+"2026-12-12").get_json()
            self.assertEqual(reader.call_args.kwargs["grid_slot"],2)
            self.assertEqual(data["gaps"],[[0,2],[3,4]])
            self.assertEqual(data["frames"][2]["breaks"],[0,1,2])
            self.assertEqual(data["frames"][data["peak"]]["frame_id"],21)
            self.assertEqual(data["frames"][0]["voltage_state"],"all_low")
            self.assertEqual(data["frames"][1]["v"],[None]*6)
            reader.side_effect=TimeoutError
            self.assertEqual(self.client.get(path+"2026-12-12").get_json()["state"],"unavailable")

    def test_battery_day_errors_and_empty_are_distinct(self):
        from standalone import archive_integrity
        path="/api/v1/battery/paired-day?day="
        with patch.object(module,"conn",return_value=MagicMock()), \
             patch.object(archive_integrity,"channel_day") as day:
            self.assertEqual(self.client.get(path+"2026-02-31").status_code,400)
            day.assert_not_called()
            day.return_value={"state":"empty","pairs":0}
            self.assertEqual(self.client.get(path+"2026-12-12").get_json()["state"],"empty")
            self.assertTrue(day.call_args.kwargs['battery'])
            day.side_effect=TimeoutError
            self.assertEqual(self.client.get(path+"2026-12-12").get_json()["state"],"unavailable")

    def test_event_filter_validation(self):
        self.assertEqual(self.client.get("/api/v1/events?severity=invalid").status_code,400)
        self.assertEqual(self.client.get("/api/v1/events?limit=101").status_code,400)
        result=self.client.get("/api/v1/events?severity=critical&device=deye_inverter_1&limit=25&offset=50")
        self.assertEqual(result.status_code,200)
        self.assertEqual(result.get_json()["offset"],50)
        self.assertIn("critical",self.data_calls[-1][2])
        self.assertEqual(self.data_calls[-1][2][-2:],(26,50))

    def test_missing_latest_is_empty(self):
        self.assertEqual(
            self.client.get("/api/v1/latest?keys=pv_power,battery_soc")
            .get_json()["values"], {}
        )
        self.assertEqual(len(self.data_calls), 1)
        self.assertIn("SELECT d.id AS id", self.data_calls[0][1])

    def test_latest_returns_any_stored_mysql_measurement(self):
        val = {
            "signal_key": "pv_power", "label_uk": "Генерація",
            "unit": "кВт", "value_decimal": Decimal("2.500000000"),
            "raw_value": 2500, "quality": "simulated",
            "observed_at_utc": datetime(2026, 11, 24, 14, 30),
        }
        self.data_one = lambda sql, _: {"id": 5} if "SELECT d.id AS id" in sql else None
        self.data_rows = lambda sql, params: ([{"id":7,"signal_key":"pv_power"}]
            if sql.startswith("SELECT id,signal_key FROM rakurs_signals WHERE signal_key IN")
            else [val] if "AS latest_signal" in sql else [])
        res = self.client.get("/api/v1/latest?keys=pv_power")
        self.assertEqual(res.status_code, 200)
        obj = res.get_json()["values"]["pv_power"]
        self.assertEqual(obj["value_decimal"], "2.500000000")
        self.assertEqual(obj["observed_at_utc"], "2026-11-24T14:30:00Z")
        _, query, params = next(row for row in self.data_calls if "AS latest_signal" in row[1])
        self.assertEqual(params,(5,7,"pv_power"))
        self.assertIn("WHERE mx.device_id=%s AND mx.signal_id=%s", query)
        self.assertIn("NOT (m.ingest_source <=> 'rakurs_verified_decoder') OR EXISTS", query)
        self.assertNotIn("m.quality=", query)

    def test_full_modbus_fields_api_displays_all_stored_values(self):
        self.data_rows = lambda sql, params: [{
            "field_key": "p3_0001", "group_name": "Info", "field_name": "Device",
            "platform": "sensor", "unit": None,
            "registers_json": "[0]", "derived": 0, "verified": 0,
            "value_decimal": Decimal("5"), "value_text": None,
            "quality": "simulated",
            "observed_at_utc": datetime(2026, 11, 24, 17, 0),
        }]
        self.data_one = lambda sql, params: (
            {"id": 5} if "SELECT d.id AS id" in sql else {"n": 815}
        )
        response = self.client.get("/api/v1/modbus-fields")
        self.assertEqual(response.status_code, 200)
        payload = response.get_json()
        self.assertEqual(payload["register_count"], 815)
        self.assertEqual(payload["fields"][0]["field_key"], "p3_0001")
        self.assertEqual(payload["fields"][0]["quality"], "simulated")
        self.assertEqual(payload["fields"][0]["coverage_state"], "unverified")
        self.assertEqual(payload["coverage"]["unverified"], 1)
        self.assertEqual(payload["coverage"]["verified"], 0)
        self.assertNotIn("simulation", payload)
        sql, params = next((q,p) for action, q, p in self.data_calls
                           if action == "rows" and "rakurs_modbus_fields" in q)
        self.assertEqual(params,(5,5))
        self.assertIn("WHERE device_id=%s GROUP BY device_id,field_id", sql)
        self.assertIn("m.device_id=newest.device_id", sql)
        self.assertIn("m.field_id=newest.field_id AND m.observed_at_utc=newest.latest_at", sql)
        self.assertIn("m.quality=\'good\'", sql)
        self.assertIn("THEN 1 ELSE 0 END AS physical_verified", sql)
        self.assertNotIn("WHERE m.quality", sql)

    def test_malformed_keys_no_data_queries(self):
        for p in ("/api/v1/latest?keys=", "/api/v1/latest?keys=pv%27%3Bdrop",
                  "/api/v1/history?key=pv%3BDELETE"):
            self.assertEqual(self.client.get(p).status_code, 400)
        self.assertEqual(self.data_calls, [])

    def test_history_bounds_and_missing_primary_device(self):
        r = self.client.get("/api/v1/history?key=pv_power&hours=24")
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.get_json()["points"], [])
        self.assertEqual(len(self.data_calls), 1)
        self.assertEqual(self.client.get("/api/v1/history?key=pv_power&hours=24&anchor=invalid").status_code, 400)
        for value in ("0", "169", "abc"):
            self.assertEqual(
                self.client.get("/api/v1/history?key=pv_power&hours="+value).status_code, 400
            )

    def test_primary_homepage_and_api_use_stored_mysql_data(self):
        value = {
            "signal_key": "pv_power", "unit": "кВт",
            "value_decimal": Decimal("5.100000000"), "quality": "simulated",
            "label_uk": "Генерація PV", "raw_value": None,
            "observed_at_utc": datetime(2026, 11, 24, 17, 0),
        }
        def lookup(sql, params):
            if "SELECT d.id AS id" in sql:
                return {"id": 7}
            if "COUNT(*) AS n FROM rakurs_devices" in sql:
                return {"n": 3}
            if "COUNT(DISTINCT signal_id)" in sql:
                return {"n": 316}
            if "SELECT 1 AS n FROM rakurs_samples LIMIT 1" in sql:
                return {"n": 1}
            if "m.value_decimal" in sql:
                return value
            return None
        self.data_one = lookup
        self.data_rows = lambda sql, params: ([{"id":7,"signal_key":"pv_power"}]
            if sql.startswith("SELECT id,signal_key FROM rakurs_signals WHERE signal_key IN")
            else [value] if "m.value_decimal" in sql else [])
        homepage = self.client.get("/")
        self.assertEqual(homepage.status_code, 200)
        html = homepage.get_data(as_text=True)
        self.assertIn("Генерація PV", html)
        self.assertIn("5,1", html)
        self.assertIn('data-initial-mode="real"', html)
        self.assertIn("Завантаження стану", html)
        self.assertNotIn(">Архів MySQL</span>", html)
        self.assertIn("Отримання стану архіву MySQL", html)
        self.assertRegex(html, r"/static/rakurs-overview\.bundle\.css\?v=git-[0-9a-f]{16}")
        status = self.client.get("/api/v1/status").get_json()
        self.assertEqual(status["mode"], "real")
        self.assertEqual(status["registered_devices"], 3)
        self.assertEqual(status["displayed_signals"], 316)
        latest = self.client.get("/api/v1/latest?keys=pv_power").get_json()
        self.assertEqual(latest["values"]["pv_power"]["value_decimal"], "5.100000000")
        self.assertEqual(latest["primary_device_id"], 7)

    def test_energy_selected_calendar_is_not_latest_device_period(self):
        self.data_one = lambda sql, params: ({"id":7} if "SELECT d.id AS id" in sql else {"stamp":datetime(2026,12,13)})
        calls = []
        self.data_rows = lambda sql, params: calls.append(params[-2:]) or []
        for period, day, opening, closing in [
            ("day","2026-03-29",datetime(2026,3,28,22),datetime(2026,3,29,21)),
            ("day","2026-10-25",datetime(2026,10,24,21),datetime(2026,10,25,22)),
            ("month","2026-10-06",datetime(2026,9,30,21),datetime(2026,10,31,22)),
            ("year","2024-02-29",datetime(2023,12,31,22),datetime(2024,12,31,22)),
        ]:
            out = self.client.get(f"/api/v1/energy?period={period}&date={day}").get_json()
            self.assertEqual(out["date"], day)
            self.assertEqual(out["period_end"], closing.isoformat()+"Z")
            self.assertEqual(calls[-1], (opening, closing-timedelta(microseconds=1)))
        self.client.get("/api/v1/energy?period=month&date=2026-12-01")
        self.assertEqual(calls[-1], (datetime(2026,11,30,22),datetime(2026,12,13)))
        empty = self.client.get("/api/v1/energy?period=day&date=2027-01-01").get_json()
        self.assertIsNone(empty["anchor"])
        self.assertEqual(empty["counters"], [])
        self.assertEqual(len(calls), 5)
        for extra in ("period=range", "period=all", "date=2026-05-08", "end=x"):
            self.assertEqual(self.client.get("/api/v1/energy?date=2026-05-01&"+extra).status_code,400)

    def test_energy_counter_observed_window_and_reset(self):
        self.data_one = lambda sql, params: ({"id": 7} if "SELECT d.id AS id" in sql else {"stamp": datetime(2026, 11, 25, 2, 30)} if "MAX(observed_at_utc)" in sql else None)
        self.data_rows = lambda sql, params: [
            {"signal_key":"pv_energy_total","unit":"кВт·год","samples":4,"valid_samples":4,"first_at":datetime(2026,11,25,0,0),"last_at":datetime(2026,11,25,2,30),"opening_value":Decimal("10.5"),"closing_value":Decimal("13.7"),"decreases":0},
            {"signal_key":"grid_import_total","unit":"кВт·год","samples":4,"valid_samples":4,"first_at":datetime(2026,11,25,0,0),"last_at":datetime(2026,11,25,2,30),"opening_value":Decimal("2"),"closing_value":Decimal("4"),"decreases":1}]
        result=self.client.get("/api/v1/energy?period=month")
        self.assertEqual(result.status_code,200)
        payload=result.get_json()
        self.assertEqual(payload["start"],"2026-10-31T22:00:00Z")
        self.assertEqual(payload["counters"][0]["value"],"3.2")
        self.assertIsNone(payload["counters"][1]["value"])
        self.assertFalse(payload["aggregate_verified"])
        self.assertEqual(self.client.get("/api/v1/energy?period=bad").status_code,400)

    def test_password_file_mode_and_ownership(self):
        with patch.dict(os.environ, {}, clear=True):
            with self.assertRaises(module.ConfigurationError):
                module._password()
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "secret"
            path.write_text("fake-password", encoding="utf-8")
            path.chmod(0o644)
            with patch.dict(os.environ, {"RAKURS_DB_PASSWORD_FILE": str(path)}, clear=True):
                with self.assertRaises(module.ConfigurationError):
                    module._password()
            path.chmod(0o600)
            with patch.dict(os.environ, {"RAKURS_DB_PASSWORD_FILE": str(path)}, clear=True):
                self.assertEqual(module._password(), "fake-password")

    def test_no_ha_data_access(self):
        code = (RAKURS / "standalone/app.py").read_text()
        self.assertIn('SCHEMA = "rakurs"', code)
        self.assertIn('HOST = "192.168.5.30"', code)
        self.assertNotIn("sqlite3.connect", code)
        self.assertNotIn("requests.get", code)
        for fragment in ('cur.execute("INSERT', 'cur.execute("DELETE',
                         'cur.execute("DROP'):
            self.assertNotIn(fragment, code)


class AuthenticationTests(unittest.TestCase):
    def setUp(self):
        module.app.config.update(
            TESTING=True, SECRET_KEY="test-secret-used-only-in-ci",
            AUTH_READY=True, SESSION_COOKIE_SECURE=False,
        )
        self.client = module.app.test_client()
        self.calls = []
        self.one_patch = patch.object(module, "one", side_effect=self.fake_one)
        self.one_patch.start()
        self.addCleanup(self.one_patch.stop)
        self.data_one = lambda _sql, _params: None

    def fake_one(self, sql, params=()):
        self.calls.append((sql, params))
        return self.data_one(sql, params)

    def test_anonymous_get_redirects_and_api_fails_closed(self):
        self.assertEqual(self.client.get("/").status_code, 303)
        api = self.client.get("/api/v1/status")
        self.assertEqual(api.status_code, 401)
        self.assertEqual(api.get_json()["error"], "Потрібна авторизація")
        self.assertEqual(self.client.get("/login").status_code, 200)
        self.assertIn("csrf", self.client.get("/login").get_data(as_text=True))

    def test_server_rendered_deye_routes_are_authenticated(self):
        self.assertEqual(
            self.client.get("/deye").headers["Location"], "/login?next=/deye"
        )
        self.assertEqual(
            self.client.get("/deye/modbus").headers["Location"],
            "/login?next=/deye/modbus"
        )
        login = self.client.get("/login?next=/deye/modbus")
        self.assertIn('name="next" value="/deye/modbus"',
                      login.get_data(as_text=True))
        unsafe = self.client.get("/login?next=https://example.org/")
        self.assertNotIn('name="next"', unsafe.get_data(as_text=True))
        with self.client.session_transaction() as sess:
            sess["uid"] = AUTH_ACCOUNT["id"]
            sess["ver"] = AUTH_ACCOUNT["session_version"]
            sess["at"] = int(time.time())
        self.data_one = lambda sql, params: (
            AUTH_ACCOUNT if "FROM rakurs_users WHERE id=%s" in sql
            else {"id": 7} if "SELECT d.id AS id" in sql else None
        )
        ui = {
            "signal_key": "pv_power", "label_uk": "Генерація PV",
            "unit": "кВт", "value_decimal": Decimal("5.100000000"),
            "quality": "simulated",
            "observed_at_utc": datetime(2026, 11, 24, 17, 0),
        }
        field = {
            "field_key": "p3_0001", "group_name": "PV", "field_name": "PV Power",
            "unit": "W", "registers_json": "[672,673]",
            "value_decimal": Decimal("5100"), "value_text": None,
            "quality": "simulated",
        }
        catalog = [{"signal_key": "pv_power"}]
        ids = [{"id": 1, "signal_key": "pv_power"}]
        with patch.object(module, "rows", side_effect=[catalog, ids, [ui], [field]]) as query:
            summary = self.client.get("/deye")
            self.assertEqual(summary.status_code, 200)
            body = summary.get_data(as_text=True)
            self.assertIn("Генерація PV", body)
            self.assertIn("5,1", body)
            self.assertIn("DEYE", body)
            self.assertNotIn("/static/app.js", body)
            modbus = self.client.get("/deye/modbus")
            self.assertEqual(modbus.status_code, 200)
            modbus_html = modbus.get_data(as_text=True)
            self.assertIn("PV Power", modbus_html)
            self.assertIn("0x02A0, 0x02A1", modbus_html)
            self.assertNotIn("/static/app.js", modbus_html)
            self.assertEqual(query.call_count, 4)
            for call in query.call_args_list:
                self.assertNotIn("WHERE m.quality", call.args[0])
            # /deye must use the explicit-key, primary-key lookup path; the
            # unscoped correlated subquery times out on the live archive.
            self.assertIn("FROM rakurs_signals ORDER BY id", query.call_args_list[0].args[0])
            self.assertEqual(query.call_args_list[1].args[1], ("pv_power",))
            self.assertIn("WHERE mx.device_id=%s AND mx.signal_id=%s", query.call_args_list[2].args[0])
            self.assertNotIn("m.observed_at_utc=(SELECT", query.call_args_list[2].args[0])
            self.assertEqual(query.call_args_list[2].args[1][:2], (7, 1))
            modbus_sql, params = query.call_args_list[3].args
            self.assertEqual(params, (7,7))
            self.assertIn("WHERE device_id=%s GROUP BY device_id,field_id", modbus_sql)
            self.assertIn("m.device_id=newest.device_id", modbus_sql)
            self.assertIn("m.field_id=newest.field_id AND m.observed_at_utc=newest.latest_at", modbus_sql)
            self.assertIn("THEN 1 ELSE 0 END AS physical_verified", modbus_sql)
            self.assertIn("e.mapping_revision=b.mapping_revision", modbus_sql)

    def test_login_ignores_legacy_demo_query(self):
        login = self.client.get("/login?demo=1")
        self.assertEqual(login.status_code, 200)
        self.assertNotIn('name="demo"', login.get_data(as_text=True))
        self.assertIn('action="/login" method="post"', login.get_data(as_text=True))
        login = self.client.get("/login?next=/deye")
        self.assertIn('name="next" value="/deye"', login.get_data(as_text=True))
        unsafe = self.client.get("/login?next=https://example.org")
        self.assertNotIn('name="next"', unsafe.get_data(as_text=True))

    def test_versioned_js_prevents_stale_dashboard_after_ha_migration(self):
        html = (RAKURS / "standalone/templates/index.html").read_text()
        js = (RAKURS / "standalone/static/app.js").read_text()
        self.assertIn('/static/app-parallel-twin-20261125.js', html)
        self.assertIn('/static/rakurs-overview.bundle.css', html)
        self.assertNotIn('/static/events-ui-20261124.css', html)
        self.assertNotIn('/static/clarity-ui-20261124.css', html)
        self.assertIn('data-initial-mode=', html)
        stable = (RAKURS / "standalone/static/app-stable-20261124.js").read_text()
        self.assertEqual(stable, js)
        self.assertIn('restoreServerReadings()', stable)
        self.assertIn('["modbus", "Modbus", "▤"]', js)
        self.assertNotIn("DEMO_MODE", js)

    def test_primary_dashboard_displays_existing_samples_without_demo_url(self):
        js = (RAKURS / "standalone/static/app.js").read_text()
        self.assertNotIn('DEMO_MODE', js)
        self.assertIn('restoreServerReadings();', js)
        self.assertIn('critical.every(key => values[key]', js)
        self.assertNotIn('FORCE_REAL_MODE', js)
        self.assertIn('const base = "/api/v1";', js)
        self.assertIn('const url = base + path + suffix + chartFormat;', js)
        self.assertIn('format=compact-v1', js)
        self.assertIn('decodeChartPayload(await response.json())', js)
        self.assertNotIn('window.location.replace(', js)
        self.assertNotIn('message("СИМУЛЯЦІЯ DEYE — НЕ РЕАЛЬНІ ВИМІРЮВАННЯ"', js)
        html = (RAKURS / "standalone/templates/index.html").read_text()
        self.assertIn('Показники Deye з бази даних', html)
        self.assertIn('{{ item.value }}', html)

    def test_browser_login_and_logout_forms_allowed_by_csp(self):
        login = self.client.get("/login")
        self.assertEqual(login.status_code, 200)
        self.assertIn('action="/login" method="post"', login.get_data(as_text=True))
        login_csp = login.headers["Content-Security-Policy"]
        self.assertIn("form-action 'self'", login_csp)
        self.assertNotIn("form-action 'none'", login_csp)
        self.assertIn("frame-ancestors 'none'", login_csp)

        with self.client.session_transaction() as sess:
            sess["uid"] = AUTH_ACCOUNT["id"]
            sess["ver"] = AUTH_ACCOUNT["session_version"]
            sess["at"] = int(time.time())
        self.data_one = lambda sql, params: (
            AUTH_ACCOUNT if "FROM rakurs_users WHERE id=%s" in sql else None
        )
        with patch.object(module, "rows", return_value=[]):
            dashboard = self.client.get("/")
        self.assertEqual(dashboard.status_code, 200)
        self.assertIn("form-action 'self'", dashboard.headers["Content-Security-Policy"])

    def test_login_requires_csrf_and_no_default_credentials(self):
        self.assertEqual(self.client.post("/login", data={
            "username": "admin", "password": "incorrect", "csrf": "bogus",
        }).status_code, 400)
        self.assertNotIn("CREATE USER", (RAKURS / "standalone/auth_schema.sql").read_text())

    def test_logout_must_be_post_and_csrf_protected(self):
        with self.client.session_transaction() as sess:
            sess["uid"] = 123
            sess["ver"] = 1
            sess["at"] = int(time.time())
            sess["csrf"] = "token"
        self.data_one = lambda sql, p: AUTH_ACCOUNT if "WHERE id=%s" in sql else None
        self.assertEqual(self.client.get("/logout").status_code, 405)
        self.assertEqual(self.client.post("/logout", data={"csrf": "invalid"}).status_code, 400)
        stolen = self.client.get_cookie(module.app.config["SESSION_COOKIE_NAME"]).value
        account = dict(AUTH_ACCOUNT)
        self.data_one = lambda sql, p: account if "WHERE id=%s" in sql else None
        db = MagicMock()
        def execute(sql, params):
            self.assertIn("SET session_version=session_version+1", sql)
            self.assertEqual(params, (123, 1))
            account["session_version"] += 1
            return 1
        db.cursor.return_value.__enter__.return_value.execute.side_effect = execute
        with patch.object(module, "conn", return_value=db):
            self.assertEqual(self.client.post("/logout", data={"csrf": "token"}).status_code, 303)
        self.assertEqual(self.client.get("/api/v1/auth").status_code, 401)
        replay = module.app.test_client()
        replay.set_cookie(module.app.config["SESSION_COOKIE_NAME"], stolen)
        self.assertEqual(replay.get("/api/v1/auth").status_code, 401)
        self.assertEqual(account["session_version"], 2)

    def test_session_expiry_and_revocation(self):
        with self.client.session_transaction() as sess:
            sess["uid"] = 123
            sess["ver"] = 1
            sess["at"] = int(time.time()) - 9 * 3600
        self.assertEqual(self.client.get("/api/v1/status").status_code, 401)
        with self.client.session_transaction() as sess:
            sess["uid"] = 123
            sess["ver"] = 1
            sess["at"] = int(time.time())
        self.data_one = lambda sql, p: {
            **AUTH_ACCOUNT, "session_version": 2
        } if "WHERE id=%s" in sql else None
        self.assertEqual(self.client.get("/api/v1/status").status_code, 401)

    def test_role_session_deadline_and_audit(self):
        from standalone import auth
        from datetime import timezone
        import json
        import os
        issued=int(time.time())-5*3600
        with patch.dict(os.environ,{"RAKURS_ADMIN_SESSION_SECONDS":"14400",
                                    "RAKURS_VIEWER_SESSION_SECONDS":"28800"}):
            for role,expected in (("admin",401),("viewer",200)):
                self.data_one=lambda sql,p: {**AUTH_ACCOUNT,"role":role} if "WHERE id=%s" in sql else None
                with self.client.session_transaction() as sess:
                    sess.update(uid=123,ver=1,at=issued,csrf="not-for-logs")
                if role=="admin":
                    with self.assertLogs("rakurs.auth",level="WARNING") as logs:
                        result=self.client.get("/api/v1/auth",headers={"X-Real-IP":"192.0.2.81"})
                    record=json.loads(logs.output[-1].split("RAKURS_SECURITY_AUDIT ",1)[1])
                    self.assertEqual(record["event"],"session_rejected")
                    self.assertEqual(record["reason"],"role_lifetime")
                    self.assertEqual(record["user_id"],123)
                    self.assertNotIn("192.0.2.81",logs.output[-1])
                    self.assertNotIn("not-for-logs",logs.output[-1])
                else:
                    result=self.client.get("/api/v1/auth")
                    expires=datetime.fromisoformat(result.get_json()["session_expires_at_utc"])
                    self.assertEqual(int(expires.timestamp()),issued+28800)
                    self.assertTrue(result.get_json()["logout_revokes_all_sessions"])
                self.assertEqual(result.status_code,expected)
        self.assertFalse(module.app.config["SESSION_REFRESH_EACH_REQUEST"])
        with patch.dict(os.environ,{"RAKURS_ADMIN_SESSION_SECONDS":"999999"}):
            self.assertEqual(auth.session_seconds("admin"),28800)

    def test_read_requests_never_extend_absolute_session_lifetime(self):
        from standalone import auth
        issued=int(time.time())
        for role,limit in (("admin",14400),("viewer",28800)):
            with self.subTest(role=role),patch.dict(os.environ,{"RAKURS_ADMIN_SESSION_SECONDS":"14400","RAKURS_VIEWER_SESSION_SECONDS":"28800"}),patch.object(module,"one",return_value={**AUTH_ACCOUNT,"role":role}):
                with self.client.session_transaction() as sess:
                    sess.update(uid=123,ver=1,at=issued,csrf="test-only")
                with patch.object(auth.time,"time",return_value=issued+limit-2):
                    for _ in range(3):
                        with self.client.get("/api/v1/auth") as response:
                            self.assertEqual(response.status_code,200)
                            self.assertIn("no-store",response.headers["Cache-Control"])
                            self.assertEqual(int(datetime.fromisoformat(response.get_json()["session_expires_at_utc"]).timestamp()),issued+limit)
                    with self.client.session_transaction() as sess:
                        self.assertEqual(sess["at"],issued)
                with patch.object(auth.time,"time",return_value=issued+limit+1):
                    with self.client.get("/api/v1/auth") as expired:
                        self.assertEqual(expired.status_code,401)

    def test_admin_audit_does_not_record_request_secrets(self):
        import json
        with self.client.session_transaction() as sess:
            sess.update(uid=123,ver=1,at=int(time.time()),csrf="fixture-csrf")
        self.data_one=lambda sql,p: AUTH_ACCOUNT if "WHERE id=%s" in sql else None
        with self.assertLogs("rakurs.auth",level="WARNING") as logs:
            result=self.client.post("/api/v1/config/inverters/987?secret=private-query",
                json={"password":"private-password"},headers={"X-CSRF-Token":"bad-token","X-Real-IP":"192.0.2.81"})
        self.assertGreaterEqual(result.status_code,400)
        record=json.loads(logs.output[-1].split("RAKURS_SECURITY_AUDIT ",1)[1])
        self.assertEqual(record["event"],"device_update")
        self.assertEqual(record["device_id"],987)
        self.assertEqual(record["outcome"],"denied")
        for secret in ("private-query","private-password","bad-token","192.0.2.81"):
            self.assertNotIn(secret,logs.output[-1])

    def test_no_secret_file_means_app_unavailable(self):
        before = module.app.config["AUTH_READY"]
        try:
            module.app.config["AUTH_READY"] = False
            self.assertEqual(self.client.get("/").status_code, 503)
            self.assertEqual(self.client.get("/login").status_code, 503)
        finally:
            module.app.config["AUTH_READY"] = before

    def test_successful_login_rotates_session(self):
        from werkzeug.security import generate_password_hash
        username = "administrator"
        password = "a-long-test-password-unique-123!"
        password_hash = generate_password_hash(password, method="scrypt:32768:8:1")
        account = {
            "id": 77, "username": username, "role": "admin",
            "password_hash": password_hash, "is_active": 1, "session_version": 1,
        }
        def lookup(sql, params):
            if "FROM rakurs_login_attempts" in sql:
                return None
            if "FROM rakurs_users WHERE username=%s" in sql:
                return account
            if "FROM rakurs_users WHERE id=%s" in sql:
                return account
            return None
        self.data_one = lookup
        class FakeCursor:
            def __enter__(self): return self
            def __exit__(self, *args): return False
            def execute(self, *args): return 1
        class FakeConn:
            def cursor(self): return FakeCursor()
        with patch.object(module, "conn", return_value=FakeConn()):
            self.client.get("/login")
            with self.client.session_transaction() as sess:
                csrf = sess["csrf"]
            response = self.client.post("/login", data={
                "username": username, "password": password, "csrf": csrf,
            })
            self.assertEqual(response.status_code, 303)
            me = self.client.get("/api/v1/auth")
            self.assertEqual(me.status_code, 200)
            self.assertEqual(me.get_json()["username"], username)

    def test_failed_login_is_rejected_without_disclosing_user(self):
        class FakeCursor:
            def __enter__(self): return self
            def __exit__(self, *args): return False
            def execute(self, *args): return 1
        class FakeConn:
            def cursor(self): return FakeCursor()
        with patch.object(module, "conn", return_value=FakeConn()):
            self.client.get("/login")
            with self.client.session_transaction() as sess:
                csrf = sess["csrf"]
            result = self.client.post("/login", data={
                "username": "missing_user", "password": "wrong", "csrf": csrf,
            })
        self.assertEqual(result.status_code, 401)
        self.assertIn("Неправильний логін або пароль", result.get_data(as_text=True))
        self.assertEqual(self.client.get("/api/v1/auth").status_code, 401)

    def test_ip_scoped_login_lockout(self):
        from werkzeug.security import generate_password_hash
        from datetime import timedelta, timezone
        account = {**AUTH_ACCOUNT, "password_hash":generate_password_hash("fixture-only-password",method="scrypt:32768:8:1")}
        attempts = {}
        def lookup(sql, params):
            if "FROM rakurs_login_attempts" in sql:
                return attempts.get(params[0])
            if "FROM rakurs_users WHERE username=%s" in sql:
                return account
            if "FROM rakurs_users WHERE id=%s" in sql:
                return account
        self.data_one = lookup
        db = MagicMock()
        def execute(sql, params):
            if sql.startswith("INSERT INTO rakurs_login_attempts"):
                n=attempts.get(params[0],{}).get("failure_count",0)+1
                attempts[params[0]]={"failure_count":n,"locked_until_utc":datetime.now(timezone.utc).replace(tzinfo=None)+timedelta(minutes=15) if n>=5 else None}
            elif sql.startswith("UPDATE rakurs_login_attempts"):
                self.assertEqual(len(params),1)
                attempts.pop(params[0],None)
        db.cursor.return_value.__enter__.return_value.execute.side_effect=execute
        def attempt(client, ip, password):
            with client.session_transaction() as s:s["csrf"]="fixture"
            return client.post("/login",data={"csrf":"fixture","username":"admin","password":password},headers={"X-Real-IP":ip})
        with patch.object(module,"conn",return_value=db):
            for _ in range(5):self.assertEqual(attempt(self.client,"203.0.113.9","wrong").status_code,401)
            self.assertEqual(attempt(self.client,"203.0.113.9","fixture-only-password").status_code,429)
            real=module.app.test_client()
            self.assertEqual(attempt(real,"198.51.100.7","fixture-only-password").status_code,303)
            self.assertEqual(attempt(self.client,"203.0.113.9","fixture-only-password").status_code,429)

    def test_static_cache_policy_and_request_size(self):
        with self.client.get("/static/app.js?v=arbitrary") as asset:
            self.assertEqual(asset.headers["Cache-Control"],"public, max-age=0, must-revalidate")
            with self.client.get("/static/app.js?v=arbitrary",headers={"If-None-Match":asset.headers["ETag"]}) as conditional:
                self.assertEqual(conditional.status_code,304)
        with self.client.get("/static/vendor/echarts-6.1.0.common.min.js?v=6.1.0") as vendor:
            self.assertIn("immutable",vendor.headers["Cache-Control"])
        with self.client.get("/static/rakurs-sw.js") as worker:
            self.assertEqual(worker.headers["Cache-Control"],"no-store")
        self.assertEqual(self.client.get("/api/v1/auth").headers["Cache-Control"],"no-store")
        self.assertEqual(self.client.post("/login",data=b"x"*65537,content_type="application/x-www-form-urlencoded").status_code,413)

    def test_auth_scripts_do_not_embed_credentials(self):
        check_script = (RAKURS / "standalone/apply_auth_schema.sh").read_text()
        web_user = (RAKURS / "standalone/provision_mysql_web_user.py").read_text()
        bootstrap = (RAKURS / "standalone/bootstrap_admin.py").read_text()
        for code in (check_script, web_user, bootstrap):
            self.assertNotIn("MYSQL_PWD", code)
            self.assertNotIn("--password=", code)
            self.assertNotIn("DROP DATABASE", code)
            self.assertNotIn("DROP TABLE", code)
        self.assertIn("getpass.getpass", web_user)
        self.assertIn("generate_password_hash", bootstrap)




class FullModbusSimulationTests(unittest.TestCase):
    def test_installed_web_files_checked_as_root(self):
        script = (RAKURS / "standalone/install_full_modbus_demo.sh").read_text()
        self.assertIn('sudo test -s "$TARGET/app.py"', script)
        self.assertIn('sudo test -s "$TARGET/static/app.js"', script)
        self.assertNotIn('\ntest -s "$TARGET/app.py"', script)
        self.assertNotIn('\ntest -s "$TARGET/static/app.js"', script)
        self.assertIn('STOP: installed Rakurs app.py missing or empty', script)
        self.assertIn('STOP: installed Rakurs app.js missing or empty', script)

    def test_full_catalog_matches_every_yaml_source_item(self):
        import yaml
        profile = yaml.safe_load((
            REPO / "deploy/rakurs/reference/deye_p3.yaml"
        ).read_text(encoding="utf-8"))
        catalog = json.loads((
            RAKURS / "modbus_full_catalog.json"
        ).read_text(encoding="utf-8"))
        extracted = [
            (group["group"], item)
            for group in profile["parameters"]
            for item in group["items"]
        ]
        fields = catalog["field_definitions"]
        self.assertEqual(len(extracted), 624)
        self.assertEqual(len(fields), len(extracted))
        addresses = set()

        def flatten_registers(value):
            if isinstance(value, int) and not isinstance(value, bool):
                yield value
            elif isinstance(value, list):
                for item in value:
                    yield from flatten_registers(item)

        def all_register_addresses(value):
            if isinstance(value, dict):
                for k, v in value.items():
                    if k == "registers":
                        yield from flatten_registers(v)
                    else:
                        yield from all_register_addresses(v)
            elif isinstance(value, list):
                for item in value:
                    yield from all_register_addresses(item)

        for field, (group, entry) in zip(fields, extracted):
            self.assertEqual(field["group"], group)
            self.assertEqual(field["name"], entry.get("name") or "(unnamed switch)")
            from_yaml = set(all_register_addresses(entry))
            self.assertEqual(set(field["registers"]), from_yaml)
            self.assertFalse(field["verified"] if "verified" in field else False)
            addresses.update(field["registers"])
        self.assertEqual(len(addresses), 815)
        self.assertEqual(catalog["register_count"], 815)

    def test_one_shot_dry_run_covers_every_field_without_db(self):
        import runpy
        ns = runpy.run_path(str(RAKURS / "standalone/simulate_deye_once.py"))
        fields, ui_metrics, registers = ns["prepare"]()
        self.assertEqual(len(fields), 624)
        self.assertEqual(len(ui_metrics), 316)
        self.assertEqual(len(registers), 815)
        self.assertEqual(len(set(registers)), 815)
        self.assertEqual(ns["INGEST_SOURCE"], "rakurs_demo_one_shot")
        self.assertEqual(ns["QUALITY"], "simulated")
        for i, field in enumerate(fields, 1):
            number, text_value = ns["_demo_value"](
                field["key"], field["name"], field["unit"], i
            )
            self.assertTrue(number is not None or text_value is not None)
        for i, field in enumerate(ui_metrics, 1):
            number, text_value = ns["_demo_value"](
                field["key"], field["label"], field.get("unit"), i
            )
            self.assertTrue(number is not None or text_value is not None)
        src = (RAKURS / "standalone/simulate_deye_once.py").read_text()
        self.assertNotIn("socket.create_connection", src)
        self.assertNotIn("ModbusTcpClient", src)
        self.assertNotIn("requests.post", src)
        self.assertIn("db.rollback()", src)
        self.assertIn("db.commit()", src)

    def test_schema_adds_only_three_typed_tables(self):
        schema = (RAKURS / "standalone/modbus_full_schema.sql").read_text()
        self.assertEqual(schema.count("CREATE TABLE IF NOT EXISTS"), 3)
        self.assertIn("rakurs_modbus_fields", schema)
        self.assertIn("rakurs_modbus_field_samples", schema)
        self.assertIn("rakurs_modbus_register_inventory", schema)
        self.assertIn("value_text VARCHAR(512)", schema)
        self.assertIn("registers_json JSON", schema)
        for dangerous in ("DROP TABLE", "TRUNCATE TABLE", "DELETE FROM",
                          "ALTER TABLE rakurs_samples"):
            self.assertNotIn(dangerous, schema)


if __name__ == "__main__":
    unittest.main()
