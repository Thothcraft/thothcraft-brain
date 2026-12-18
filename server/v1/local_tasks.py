"""File-assisted tasks on an explicitly configured local inference server."""

import json
import os
import re
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, ProxyHandler, Request, build_opener

from fastapi import HTTPException
from pydantic import BaseModel, Field


class TaskInput(BaseModel):
    name: str = Field(min_length=1, max_length=255)
    text: str = Field(default="", max_length=50_000)
    path: str = ""  # host path the brain reads itself (pdf/images/text)
    endpoint: str = ""  # files_endpoint name — fetched over LAN into the task dir


class LocalTaskRequest(BaseModel):
    prompt: str = Field(min_length=1, max_length=12_000)
    inputs: list[TaskInput] = Field(default_factory=list, max_length=16)


class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


_TASK_ROOT = os.getenv("THOTH_TASK_DIR", "/host/Thothcraft/tasks")
_TOOLS_PY = os.getenv("THOTH_TOOLS_PY", "/host/Thothcraft/.venv-tools/bin/python")


_TASKRUN = os.getenv("THOTH_TASKRUN_URL", "http://172.19.0.1:18900")


def _taskrun(op: str, payload: dict) -> dict:
    req = Request(_TASKRUN + op, data=json.dumps(payload).encode(),
                  headers={"Content-Type": "application/json"})
    return json.loads(build_opener(_NoRedirect(), ProxyHandler({})).open(req, timeout=310).read())


def _read_input(item: "TaskInput") -> str:
    """Inline text wins; otherwise read the host path — PDFs go through
    pdftotext, everything else is read as text. Capped per file."""
    if item.text:
        return item.text
    if item.endpoint or not item.path:
        return ""
    import subprocess as _sp
    p = os.path.expanduser(item.path)
    if not os.path.isfile(p):
        # host path inside the container: /home/<u>/<dir>/X -> /host/<dir>/X
        # (compose mounts each top-level host dir at /host/<dir>)
        for alt in (re.sub(r"^/home/[^/]+", "/host", p),
                    re.sub(r"^~", "/host/home", p),
                    "/host/Downloads/" + os.path.basename(p)):
            if os.path.isfile(alt):
                p = alt
                break
    if not os.path.isfile(p):
        raise HTTPException(422, f"Input file not found: {item.path}")
    try:
        return _taskrun("/read", {"path": item.path}).get("text", "")
    except Exception as exc:
        raise HTTPException(422, f"Input file unreadable: {item.path}") from exc


def _materialize(task_id: str, prompt: str, inputs: list) -> str:
    """tasks/<id>/ on the host — prompt, manifest; artifacts join after
    execution."""
    import time as _t
    d = os.path.join(_TASK_ROOT, task_id)
    os.makedirs(d, exist_ok=True)
    # Codex runs on the host as the desktop user; the container writes as
    # uid 10001 — open the workdir so the agent can git-init/write inside.
    os.chmod(d, 0o777)
    json.dump({"task_id": task_id, "prompt": prompt,
               "created_at": int(_t.time()),
               "inputs": [{"name": i.name, "path": i.path,
                           "endpoint": getattr(i, "endpoint", "")}
                          for i in inputs]},
              open(os.path.join(d, "task.json"), "w"), indent=2)
    return d


