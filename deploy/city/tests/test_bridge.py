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

from edge_bridge import task_command, announce_command, CHAT, Bridge
class TestThothBridge(unittest.TestCase):
 def test_task_command(self):
  self.assertEqual(task_command({"text":"Reviewing submissions"}),'scriptevent thoth:task {"text":"Reviewing submissions"}')
  for bad in [{"text":""},{"text":"x"*121},{"text":"a\nb"},{"text":"ok","extra":1},"x"]:
   try:task_command(bad);self.fail("accepted "+repr(bad))
   except ValueError:pass
 def test_announce_command(self):
  cmd=announce_command({"text":"He said \"hi\""})
  self.assertTrue(cmd.startswith("tellraw @a "))
  self.assertIn("Thoth:",cmd)
  self.assertIn("\\u00a7",cmd)
  for bad in [{"text":""},{"text":"x"*241},{}]:
   try:announce_command(bad);self.fail("accepted "+repr(bad))
   except ValueError:pass
 def test_chat_ingest(self):
  class P:
   def poll(self):return 0
  b=Bridge("t",P())
  b.ingest('[INFO] [TC_CHAT]{"player":"Gad","text":"Thoth, how is the city?"}\n')
  b.ingest('[TC_CHAT]{"player":"Gad"}')
  b.ingest('[TC_CHAT]{"text":"   "}')
  self.assertEqual(list(b.chat),[{"player":"Gad","text":"Thoth, how is the city?"}])
