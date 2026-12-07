"""Every shared metric uses both branch counters, never a missing peer as zero."""
from datetime import datetime,timedelta
from decimal import Decimal as D
from pathlib import Path
import sys
import unittest

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/"deploy/rakurs"))
from standalone import counter_estimates as ce

class BranchHeatmapTests(unittest.TestCase):
    def test_all_metric_members(self):
        keys={"pv":"pv_energy_total","load":"load_energy_total","import":"grid_import_total",
              "export":"grid_export_total","charge":"battery_charge_total","discharge":"battery_discharge_total"}
        for metric,key in keys.items():
            self.assertEqual(ce.branch_heatmap_members(metric),((1,key),(2,key)))
        for slot in (1,2):
            self.assertEqual(ce.branch_heatmap_members("pv"+str(slot)),((slot,"pv_energy_total"),))
        with self.assertRaises(ValueError):ce.branch_heatmap_members("unknown")

    def test_complete_intersection_zero_and_missing_peer(self):
        t=datetime(2026,12,7)
        buckets=[(t+timedelta(hours=i),t+timedelta(hours=i+1),str(i),str(i)) for i in range(4)]
        end=buckets[-1][1]
        devices=[{"slot_no":i,"device_key":str(i)} for i in (1,2)]
        def r(value,state="estimated"):
            return {"state":state,"value":None if value is None else D(value),
                    "covered_seconds":3600 if value is not None else 0}
        for metric in ("pv","load","import","export","charge","discharge"):
            members=ce.branch_heatmap_members(metric)
            result={members[0]:[r(1),r(0,"exact"),r(5),r(2)],
                    members[1]:[r(3),r(0,"exact"),r(None,"missing"),r(None,"reset")]}
            report=ce.heatmap(devices,buckets,end,result,{},metric,members)
            self.assertEqual([c["value"] for c in report["cells"]],[D(4),D(0),None,None])
            self.assertEqual([c["state"] for c in report["cells"]],["estimated","exact","partial","reset"])
            self.assertEqual(report["summary"]["complete_total_kwh"],D(4))
            self.assertFalse(report["aggregation_verified"])
