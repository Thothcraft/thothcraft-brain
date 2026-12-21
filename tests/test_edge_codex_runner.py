"""Queue and local-backend contract for the host Codex runner."""

import asyncio
import importlib.util
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch


_runner_path = Path(__file__).resolve().parents[1] / "deploy/edge/codex-runner.py"
_spec = importlib.util.spec_from_file_location("edge_codex_runner", _runner_path)
runner_module = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(runner_module)


class RunnerTest(unittest.IsolatedAsyncioTestCase):
    def make_runner(self):
        directory = self.enterContext(tempfile.TemporaryDirectory())
        self.enterContext(patch.dict("os.environ", {
            "THOTH_CODEX_HOME": directory,
            "THOTH_CODEX_NATIVE_URL": "http://127.0.0.1:18881/v1",
            "THOTH_CODEX_OLLAMA_URL": "http://127.0.0.1:11434/v1",
        }))
        runner = runner_module.Runner()
        self.addCleanup(runner.isolation.cleanup)
        return runner

    async def test_interactive_preempts_report_and_releases_slot(self):
        runner = self.make_runner()
        background_started = asyncio.Event()

        async def model(prompt, effort, schema, *, cwd=None, tools=False):
            if prompt == "report":
                background_started.set()
                await asyncio.Future()
            return prompt

        with patch.object(runner, "run", model):
            report = asyncio.create_task(runner.complete("report", True))
            await asyncio.wait_for(background_started.wait(), timeout=2)
            self.assertEqual(await runner.complete("chat", False), "chat")
            with self.assertRaises(runner_module.Busy):
                await report
            self.assertEqual(await runner.complete("later report", True), "later report")

    async def test_ollama_follows_native_failure(self):
        runner = self.make_runner()
        attempts = []

        async def turn(endpoint, prompt, effort, schema, *, cwd=None, tools=False):
            attempts.append(endpoint)
            if endpoint == runner.backends[0]:
                raise RuntimeError("unavailable")
            return prompt

        with (
            patch.object(runner, "turn", turn),
            patch.object(runner, "fallback_has_headroom", return_value=True),
        ):
            self.assertEqual(await runner.complete("chat", False), "chat")
        self.assertEqual(attempts, list(runner.backends))

    async def test_low_memory_blocks_fallback(self):
        runner = self.make_runner()
        attempts = []

        async def turn(endpoint, prompt, effort, schema, *, cwd=None, tools=False):
            attempts.append(endpoint)
            raise RuntimeError("unavailable")

        with (
            patch.object(runner, "turn", turn),
            patch.object(runner, "fallback_has_headroom", return_value=False),
        ):
            with self.assertRaises(RuntimeError):
                await runner.complete("chat", False)
        self.assertEqual(attempts, [runner.native])

    def test_model_bridge_removes_tools_without_changing_schema(self):
        payload = {
            "model": "gpt-oss:20b", "input": "Example report",
            "tools": [{"type": "function", "name": "request_user_input"}],
            "tool_choice": "auto", "parallel_tool_calls": False,
            "text": {"format": {"type": "json_schema"}},
        }
        forwarded = json.loads(runner_module.tool_free_request(json.dumps(payload)))
        self.assertEqual(forwarded, {name: payload[name] for name in ("model", "input", "text")})

    def test_model_bridge_rejects_unsolicited_tool_event(self):
        self.assertTrue(runner_module.text_only_event(
            b'data: {"item":{"type":"message"}}\n'
        ))
        self.assertFalse(runner_module.text_only_event(
            b'data: {"item":{"type":"function_call"}}\n'
        ))

    async def test_remote_inference_endpoint_is_rejected(self):
        self.make_runner()
        with patch.dict("os.environ", {"THOTH_CODEX_NATIVE_URL": "https://example.com/v1"}):
            with self.assertRaises(ValueError):
                runner_module.Runner()
