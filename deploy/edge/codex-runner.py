#!/usr/bin/env python3
"""Run read-only, text-only Codex jobs against host-local inference."""

import asyncio
from concurrent.futures import CancelledError as FutureCancelled, TimeoutError as FutureTimeout
from hmac import compare_digest
from http.client import HTTPConnection, HTTPException
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import logging
import os
import secrets
import select
import socket
from pathlib import Path
import signal
import tempfile
import threading
from urllib.parse import urlsplit

MAX_PROMPT = 100_000
MAX_BODY = 2 * MAX_PROMPT
MAX_SCHEMA = 16_000
MAX_INTERACTIVE = 4
MAX_MODEL_REQUEST = 1024 * 1024
MAX_MODEL_EVENT = 256 * 1024
REASONING_EFFORTS = ("none", "low", "medium", "high")
MODEL = os.getenv("THOTH_CODEX_MODEL", "gpt-oss:20b")
MODEL_TIMEOUT = int(os.getenv("THOTH_CODEX_MODEL_TIMEOUT_S", "900"))
logger = logging.getLogger("edge-codex")


class Busy(Exception):
    pass


def local_endpoint(variable, default):
    url = os.getenv(variable, default).rstrip("/")
    if not url:
        return None
    parsed = urlsplit(url)
    if (parsed.scheme != "http" or parsed.hostname not in {"127.0.0.1", "::1"}
            or parsed.username or parsed.password or parsed.query or parsed.fragment):
        raise ValueError(f"{variable} must be an HTTP loopback endpoint")
    return url


