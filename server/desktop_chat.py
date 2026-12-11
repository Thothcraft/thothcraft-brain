"""OpenAI-compatible local inference for the existing desktop agent clients."""

import json
import os
import ipaddress
from urllib.parse import urlsplit

import httpx
from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import JSONResponse, StreamingResponse

from server.db import User
from server.desktop_media import local_owner

router = APIRouter(tags=["desktop-inference"])

_CTRL = __import__("re").compile(r"<\|[^>]*\|>")
_FINAL_MARK = "<|channel|>final<|message|>"
_EOS_MARK = "<|end|>"


def _visible_text(raw: str) -> str:
    """gpt-oss emits harmony channels + control tokens as plain text when
    llama-server's template doesn't split them: analysis monologue,
    tool-call channels and <|end|><|start|> markers all land in content.
    Keep only the final-channel segment; if the model never reached it,
    keep clean pre-channel prose and drop the rest."""
    if "<|" not in raw:
        return raw
    if _FINAL_MARK in raw:
        raw = raw.split(_FINAL_MARK)[-1]
    else:
        cut = len(raw)
        for mark in ("<|end|>", "<|start|>", "<|channel|>"):
            i = raw.find(mark)
            if 0 <= i < cut:
                cut = i
        raw = raw[:cut]
    if _EOS_MARK in raw:
        raw = raw.split(_EOS_MARK)[0]
    text = _CTRL.sub("", raw)
    # degenerate decoder guard: collapse char floods ("…………", "..……")
    import re as _re
    text = _re.sub(r"(\u2026|\.{3,}){4,}", "\u2026", text)
    return text.strip()


def _sanitize_body(doc: dict) -> dict:
    for choice in doc.get("choices") or []:
        msg = choice.get("message")
        if isinstance(msg, dict) and isinstance(msg.get("content"), str):
            msg["content"] = _visible_text(msg["content"])
    return doc


class _StreamSanitizer:
    """Hold SSE deltas until the final channel starts, then forward text
    only — clients never see reasoning or control tokens."""

    def __init__(self) -> None:
        self.buf = ""
        self.live = False

    def feed(self, chunk: bytes):
        if self.live:
            yield chunk
            return
        self.buf += chunk.decode("utf-8", "replace")
        if _FINAL_MARK not in self.buf:
            return
        self.live = True
        out = []
        for line in self.buf.split("\n"):
            if not line.startswith("data: ") or line == "data: [DONE]":
                out.append(line)
                continue
            try:
                doc = json.loads(line[6:])
                for ch in doc.get("choices") or []:
                    d = ch.get("delta") or {}
                    c = d.get("content")
                    if isinstance(c, str):
                        d["content"] = _visible_text(
                            c.split(_FINAL_MARK)[-1])
                line = "data: " + json.dumps(doc)
            except ValueError:
                pass
            out.append(line)
        yield "\n".join(out).encode()



@router.post("/v2/chat/completions")
async def completions(request: Request, _user: User = Depends(local_owner)):
    endpoint = os.getenv("THOTH_LOCAL_LLM_URL", "")
    target = urlsplit(endpoint)
    model = os.getenv("THOTH_LOCAL_MODEL", "")
    host = target.hostname or ""
    try:
        private = ipaddress.ip_address(host).is_private or ipaddress.ip_address(host).is_loopback
    except ValueError:
        private = host in {"host.docker.internal", "localhost"}
    if (not model or target.scheme != "http" or not private
            or target.username or target.query or target.fragment):
        raise HTTPException(503, "Local model is unavailable")
    body = bytearray()
    async for chunk in request.stream():
        if len(body) + len(chunk) > 1024 * 1024:
            raise HTTPException(413, "Model request is too large")
        body.extend(chunk)
    try:
        data = json.loads(body)
        messages = data["messages"]
        if not isinstance(messages, list) or not messages:
            raise ValueError()
    except (KeyError, TypeError, ValueError):
        raise HTTPException(422, "Provide a list of chat messages") from None
    payload = {key: data[key] for key in (
        "messages", "stream", "temperature", "max_tokens", "tools", "tool_choice", "response_format",
    ) if key in data}
    payload["model"] = model
    timeout = float(os.getenv("THOTH_LOCAL_LLM_TIMEOUT_S", "600"))
    client = httpx.AsyncClient(timeout=timeout, trust_env=False)
    try:
        call = client.build_request("POST", f"{endpoint.rstrip('/')}/chat/completions", json=payload)
        response = await client.send(call, stream=payload.get("stream") is True)
        response.raise_for_status()
    except httpx.HTTPError:
        await client.aclose()
        raise HTTPException(502, "Local model did not complete the request") from None

    if payload.get("stream") is not True:
        try:
            return JSONResponse(_sanitize_body(response.json()))
        finally:
            await client.aclose()

    async def stream():
        san = _StreamSanitizer()
        try:
            async for chunk in response.aiter_bytes():
                for out in san.feed(chunk):
                    yield out
        finally:
            await client.aclose()

    return StreamingResponse(stream(), media_type="text/event-stream")
