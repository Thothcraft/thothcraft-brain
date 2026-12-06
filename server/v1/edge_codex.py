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
    return await asyncio.to_thread(_complete, prompt, background, effort, schema)
