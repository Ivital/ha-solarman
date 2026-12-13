"""Reference classification, diagnostic age limits and evidence isolation."""
from pathlib import Path
import sys
import unittest
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/"deploy/rakurs"))
from standalone.archive_integrity import reference_register_class,register_policy_report


def row(key,words,age,*,verified=1,bound=True,value=0):
    return dict(field_key=key,field_name=key,registers_json=words,
                selected_words=words if bound else [],binding_fc=3 if bound else None,
                age_seconds=age,physical_verified=verified,value_decimal=value,value_text=None,
                evidence_frame_id=11,evidence_poll_id=12,evidence_mapping_revision="a"*64,
                observed_at_utc="2026-12-13T21:00:00Z")


class RegisterPolicyTests(unittest.TestCase):
    def test_reference_classes_and_clock(self):
        for words,wanted in [([3,4,5,6,7],"identity"),([11,12],"identity"),
                             ([62,63,64],"telemetry"),([133],"settings"),([142],"settings"),
                             ([500],"telemetry"),([661,662,663],"telemetry"),
                             ([133,552],"unclassified"),([10040],"unclassified"),
                             ([36],"unclassified"),([],"unclassified")]:
            self.assertEqual(reference_register_class(words),wanted)

    def test_boundaries_and_evidence(self):
        fields=[row("id",[3],300),row("config",[133],600),row("mode",[142],601),
                row("gen",[667],120),row("relay",[552],121),
                row("unknown",[10040],120),row("badtime",[500],-1),
                row("reference",[132],0,bound=False),
                row("unverified",[134],0,verified=0),row("missing",[135],None,value=None)]
        r=register_policy_report(fields)
        self.assertEqual([f["register_policy"]["state"] for f in fields],
                         ["within_budget","within_budget","over_budget","within_budget",
                          "over_budget","verified_unclassified","invalid_time","unverified",
                          "unverified","missing"])
        self.assertEqual(sum(c["total"] for c in r["counts"].values()),len(fields))
        self.assertFalse(r["gen_port_role_verified"])
        self.assertFalse(r["firmware_semantics_verified"])
        self.assertFalse(r["acquisition_changed"])
        focus={f["field_key"]:f for f in r["focus"]}
        self.assertEqual(focus["config"]["roles"],["gen_port_role"])
        self.assertEqual(focus["config"]["value_decimal"],0)
        self.assertEqual(focus["config"]["frame_id"],11)
        self.assertIsNone(focus["reference"]["value_decimal"])
        self.assertIsNone(focus["reference"]["frame_id"])
        self.assertEqual(focus["reference"]["policy"]["source"],"reference_only")
        self.assertFalse(focus["unverified"]["evidence_verified"])


if __name__=="__main__":
    unittest.main()
