#!/usr/bin/env python3
"""Opt-in Edge Brain latency benchmarks. Run on the actual Ubuntu host/container."""
from __future__ import annotations

import argparse
import io
import json
import math
import os
from pathlib import Path
import platform
import secrets
import statistics
import subprocess
import sys
import tempfile
import time
from urllib.parse import urlsplit, urlencode
from urllib.request import Request, build_opener, ProxyHandler, HTTPRedirectHandler
import wave

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
NS = 1_000_000_000
clock = time.perf_counter_ns


def seconds(start):
    return (clock() - start) / NS


def available_mib():
    try:
        return int(next(line.split()[1] for line in Path("/proc/meminfo").read_text().splitlines()
                        if line.startswith("MemAvailable:"))) / 1024
    except (StopIteration, OSError, ValueError):
        return None


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


def local_url(value):
    parsed = urlsplit(value)
    import ipaddress
    try:
        addr = ipaddress.ip_address(parsed.hostname or "")
        allowed = addr.is_loopback or (addr.is_private and not addr.is_unspecified and not addr.is_link_local)
    except ValueError:
        allowed = parsed.hostname in {"localhost", "host.docker.internal"}
    if not allowed or parsed.scheme not in {"http", "https"} or parsed.username or parsed.password or parsed.query or parsed.fragment:
        raise ValueError("Use a local/private endpoint; no hosted inference or credentials in URLs")
    return value.rstrip("/")


class HTTP:
    def __init__(self, url, timeout=300, token="", api_key=""):
        self.base = local_url(url)
        self.timeout = timeout
        self.token = token
        self.api_key = api_key
        self.opener = build_opener(ProxyHandler({}), NoRedirect())

    def request(self, path, body=None, raw=None, mime="application/json"):
        headers = {"Accept": "application/json"}
        if self.token:
            headers["Authorization"] = "Bearer " + self.token
        if self.api_key:
            headers["X-API-Key"] = self.api_key
        data = raw if raw is not None else (json.dumps(body).encode() if body is not None else None)
        if data is not None:
            headers["Content-Type"] = mime
        return self.opener.open(Request(self.base + path, data=data, headers=headers), timeout=self.timeout)

    def get(self, path):
        with self.request(path) as r:
            return json.load(r)

    def post(self, path, body):
        with self.request(path, body) as r:
            return json.load(r)


class Report:
    def __init__(self):
        self.samples = []

    def add(self, operation, elapsed_s=None, status="ok", **details):
        row = dict(operation=operation, status=status, elapsed_s=elapsed_s, **details)
        self.samples.append(row)
        print(json.dumps(row, default=str), flush=True)
        return row

    def run(self, operation, fn, **details):
        before = available_mib()
        started = clock()
        try:
            result = fn() or {}
            return self.add(operation, seconds(started), **details,
                            ram_available_before_mib=before,
                            ram_available_after_mib=available_mib(), **result)
        except Exception as exc:
            return self.add(operation, seconds(started), "error", **details,
                            error_type=type(exc).__name__,http_status=getattr(exc,"code",None))

    def summary(self):
        groups = {}
        for row in self.samples:
            key = (row["operation"], row.get("model"), row.get("endpoint"),
                   row.get("prompt_target"), row.get("max_output"), row.get("mode"),
                   row.get("audio_target_s"), row.get("load"))
            groups.setdefault(key, []).append(row)
        out = []
        for key, rows in groups.items():
            values = sorted(r["elapsed_s"] for r in rows if r["status"] == "ok" and r["elapsed_s"] is not None)
            if values:
                out.append(dict(zip(("operation", "model", "endpoint", "prompt_target", "max_output",
                                     "mode", "audio_target_s", "load"), key),
                                n=len(values), failures=len(rows)-len(values),
                                p50_s=statistics.median(values),
                                p95_s=values[math.ceil(.95*len(values))-1], max_s=max(values),
                                other_metrics={metric: {"n": len(v), "p50": statistics.median(v),
                                    "p95": v[math.ceil(.95*len(v))-1]}
                                    for metric in ("ttft_s","first_visible_s","load_duration_s","prompt_eval_duration_s",
                                                   "eval_duration_s","prompt_tokens","generated_tokens","generation_tps",
                                                   "prompt_tps","rtf","ram_available_after_mib","commit_to_transcript_s","commit_to_first_text_s",
                                                   "commit_to_first_audio_s","commit_to_done_s","server_cycle_to_save_s",
                                                   "server_queue_s","server_browse_s","server_accept_to_first_s","server_accept_to_done_s","to_review_s")
                                    if (v := sorted(r[metric] for r in rows if r["status"]=="ok"
                                                   and isinstance(r.get(metric),(int,float))))}))
            else:
                out.append(dict(operation=key[0], n=0, failures=len(rows)))
        return out