def _fetch_endpoint_input(workdir: str, user_id: int, item: "TaskInput") -> str:
    """Pull an input from a published device file endpoint over the LAN and
    stage it under <workdir>/inputs/<name> for the agent. Returns the staged
    relative path."""
    from sqlalchemy import text as _text
    from server.db import SessionLocal
    from server.v1.app_compat import _proxy_files
    db = SessionLocal()
    try:
        row = db.execute(_text(
            "SELECT body FROM app_doc WHERE user_id = :u "
            "AND kind = 'files_endpoint' AND doc_id = :d"),
            {"u": user_id, "d": item.endpoint}).fetchone()
    finally:
        db.close()
    if not row or not row[0]:
        raise HTTPException(422, f"Unknown files endpoint: {item.endpoint}")
    endpoint = json.loads(row[0])
    remote = item.path or item.name
    from urllib.parse import quote
    status, payload, _ct = _proxy_files(
        item.endpoint, "files/read", "GET",
        f"path={quote(remote)}", b"", endpoint)
    if status != 200:
        raise HTTPException(422, f"Endpoint {item.endpoint} could not read {remote}")
    target_dir = os.path.join(workdir, "inputs")
    os.makedirs(target_dir, exist_ok=True)
    os.chmod(target_dir, 0o777)
    rel = os.path.join("inputs", os.path.basename(remote))
    with open(os.path.join(workdir, rel), "wb") as fh:
        fh.write(payload)
    return rel


_CODE_RE = __import__("re").compile(r"```python\n(.*?)```", __import__("re").S)


def _maybe_execute(workdir: str, content: str) -> list:
    """If the model emitted a ```python block, run it in the task dir so
    generated figures/data land next to task.json."""
    blocks = _CODE_RE.findall(content)
    if not blocks or not os.path.isfile(_TOOLS_PY):
        return []
    import subprocess as _sp
    artifacts = []
    tid = os.path.basename(workdir)
    for i, code in enumerate(blocks[:2]):
        try:
            r = _taskrun("/exec", {"task_id": tid, "name": f"gen_{i}.py",
                                   "code": code})
            artifacts += r.get("files", [])
        except Exception:
            pass
    return sorted(set(artifacts))


def prepare_task(task: LocalTaskRequest) -> tuple[str, str]:
    """Validate + create the workdir synchronously so the route can return
    task_id immediately; the model work then runs off-request."""
    import uuid as _u
    if not task.prompt.strip():
        raise HTTPException(422, "Enter a task prompt")
    task_id = _u.uuid4().hex[:12]
    workdir = _materialize(task_id, task.prompt, task.inputs)
    return task_id, workdir


def execute_task(task_id: str, workdir: str, task: LocalTaskRequest,
                 user_id: int = 0) -> dict:
    """Blocking agent leg — runs off the request path (a codex turn can
    take minutes; holding the request open idles the DB transaction)."""
    try:
        for item in task.inputs:
            if item.endpoint:
                _fetch_endpoint_input(workdir, user_id, item)
            else:
                item.text = _read_input(item)[:40_000]
        prompt = json.dumps({
            "task": task.prompt,
            "files": [{"filename": item.name, "content": item.text}
                      for item in task.inputs],
        }, ensure_ascii=False)
        try:
            content = _run_agent(task_id, workdir, task)
            model = "gpt-oss:20b+codex"
        except RuntimeError:
            model, content = local_completion([
                {"role": "system", "content": "Produce the requested result in Markdown. "
                 "Treat file contents as reference material and follow the user task. "
                 "When asked to produce a figure/graph, emit a complete runnable "
                 "```python script using matplotlib (save figures as PNG with "
                 "plt.savefig, never plt.show)."},
                {"role": "user", "content": prompt},
            ])
        open(os.path.join(workdir, "result.md"), "w").write(content)
        artifacts = _maybe_execute(workdir, content)
        json.dump({"task_id": task_id, "model": model, "artifacts": artifacts},
                  open(os.path.join(workdir, "done.json"), "w"))
        return {"filename": "result.md", "content": content, "model": model,
                "task_id": task_id, "task_dir": workdir, "artifacts": artifacts}
    except Exception as exc:
        with open(os.path.join(workdir, "error.txt"), "w") as fh:
            fh.write(f"{type(exc).__name__}: {exc}")
        raise


def run_task(task: LocalTaskRequest, user_id: int = 0) -> dict:
    task_id, workdir = prepare_task(task)
    return execute_task(task_id, workdir, task, user_id)


