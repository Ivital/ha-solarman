"""Independent synthetic signal reconciliation tests; no database connection."""
import json
import unittest
from unittest.mock import patch
from hashlib import sha256
from datetime import datetime
from decimal import Decimal
from deploy.rakurs.standalone import jsonl_intake as intake


def row(signal=1, value="1.000000001", **extra):
    return dict(format=intake.AUDIT_FORMAT, device_id=1, signal_id=signal,
                observed_at_utc="2026-01-01T00:00:00.123456Z", value_decimal=value, **extra)


def raw(*items):
    return ("\n".join(json.dumps(item) for item in items)+"\n").encode()


class ReconciliationTests(unittest.TestCase):
    def test_match_missing_conflict(self):
        stamp = datetime(2026,1,1,0,0,0,123456)
        calls = []
        def rows(sql, params):
            calls.append((sql,params))
            return [
                dict(device_id=1,signal_id=1,observed_at_utc=stamp,value_decimal=Decimal("1.000000001")),
                dict(device_id=1,signal_id=3,observed_at_utc=stamp,value_decimal=Decimal("2"))]
        report = intake.signal_audit_report(raw(row(),row(2),row(3)),rows)
        self.assertEqual((report["matched"],report["missing"],report["conflicting"]),(1,1,1))
        self.assertEqual(report["database_writes"],0)
        self.assertFalse(report["import_available"])
        self.assertFalse(report["provenance_verified"])
        self.assertEqual(len(calls),1)
        self.assertTrue(calls[0][0].startswith("SELECT "))
        self.assertEqual(len(calls[0][1]),9)

    def test_fail_closed(self):
        cases = [raw(row(),row()), raw(row(extra="not allowed")),
                 raw(row(value=1.0)), raw(row(value="0.0000000001")),
                 raw(dict(row(), format="unknown")), raw(dict(row(), device_id=True)),
                 raw(dict(row(), observed_at_utc="2026-02-30T00:00:00.000000Z"))]
        def forbidden(*_):
            self.fail("Invalid file must not reach database")
        for item in cases:
            with self.subTest(item=item), self.assertRaises(intake.InvalidFile):
                intake.signal_audit_report(item,forbidden)

    def test_conditional_review_only_exact_complete_packet(self):
        data = []
        for frame in sorted(intake.V1066_FRAMES):
            for field in sorted(intake.V1066_FIELDS):
                data.append(dict(format=intake.CONDITIONAL_FORMAT, scope="V1066_R12_TRANSIENT",
                    device_id=1, frame_id=frame, field_id=field, field_key="field:"+str(field),
                    signal_id=None if field==180 else field, signal_key=None if field==180 else "s",
                    observed_at_utc="2026-12-14T21:46:27.717512Z", raw_words=[123],
                    candidate_value_decimal="123",candidate_value_text=None,
                    candidate_signal_value=None if field==180 else "123",
                    quality="conditional_unapproved",archive_write_authorized=False,
                    aggregate_eligible=False,firmware_compatibility_proven=False,
                    captured_identity_status="unapproved",observed_r12=256,reference_r12=53770))
        payload=raw(*data)
        with self.assertRaises(intake.InvalidFile):
            intake.conditional_review(payload)
        with patch.object(intake,"V1066_DIGEST",sha256(payload).hexdigest()):
            report=intake.conditional_review(payload)
            self.assertEqual((report["rows"],report["signals"],report["frames"]),(68,64,4))
            self.assertFalse(report["import_available"])
            self.assertFalse(report["aggregate_eligible"])
            self.assertEqual(report["database_writes"],0)
            with self.assertRaises(intake.InvalidFile):
                intake.conditional_review(payload+b" ")
        for broken in (data[:-1],data[:-1]+[data[0]],data[:-1]+[dict(data[-1],quality="good")],
                       data[:-1]+[dict(data[-1],archive_write_authorized=True)],
                       data[:-1]+[dict(data[-1],aggregate_eligible=True)]):
            payload=raw(*broken)
            with patch.object(intake,"V1066_DIGEST",sha256(payload).hexdigest()):
                with self.assertRaises(intake.InvalidFile):
                    intake.conditional_review(payload)
        with self.assertRaises(intake.InvalidFile):
            intake.signal_audit_rows(raw(*data))

    def test_null_is_not_missing(self):
        def rows(*_):
            return [dict(device_id=1,signal_id=1,observed_at_utc=datetime(2026,1,1,0,0,0,123456),
                         value_decimal=None)]
        result = intake.signal_audit_report(raw(row(value=None),row(2,value=None)),rows)
        self.assertEqual((result["matched"],result["missing"],result["conflicting"]),(1,1,0))


if __name__ == "__main__":
    unittest.main()