def prompt(target):
    # A unique prefix prevents reuse of a long common KV prefix. Token target is
    # approximate; server-reported evaluated tokens are authoritative.
    words = "apple garden table river yellow morning paper cloud mountain street "
    return ("Benchmark " + secrets.token_hex(12) + ". Read the context below.\n" +
            (words * math.ceil(target/10))[:target*7] +
            "\nWrite a detailed numbered list of unrelated neutral facts until the output limit. "
            "Do not summarize or repeat the context.")


def ollama_generate(http, model, target, limit, think=None, keep_alive="10m"):
    body = dict(model=model, prompt=prompt(target), stream=True, keep_alive=keep_alive,
                options=dict(num_predict=limit, temperature=0, num_ctx=max(2048, target+limit+1024)))
    if think is not None:
        body["think"] = think
    started = clock()
    first_token = first_visible = None
    final = {}
    hidden_chars = 0
    with http.request("/api/generate", body) as response:
        for line in response:
            frame = json.loads(line)
            if frame.get("error"):
                raise RuntimeError("Ollama generation failed")
            if frame.get("thinking") or frame.get("response"):
                if first_token is None:
                    first_token = seconds(started)
            hidden_chars += len(frame.get("thinking", ""))
            if frame.get("response") and first_visible is None:
                first_visible = seconds(started)
            if frame.get("done"):
                final = frame
    if not final:
        raise RuntimeError("Missing final Ollama stats")
    data = dict(ttft_s=first_token, first_visible_s=first_visible, hidden_chars=hidden_chars,
                prompt_tokens=final.get("prompt_eval_count"), generated_tokens=final.get("eval_count"),
                finish_reason=final.get("done_reason"))
    for key in ("total_duration", "load_duration", "prompt_eval_duration", "eval_duration"):
        if key in final:
            data[key+"_s"] = final[key]/NS
    if data.get("eval_duration_s"):
        data["generation_tps"] = data["generated_tokens"]/data["eval_duration_s"]
    if data.get("prompt_eval_duration_s"):
        data["prompt_tps"] = data["prompt_tokens"]/data["prompt_eval_duration_s"]
    return data


def ollama_models(report, args):
    http = HTTP(args.ollama_url, args.timeout)
    for model in args.ollama_model:
        for target in args.prompts:
            for limit in args.outputs:
                # Primer uses the same context window, so warm tests do not
                # accidentally reload the runner due to a context-size change.
                if args.cold:
                    for _ in range(args.repeats):
                        try:
                            http.post("/api/generate", {"model":model,"keep_alive":0})
                            active=http.get("/api/ps").get("models",[])
                            names={model, model+":latest"} if ":" not in model else {model}
                            if any(names.intersection((m.get("name"),m.get("model"))) for m in active):
                                raise RuntimeError("Model still loaded")
                        except Exception as exc:
                            report.add("ollama.unload",status="error",model=model,error_type=type(exc).__name__)
                            continue
                        report.run("ollama.generate",lambda:ollama_generate(http,model,target,limit,args.think),
                                   model=model,endpoint="ollama",prompt_target=target,max_output=limit,load="unloaded")
                try:
                    loaded = dict(model=model,prompt="Warm runner",stream=False,keep_alive="10m",
                                  options=dict(num_predict=1,num_ctx=max(2048,target+limit+1024)))
                    if args.think is not None:
                        loaded["think"]=args.think
                    http.post("/api/generate", loaded)
                except Exception as exc:
                    report.add("ollama.prime",status="error",model=model,error_type=type(exc).__name__)
                    continue
                for _ in range(args.repeats):
                    report.run("ollama.generate", lambda: ollama_generate(http,model,target,limit,args.think),
                               model=model,endpoint="ollama",prompt_target=target,max_output=limit,load="resident")
                try:
                    active = http.get("/api/ps").get("models", [])
                    for m in active:
                        report.add("ollama.residency", model=m.get("name"), size_bytes=m.get("size"),
                                   size_vram_bytes=m.get("size_vram"), context_length=m.get("context_length"))
                except Exception as exc:
                    report.add("ollama.residency",status="error",error_type=type(exc).__name__)