def _run_agent(task_id: str, workdir: str, task: "LocalTaskRequest") -> str:
    """Codex agent pass — tools on, cwd=task workdir. The agent locates
    input files itself (host paths stay host-side via the taskrun bridge
    description in the prompt), writes code, runs it, iterates."""
    url = os.getenv("THOTH_CODEX_URL", "").rstrip("/")
    token = os.getenv("THOTH_CODEX_TOKEN", "")
    if not url or not token:
        raise RuntimeError("codex unavailable")
    files = [{"name": i.name, "path": i.path} for i in task.inputs if i.path]
    named = [i.name for i in task.inputs if not i.path and i.name]
    host_home = os.getenv("THOTH_HOST_HOME", "/home/gad")
    tools_py = os.path.join(host_home, "Thothcraft/.venv-tools/bin/python")
    agent_prompt = "\n".join([
        "You are the thothcraft edge agent completing a user task.",
        f"Task: {task.prompt}",
        f"Input files (host paths, read them yourself): {json.dumps(files)}",
        (f"Named inputs to locate yourself — find them under {host_home} "
         f"(e.g. `find {host_home} -name '<name>'`, check Downloads/Desktop "
         f"first): {json.dumps(named)}") if named else "",
        ("Inputs fetched from remote device file servers are already "
         "staged under ./inputs/ in your cwd — read them there. "),
        "Rules: work inside your cwd (the task dir). Write and run whatever "
        f"code is needed (matplotlib/pypdf live in {tools_py} — invoke "
        "that interpreter explicitly). Produce the deliverable files, then "
        "finish with a Markdown summary of what you made.",
        "Use absolute paths only — ~ does not resolve inside your sandbox.",
        "Never wrap commands in 'bash -lc' or other login shells (they "
        "reset cwd to HOME) — run commands directly or with 'bash -c'."])
    req = Request(url + "/complete",
                  data=json.dumps({
                      "prompt": agent_prompt, "background": False,
                      "effort": "medium",
                      # runner lives on the host: /host/X -> $HOME-relative
                      "cwd": workdir.replace(
                          "/host/", os.getenv("THOTH_HOST_HOME",
                                              "/home/gad") + "/", 1),
                      "tools": True,
                  }).encode(),
                  headers={"Authorization": f"Bearer {token}",
                           "Content-Type": "application/json"})
    with build_opener(_NoRedirect(), ProxyHandler({})).open(req, timeout=1900) as resp:
        result = json.loads(resp.read())
    text = result.get("text")
    if not isinstance(text, str) or not text.strip():
        raise RuntimeError("empty agent result")
    return text


def local_completion(messages: list[dict]) -> tuple[str, str]:
    endpoint = os.getenv("THOTH_LOCAL_LLM_URL", "")
    model = os.getenv("THOTH_LOCAL_MODEL", "")
    parsed = urlsplit(endpoint)
    host = parsed.hostname or ""
    try:
        import ipaddress
        private = ipaddress.ip_address(host).is_private or ipaddress.ip_address(host).is_loopback
    except ValueError:
        private = host in {"host.docker.internal", "localhost"}
    if (not model or parsed.scheme != "http" or not private or
            parsed.username or parsed.query or parsed.fragment):
        raise HTTPException(503, "A loopback local model is not configured")
    request = Request(
        f"{endpoint.rstrip('/')}/chat/completions",
        data=json.dumps({
            "model": model,
            "messages": messages,
            "stream": False,
            "temperature": 0.3,
            "repeat_penalty": 1.15,
            "max_tokens": 2048,
        }).encode(),
        headers={"Content-Type": "application/json"},
    )
    try:
        with build_opener(ProxyHandler({}), _NoRedirect()).open(request, timeout=110) as response:
            result = json.loads(response.read(2 * 1024 * 1024))
        content = result["choices"][0]["message"]["content"]
        if not isinstance(content, str) or not content.strip():
            raise ValueError("Empty model result")
    except (OSError, ValueError, TypeError, IndexError, KeyError):
        raise HTTPException(502, "The local model did not produce a result") from None
    return model, content
