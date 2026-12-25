"""Client for the dedicated host-local Codex process."""

import asyncio
import json
import os
from urllib.error import HTTPError
from urllib.request import HTTPRedirectHandler, Request, build_opener


class CodexBusy(RuntimeError):
    """The inference queue cannot currently accept this work."""


class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def _complete(prompt: str, background: bool, effort: str, schema: dict | None) -> str:
    url = os.getenv("THOTH_CODEX_URL", "").rstrip("/")
    token = os.getenv("THOTH_CODEX_TOKEN")
    if not url or not token:
        raise RuntimeError("Edge Codex is unavailable")
    request = Request(
        f"{url}/complete",
        data=json.dumps({
            "prompt": prompt, "background": background, "effort": effort, "schema": schema,
        }).encode(),
        headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json"},
    )
    try:
        with build_opener(_NoRedirect()).open(request, timeout=330) as response:
            result = json.load(response)
    except HTTPError as error:
        if error.code in (409, 429):
            raise CodexBusy("Edge Codex is busy") from None
        raise RuntimeError("Edge Codex could not complete this request") from None
    except (ValueError, OSError):
        raise RuntimeError("Edge Codex is unreachable") from None
    if not isinstance(result, dict) or not isinstance(result.get("text"), str):
        raise RuntimeError("Edge Codex returned an invalid response")
    return result["text"]


async def complete(
    prompt: str, *, background: bool = False, effort: str = "low", schema: dict | None = None
) -> str:
    if os.getenv("THOTH_CHAT_TRANSPORT") == "ollama":
        from server.thoth import inference
        import httpx
        if background:
            from server.thoth.desktop import workflow
            if workflow.lock.locked() or inference.owner_recent():
                raise CodexBusy("Interactive work has priority")
        else:
            inference.interactive()
        endpoint = inference.endpoint()
        if not endpoint.endswith("/v1/chat/completions"):
            raise ValueError("Expected the local Ollama /v1 endpoint")
        body = {"model":inference.model(),"think":False,"stream":False,
                "messages":[{"role":"user","content":prompt}],
                "options":{"num_predict":300 if background else 768,"temperature":0.1,"num_ctx":8192}}
        if schema:
            body["format"]=schema
        async with httpx.AsyncClient(trust_env=False,timeout=80) as client:
            post = asyncio.create_task(client.post(endpoint.removesuffix("/v1/chat/completions")+"/api/chat",json=body))
            try:
                if background:
                    while not post.done():
                        await asyncio.wait({post},timeout=.5)
                        if not post.done() and (inference.owner_recent() or workflow.lock.locked()):
                            raise CodexBusy("Interactive work has priority")
                reply=await post
            finally:
                if not post.done():
                    post.cancel()
                    await asyncio.gather(post,return_exceptions=True)
            reply.raise_for_status()
            data=reply.json()
            if data.get("done_reason")=="length":
                raise ValueError("Incomplete local response")
            return data["message"]["content"]
    return await asyncio.to_thread(_complete, prompt, background, effort, schema)
