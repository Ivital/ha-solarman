"""Offline replay checks using real encoded RTU requests and synthetic signed power."""
from collections import Counter, defaultdict
from datetime import date, datetime, timedelta
from io import StringIO
from contextlib import redirect_stderr
from pathlib import Path
import struct
import sys
import unittest
from unittest.mock import Mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]/"deploy/rakurs"))
from standalone.modbus_wire import crc16
from test_rakurs_v100_wide_snapshot import fixture
import manual_rakurs_v166_wire_day as w


def make_profile(slot):
    rows = []
    for index, (key, (addresses, unit, signed, scale)) in enumerate(w.layout(slot).items()):
        rule = dict(mode="sum_words" if len(addresses)==4 else "numeric", scale=scale, signed=signed,
                    word_offsets=[a-addresses[0] for a in addresses])
        if len(addresses)==2:
            rule["word_order"] = [1, 0]
        if len(addresses)==4:
            rule["invalid_components"] = [65535]
        revision = w.rule_revision(rule, {}, "serial", 3, addresses[0], len(addresses))
        rows.append(dict(field_key=key, field_id=index, rule_json=rule, start_address=addresses[0],
                         word_count=len(addresses), unit=unit, signal_id=None,
                         identity_words_json={}, mapping_revision=revision))
    return w.profile(Mock(return_value=rows), dict(id=slot, serial_number="serial"))


def frame(slot=1, low=False, extra=0):
    f = fixture(True)[2][slot-1]
    words = [0]*125
    if not low:
        words[14:17] = [2300]*3
        words[25] = 5000
    for a, b in ((616,705), (622,687)):
        for i, value in enumerate([120, 100, -220, 0]):
            words[a+i-584] = value & 65535
            words[b+i-584] = (value >> 16) & 65535
    words[88:92] = [200, 0, extra, 0]
    reply = bytes([slot,3,250])+struct.pack(">125H", *words)
    f.update(response_bytes=reply+crc16(reply).to_bytes(2,"little"), fingerprint_id=f["poll_id"],
             poll_status="complete", request_count=1, response_count=1, exception_count=0,
             db_grid=0, db_ct=0, db_pv=200+extra)
    return f


