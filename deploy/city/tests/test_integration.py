import io,json,os,subprocess,sys,tempfile,threading,unittest,urllib.error,urllib.request,zipfile
from http.server import ThreadingHTTPServer
from pathlib import Path
ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT/"bridge"))
from edge_bridge import Bridge,handler
class FakeProc:
 def __init__(self):self.stdin=io.StringIO()
 def poll(self):return None
class Tests(unittest.TestCase):
 def test_loopback_policy_api(self):
  proc=FakeProc();b=Bridge("a"*48,proc);b.ingest('[TC_REPORT]{"status":"ready","proposals":[{"id":"P1"}]}')
  srv=ThreadingHTTPServer(("127.0.0.1",0),handler(b));t=threading.Thread(target=srv.serve_forever,daemon=True);t.start()
  base=f"http://127.0.0.1:{srv.server_port}"
  def req(path,token=None,data=None):
   headers={"Content-Type":"application/json"}
   if token is not None:headers["Authorization"]="Bearer "+token
   return urllib.request.urlopen(urllib.request.Request(base+path,headers=headers,data=json.dumps(data).encode() if data is not None else None),timeout=2)
  try:
   with self.assertRaises(urllib.error.HTTPError) as e:req("/report","wrong")
   self.assertEqual(e.exception.code,401)
   with req("/report","a"*48) as r:self.assertEqual(json.load(r)["report"]["status"],"ready")
   with req("/decision","a"*48,{"id":"P1","decision":"approve"}) as r:self.assertEqual(r.status,202)
   self.assertIn('scriptevent thoth:decision',proc.stdin.getvalue())
   with self.assertRaises(urllib.error.HTTPError) as e:req("/decision","a"*48,{"id":"P2","decision":"approve"})
   self.assertEqual(e.exception.code,400)
   with req("/rehearse","a"*48,{"player":"Guest","destination":2}) as r:self.assertEqual(r.status,202)
   self.assertIn("scriptevent thoth:rehearse",proc.stdin.getvalue())
   for bad in [{"player":"Guest\\nstop","destination":2},{"player":"Guest","destination":True},{"player":"Guest","destination":4}]:
    with self.assertRaises(urllib.error.HTTPError) as e:req("/rehearse","a"*48,bad)
    self.assertEqual(e.exception.code,400)
   with req("/address","a"*48,{"text":"Welcome to the city."}) as r:self.assertEqual(r.status,202)
  finally:srv.shutdown();srv.server_close()
 def test_installer_fresh_world_and_refusal(self):
  with tempfile.TemporaryDirectory() as tmp:
   d=Path(tmp);bds=d/"bds";bds.mkdir();(bds/"bedrock_server").touch();(bds/"server.properties").write_text("server-name=Test\n")
   empty=d/"blank.mcworld"
   with zipfile.ZipFile(empty,"w") as z:z.writestr("level.dat",b"test-only");z.writestr("db/CURRENT","test-only")
   pack=d/"p.mcpack";m=json.loads((ROOT/"behavior_pack/manifest.json").read_text())
   with zipfile.ZipFile(pack,"w") as z:z.writestr("manifest.json",json.dumps(m));z.writestr("scripts/main.js","//test")
   cmd=[sys.executable,str(ROOT/"bridge/install_city.py"),"--bds-dir",str(bds),"--flat-world",str(empty),"--pack",str(pack),"--confirm-new-flat"]
   r=subprocess.run(cmd,capture_output=True,text=True);self.assertEqual(r.returncode,0,r.stderr+r.stdout)
   ref=json.loads((bds/"worlds/TwoHorizonsLiving/world_behavior_packs.json").read_text())
   self.assertEqual(ref[0]["pack_id"],m["header"]["uuid"]);self.assertIn("allow-list=true",(bds/"server.properties").read_text());self.assertTrue((bds/"server.properties.before-thoth").exists())
   r=subprocess.run(cmd,capture_output=True,text=True);self.assertNotEqual(r.returncode,0)
if __name__=="__main__":unittest.main()
