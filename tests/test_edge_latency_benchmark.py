"""Offline tests for the explicitly invoked latency benchmark harness."""
import io
import json
from pathlib import Path
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import patch
import wave

from benchmarks import edge_latency as bench


def lines(frames):
    return io.BytesIO(b"".join(json.dumps(frame).encode()+b"\n" for frame in frames))


class FakeHTTP:
    def __init__(self, response):
        self.response=response
        self.calls=[]
    def request(self,path,body):
        self.calls.append((path,body))
        return self.response


class BenchmarkTests(unittest.TestCase):
    def test_ollama_stream_separates_reasoning_from_visible(self):
        http=FakeHTTP(lines([{"thinking":"hidden"},{"response":"visible"},
                            {"done":True,"prompt_eval_count":512,"eval_count":80,
                             "prompt_eval_duration":2_000_000_000,"eval_duration":8_000_000_000,
                             "load_duration":100_000_000,"total_duration":10_100_000_000}]))
        result=bench.ollama_generate(http,"sample",512,128,"low")
        self.assertEqual(result["prompt_tokens"],512)
        self.assertEqual(result["generated_tokens"],80)
        self.assertEqual(result["generation_tps"],10)
        self.assertEqual(result["prompt_tps"],256)
        self.assertGreaterEqual(result["first_visible_s"],result["ttft_s"])
        self.assertEqual(http.calls[0][1]["think"],"low")

    def test_openai_counts_usage_and_visible(self):
        frames=[{"choices":[{"delta":{"reasoning_content":"thinking"}}]},
                {"choices":[{"delta":{"content":"answer"}}]},
                {"choices":[{"delta":{},"finish_reason":"stop"}]},
                {"choices":[],"usage":{"prompt_tokens":17,"completion_tokens":12}}]
        http=FakeHTTP(io.BytesIO(b"".join(b"data: "+json.dumps(f).encode()+b"\n\n" for f in frames)+b"data: [DONE]\n\n"))
        result=bench.openai_stream(http,"small",512,128,True)
        self.assertEqual(result["prompt_tokens"],17)
        self.assertEqual(result["generated_tokens"],12)
        self.assertEqual(result["visible_chars"],6)
        self.assertEqual(http.calls[0][1]["chat_template_kwargs"],{"enable_thinking":False})

    def test_cold_and_warm_groups_separate_and_failures_not_counted(self):
        report=bench.Report()
        report.add("generate",1,model="m",load="resident",ttft_s=.1)
        report.add("generate",4,model="m",load="resident",ttft_s=.4)
        report.add("generate",12,model="m",load="unloaded")
        report.add("generate",50,"error",model="m",load="resident")
        warm,cold=report.summary()
        self.assertEqual(warm["n"],2)
        self.assertEqual(warm["failures"],1)
        self.assertEqual(warm["p50_s"],2.5)
        self.assertEqual(warm["p95_s"],4)
        self.assertEqual(cold["p50_s"],12)

    def test_reject_hosted_endpoint_and_embedded_credentials(self):
        for url in ("https://example.com","http://user:secret@localhost","http://127.0.0.1?token=secret"):
            with self.assertRaises(ValueError):
                bench.local_url(url)
        self.assertEqual(bench.local_url("http://127.0.0.1:1234/v1/"),"http://127.0.0.1:1234/v1")

    def test_wav_duration_is_exact(self):
        buffer=io.BytesIO()
        with wave.open(buffer,"wb") as w:
            w.setparams((1,2,16000,0,"NONE",""))
            w.writeframes(b"\0\0"*1600)
        self.assertEqual(bench.wav_length(bench.wav_clip(buffer.getvalue(),5)),5)

    def test_real_store_and_file_fixture(self):
        report=bench.Report()
        bench.file_store(report,SimpleNamespace(records=10,repeats=2,file_bytes=512))
        self.assertGreaterEqual(len(report.samples),16)
        self.assertTrue(all(s["status"]=="ok" for s in report.samples))
        self.assertEqual(sum(s["operation"]=="memory.save_context" for s in report.samples),2)


if __name__=="__main__":
    unittest.main()