def openai_stream(http, model, target, limit, fast=False):
    t = clock()
    first = first_visible = None
    usage, finish, timings = {}, None, {}
    chunks, visible = 0, 0
    body = dict(model=model, messages=[{"role":"user","content":prompt(target)}],
                stream=True, temperature=0, max_tokens=limit, stream_options={"include_usage":True})
    if fast:
        body["chat_template_kwargs"]={"enable_thinking":False}
    with http.request("/chat/completions", body) as response:
        for raw in response:
            line = raw.decode().strip()
            if not line.startswith("data:"):
                continue
            payload = line[5:].strip()
            if payload == "[DONE]":
                break
            frame = json.loads(payload)
            if frame.get("error"):
                raise RuntimeError("Model stream returned error")
            usage = frame.get("usage") or usage
            timings = frame.get("timings") or timings
            for choice in frame.get("choices", []):
                delta = choice.get("delta", {})
                content = delta.get("content") or ""
                reasoning = delta.get("reasoning_content") or delta.get("reasoning") or ""
                if content or reasoning:
                    chunks += 1
                    if first is None:
                        first = seconds(t)
                if content:
                    visible += len(content)
                    if first_visible is None:
                        first_visible = seconds(t)
                finish = choice.get("finish_reason") or finish
    if not finish and not chunks:
        raise RuntimeError("No completion")
    return dict(ttft_s=first, first_visible_s=first_visible,prompt_tokens=usage.get("prompt_tokens"),
                generated_tokens=usage.get("completion_tokens"),visible_chars=visible,
                stream_chunks=chunks,finish_reason=finish,server_timings=timings)


def compatible_models(report,args):
    for role,url,model in (("chat",args.chat_url,args.chat_model),("reason",args.reason_url,args.reason_model)):
        if not url:
            continue
        http=HTTP(url,args.timeout)
        for target in args.prompts:
            for limit in args.outputs:
                for n in range(args.repeats):
                    report.run("compatible.generate",lambda:openai_stream(http,model,target,limit,role=="chat"),
                               model=model,endpoint=role,prompt_target=target,max_output=limit,
                               load="first-request" if n==0 else "repeated")


def concurrent_models(report,args):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier
    for _ in range(args.repeats):
        barrier=Barrier(2)
        def run(role,url,model,target,limit):
            barrier.wait(timeout=10)
            return report.run("compatible.generate.concurrent",lambda:openai_stream(
                HTTP(url,args.timeout),model,target,limit,role=="chat"),
                model=model,endpoint=role,prompt_target=target,max_output=limit,mode="overlap")
        with ThreadPoolExecutor(max_workers=2) as pool:
            chat=pool.submit(run,"chat",args.chat_url,args.chat_model,min(args.prompts),min(args.outputs))
            reason=pool.submit(run,"reason",args.reason_url,args.reason_model,max(args.prompts),max(args.outputs))
            chat.result();reason.result()


