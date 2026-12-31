#!/usr/bin/env python3
"""Local-only policy gateway; owns the official BDS child process, no LLM."""
import argparse, hmac, json, os, re, signal, subprocess, sys, threading, time, urllib.request
from collections import deque
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
REPORT="[TC_REPORT]"; DECISION="[TC_DECISION]"; CHAT="[TC_CHAT]"
def parse_line(line, marker=REPORT):
    i=line.find(marker)
    if i<0:return None
    try:
        d,_=json.JSONDecoder().raw_decode(line[i+len(marker):].lstrip())
        return d if isinstance(d,dict) else None
    except ValueError:return None
def decision_command(data):
    if not isinstance(data,dict) or set(data)!={"id","decision"}:raise ValueError("Expected id and decision only")
    pid,decision=data["id"],data["decision"]
    if not isinstance(pid,str) or not re.fullmatch(r"P[0-9]{1,9}",pid) or decision not in ("approve","reject"):raise ValueError("Invalid decision")
    return "scriptevent thoth:decision "+json.dumps({"id":pid,"decision":decision},separators=(",",":"))
def address_command(data):
    if not isinstance(data,dict) or set(data)!={"text"}:raise ValueError("Expected text only")
    text=data["text"]
    if not isinstance(text,str) or not 1<=len(text)<=400 or any(ord(c)<32 for c in text):raise ValueError("Invalid address")
    return "scriptevent thoth:address "+json.dumps({"text":text},ensure_ascii=True,separators=(",",":"))
def rehearse_command(data):
    if not isinstance(data, dict) or set(data) != {"player", "destination"}:
        raise ValueError("Expected player and destination")
    if not isinstance(data["player"], str) or not re.fullmatch(r"[A-Za-z0-9_. #()-]{1,32}", data["player"]):
        raise ValueError("Invalid player")
    if type(data["destination"]) is not int or not 0 <= data["destination"] < 4:
        raise ValueError("Unknown destination")
    return "scriptevent thoth:rehearse " + json.dumps(data, separators=(",", ":"))

def task_command(data):
    if not isinstance(data,dict) or set(data)!={"text"}:raise ValueError("Expected text only")
    text=data["text"]
    if not isinstance(text,str) or not 1<=len(text)<=120 or any(ord(c)<32 for c in text):raise ValueError("Invalid task text")
    return "scriptevent thoth:task "+json.dumps({"text":text},ensure_ascii=True,separators=(",",":"))
def announce_command(data):
    if not isinstance(data,dict) or set(data)!={"text"}:raise ValueError("Expected text only")
    text=data["text"]
    if not isinstance(text,str) or not 1<=len(text)<=240 or any(ord(c)<32 for c in text):raise ValueError("Invalid announcement")
    return 'tellraw @a '+json.dumps({"rawtext":[{"text":"§6Thoth: §f"+text}]},ensure_ascii=True,separators=(",",":"))
class Bridge:
    def __init__(self,token,proc):
        self.token=token;self.proc=proc;self.report=None;self.report_at=None;self.last_result=None;self.lock=threading.RLock()
        self.chat=deque(maxlen=50)
    def submit(self,cmd):
        if self.proc.poll() is not None:raise RuntimeError("Bedrock server is stopped")
        if "\n" in cmd or "\r" in cmd:raise ValueError("Multiline commands forbidden")
        with self.lock:self.proc.stdin.write(cmd+"\n");self.proc.stdin.flush()
    def ingest(self,line):
        r=parse_line(line);d=parse_line(line,DECISION);c=parse_line(line,CHAT)
        with self.lock:
            if r is not None:self.report=r;self.report_at=time.time()
            if d is not None:self.last_result=d
            if isinstance(c,dict) and isinstance(c.get("player"),str) and isinstance(c.get("text"),str) and c["text"].strip():
                self.chat.append({"player":c["player"][:64],"text":c["text"][:400]})
    def read_report(self):
        with self.lock:
            return {"report":self.report,"ageSeconds":round(time.time()-self.report_at,2) if self.report_at else None,"lastDecision":self.last_result}
    def reader(self):
        for line in self.proc.stdout:
            print(line,end="",flush=True);self.ingest(line)
    def tail(self,path,stop):
        """Optional fallback for BDS versions routing content warnings only to a file."""
        f=None
        while not stop.is_set():
            try:
                if f is None:f=open(path,encoding="utf-8",errors="replace");f.seek(0,os.SEEK_END)
                line=f.readline()
                if line:self.ingest(line)
                else:stop.wait(.25)
            except OSError:
                if f:f.close();f=None
                stop.wait(1)
        if f:f.close()
