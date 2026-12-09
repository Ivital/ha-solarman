"""V154: status evidence is per device; no optimistic status on stale data."""
import sys
from pathlib import Path
from datetime import datetime,timedelta
import unittest
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/"deploy/rakurs"))
from standalone.app import telemetry_observation_state

class ObservationTests(unittest.TestCase):
    def test_states(self):
        now=datetime(2026,12,9,12)
        fresh=now-timedelta(seconds=10)
        stale=now-timedelta(seconds=121)
        for r,d,state in [(fresh,fresh,"fresh"),(fresh,stale,"raw_only"),(stale,fresh,"decoded_only"),(stale,stale,"stale"),(None,None,"no_data"),(now+timedelta(seconds=1),None,"invalid_time")]:
            with self.subTest(state=state):
                result=telemetry_observation_state(now,r,d)
                self.assertEqual(result["state"],state)
                self.assertEqual(result["raw_fresh"],r==fresh)
                self.assertEqual(result["decoded_fresh"],d==fresh)
if __name__=="__main__":unittest.main()
