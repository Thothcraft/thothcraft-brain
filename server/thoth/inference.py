"""OpenAI-compatible local transport. No proxy, redirects, hosted fallback or hosted key."""
import ipaddress
import time
import json
import os
from urllib.parse import urlsplit
import httpx


# Don't queue the historical report backlog ahead of an interactive turn.
# A monotonic timestamp is shared by the HTTP loop and planner threads.
_last_turn = time.monotonic()


def interactive():
    global _last_turn
    _last_turn = time.monotonic()


def owner_recent():
    return time.monotonic() - _last_turn < 30


def endpoint(reason=False):
    value = os.getenv("THOTH_REASON_URL" if reason else "THOTH_CHAT_URL") or os.getenv("THOTH_LOCAL_LLM_URL", "")
    return local_endpoint(value)


def local_endpoint(value):
    url = urlsplit(value)
    host = url.hostname or ""
    try:
        ip = ipaddress.ip_address(host)
        local = (ip.is_loopback or ip.is_private) and not (ip.is_unspecified or ip.is_link_local or ip.is_multicast)
    except ValueError:
        local = host in {"localhost", "host.docker.internal"}
    if not local or url.scheme not in ("http", "https") or url.username is not None or url.query or url.fragment:
        raise ValueError("Configure a local Thoth model endpoint")
    return value.rstrip("/") + "/chat/completions"


def model(reason=False):
    if reason:
        return os.getenv("THOTH_REASON_MODEL", "qwen3.5:4b")
    return os.getenv("THOTH_CHAT_MODEL") or os.getenv("THOTH_LOCAL_MODEL") or "qwen3.5:4b"


def structured(system, data, schema=None, fast=False, *, routine=False):
    """JSON from the reasoning model, or from the lightweight chat model when
    ``fast`` (interactive mapping that must not queue behind cognition)."""
    prompt = system + "\nReturn a single JSON object. No markdown, hidden reasoning or tools."
    if schema:
        prompt += "\nRequired shape: " + json.dumps(schema, ensure_ascii=False)
    body = {"model": model(not fast), "stream": False, "temperature": 0.1, "max_tokens": 1500 if fast else 6000,
            "response_format": {"type": "json_object"},
            "messages": [{"role": "system", "content": prompt},
                         {"role": "user", "content": json.dumps(data, default=str, ensure_ascii=False)}]}
    if schema and (routine or "blocks" in schema.get("properties", {})):
        if routine or os.getenv("THOTH_PLANNER_TRANSPORT") == "ollama":
            url = endpoint()
            if not url.endswith("/v1/chat/completions"):
                raise ValueError("Ollama requires a local /v1 endpoint")
            # Constrain the result with Ollama's native schema instead of repeating it as prompt text.
            with httpx.Client(trust_env=False, timeout=45) as client:
                response = client.post(url.removesuffix("/v1/chat/completions") + "/api/chat", json={
                    "model":model(), "think":False, "stream":False, "format":schema,
                    "messages":[{"role":"system","content":system}, body["messages"][1]],
                    "options":{"temperature":0,"num_ctx":8192,"num_predict":150 if routine else 512}})
                response.raise_for_status()
                doc = response.json()
            if doc.get("done_reason") == "length":
                raise ValueError("Incomplete structured response")
            result = json.loads(doc["message"]["content"])
            if not isinstance(result, dict):
                raise ValueError("Invalid structured response")
            return result
        body["response_format"] = {"type":"json_schema","json_schema":{"name":"task_plan","schema":schema}}
        body["max_tokens"] = 1400
    body["chat_template_kwargs"] = {"enable_thinking": False}
    if effort := os.getenv("THOTH_CHAT_REASONING_EFFORT" if fast else "THOTH_REASON_EFFORT"):
        body["reasoning_effort"] = effort
    timeout = 90 if fast else float(os.getenv("THOTH_LOCAL_LLM_TIMEOUT_S", "180"))
    with httpx.Client(trust_env=False, timeout=timeout) as client:
        response = client.post(endpoint(not fast), json=body)
        response.raise_for_status()
        result = json.loads(response.json()["choices"][0]["message"]["content"])
    if not isinstance(result, dict):
        raise ValueError("Invalid local inference document")
    return result


async def stream(messages):
    interactive()
    payload = {"model": model(), "messages": messages, "stream": True, "max_tokens": 2048,
               "chat_template_kwargs": {"enable_thinking": False}}
    if effort := os.getenv("THOTH_CHAT_REASONING_EFFORT"):
        payload["reasoning_effort"] = effort
    async with httpx.AsyncClient(trust_env=False, timeout=90) as client:
        async with client.stream("POST", endpoint(), json=payload) as response:
            response.raise_for_status()
            hidden, pending = False, ""
            async for line in response.aiter_lines():
                if not line.startswith("data:"):
                    continue
                raw = line[5:].strip()
                if raw == "[DONE]":
                    return
                choices = json.loads(raw).get("choices") or []
                if not choices:
                    continue
                pending += choices[0].get("delta", {}).get("content") or ""
                while pending:
                    mark = "</think>" if hidden else "<think>"
                    if mark in pending:
                        part, pending = pending.split(mark, 1)
                        if not hidden and part:
                            yield part
                        hidden = not hidden
                    else:
                        keep = next((n for n in range(len(mark)-1, 0, -1)
                                     if pending.endswith(mark[:n])), 0)
                        part, pending = pending[:len(pending)-keep], pending[len(pending)-keep:]
                        if not hidden and part:
                            yield part
                        break
                if choices[0].get("finish_reason"):
                    if pending and not hidden:
                        yield pending
                    return
            raise RuntimeError("Model stream ended without a final frame")