def handler(bridge):
    class H(BaseHTTPRequestHandler):
        def reply(self,code,payload):
            body=json.dumps(payload,separators=(",",":")).encode()
            self.send_response(code);self.send_header("Content-Type","application/json");self.send_header("Content-Length",str(len(body)));self.end_headers();self.wfile.write(body)
        def authorized(self):
            ok=hmac.compare_digest(self.headers.get("Authorization",""),"Bearer "+bridge.token)
            if not ok:self.reply(401,{"error":"unauthorized"})
            return ok
        def do_GET(self):
            if not self.authorized():return
            if self.path=="/health":self.reply(200,{"running":bridge.proc.poll() is None,"hasReport":bridge.report is not None});return
            if self.path=="/report":self.reply(200,bridge.read_report());return
            self.reply(404,{"error":"not found"})
        def do_POST(self):
            if not self.authorized():return
            if self.path=="/refresh":
                try:bridge.submit("scriptevent thoth:status");self.reply(202,{"queued":True})
                except Exception as e:self.reply(503,{"error":str(e)})
                return
            if self.path not in ("/decision","/address","/task","/announce","/rehearse"):self.reply(404,{"error":"not found"});return
            try:
                n=int(self.headers.get("Content-Length","0"))
                if n<1 or n>4096:raise ValueError("Request body must be 1–4096 bytes")
                data=json.loads(self.rfile.read(n))
                if self.path == "/rehearse":
                    bridge.submit(rehearse_command(data))
                    self.reply(202, {"queued": True})
                    return
                if self.path=="/task":
                    bridge.submit(task_command(data));self.reply(202,{"queued":True});return
                if self.path=="/announce":
                    bridge.submit(announce_command(data));self.reply(202,{"queued":True});return
                if self.path=="/address":
                    bridge.submit(address_command(data));self.reply(202,{"queued":True,"note":"Governor address will be used on the next Thoth interaction."});return
                cmd=decision_command(data)
                with bridge.lock:
                    if not bridge.report or bridge.report.get("status")!="ready":raise ValueError("No ready world report. Refresh first.")
                    if not bridge.report_at or time.time()-bridge.report_at>600:raise ValueError("World report is stale. Refresh first.")
                    if not any(p.get("id")==data["id"] for p in bridge.report.get("proposals",[])):raise ValueError("Proposal is not pending in latest report")
                bridge.submit(cmd);self.reply(202,{"queued":True,"id":data["id"],"note":"Check /report for actual decision result."})
            except (ValueError,TypeError,json.JSONDecodeError) as e:self.reply(400,{"error":str(e)})
            except Exception as e:self.reply(503,{"error":str(e)})
    return H