class Runner:
    def __init__(self):
        self.native = local_endpoint("THOTH_CODEX_NATIVE_URL", "http://127.0.0.1:18881/v1")
        self.ollama = local_endpoint("THOTH_CODEX_OLLAMA_URL", "http://127.0.0.1:11434/v1")
        self.backends = tuple(filter(None, (self.native, self.ollama)))
        self.fallback_min_available_mb = int(
            os.getenv("THOTH_CODEX_FALLBACK_MIN_AVAILABLE_MB", "18000")
        )
        if not self.backends:
            raise ValueError("Configure at least one local inference endpoint")
        self.home = Path(os.environ["THOTH_CODEX_HOME"]).resolve()
        if (self.home == Path.home().resolve() / ".codex"
                or self.home == Path(os.getenv("CODEX_HOME", "~/.codex")).expanduser().resolve()):
            raise ValueError("Use a dedicated THOTH_CODEX_HOME")
        self.home.mkdir(parents=True, exist_ok=True, mode=0o700)
        self.isolation = tempfile.TemporaryDirectory(prefix="runtime-", dir=self.home)
        self.work = Path(self.isolation.name)
        self.catalog = self.work / "models.json"
        fallback_catalog = {
            "slug": MODEL,
            "display_name": MODEL,
            "base_instructions": "",
            "context_window": int(os.getenv("THOTH_CODEX_CONTEXT", "131072")),
            "default_reasoning_level": "low",
            "default_verbosity": "low",
            "experimental_supported_tools": [],
            "input_modalities": ["text"],
            "support_verbosity": False,
            "supports_reasoning_summaries": False,
            "supported_reasoning_levels": [
                {"effort": effort, "description": f"{effort} reasoning"}
                for effort in REASONING_EFFORTS
            ],
            "shell_type": "default",
            "visibility": "list",
            "supported_in_api": True,
            "priority": 0,
            "supports_parallel_tool_calls": False,
            "truncation_policy": {"mode": "bytes", "limit": MAX_PROMPT},
        }
        self.catalog.write_text(json.dumps({"models": [fallback_catalog]}), encoding="utf-8")
        self.interactive = 0
        self.background = None
        self.slot = asyncio.Lock()
        self.process = None
        self.endpoint = None
        self.request_id = 0
        self.retry_native_at = 0.0
        self.model_bridge = None

    async def complete(self, prompt, background, effort="low", schema=None,
                       cwd=None, tools=False):
        if background:
            if self.interactive or self.background or self.slot.locked():
                raise Busy
            self.background = asyncio.create_task(
                    self.run(prompt, effort, schema, cwd=cwd,
                             tools=tools))
            try:
                async with self.slot:
                    return await self.background
            except asyncio.CancelledError:
                raise Busy from None
            finally:
                self.background = None
        if self.interactive >= MAX_INTERACTIVE:
            raise Busy
        self.interactive += 1
        try:
            if self.background and not self.background.done() and not self.background.cancelling():
                self.background.cancel()
            async with self.slot:
                return await self.run(prompt, effort, schema, cwd=cwd,
                                  tools=tools)
        finally:
            self.interactive -= 1

    async def run(self, prompt, effort, schema, cwd=None, tools=False):
        clock = asyncio.get_running_loop().time
        endpoints = self.backends
        if len(endpoints) > 1 and clock() < self.retry_native_at:
            endpoints = endpoints[1:]
        for endpoint in endpoints:
            if endpoint == self.ollama and self.native and not self.fallback_has_headroom():
                logger.warning("Ollama fallback postponed due to low available memory")
                break
            try:
                timeout = 1800 if tools or self.interactive == 0 else 120
                return await asyncio.wait_for(
                    self.turn(endpoint, prompt, effort, schema, cwd=cwd, tools=tools), timeout=timeout
                )
            except asyncio.CancelledError:
                await self.stop()
                raise
            except (RuntimeError, OSError, ValueError, asyncio.TimeoutError) as exc:
                logger.warning("codex turn failed (%s): %r", endpoint, exc)
                await self.stop()
                if endpoint == self.backends[0]:
                    self.retry_native_at = clock() + 30
                logger.warning("Local Codex failed for endpoint %s", endpoint)
        raise RuntimeError("Local inference failed")

    def fallback_has_headroom(self):
        # This runs only on the Linux host, where the native model and Ollama
        # share RAM and integrated GPU memory.
        try:
            for line in Path("/proc/meminfo").read_text(encoding="ascii").splitlines():
                if line.startswith("MemAvailable:"):
                    available_kb = int(line.split()[1])
                    return available_kb >= self.fallback_min_available_mb * 1024
        except (OSError, ValueError, IndexError):
            pass
        return False

    async def start(self, endpoint):
        if self.endpoint == endpoint and self.process.returncode is None:
            return
        await self.stop()
        env = {
            key: os.environ[key] for key in ("PATH", "LANG", "LC_ALL", "XDG_RUNTIME_DIR")
            if key in os.environ
        }
        env.update(HOME=str(self.work), CODEX_HOME=str(self.work))
        provider_url = endpoint
        provider_auth = []
        if self.model_bridge:
            provider_url = self.model_bridge.url_for(endpoint)
            env["THOTH_CODEX_PROVIDER_TOKEN"] = self.model_bridge.token
            provider_auth = ["-c", 'model_providers.thoth-local.env_key="THOTH_CODEX_PROVIDER_TOKEN"']
        self.process = await asyncio.create_subprocess_exec(
            os.getenv("THOTH_CODEX_BIN", "codex"), "app-server", "--stdio",
            *([] if getattr(self, "tools_mode", False)
              else ["--disable", "shell_tool"]),
            "--disable", "shell_snapshot",
            "--disable", "shell_snapshot_v2", "--disable", "plugins", "--disable", "apps",
            "--disable", "view_image", "--disable", "image_generation",
            "--disable", "multi_agent", "--disable", "multi_agent_v2",
            "--disable", "request_permissions_tool", "--disable", "goals",
            "-c", 'approval_policy="never"', "-c", 'web_search="disabled"',
            "-c", "project_doc_max_bytes=0", "-c", "allow_login_shell=false",
            # workspace-write otherwise sandboxes the network away — tasks that
            # reach LAN peers (e.g. driving the Mac browser over ssh) need it.
            "-c", "sandbox_workspace_write.network_access=true",
            # The shared filesystem apps expose to each other — deliverables
            # like feedback.md must land here to be visible beyond the task dir.
            # THOTH_WRITABLE_DIRS adds colon-separated extra roots for tasks
            # whose deliverables live outside the shared dir.
            "-c", f"sandbox_workspace_write.writable_roots={json.dumps([os.getenv('THOTH_SHARED_DIR', '/home/gad/Thothcraft')] + [d for d in os.getenv('THOTH_WRITABLE_DIRS', '').split(':') if d])}",
            "-c", 'model_provider="thoth-local"',
            "-c", 'model_providers.thoth-local.name="Thothcraft local"',
            "-c", f"model_providers.thoth-local.base_url={json.dumps(provider_url)}",
            *provider_auth,
            "-c", 'model_providers.thoth-local.wire_api="responses"',
            "-c", "model_providers.thoth-local.request_max_retries=0",
            "-c", "model_providers.thoth-local.stream_max_retries=0",
            "-c", f"model_catalog_json={json.dumps(str(self.catalog))}",
            cwd=self.work, env=env, stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE, stderr=open("/tmp/codex-stderr.log","ab"),
            start_new_session=True, limit=4 * MAX_BODY,
        )
        self.endpoint = endpoint
        await self.request("initialize", {
            "clientInfo": {"name": "thothcraft_edge", "version": "1"},
            "capabilities": None,
        })
        await self.send({"method": "initialized", "params": {}})

    async def send(self, message):
        self.process.stdin.write(json.dumps(message).encode() + b"\n")
        await self.process.stdin.drain()

    async def receive(self):
        data = await self.process.stdout.readline()
        if not data:
            raise RuntimeError("Codex app-server exited")
        message = json.loads(data)
        if "method" in message and "id" in message:
            # This runtime exposes no client tools, approvals or input dialogs.
            await self.send({
                "id": message["id"],
                "error": {"code": -32601, "message": "Client method unavailable"},
            })
        return message

    async def request(self, method, params, notifications=None):
        self.request_id += 1
        request_id = self.request_id
        await self.send({"id": request_id, "method": method, "params": params})
        while True:
            message = await self.receive()
            if message.get("id") == request_id and "method" not in message:
                if "result" not in message:
                    raise RuntimeError(f"Codex rejected {method}")
                return message["result"]
            if notifications is not None:
                notifications.append(message)

    async def turn(self, endpoint, prompt, effort, schema,
                   cwd=None, tools=False):
        self.last_activity = "starting"
        tools = bool(tools)
        if (self.process and getattr(self, "tools_mode", None)
                not in (None, tools)):
            await self.stop()
        self.tools_mode = tools
        if self.model_bridge is not None:
            self.model_bridge.tools_allowed = tools
        await self.start(endpoint)
        thread = await self.request("thread/start", {
            "model": MODEL, "cwd": str(cwd or self.work), "ephemeral": True,
            "sandbox": "workspace-write" if tools else "read-only",
            "approvalPolicy": "never",
        })
        thread_id = thread["thread"]["id"]
        pending = []
        turn = {
            "threadId": thread_id, "effort": effort,
            "input": [{"type": "text", "text": prompt, "text_elements": []}],
        }
        if schema is not None:
            turn["outputSchema"] = schema
        await self.request("turn/start", turn, pending)
        answer = None
        while True:
            message = pending.pop(0) if pending else await self.receive()
            params = message.get("params", {})
            if params.get("threadId") != thread_id:
                continue
            if message.get("method") == "item/completed":
                item = params.get("item", {})
                it = item.get("type")
                logger.warning("item: %s %s", it, str(item)[:160])
                if it == "commandExecution":
                    self.last_activity = "running: " + str(
                        item.get("command") or "")[:80]
                elif it == "fileChange":
                    self.last_activity = "writing: " + str(
                        item.get("path") or item.get("changes") or "")[:80]
                elif it == "agentMessage":
                    self.last_activity = "answering"
                    answer = item.get("text", "").strip()
            if message.get("method") and "item" in message["method"]:
                pass
            if message.get("method") == "turn/completed":
                logger.warning("turn status: %s",
                               str(params.get("turn", {}))[:300])
                if params["turn"]["status"] != "completed" or not answer:
                    raise RuntimeError("Codex returned no answer")
                await self.request("thread/unsubscribe", {"threadId": thread_id})
                return answer

    async def stop(self):
        if not self.process:
            return
        try:
            os.killpg(self.process.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
        await self.process.wait()
        self.process = self.endpoint = None


def tool_free_request(body, tools_allowed=False):
    request = json.loads(body)
    if not isinstance(request, dict):
        raise ValueError("Expected a Responses request object")
    if tools_allowed:
        return json.dumps(request, ensure_ascii=False).encode()
    for key in ("tools", "tool_choice", "parallel_tool_calls"):
        request.pop(key, None)
    return json.dumps(request, ensure_ascii=False).encode()


def text_only_event(line):
    if not line.startswith(b"data:"):
        return True
    data = line[5:].strip()
    if data == b"[DONE]":
        return True
    event = json.loads(data)
    item = event.get("item")
    if item is not None and item.get("type") not in {"message", "reasoning"}:
        return False
    output = event.get("response", {}).get("output") or ()
    return all(item.get("type") in {"message", "reasoning"} for item in output)


class ModelHandler(BaseHTTPRequestHandler):
    """Internal Responses adapter for text-only inference turns."""

    def log_message(self, *_args):
        pass

    def setup(self):
        self.request.settimeout(MODEL_TIMEOUT)
        super().setup()

    def do_POST(self):
        token = self.headers.get("Authorization", "").encode()
        if not compare_digest(token, self.server.authorization):
            logger.warning("bridge 401 path=%s", self.path)
            return self.send_error(401)
        endpoint = self.server.routes.get(self.path)
        if endpoint is None:
            logger.warning("bridge 404 path=%s", self.path)
            return self.send_error(404)
        try:
            size = int(self.headers["Content-Length"])
            if not 0 < size <= MAX_MODEL_REQUEST:
                logger.warning("bridge 413 size=%s", size)
                return self.send_error(413)
            body = tool_free_request(self.rfile.read(size),
                                     self.server.tools_allowed)
        except (KeyError, ValueError, TypeError, OSError):
            logger.warning("bridge 400 path=%s", self.path)
            return self.send_error(400)
        target = urlsplit(endpoint)
        connection = HTTPConnection(target.hostname, target.port, timeout=MODEL_TIMEOUT)
        try:
            connection.request("POST", target.path + "/responses", body, {
                "Content-Type": "application/json",
                "Accept": "text/event-stream",
            })
            upstream = connection.getresponse()
        except (HTTPException, OSError) as exc:
            logger.warning("bridge 502 upstream=%r", exc)
            connection.close()
            return self.send_error(502)
        try:
            self.send_response(upstream.status)
            self.send_header("Content-Type", upstream.headers.get("Content-Type", "application/json"))
            self.end_headers()
            if upstream.status >= 400:
                return
            while line := upstream.readline(MAX_MODEL_EVENT + 1):
                if len(line) > MAX_MODEL_EVENT or (
                    not self.server.tools_allowed
                    and not text_only_event(line)):
                    return
                self.wfile.write(line)
        except (HTTPException, OSError, ValueError, AttributeError, TypeError):
            pass
        finally:
            connection.close()


class ModelBridge(ThreadingHTTPServer):
    tools_allowed = False

    def __init__(self, backends):
        self.token = secrets.token_hex(32)
        self.authorization = f"Bearer {self.token}".encode()
        self.routes = {
            f"/{index}/v1/responses": endpoint for index, endpoint in enumerate(backends)
        }
        self.backends = backends
        super().__init__(("127.0.0.1", 0), ModelHandler)

    def url_for(self, endpoint):
        return f"http://127.0.0.1:{self.server_port}/{self.backends.index(endpoint)}/v1"


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *_args):
        # Requests carry private prompts and are intentionally absent from logs.
        pass

    def setup(self):
        self.request.settimeout(5)
        super().setup()

    def do_GET(self):
        if self.path == "/status":
            r = self.server.runner
            self.reply(200, {
                "busy": bool(r.background or r.interactive or r.slot.locked()),
                "activity": getattr(r, "last_activity", "idle")})
            return
        self.reply(404, {})

    def reply(self, status, body):
        data = json.dumps(body).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_POST(self):
        if self.path not in ("/complete", "/cancel"):
            return self.reply(404, {})
        authorization = self.headers.get("Authorization", "").encode()
        if not compare_digest(authorization, self.server.authorization):
            return self.reply(401, {})
        if self.path == "/cancel":
            # Owner stop/pause: abandon in-flight turns; run() kills the app-server.
            jobs = list(self.server.inflight)
            for job in jobs:
                job.cancel()
            return self.reply(200, {"cancelled": len(jobs)})
        try:
            size = int(self.headers["Content-Length"])
            if not 0 < size <= MAX_BODY:
                return self.reply(413, {})
            body = json.loads(self.rfile.read(size))
            prompt = body["prompt"]
            background = body["background"]
            effort = body.get("effort", "low")
            schema = body.get("schema")
            if not isinstance(prompt, str) or not 0 < len(prompt.encode()) <= MAX_PROMPT:
                return self.reply(400, {})
            if not isinstance(background, bool) or effort not in REASONING_EFFORTS:
                return self.reply(400, {})
            if schema is not None and (
                not isinstance(schema, dict) or len(json.dumps(schema)) > MAX_SCHEMA
            ):
                return self.reply(400, {})
        except (ValueError, TypeError, KeyError, OSError):
            return self.reply(400, {})
        if body.get("cwd") is not None and not isinstance(body["cwd"], str):
            return self.reply(400, {})
        future = asyncio.run_coroutine_threadsafe(
            self.server.runner.complete(
                prompt, background, effort, schema,
                cwd=body.get("cwd"), tools=bool(body.get("tools"))),
            self.server.loop)
        self.server.inflight.add(future)
        try:
            # Cancel the turn if the caller disconnects; otherwise the orphaned
            # job keeps a model slot busy long after the HTTP response is moot.
            waited = 0.0
            while waited < 1800:
                try:
                    result = future.result(timeout=2)
                    break
                except FutureTimeout:
                    waited += 2
                    readable, _, _ = select.select([self.connection], [], [], 0)
                    if readable:
                        try:
                            if not self.connection.recv(1, socket.MSG_PEEK):
                                future.cancel()
                                return
                        except OSError:
                            future.cancel()
                            return
            else:
                raise FutureTimeout
        except FutureCancelled:
            return self.reply(499, {})
        except Busy:
            return self.reply(409, {})
        except FutureTimeout:
            future.cancel()
            return self.reply(504, {})
        except (RuntimeError, OSError):
            return self.reply(503, {})
        finally:
            self.server.inflight.discard(future)
        return self.reply(200, {"text": result})


