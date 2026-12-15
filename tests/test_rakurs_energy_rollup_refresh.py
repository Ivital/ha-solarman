from datetime import timedelta
import json
import unittest
from unittest.mock import patch,MagicMock
from test_rakurs_energy_period_rollup import DAY,record
from test_rakurs_energy_rollup_store import bundle
from standalone import energy_rollup_refresh as r


class RefreshTests(unittest.TestCase):
    def test_only_valid_days_written_and_missing_explicit(self):
        next_day=DAY+timedelta(days=1)
        b=bundle(record(DAY),{"schema":r.SCHEMA,"date":next_day.isoformat(),
                             "report":{"state":"unavailable"}})
        f=MagicMock(side_effect=[b,{"inserted":1}])
        out=r.refresh(DAY,next_day,invoke_fn=f)
        self.assertEqual(out["state"],"partial")
        self.assertEqual(out["unavailable_days"],[next_day.isoformat()])
        self.assertEqual(f.call_args_list[0].args[0],r.READER)
        self.assertEqual(f.call_args_list[1].args[0],r.WRITER)
        self.assertEqual(f.call_args_list[0].kwargs["timeout"],42)
        self.assertEqual(f.call_args_list[1].kwargs["timeout"],20)
        self.assertLess(42+20,65)
        self.assertEqual(json.loads(f.call_args_list[1].kwargs["payload"])["records"],[b["records"][0]])

    def test_check_never_invokes_writer(self):
        f=MagicMock(return_value=bundle(record(DAY)))
        self.assertEqual(r.refresh(DAY,DAY,check_only=True,invoke_fn=f)["state"],"available")
        f.assert_called_once()
        self.assertEqual(f.call_args.args[0],r.READER)

    def test_empty_coverage_never_invokes_writer(self):
        f=MagicMock(return_value=bundle({"schema":r.SCHEMA,"date":DAY.isoformat(),
                                        "report":{"state":"unavailable"}}))
        self.assertEqual(r.refresh(DAY,DAY,invoke_fn=f)["state"],"unavailable")
        f.assert_called_once()

    def test_invalid_dates_and_mixed_sources_refused(self):
        f=MagicMock(return_value=bundle(record(DAY),record(DAY+timedelta(days=1),signature="b"*64)))
        with self.assertRaises(ValueError):
            r.refresh(DAY,DAY+timedelta(days=1),invoke_fn=f)
        f.assert_called_once()
        with self.assertRaises(ValueError):
            r.refresh(DAY,DAY+timedelta(days=3),invoke_fn=f)
        f.assert_called_once()

    def test_credentials_never_inherited_from_web(self):
        with patch.dict(r.os.environ,{"RAKURS_DB_USER":"rakurs_web",
                        "RAKURS_DB_PASSWORD_FILE":"/web/secret",
                        "RAKURS_SESSION_SECRET_FILE":"/web/session"}):
            reader=r.environment(r.READER)
            writer=r.environment(r.WRITER)
        self.assertEqual(reader["RAKURS_DB_PASSWORD_FILE"],"/etc/rakurs-rollup/reader_password")
        self.assertEqual(writer["RAKURS_DB_PASSWORD_FILE"],"/etc/rakurs-rollup/mysql_password")
        for env in (reader,writer):
            self.assertNotIn("RAKURS_SESSION_SECRET_FILE",env)
            self.assertEqual(env["RAKURS_MYSQL_REQUIRE_TLS"],"1")

if __name__=="__main__":
    unittest.main()
