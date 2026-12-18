"""Offline tests for the first independently corroborated V105.3 fields."""
import json
from pathlib import Path
import sys
import unittest
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/"deploy/rakurs"))
from standalone import commission_v1053_topology as m
from standalone.verified_decode import decode_words

class TopologyTests(unittest.TestCase):
    def test_observed_pair(self):
        for device,words in ((1,{336:0x0403,344:0,550:0x0a00}),
                             (2,{336:0x0801,344:0,550:0x0800})):
            for address,raw in words.items():
                with self.subTest(device=device,address=address):
                    self.assertTrue(m.topology_ok(device,address,raw))
                    number,value,state=decode_words([raw],m.FIELDS[address][2])
                    self.assertEqual(state,"good")
                    self.assertIsNone(number)
                    self.assertEqual(json.loads(value)["raw"],f"0x{raw:04X}")
    def test_wrong_member_or_source_rejected(self):
        for device,address,raw in ((1,336,0x0801),(2,336,0x0403),
                                   (1,336,0x0402),(1,336,0x0503),
                                   (1,344,1),(2,344,1),
                                   (1,550,0x0800),(2,550,0x0a00),
                                   (3,336,0x0403),(1,999,0),(1,336,-1)):
            with self.subTest(device=device,address=address,raw=raw):
                self.assertFalse(m.topology_ok(device,address,raw))
    def test_unknown_bits_preserved(self):
        number,value,state=decode_words([0x0a01],m.FIELDS[550][2])
        self.assertEqual(state,"good")
        self.assertEqual(json.loads(value)["bits"],[0,9,11])
        self.assertIn("bit 0",json.loads(value)["labels"])
    def test_meter2_grid_and_load_flags_v1057(self):
        _,value,state=decode_words([6],m.FIELDS[344][2])
        self.assertEqual(state,"good")
        self.assertEqual(json.loads(value)["bits"],[1,2])
        self.assertEqual(json.loads(value)["labels"],[
            "Extra meter2 for grid tie enable","Extra meter2 for load enable"])
        self.assertTrue(m.topology_ok(1,344,6))
        _,value,state=decode_words([8],m.FIELDS[344][2])
        self.assertEqual(state,"good")
        self.assertEqual(json.loads(value)["labels"],["bit 3"])
    def test_scope(self):
        self.assertEqual(set(m.FIELDS),{336,344,550})
        self.assertEqual(m.NEW_FIELDS,3)
        self.assertEqual(m.NEW_BINDINGS,6)
        self.assertEqual(m.BASE_FIELDS+m.NEW_FIELDS,630)
        self.assertEqual(m.BASE_BINDINGS+m.NEW_BINDINGS,432)
