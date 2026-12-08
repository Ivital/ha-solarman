import sys
import unittest
from pathlib import Path
from decimal import Decimal
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/"deploy/rakurs"))
from standalone.ops.review_v125_document_fields import decode

class DocumentFieldTests(unittest.TestCase):
    def test_bms_temperature_requires_source(self):
        self.assertEqual(decode("bms_temp",[1210],"0.1",[67,5390]),(Decimal(21),"candidate"))
        self.assertEqual(decode("bms_temp",[0],"0.1",[0,0]),(None,"bms_source_unavailable"))
        self.assertEqual(decode("bms_temp",[0],"0.1",[67,5390]),(None,"out_of_range"))
    def test_signed_and_unsigned_word_pairs(self):
        self.assertEqual(decode("s32",[65535,65535],"1"),(Decimal(-1),"candidate"))
        self.assertEqual(decode("u32",[1,2],"0.1"),(Decimal("13107.3"),"candidate"))
        self.assertEqual(decode("u32",[65535,65535],"1"),(None,"all_ones"))
    def test_control_status_and_hex(self):
        self.assertEqual(decode("enum01",[1],"1"),(1,"candidate"))
        self.assertEqual(decode("low_nibble01",[17],"1"),(1,"candidate"))
        self.assertEqual(decode("enum01",[17],"1"),(None,"unknown_enum"))
        self.assertEqual(decode("hex",[65535],"1"),("0xFFFF","raw_bitmask_only"))