class WireDay(unittest.TestCase):
    def test_crc_metadata_and_slave(self):
        f = frame()
        for change in (dict(fingerprint_id=None), dict(slave_id=2), dict(request_count=2),
                       dict(response_bytes=f["response_bytes"][:-1]+bytes([f["response_bytes"][-1]^1]))):
            with self.assertRaises(ValueError):
                w.verify({**f, **change}, 1)

    def test_phase_sign_raw_zero_voltage_and_uninstalled(self):
        for low, state in ((True,"all_low"), (False,"normal_window")):
            f = frame(low=low, extra=7)
            words = w.verify(f, 1)
            values = w.decode(words, make_profile(1))
            self.assertEqual(values["p3_0178"], -220)
            states, counts = defaultdict(Counter), Counter()
            row = w.analyse(1, f, words, values, counts, states)
            self.assertEqual(row["voltage_state"], state)
            self.assertEqual(states[state]["ct_l3_negative_l12_positive"], 1)
            self.assertEqual(states[state]["total_equal"], 1)
            self.assertEqual(counts["grid_match"], 1)
            self.assertEqual(counts["pv3_outside_nonzero"], 1)
            self.assertEqual(row["pv_minus_installed_w"], 7)

    def test_sentinel_no_ct_on_second_no_zero_substitution(self):
        f = dict(frame(2, extra=65535), db_grid=None)
        words = w.verify(f, 2)
        values = w.decode(words, make_profile(2))
        counts = Counter()
        row = w.analyse(2, f, words, values, counts, defaultdict(Counter))
        self.assertNotIn("db_ct", row)
        self.assertNotIn("pv_minus_installed_w", row)
        self.assertEqual(counts["grid_missing"], 1)
        self.assertEqual(counts["pv3_sentinel"], 1)

    def test_gaps_duplicates_mismatch_and_missing(self):
        f = frame()
        at = f["captured_at_utc"]
        for samples, end, ok in (([f],45,True), ([f],46,False), ([f,f],1,False),
                                 ([dict(f, db_grid=1)],1,False), ([],1,False)):
            with redirect_stderr(StringIO()):
                _, actual = w.export_slot(Mock(), 1, make_profile(1), samples, at, at+timedelta(seconds=end))
            self.assertEqual(actual, ok)

    def test_dst_half_open_hours_and_sql_limit(self):
        for day, hours in ((date(2026,3,29),23), (date(2026,10,25),25), (w.DAY,24)):
            lo, hi = w.bounds(day)
            query = Mock(return_value=[])
            list(w.frames(query, 2, make_profile(2), lo, hi))
            self.assertEqual(query.call_count, hours)
            for call in query.call_args_list:
                sql, params = call.args
                self.assertIn("f.captured_at_utc < %s", sql)
                self.assertEqual(sql.count("%s"), len(params))
                self.assertEqual(params[-2], lo)
                lo = params[-1]
            self.assertEqual(lo, hi)
        with self.assertRaises(ValueError):
            list(w.frames(Mock(return_value=[{}]*1501), 1, make_profile(1), *w.bounds(w.DAY)))

    def test_uid_not_nearest_stamp(self):
        at = datetime(2026,12,12)
        report = w.compare_cycles({"a":at,"b":at}, {"b":at+timedelta(seconds=3),"c":at})
        self.assertEqual([report[k] for k in ("only_1","only_2","out_of_order_or_late")], [1,1,1])

    def test_anchor_rejects_wrong_projection(self):
        fields = []
        for s in (1,2):
            def add(n, value):
                fields.append(dict(slot=s, field=f"p3_{n:04d}", state="PASS", projection_state="PASS",
                                   unit="W", frame_id=s, decoded=value, stored=value, paired_projection=value))
            add(184, 1773 if s==1 else 1321)
            for n, value in enumerate((1731,350,3619,5700), 208):
                add(n, value if s==1 else 0)
        for n, value in enumerate((751,143,879,1773), 176):
            fields.append(dict(fields[0],field=f"p3_{n:04d}",decoded=value,stored=value,paired_projection=value))
        report = dict(fields=fields, cycle=w.ANCHOR, review_mode="archive")
        self.assertEqual(w.check_anchor(report)["office_w"][-1], 5700)
        fields[-1]["paired_projection"] = 0
        with self.assertRaises(ValueError):
            w.check_anchor(report)

    def test_export_private_csv_and_rollback(self):
        from unittest.mock import MagicMock, patch
        import csv
        db = MagicMock()
        db.parallel_registered_devices.return_value = fixture(True)[0]
        lo = frame()["captured_at_utc"] - timedelta(seconds=1)
        hi = lo + timedelta(seconds=10)
        db.one.return_value = {"utc": hi}
        output = StringIO()
        with patch.object(w, "bounds", return_value=(lo, hi)), \
             patch.object(w, "profile", side_effect=[make_profile(1), make_profile(2)]), \
             patch.object(w, "frames", side_effect=lambda _, s, *args: [frame(s)]), \
             redirect_stderr(StringIO()):
            self.assertTrue(w.export_day(db, output))
            db.conn.return_value.rollback.assert_called_once()
            rows = list(csv.DictReader(StringIO(output.getvalue())))
            self.assertEqual([r["db_ct"] for r in rows], ["0", ""])
            self.assertEqual(rows[0]["response_hex"], frame()["response_bytes"].hex())
            db.parallel_registered_devices.return_value = []
            with self.assertRaises(ValueError):
                w.export_day(db, output)
            self.assertEqual(db.conn.return_value.rollback.call_count, 2)