def native_startup(report,args):
    for service in args.restart_native:
        compose=["docker","compose","--project-directory",str(Path(args.compose_dir).resolve()),"--profile","thoth-chat"]
        if service=="vulkan":
            stop=["systemctl","--user","stop","thothcraft-vulkan.service"]
            start=["systemctl","--user","start","thothcraft-vulkan.service"]
        else:
            stop=compose+["stop","chat-llm"]
            start=compose+["up","-d","--no-deps","chat-llm"]
        def ready():
            try:
                if service=="vulkan":
                    health=HTTP("http://127.0.0.1:18881",2).get("/health")
                    return health.get("status")=="ok"
                check=compose+["exec","-T","brain","python","-c",
                    "import urllib.request,json; assert json.load(urllib.request.urlopen('http://127.0.0.1:18883/health',timeout=2))['status']=='ok'"]
                return subprocess.run(check,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,timeout=5).returncode==0
            except Exception:
                return False
        for _ in range(args.repeats):
            stopped=subprocess.run(stop,timeout=60,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
            if stopped.returncode:
                report.add("native.stop",status="error",endpoint=service)
                continue
            def load():
                subprocess.run(start,check=True,timeout=args.timeout,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
                poll_until(ready,bool,args.timeout,.25)
                return {"ready":True}
            report.run("native.start_to_ready",load,endpoint=service,load="process-unloaded")


def file_store(report,args):
    from server.thoth.working_context import Store, WorkingContext
    from server.thoth.events import Events
    from server.thoth.plugins import embed, work
    with tempfile.TemporaryDirectory(prefix="thoth-latency-") as d:
        store=Store(999999999,d)
        try:
            now=time.time()
            for i in range(args.records):
                store.observe(f"seed:{i}","bench","event","Synthetic benchmark evidence "*10)
            events=Events(store)
            for n in range(args.repeats):
                evidence=store.evidence(now-1,time.time()+1)
                report.run("embedding.lexical_hash",lambda:{"dimensions":len(embed("synthetic prompt with several terms"))})
                report.run("embedding.lexical_search",lambda:{"returned_bytes":len(work("embeddings","benchmark",evidence,[])),"rows":len(evidence)})
                ctx=WorkingContext(revision=n+1,current_situation={"summary":"sample "*500})
                report.run("memory.observe",lambda:(store.observe(f"new:{n}","bench","event","sample"),{})[1])
                report.run("memory.retrieve_evidence",lambda:{"rows":len(store.evidence(now-1,time.time()+1))})
                report.run("memory.save_context",lambda:(store.save(ctx,time.time()),{})[1])
                report.run("memory.load_context",lambda:{"revision":store.context().revision})
                report.run("memory.serialize_prompt",lambda:{"bytes":len(json.dumps(
                    {"context":store.context().model_dump(),"evidence":store.evidence(now-1,time.time()+1)}).encode())})
                report.run("events.persist",lambda:{"seq":events.emit("benchmark",str(n),"bench",value="sample")})
                p=Path(d)/"test.txt"
                data=b"a"*args.file_bytes
                def edit():
                    p.write_bytes(data)
                    with p.open("r+b") as f:
                        f.seek(0);f.write(b"b");f.flush();os.fsync(f.fileno())
                    assert p.read_bytes()==b"b"+data[1:]
                    return {"bytes":len(data),"verified":True}
                report.run("file.write_edit_fsync_read_verify",edit)
        finally:
            store.db.close()


SPEECH = "The benchmark measures speech recognition and voice generation on the local computer. Today's test uses synthetic text, not personal information."


def wav_length(data):
    with wave.open(io.BytesIO(data),"rb") as w:
        return w.getnframes()/w.getframerate()


def wav_clip(data, length):
    with wave.open(io.BytesIO(data),"rb") as w:
        p=w.getparams()
        audio=w.readframes(w.getnframes())
    if not audio:
        raise ValueError("Empty WAV")
    frames=int(length*p.framerate)
    size=frames*p.nchannels*p.sampwidth
    repeated=(audio*math.ceil(size/len(audio)))[:size]
    out=io.BytesIO()
    with wave.open(out,"wb") as w:
        w.setparams(p)
        w.writeframes(repeated)
    return out.getvalue()


def speech_suite(report,args,api=None):
    if api:
        def synth(txt):
            with api.request("/v1/thoth/voice/synthesize",{"text":txt}) as r:
                return r.read()
        def transcribe(data):
            with api.request("/v1/thoth/voice/transcribe",raw=data,mime="audio/wav") as r:
                return json.load(r)["text"]
        mode="api"
    else:
        from server.local_media import synthesize, transcribe_segments, speech_model
        def synth(txt): return synthesize(txt,voice="en")
        def transcribe(data): return " ".join(x.text for x in transcribe_segments(data,maximum_seconds=60))
        mode="local"
        report.run("asr.model_load",lambda:(speech_model(),{})[1],mode=mode)
        try:
            from PIL import Image, ImageDraw
            from server.local_media import read_screen_text
            im=Image.new("RGB",(1920,1080),"white")
            draw=ImageDraw.Draw(im)
            for i in range(25):
                draw.text((40,30+i*40),SPEECH,fill="black")
            buf=io.BytesIO();im.save(buf,format="PNG")
            for _ in range(args.repeats):
                report.run("screen.ocr",lambda:{"chars":len(read_screen_text(buf.getvalue()))},mode=mode)
        except ImportError:
            report.add("screen.ocr",status="skipped",mode=mode)
    for n in range(args.repeats):
        for chars in (120,350,1000):
            def tts():
                txt=(SPEECH*math.ceil(chars/len(SPEECH)))[:chars]
                audio=synth(txt)
                return {"chars":chars,"audio_s":wav_length(audio),"bytes":len(audio)}
            report.run("tts.synthesize",tts,mode=mode,max_output=chars)
    base = Path(args.audio).read_bytes() if args.audio else synth(SPEECH)
    for length in args.audio_seconds:
        audio=wav_clip(base,length)
        for n in range(args.repeats):
            def asr():
                start=clock()
                text=transcribe(audio)
                elapsed=seconds(start)
                return {"audio_s":wav_length(audio),"chars":len(text),"rtf":elapsed/wav_length(audio),
                        "nonempty":bool(text)}
            report.run("asr.transcribe",asr,mode=mode,audio_target_s=length,
                       load="first-request" if api and n==0 and length==args.audio_seconds[0] else "repeated")


def event_stream(http, key, deadline):
    query=urlencode({"turn_id":key})
    with http.request("/v1/thoth/events?"+query) as response:
        for raw in response:
            if time.monotonic() >= deadline: raise TimeoutError("Event stream deadline exceeded")
            if raw.startswith(b"data:"):
                yield json.loads(raw[5:])


def live_chat(report,args,http):
    for mode,include,complex_turn in (("simple-no-context",False,False),("normal-context",True,False),("complex-context",True,True)):
        for n in range(args.repeats):
            def run():
                tid="bench-"+secrets.token_hex(12)
                t=clock()
                http.post("/v1/thoth/turns",{"turn_id":tid,"text":"Benchmark only. Reply with a short neutral description of a tree.",
                    "source":"benchmark","include_context":include,"complex":complex_turn})
                ack=seconds(t)
                first=None
                server_times={}
                with __import__("contextlib").closing(event_stream(http,tid,time.monotonic()+args.timeout)) as events:
                    for e in events:
                        kind=e["type"]
                        server_times.setdefault(kind,e["at"])
                        if kind=="turn.delta" and first is None:
                            first=seconds(t)
                        if kind in ("turn.done","turn.error","turn.interrupted"):
                            if kind!="turn.done":
                                raise RuntimeError("Conversation did not complete")
                            return dict(ack_s=ack,first_visible_s=first,
                                server_accept_to_done_s=e["at"]-server_times.get("turn.accepted",e["at"]),
                                server_accept_to_first_s=(server_times["turn.delta"]-server_times.get("turn.accepted",server_times["turn.delta"])) if first is not None else None,
                                reasoning_started="turn.reasoning" in server_times)
                raise RuntimeError("No terminal event")
            report.run("runtime.chat",run,mode=mode)


def observe_cognition(report,args,http):
    # Passive measurement: no owner notes, synthetic observations or triggers.
    for _ in range(args.repeats):
        def run():
            seq=http.get("/v1/thoth/state")["seq"]
            started=None
            deadline=time.monotonic()+args.timeout
            with http.request("/v1/thoth/events?"+urlencode({"after":seq})) as response:
                for raw in response:
                    if time.monotonic()>=deadline:
                        raise TimeoutError("No complete cognition cycle")
                    if not raw.startswith(b"data:"):
                        continue
                    e=json.loads(raw[5:])
                    if e["type"]=="presence" and e["data"].get("value")=="reasoning":
                        started=e["at"]
                    if started is not None and e["type"]=="context.updated":
                        return {"server_cycle_to_save_s":e["at"]-started,"revision":e["data"]["revision"]}
                    if started is not None and e["type"]=="context.error":
                        raise RuntimeError("Cognition failed")
            raise RuntimeError("Event stream closed")
        report.run("runtime.cognition.observe",run,mode="passive_wait_included")


def live_voice(report,args,http):
    from websockets.sync.client import connect
    with http.request("/v1/thoth/voice/synthesize",{"text":"Describe a tree in five words."}) as r:
        wav=r.read()
    raw=subprocess.run(["ffmpeg","-hide_banner","-loglevel","error","-i","pipe:0",
                        "-ac","1","-ar","16000","-f","s16le","pipe:1"],input=wav,
                       capture_output=True,check=True,timeout=15).stdout
    if not raw:
        raise RuntimeError("Empty test audio")
    for _ in range(args.repeats):
        def run():
            issued=http.post("/v1/thoth/voice/session",{"source":"benchmark:voice"})
            url=("wss" if http.base.startswith("https") else "ws")+http.base[http.base.index(":"):]+issued["path"]
            with connect(url,open_timeout=10,max_size=2**23) as ws:
                ws.send(json.dumps({"ticket":issued["ticket"]}))
                if json.loads(ws.recv(timeout=10))["type"]!="ready":
                    raise RuntimeError("Voice session not ready")
                for off in range(0,len(raw),32000):
                    ws.send(raw[off:off+32000])
                t=clock()
                ws.send(json.dumps({"type":"commit"}))
                timeline={}
                deadline=time.monotonic()+args.timeout
                while time.monotonic()<deadline:
                    event=json.loads(ws.recv(timeout=max(.1,deadline-time.monotonic())))
                    kind=event["type"]
                    timeline.setdefault(kind,seconds(t))
                    if kind=="turn.done":
                        if "audio" not in timeline:
                            raise RuntimeError("No audio produced")
                        ws.send(json.dumps({"type":"close"}))
                        return {"audio_input_s":len(raw)/32000,"commit_to_transcript_s":timeline.get("transcript.final"),
                                "commit_to_first_text_s":timeline.get("turn.delta"),
                                "commit_to_first_audio_s":timeline["audio"],"commit_to_done_s":timeline[kind]}
                    if kind in ("voice.error","silence","turn.error","turn.interrupted"):
                        raise RuntimeError("Voice turn failed")
                raise TimeoutError("Voice turn deadline")
        report.run("runtime.voice.websocket",run,mode="synthetic_audio_no_playback")


def poll_until(fn, done, timeout, delay=.25):
    deadline=time.monotonic()+timeout
    while True:
        result=fn()
        if done(result): return result
        if time.monotonic()>=deadline: raise TimeoutError("Job deadline exceeded")
        time.sleep(delay)


def browser_suite(report,args,http):
    for n in range(args.repeats):
        def run():
            result=http.post("/v1/browser-jobs",{"url":args.browser_url,"ops":[
                {"op":"goto","url":args.browser_url},{"op":"extract_text"}]})
            key=result["job_id"]
            job=poll_until(lambda:http.get("/v1/browser-jobs/"+key)["job"],
                           lambda j:j["state"] in ("done","error"),args.timeout)
            result=job.get("result") or {}
            if job["state"]!="done" or not result.get("ok") or args.browser_expect not in result.get("text",""):
                raise RuntimeError("Browser extraction was not verified")
            from datetime import datetime
            def dt(field): return datetime.fromisoformat(job[field]).timestamp()
            return {"job_id":key,"verified":True,"text_chars":len(result["text"]),
                    "server_queue_s":dt("claimed_at")-dt("created_at"),
                    "server_browse_s":dt("finished_at")-dt("claimed_at")}
        report.run("browser.extension.goto_extract_verify",run)


def task_suite(report,args,http):
    # The user explicitly opts in; only a new isolated synthetic repository
    # is edited. Never upload, use credentials, touch an existing repo or auto-approve.
    base=Path(args.fixture_root).expanduser().resolve()
    base.mkdir(parents=True,exist_ok=True)
    for n in range(args.repeats):
        fixture=Path(tempfile.mkdtemp(prefix="thoth-bench-",dir=base))
        target=fixture/"fixture.txt"
        target.write_text("before\n")
        subprocess.run(["git","init","-q",str(fixture)],check=True)
        subprocess.run(["git","-C",str(fixture),"add","fixture.txt"],check=True)
        subprocess.run(["git","-C",str(fixture),"-c","user.name=Benchmark","-c","user.email=benchmark@example.invalid",
                        "commit","-qm","Synthetic fixture"],check=True)
        def run():
            if any(t["status"] in {"queued","running"} for t in http.get("/v1/thoth/tasks")["tasks"]):
                raise RuntimeError("Run task benchmark only when other tasks are idle")
            start=clock()
            task=http.post("/v1/thoth/tasks",{"template":"code.change","params":{
                "repo":str(fixture),"change":"Only modify fixture.txt in this synthetic repository. Replace its contents with exactly benchmark-ok followed by a newline. Do not modify anything else.",
                "test":"test \"$(cat fixture.txt)\" = benchmark-ok"},
                "title":"Synthetic latency benchmark","source":"benchmark"})
            key=task["id"]
            try:
                result=poll_until(lambda:http.get("/v1/thoth/tasks/"+key),
                    lambda t:t["status"] in ("done","failed","cancelled","waiting"),args.timeout)
                steps=result["steps"]
                if not (result["status"]=="waiting" and all(s["status"]=="done" for s in steps if s["id"] in {"edit","test"})
                        and target.read_text()=="benchmark-ok\n"):
                    raise RuntimeError("Fixture edit or verification failed")
                review_s=seconds(start)
                stamps={};cursor=0
                while True:
                    batch=http.get("/v1/thoth/events?"+urlencode({"turn_id":key,"poll":"true","after":cursor}))["events"]
                    for e in batch:
                        if e["type"]=="task.step":
                            d=e["data"]
                            if "status" in d: stamps.setdefault(d["step"],{})[d["status"]]=e["at"]
                    if len(batch)<256: break
                    cursor=batch[-1]["seq"]
                durations={k:v["done"]-v["running"] for k,v in stamps.items() if "done" in v and "running" in v}
                return {"task_id":key,"verified":True,"fixture":str(fixture),"step_s":durations,
                        "to_review_s":review_s,"approval":"not included; stopped test at owner review gate"}
            finally:
                # Stop any unfinished synthetic task; no automatic approval.
                try:
                    state=http.get("/v1/thoth/tasks/"+key)["status"]
                    if state not in ("done","failed","cancelled"):
                        http.post("/v1/thoth/tasks/"+key+"/control",{"action":"stop"})
                except Exception:
                    pass
        report.run("task.code_change_to_review",run,mode="agent_edit_verify_approval_gate")


def parse_args():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("--repeats",type=int,default=3)
    p.add_argument("--prompts",type=int,nargs="+",default=[512,4096,16384])
    p.add_argument("--outputs",type=int,nargs="+",default=[128])
    p.add_argument("--timeout",type=float,default=600)
    p.add_argument("--out",default="edge-latency.json")
    p.add_argument("--store",action="store_true")
    p.add_argument("--media",action="store_true")
    p.add_argument("--records",type=int,default=10000)
    p.add_argument("--file-bytes",type=int,default=65536)
    p.add_argument("--audio",help="Optional representative WAV fixture")
    p.add_argument("--audio-seconds",type=int,nargs="+",default=[5,15,30,60])
    p.add_argument("--ollama-url",default="http://127.0.0.1:11434")
    p.add_argument("--ollama-model",action="append",default=[])
    p.add_argument("--restart-native",action="append",choices=["vulkan","chat"],default=[],help="DISRUPTIVE: stop/start native service, time readiness")
    p.add_argument("--compose-dir",default=str(ROOT/"deploy"/"edge"))
    p.add_argument("--cold",action="store_true",help="Explicitly unload selected Ollama models; disrupts model residency")
    p.add_argument("--think",choices=["low","medium","high","true","false"])
    p.add_argument("--concurrent",action="store_true",help="Measure overlapping chat and reasoning calls (requires both model URLs)")
    p.add_argument("--chat-url");p.add_argument("--chat-model",default="thoth-chat")
    p.add_argument("--reason-url");p.add_argument("--reason-model",default="gpt-oss:20b")
    p.add_argument("--api-url",help="Brain base URL; auth token read only from THOTH_BENCH_TOKEN")
    p.add_argument("--api-voice",action="store_true")
    p.add_argument("--observe-cognition",action="store_true",help="Passively time next context.updated cycle; use --timeout 1200")
    p.add_argument("--live-voice",action="store_true",help="Synthetic voice WebSocket turn; persists a conversation turn")
    p.add_argument("--live-chat",action="store_true",help="Writes synthetic turns in owner's existing conversation")
    p.add_argument("--live-task",action="store_true",help="Creates synthetic task and edits only a fresh fixture repo")
    p.add_argument("--fixture-root",default="~/Thothcraft/bench-fixtures")
    p.add_argument("--browser-url",help="Explicit public test page for connected browser extension")
    p.add_argument("--browser-expect",help="Expected text confirming correct extraction")
    a=p.parse_args()
    if a.think in ("true","false"): a.think=a.think=="true"
    if a.repeats<1 or a.timeout<=0 or min(a.prompts+a.outputs+a.audio_seconds+[a.file_bytes,a.records])<1 or max(a.audio_seconds)>60:
        p.error("Positive sizes/repeats/timeouts required; audio at most 60 seconds")
    if (a.api_voice or a.live_chat or a.live_voice or a.observe_cognition or a.live_task or a.browser_url) and not a.api_url:
        p.error("Live suites require --api-url")
    if a.concurrent and not (a.chat_url and a.reason_url):
        p.error("--concurrent requires both model URLs")
    if a.browser_url and (not a.browser_expect or urlsplit(a.browser_url).scheme not in ("http","https")):
        p.error("Browser benchmark requires HTTP(S) URL and --browser-expect")
    if not any((a.store,a.media,a.ollama_model,a.restart_native,a.chat_url,a.reason_url,a.api_voice,a.live_chat,a.live_voice,a.observe_cognition,a.live_task,a.browser_url)):
        p.error("Select at least one benchmark suite; see --help")
    return a


def main():
    args=parse_args()
    report=Report()
    metadata={"platform":platform.platform(),"python":platform.python_version(),
              "cpu_count":os.cpu_count(),"ram_available_mib":available_mib(),
              "clock":"time.perf_counter_ns","wall_started_utc":time.strftime("%Y-%m-%dT%H:%M:%SZ",time.gmtime())}
    try:
        for enabled, name, fn in [
            (args.store,"store",lambda:file_store(report,args)),
            (args.media,"media",lambda:speech_suite(report,args)),
            (args.ollama_model,"ollama",lambda:ollama_models(report,args)),
            (args.restart_native,"native_startup",lambda:native_startup(report,args)),
            (args.chat_url or args.reason_url,"models",lambda:compatible_models(report,args)),
            (args.concurrent,"concurrent",lambda:concurrent_models(report,args))]:
            if enabled:
                try: fn()
                except Exception as e: report.add(name,status="error",error_type=type(e).__name__)
        if args.api_url:
            http=HTTP(args.api_url,args.timeout,os.getenv("THOTH_BENCH_TOKEN",""),os.getenv("THOTH_BENCH_API_KEY",""))
            for enabled,name,fn in [
                (args.api_voice,"api_voice",lambda:speech_suite(report,args,http)),
                (args.live_chat,"live_chat",lambda:live_chat(report,args,http)),
                (args.live_voice,"live_voice",lambda:live_voice(report,args,http)),
                (args.observe_cognition,"cognition",lambda:observe_cognition(report,args,http)),
                (args.live_task,"live_task",lambda:task_suite(report,args,http)),
                (args.browser_url,"browser",lambda:browser_suite(report,args,http))]:
                if enabled:
                    try: fn()
                    except Exception as e: report.add(name,status="error",error_type=type(e).__name__)
    finally:
        path=Path(args.out)
        path.write_text(json.dumps({"metadata":metadata,"samples":report.samples,"summary":report.summary()},indent=2))
        print(f"Report: {path.resolve()}",file=sys.stderr)
    return int(any(s["status"]=="error" for s in report.samples))


if __name__=="__main__":
    raise SystemExit(main())
