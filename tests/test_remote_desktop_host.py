import asyncio
import importlib.util
from pathlib import Path
from types import SimpleNamespace

import pytest

HOST_PATH = Path(__file__).parents[1] / "deploy/edge/live-desktop-host.py"
spec = importlib.util.spec_from_file_location("live_desktop_host", HOST_PATH)
host = importlib.util.module_from_spec(spec)
spec.loader.exec_module(host)


def test_strict_host_input_validation():
    assert host.checked_input({"kind": "move", "x": 0.5, "y": 1}) == ("move", (0.5, 1))
    assert host.checked_input({"kind": "button", "code": 272, "down": True}) == ("button", (272, 1))
    for invalid in (
        {"kind": "move", "x": float("nan"), "y": 0},
        {"kind": "move", "x": 1.1, "y": 0},
        {"kind": "key", "code": 30, "down": "true"},
        {"kind": "button", "code": 1, "down": True},
        {"kind": "wheel", "dx": 1000000, "dy": 0},
        {"kind": "exec", "command": "echo disallowed"},
    ):
        with pytest.raises(ValueError):
            host.checked_input(invalid)


def test_host_viewer_real_webrtc_loopback(monkeypatch):
    pytest.importorskip("aiortc")
    import httpx
    import aioice.ice
    import numpy as np
    from aiortc import RTCPeerConnection, RTCSessionDescription, RTCConfiguration
    from fastapi import FastAPI
    from server import remote_desktop as remote
    from server.auth import get_current_user

    commands = []

    class FakePortal:
        async def open(self, control):
            assert control
            self.closed = asyncio.Event()
            return self

        async def input(self, value, dimensions):
            commands.append(value)

        async def close(self):
            pass

    class FakeFrames:
        def __init__(self, portal):
            self.latest = np.full((240, 320, 3), 127, dtype=np.uint8)

        async def run(self):
            await asyncio.Future()

        def close(self):
            pass

    # Restrict the test to loopback; do not enumerate real host interfaces.
    monkeypatch.setattr(aioice.ice, "get_host_addresses", lambda **_: ["127.0.0.1"])
    monkeypatch.setattr(host, "Portal", FakePortal)
    monkeypatch.setattr(host, "Frames", FakeFrames)
    monkeypatch.setattr(remote, "broker", remote.Broker())
    monkeypatch.setenv("THOTH_EDGE_ACCESS_KEY", "test")
    monkeypatch.setenv("THOTH_WEBRTC_ICE_SERVERS", "[]")
    api = FastAPI()
    api.include_router(remote.router)
    api.dependency_overrides[get_current_user] = lambda: SimpleNamespace(userId=1)

    @api.post("/v1/edge/session")
    def session():
        return {"access_token": "test"}

    real_client = httpx.AsyncClient
    monkeypatch.setattr(httpx, "AsyncClient", lambda **kwargs:
                        real_client(transport=httpx.ASGITransport(app=api), **kwargs))

    async def exercise():
        worker = asyncio.create_task(host.serve(SimpleNamespace(
            base="http://127.0.0.1", control=True, agent=True)))
        viewer = RTCPeerConnection(RTCConfiguration(iceServers=[]))
        sid = None
        try:
            async with real_client(transport=httpx.ASGITransport(app=api), base_url="http://test") as client:
                prefix = "/v1/edge/remote-desktop"
                for _ in range(100):
                    if (await client.get(prefix+"/status")).json()["online"]:
                        break
                    if worker.done():
                        worker.result()
                    await asyncio.sleep(.05)
                else:
                    pytest.fail("Host not online")
                viewer.addTransceiver("video", direction="recvonly")
                channel = viewer.createDataChannel("thoth-input")
                ready = asyncio.Event()
                track_received = asyncio.Future()

                @channel.on("open")
                def opened():
                    ready.set()

                @viewer.on("track")
                def track(track):
                    track_received.set_result(track)

                await viewer.setLocalDescription(await viewer.createOffer())
                offer = viewer.localDescription
                r = await client.post(prefix+"/viewer", json={"type": offer.type, "sdp": offer.sdp})
                r.raise_for_status()
                sid = r.json()["id"]
                for _ in range(100):
                    answer = (await client.get(prefix+"/viewer/"+sid)).json()["answer"]
                    if answer:
                        await viewer.setRemoteDescription(RTCSessionDescription(**answer))
                        break
                    if worker.done():
                        worker.result()
                    await asyncio.sleep(.1)
                else:
                    pytest.fail("No WebRTC answer")
                await asyncio.wait_for(ready.wait(), 10)
                track = await asyncio.wait_for(track_received, 5)
                video = await asyncio.wait_for(track.recv(), 5)
                assert (video.width, video.height) == (320, 240)
                channel.send('{"kind":"button","code":272,"down":true}')
                await asyncio.sleep(.5)
                assert not commands, "view-only channel cannot inject input"
                allowed = await client.post(prefix+"/agent/input", json={"kind":"move","x":.5,"y":.5})
                assert allowed.status_code == 202
                for _ in range(100):
                    if commands:
                        break
                    await asyncio.sleep(.05)
                assert commands[-1]["kind"] == "move"
                control_route = prefix+"/viewer/"+sid+"/control"
                assert (await client.post(control_route, json={"enabled": True})).json()["controlling"]
                await asyncio.sleep(.6)
                commands.clear()
                channel.send('{"kind":"button","code":272,"down":true}')
                for _ in range(100):
                    if commands:
                        break
                    await asyncio.sleep(.05)
                assert commands[-1] == {"kind":"button","code":272,"down":True}
                denied = await client.post(prefix+"/agent/input", json={"kind":"move","x":.5,"y":.5})
                assert denied.status_code == 409
                assert not (await client.post(control_route, json={"enabled": False})).json()["controlling"]
                for _ in range(100):
                    if len(commands) > 1:
                        break
                    await asyncio.sleep(.05)
                assert commands[-1] == {"kind":"button","code":272,"down":False}
                assert (await client.post(prefix+"/agent/input", json={"kind":"move","x":.1,"y":.1})).status_code == 202
                await client.delete(prefix+"/viewer/"+sid)
        finally:
            await viewer.close()
            worker.cancel()
            await asyncio.gather(worker, return_exceptions=True)

    asyncio.run(exercise())