def main():
    p=argparse.ArgumentParser();p.add_argument("--bds-dir",required=True);p.add_argument("--port",type=int,default=8769);p.add_argument("--content-log");p.add_argument("--interactive",action="store_true");p.add_argument("--extra-host",help="Additional bind address (e.g. the Docker bridge gateway); retried until it exists");p.add_argument("--console-fifo",help="Owner-only FIFO; each line is sent to the BDS console");args=p.parse_args()
    token=os.environ.get("THOTH_CITY_TOKEN","")
    if len(token)<32:sys.exit("Set THOTH_CITY_TOKEN to a private random value at least 32 characters long.")
    directory=Path(args.bds_dir).resolve();exe=directory/"bedrock_server"
    if not exe.is_file():sys.exit("Official Bedrock server binary not found: "+str(exe))
    env=os.environ.copy();env.pop("THOTH_CITY_TOKEN",None);env["LD_LIBRARY_PATH"]=str(directory)+(":"+env["LD_LIBRARY_PATH"] if env.get("LD_LIBRARY_PATH") else "")
    proc=subprocess.Popen([str(exe)],cwd=directory,env=env,stdin=subprocess.PIPE,stdout=subprocess.PIPE,stderr=subprocess.STDOUT,text=True,bufsize=1)
    b=Bridge(token,proc);threading.Thread(target=b.reader,daemon=True).start();stop=threading.Event()
    if args.content_log:threading.Thread(target=b.tail,args=(args.content_log,stop),daemon=True).start()
    if args.interactive:
        def console():
            for line in sys.stdin:
                try:b.submit(line.rstrip("\r\n"))
                except Exception as e:print("console:",e,file=sys.stderr)
        threading.Thread(target=console,daemon=True).start()
    http=ThreadingHTTPServer(("127.0.0.1",args.port),handler(b));http.timeout=1
    if args.extra_host:
        def extra():
            while not stop.is_set():
                try:srv=ThreadingHTTPServer((args.extra_host,args.port),handler(b))
                except OSError:stop.wait(5);continue
                print(f"Thoth city bridge also listening on {args.extra_host}:{args.port}",flush=True)
                srv.timeout=1
                while not stop.is_set():srv.handle_request()
                srv.server_close();return
        threading.Thread(target=extra,daemon=True).start()
    if args.console_fifo:
        fifo=Path(args.console_fifo)
        if not fifo.exists():os.mkfifo(fifo,0o600)
        if not fifo.is_fifo() or fifo.stat().st_uid!=os.getuid() or fifo.stat().st_mode&0o077:sys.exit("Console FIFO must be an owner-only FIFO: "+str(fifo))
        def fifo_console():
            while not stop.is_set():
                with open(fifo,encoding="utf-8") as f:
                    for line in f:
                        try:b.submit(line.rstrip("\r\n"))
                        except Exception as e:print("console:",e,file=sys.stderr)
        threading.Thread(target=fifo_console,daemon=True).start()
    brain=os.environ.get("THOTH_BRAIN_URL","").rstrip("/");chat_key=os.environ.get("THOTH_CHAT_KEY","")
    if brain and chat_key:
        # Minecraft chat -> Thoth's unified conversation -> spoken back in-world.
        # Tasks created this way stay approval-gated (autostart never sent as true).
        def chat_worker():
            token=[None,0.0]
            def bearer():
                if token[0] and time.time()<token[1]:return token[0]
                req=urllib.request.Request(brain+"/v1/edge/session",data=json.dumps({"secret":chat_key}).encode(),
                                           headers={"Content-Type":"application/json"},method="POST")
                with urllib.request.urlopen(req,timeout=10) as res:t=json.load(res)["access_token"]
                token[0]=t;token[1]=time.time()+36000;return t
            while not stop.is_set():
                item=None
                with b.lock:
                    if b.chat:item=b.chat.popleft()
                if item is None:stop.wait(.4);continue
                try:
                    body=json.dumps({"text":item["player"]+": "+item["text"],"source":"minecraft","autostart":False}).encode()
                    req=urllib.request.Request(brain+"/v1/thoth/chat",data=body,
                                               headers={"Authorization":"Bearer "+bearer(),"Content-Type":"application/json"},method="POST")
                    with urllib.request.urlopen(req,timeout=90) as res:r=json.load(res)
                    if r.get("mode")=="reply" and r.get("reply"):
                        b.submit(announce_command({"text":str(r["reply"])[:240]}))
                    else:
                        title=str((r.get("task") or {}).get("title") or "your request")[:120]
                        try:b.submit(task_command({"text":title}))
                        except Exception:pass
                        b.submit(announce_command({"text":"I've queued \""+title[:160]+'" — awaiting your approval.'}))
                except Exception as e:
                    print("chat relay:",e,file=sys.stderr)
                    try:b.submit(announce_command({"text":"I can't reach my mind right now — try again shortly."}))
                    except Exception:pass
        threading.Thread(target=chat_worker,daemon=True).start()
        print("Thoth chat relay enabled -> "+brain,flush=True)
    def stopping(*_):stop.set()
    signal.signal(signal.SIGINT,stopping);signal.signal(signal.SIGTERM,stopping)
    print(f"Thoth city bridge listening only on 127.0.0.1:{args.port}",flush=True)
    try:
        while not stop.is_set() and proc.poll() is None:http.handle_request()
    finally:
        stop.set();http.server_close()
        if proc.poll() is None:
            try:b.submit("stop");proc.wait(timeout=25)
            except Exception:proc.terminate();proc.wait(timeout=10)
if __name__=="__main__":main()