class Server(ThreadingHTTPServer):
    def __init__(self, address, loop, runner, token):
        self.loop = loop
        self.runner = runner
        self.authorization = f"Bearer {token}".encode()
        self.inflight = set()
        super().__init__(address, Handler)


async def main():
    logging.basicConfig(level=logging.INFO)
    token = os.environ["THOTH_CODEX_TOKEN"]
    if len(token) < 32 or not token.isascii() or any(char.isspace() for char in token):
        raise ValueError("THOTH_CODEX_TOKEN must be a random ASCII token with at least 32 characters")
    address = os.getenv("THOTH_CODEX_BIND", "127.0.0.1")
    port = int(os.getenv("THOTH_CODEX_PORT", "18882"))
    loop = asyncio.get_running_loop()
    runner = Runner()
    with (
        ModelBridge(runner.backends) as bridge,
        Server((address, port), loop, runner, token) as server,
    ):
        runner.model_bridge = bridge
        worker = threading.Thread(target=bridge.serve_forever, daemon=True)
        worker.start()
        def stop():
            asyncio.create_task(asyncio.to_thread(server.shutdown))

        loop.add_signal_handler(signal.SIGTERM, stop)
        try:
            await asyncio.to_thread(server.serve_forever)
        finally:
            await server.runner.stop()
            await asyncio.to_thread(bridge.shutdown)


if __name__ == "__main__":
    asyncio.run(main())
