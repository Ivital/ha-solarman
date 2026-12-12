"""V166 #39/#45: field-specific publication horizon and missing rows."""
import sys
import unittest
import sqlite3
import tempfile
from pathlib import Path
from datetime import date
from unittest.mock import patch
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/"deploy/rakurs"))
from standalone import weather_status as w,weather_history as n

class FieldTargetsTests(unittest.TestCase):
    def test_meteorology_target_and_recent_days_without_solar_fabrication(self):
        with tempfile.TemporaryDirectory() as d:
            p=Path(d)/"weather.sqlite"
            with sqlite3.connect(p) as c:
                c.execute("CREATE TABLE weather(stamp INTEGER PRIMARY KEY, temperature_c REAL, ghi_wh_m2 REAL)")
                lo=n.utc_day_start(date(2026,12,4))
                c.executemany("INSERT INTO weather VALUES(?,?,?)",[(lo+i*3600,2,100 if i<24 else None) for i in range(144)])
            with patch.object(n,"connect_read",side_effect=lambda path:sqlite3.connect(path)):
                r=w.archive_status(p,"weather",("temperature_c","ghi_wh_m2"),date(2026,12,4),field_targets={"temperature_c":date(2026,12,9)})
            self.assertEqual(r["fields"][0]["target_extension_days"],5)
            self.assertEqual(r["fields"][0]["hours_behind_target"],0)
            self.assertEqual(r["fields"][1]["target_extension_days"],0)
            self.assertEqual(r["fields"][1]["hours_behind_target"],0)
            self.assertEqual(len(r["days"]),90)
            self.assertEqual(r["days"][-1]["date"],"2026-12-04")
            self.assertEqual(r["days"][-1]["fields"]["ghi_wh_m2"],24)
            recent=r["recent_meteorology_days"]
            self.assertEqual(len(recent),5)
            self.assertEqual(recent[0]["date"],"2026-12-05")
            self.assertEqual(recent[-1]["date"],"2026-12-09")
            self.assertEqual(recent[-1]["fields"]["ghi_wh_m2"],0)
            self.assertEqual(recent[-1]["expected_fields"],["temperature_c"])
            self.assertEqual(recent[-1]["fields"]["temperature_c"],24)
            self.assertEqual(r["state"],"partial")
if __name__=="__main__":unittest.main()
