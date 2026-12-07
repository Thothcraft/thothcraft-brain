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
            return JSONResponse(response.json())
        finally:
            await client.aclose()

    async def stream():
        try:
            async for chunk in response.aiter_bytes():
                yield chunk
        finally:
            await client.aclose()

    return StreamingResponse(stream(), media_type="text/event-stream")
