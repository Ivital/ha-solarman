import json
from pathlib import Path
import sys
import unittest
from unittest.mock import Mock,patch

ROOT=Path(__file__).resolve().parents[1]/"deploy/rakurs"
sys.path.insert(0,str(ROOT))
import manual_rakurs_v166_trace as t
from test_rakurs_v166_registers import frame
import test_rakurs_v173_outside as outside


class TraceTests(unittest.TestCase):
    def test_visible_cells(self):
        f=dict(unit="W",selected_words=[590],binding_fc=3,value_decimal="0.000",coverage_state="archived",
               observed_at_utc="2026-12-13T15:00:09.657709Z")
        cells=["G","N","0x024E (590) · FC3 · 590","0","W","Фізичні дані · архів","13.12.2026, 17:00:09.657709"]
        self.assertIsNone(t.display_check(f,cells))
        for i in (2,3,4,5,6):
            bad=cells.copy()
            bad[i]="—"
            self.assertIsNotNone(t.display_check(f,bad))
        self.assertIsNone(t.display_check(dict(coverage_state="missing",missing_reason_uk="Без адреси"),
            ["G","N","Без адреси","—","—","Без адреси","—"]))

    def test_module_history_and_unrelated_battery_fields(self):
        data=json.loads((ROOT/"modbus_full_catalog.json").read_text())["field_definitions"]
        fields=[dict(field_key=f["key"],group_name=f["group"],field_name=f["name"],registers_json=f["registers"]) for f in data]
        result=t.summarize_history(fields,[frame(10048),frame(10056),frame(10054,(0,3)),dict(frame(),retained=None)],1)
        self.assertEqual(result["outcomes"],{"ok":3,"unverified":1})
        self.assertEqual(result["module_addresses"],4)
        self.assertEqual(result["module_not_attempted"],536)
        for metric in result["metrics"].values():
            self.assertEqual(metric,dict(attempted=1,answered=1))
        self.assertFalse(result["protocol_support_verified"])

    def test_exact_field_and_signal(self):
        fixture=outside.OutsideReplayTest()
        fixture.setUp()
        api=[]
        bindings=[]
        for slot in (1,2):
            for (binding,at),row in zip(fixture.targets,fixture.rows):
                b=dict(binding,device_id=slot)
                bindings.append(b)
                api.append(dict(slot=slot,key=b["field_key"],unit=b["field_unit"],fc=3,words=[b["start_address"]],
                    at=at.isoformat()+"Z",frame=17,poll=4,revision=b["mapping_revision"],
                    digest=t.digest("salt",row["sample_decimal"],None)))
        web=Mock()
        web.rows.return_value=bindings
        def load(cur,slot,fid,group):
            return dict(fixture.frame,device_id=slot),fixture.identity,None,None
        proof=dict(proof=api,salt="salt")
        with patch.object(outside.replay,"load_frame",side_effect=load),patch.object(outside.replay,"stored_rows",return_value=fixture.rows),patch.object(t,"emit"):
            t.replay(web,None,proof)
            for name,value in (("digest",t.digest("salt",None,"0")),("frame",18),("words",[42]),("poll",3)):
                with self.assertRaises(ValueError):
                    t.replay(web,None,dict(proof,proof=[dict(api[0],**{name:value}),*api[1:]]))
            fixture.rows[1]["signal_decimal"]=0
            with self.assertRaises(ValueError):
                t.replay(web,None,proof)
