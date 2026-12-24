import unittest,sys
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/"bridge"))
from edge_bridge import parse_line, decision_command, address_command
class TestBridge(unittest.TestCase):
 def test_parse(self):
  self.assertEqual(parse_line('[2026 INFO] [TC_REPORT]{"status":"ready","day":3}\n'),{"status":"ready","day":3})
  self.assertIsNone(parse_line('no report'))
  self.assertIsNone(parse_line('[TC_REPORT]{broken'))
 def test_command(self):
  self.assertEqual(decision_command({"id":"P4","decision":"approve"}),'scriptevent thoth:decision {"id":"P4","decision":"approve"}')
  for data in [{"id":"P1\nstop","decision":"approve"},{"id":"P1","decision":"op"}, {"id":"P1","decision":"approve","command":"stop"}]:
   with self.assertRaises(ValueError):decision_command(data)
 def test_address(self):
  self.assertEqual(address_command({"text":"Welcome visitor."}),'scriptevent thoth:address {"text":"Welcome visitor."}')
  with self.assertRaises(ValueError):address_command({"text":"hi\nstop"})
if __name__=="__main__":unittest.main()
