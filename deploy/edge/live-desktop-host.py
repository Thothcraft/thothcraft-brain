#!/usr/bin/env python3
"""Run as the logged-in Ubuntu user, NOT as root or inside the Brain container."""
from __future__ import annotations

import argparse
import asyncio
import io
import json
import math
import os
import secrets
import signal
import time
from typing import Any


def checked_input(value: Any):
    """Reject rather than execute malformed or out-of-range remote input."""
    if not isinstance(value, dict):
        raise ValueError("input must be an object")
    kind = value.get("kind")
    if kind == "move":
        x, y = value.get("x"), value.get("y")
        if any(type(v) not in (int, float) or not math.isfinite(v) or not 0 <= v <= 1 for v in (x, y)):
            raise ValueError("invalid position")
        return kind, (x, y)
    if kind in ("button", "key"):
        code, down = value.get("code"), value.get("down")
        if type(code) is not int or type(down) is not bool:
            raise ValueError("invalid key/button")
        if (kind == "button" and code not in (272, 273, 274)) or (kind == "key" and not 1 <= code <= 255):
            raise ValueError("unsupported key/button")
        return kind, (code, int(down))
    if kind == "wheel":
        dx, dy = value.get("dx", 0), value.get("dy", 0)
        if any(type(v) is not int or abs(v) > 20 for v in (dx, dy)):
            raise ValueError("invalid scroll")
        return kind, (dx, dy)
    raise ValueError("unknown input")


class Portal:
    async def open(self, control):
        from dbus_next import Variant, Message, MessageType
        from dbus_next.aio import MessageBus
        from dbus_next.constants import BusType

        self.V = Variant
        self.bus = await MessageBus(bus_type=BusType.SESSION, negotiate_unix_fd=True).connect()
        self.MessageType = MessageType
        self.path = "/org/freedesktop/portal/desktop"
        self.destination = "org.freedesktop.portal.Desktop"
        intro = await self.bus.introspect(self.destination, self.path)
        obj = self.bus.get_proxy_object(self.destination, self.path, intro)
        self.remote = obj.get_interface("org.freedesktop.portal.RemoteDesktop")
        self.screen = obj.get_interface("org.freedesktop.portal.ScreenCast")
        # Install the signal match before issuing requests; otherwise a fast
        # response can arrive before an observer is attached.
        reply = await self.bus.call(Message(
            destination="org.freedesktop.DBus", path="/org/freedesktop/DBus",
            interface="org.freedesktop.DBus", member="AddMatch", signature="s",
            body=["type='signal',interface='org.freedesktop.portal.Request',member='Response'"]))
        if reply.message_type == MessageType.ERROR:
            raise RuntimeError("Cannot subscribe to desktop portal")
        self.pending = {}
        self.closed = asyncio.Event()
        self.session = None

        def signal_handler(message):
            if message.message_type != MessageType.SIGNAL:
                return
            if message.interface == "org.freedesktop.portal.Request" and message.member == "Response":
                future = self.pending.get(message.path)
                if future and not future.done():
                    future.set_result(message.body)
            if message.interface == "org.freedesktop.portal.Session" and message.member == "Closed":
                if message.path == self.session:
                    self.closed.set()
        self.bus.add_message_handler(signal_handler)
        await self.bus.call(Message(destination="org.freedesktop.DBus", path="/org/freedesktop/DBus",
                                    interface="org.freedesktop.DBus", member="AddMatch", signature="s",
                                    body=["type='signal',interface='org.freedesktop.portal.Session',member='Closed'"]))
        token = "thoth" + secrets.token_hex(8)
        manager = self.remote if control else self.screen
        result = await self.request(manager.call_create_session, options={"session_handle_token": self.V("s", token)})
        self.session = result["session_handle"].value
        if control:
            await self.request(self.remote.call_select_devices, self.session, options={"types": self.V("u", 3)})
        await self.request(self.screen.call_select_sources, self.session, options={
            "types": self.V("u", 1), "multiple": self.V("b", False), "cursor_mode": self.V("u", 2)})
        result = await self.request(manager.call_start, self.session, "", options={})
        streams = result["streams"].value
        if len(streams) != 1:
            raise RuntimeError("Select exactly one monitor")
        self.node, props = streams[0]
        size = props.get("logical_size") or props.get("size")
        self.size = size.value if size else None
        if control and int(result.get("devices", self.V("u", 0)).value) & 3 != 3:
            raise RuntimeError("Keyboard and pointer permission were not granted")
        self.fd = await self.screen.call_open_pipe_wire_remote(self.session, {})
        return self

    async def request(self, method, *args, options):
        token = "thoth" + secrets.token_hex(12)
        path = "/org/freedesktop/portal/desktop/request/" + self.bus.unique_name[1:].replace(".", "_") + "/" + token
        future = asyncio.get_running_loop().create_future()
        self.pending[path] = future
        try:
            handle = await method(*args, {**options, "handle_token": self.V("s", token)})
            if handle != path:
                raise RuntimeError("Portal returned an unexpected request handle")
            status, result = await asyncio.wait_for(future, timeout=120)
            if status:
                raise RuntimeError("Desktop portal permission canceled or denied")
            return result
        finally:
            self.pending.pop(path, None)

    async def input(self, command, dimensions):
        kind, args = checked_input(command)
        if kind == "move":
            w, h = self.size or dimensions
            await self.remote.call_notify_pointer_motion_absolute(
                self.session, {}, self.node, float(args[0] * max(0, w - 1)), float(args[1] * max(0, h - 1)))
        elif kind == "button":
            await self.remote.call_notify_pointer_button(self.session, {}, *args)
        elif kind == "key":
            await self.remote.call_notify_keyboard_keycode(self.session, {}, *args)
        else:
            dx, dy = args
            if dx:
                await self.remote.call_notify_pointer_axis_discrete(self.session, {}, 1, dx)
            if dy:
                await self.remote.call_notify_pointer_axis_discrete(self.session, {}, 0, dy)

    async def close(self):
        if getattr(self, "session", None):
            try:
                intro = await self.bus.introspect(self.destination, self.session)
                obj = self.bus.get_proxy_object(self.destination, self.session, intro)
                await obj.get_interface("org.freedesktop.portal.Session").call_close()
            except Exception:
                pass
        if getattr(self, "fd", None) is not None:
            try:
                os.close(self.fd)
            except OSError:
                pass
        if getattr(self, "bus", None):
            self.bus.disconnect()


class Frames:
    def __init__(self, portal):
        import gi
        gi.require_version("Gst", "1.0")
        gi.require_version("GstVideo", "1.0")
        from gi.repository import Gst, GstVideo
        self.Gst, self.GstVideo = Gst, GstVideo
        Gst.init(None)
        self.pipeline = Gst.parse_launch(
            f"pipewiresrc fd={int(portal.fd)} path={int(portal.node)} do-timestamp=true "
            "! videoconvert ! video/x-raw,format=RGB ! appsink name=frames drop=true max-buffers=1 sync=false")
        self.sink = self.pipeline.get_by_name("frames")
        if self.pipeline.set_state(Gst.State.PLAYING) == Gst.StateChangeReturn.FAILURE:
            raise RuntimeError("Cannot start PipeWire video stream")
        self.latest = None
        self.last = time.monotonic()

    def pull(self):
        import numpy as np
        sample = self.sink.emit("try-pull-sample", self.Gst.SECOND)
        if not sample:
            return None
        info = self.GstVideo.VideoInfo.new_from_caps(sample.get_caps())
        buf = sample.get_buffer()
        raw = buf.extract_dup(0, buf.get_size())
        stride, width, height = info.stride[0], info.width, info.height
        return np.frombuffer(raw, dtype=np.uint8).reshape(-1, stride)[:height, :width*3].reshape(height, width, 3).copy()

    async def run(self):
        while True:
            next_frame = await asyncio.to_thread(self.pull)
            if next_frame is not None:
                self.latest, self.last = next_frame, time.monotonic()
            elif time.monotonic() - self.last > 10:
                raise RuntimeError("PipeWire screen stream ended")
            await asyncio.sleep(0.01)

    def close(self):
        self.pipeline.set_state(self.Gst.State.NULL)


async def serve(args):
    import httpx
    from aiortc import RTCPeerConnection, RTCSessionDescription, RTCConfiguration, RTCIceServer, VideoStreamTrack
    from av import VideoFrame
    from PIL import Image

    from urllib.parse import urlparse
    url = urlparse(args.base)
    if url.scheme != "https" and (url.scheme != "http" or url.hostname not in {"127.0.0.1", "localhost", "::1"}):
        raise ValueError("Use loopback HTTP or HTTPS for the desktop host")
    portal = Portal()
    frames = None
    frame_worker = None
    pc = None
    active = None
    channel_session = None
    control_epoch = None
    controlling = False
    host_secret = None
    held = set()
    input_lock = asyncio.Lock()
    input_queue = asyncio.Queue(maxsize=128)
    stop = asyncio.Event()
    for signum in (signal.SIGINT, signal.SIGTERM):
        asyncio.get_running_loop().add_signal_handler(signum, stop.set)

    async def release():
        async with input_lock:
            for kind, code in list(held):
                try:
                    await portal.input({"kind": kind, "code": code, "down": False}, (1, 1))
                except Exception:
                    pass
            held.clear()

    async def perform(command):
        if not args.control or frames.latest is None:
            return
        kind, values = checked_input(command)
        h, w = frames.latest.shape[:2]
        async with input_lock:
            await portal.input(command, (w, h))
            if kind in ("key", "button"):
                key = (kind, values[0])
                (held.add if values[1] else held.discard)(key)

    async def consume():
        while True:
            sid, epoch, command = await input_queue.get()
            if controlling and epoch == control_epoch and sid is not None and sid == active and sid == channel_session:
                try:
                    await perform(command)
                except (ValueError, TypeError):
                    pass

    class Track(VideoStreamTrack):
        async def recv(self):
            pts, base = await self.next_timestamp()
            for _ in range(100):
                if frames.latest is not None:
                    break
                await asyncio.sleep(.03)
            if frames.latest is None:
                raise RuntimeError("No PipeWire frame")
            frame = VideoFrame.from_ndarray(frames.latest, format="rgb24")
            frame.pts, frame.time_base = pts, base
            return frame

    async with httpx.AsyncClient(base_url=args.base.rstrip("/"), timeout=15) as client:
        async def login():
            key = os.environ.get("THOTH_EDGE_ACCESS_KEY")
            if not key:
                raise RuntimeError("Set THOTH_EDGE_ACCESS_KEY in the local host environment")
            response = await client.post("/v1/edge/session", json={"secret": key})
            response.raise_for_status()
            client.headers["Authorization"] = "Bearer " + response.json()["access_token"]
        uri = "/v1/edge/remote-desktop"
        await login()

        async def request(method, path, **kwargs):
            response = await client.request(method, uri+path, **kwargs)
            if response.status_code == 401:
                await login()
                response = await client.request(method, uri+path, **kwargs)
            response.raise_for_status()
            return response

        consumer = None
        try:
            await portal.open(args.control)
            frames = Frames(portal)
            frame_worker = asyncio.create_task(frames.run())
            consumer = asyncio.create_task(consume())
            ice = (await request("GET", "/ice")).json()
            config = RTCConfiguration(iceServers=[RTCIceServer(**item) for item in ice])
            host_secret = (await request("POST", "/host", json={"control": args.control, "agent": args.agent})).json()["host_token"]
            client.headers["X-Thoth-Host"] = host_secret
            print("Thoth desktop host ready; Ctrl+C revokes remote access.", flush=True)
            last_frame = 0.
            while not stop.is_set() and not portal.closed.is_set():
                if frame_worker.done():
                    frame_worker.result()
                if consumer.done():
                    consumer.result()
                state = (await request("GET", "/host")).json()
                session = state["session"]
                sid = session["id"] if session else None
                next_control = bool(session and session["controlling"])
                next_epoch = session["control_epoch"] if session else None
                if controlling or next_control or (sid == active and control_epoch != next_epoch):
                    if sid != active or control_epoch != next_epoch or controlling != next_control:
                        controlling = False
                        await release()
                control_epoch = next_epoch
                controlling = next_control
                if sid != active:
                    active = None
                    channel_session = None
                    if pc:
                        await pc.close()
                        pc = None
                    active = sid
                    if session:
                        pc = RTCPeerConnection(config)

                        @pc.on("datachannel")
                        def channel_open(channel, bound_sid=sid):
                            nonlocal channel_session
                            if channel.label != "thoth-input":
                                channel.close()
                                return
                            channel_session = bound_sid

                            @channel.on("message")
                            def message(data):
                                if not args.control or not controlling or bound_sid != active or not isinstance(data, str) or len(data) > 2048:
                                    return
                                try:
                                    command = json.loads(data)
                                    checked_input(command)
                                    input_queue.put_nowait((bound_sid, control_epoch, command))
                                except asyncio.QueueFull:
                                    channel.close()
                                except (ValueError, TypeError):
                                    pass

                            @channel.on("close")
                            def channel_closed():
                                nonlocal channel_session
                                if channel_session == bound_sid:
                                    channel_session = None
                                    if controlling:
                                        asyncio.create_task(release())
                        offer = session["offer"]
                        await pc.setRemoteDescription(RTCSessionDescription(**offer))
                        pc.addTrack(Track())
                        await pc.setLocalDescription(await pc.createAnswer())
                        answer = pc.localDescription
                        await request("POST", "/host/answer", json={"session_id": sid, "sdp": answer.sdp, "type": answer.type})
                if args.agent and not controlling:
                    for command in state["commands"]:
                        try:
                            await perform(command)
                        except (ValueError, TypeError):
                            pass
                if args.agent and frames.latest is not None and time.monotonic() - last_frame >= 1:
                    image = Image.fromarray(frames.latest)
                    image.thumbnail((1280, 720))
                    out = io.BytesIO()
                    image.save(out, format="JPEG", quality=70)
                    await request("POST", "/host/frame", content=out.getvalue())
                    last_frame = time.monotonic()
                await asyncio.sleep(.25)
        finally:
            active = None
            if consumer:
                consumer.cancel()
                await asyncio.gather(consumer, return_exceptions=True)
            await release()
            if pc:
                await pc.close()
            if host_secret:
                try:
                    await request("DELETE", "/host")
                except Exception:
                    pass
            if frame_worker:
                frame_worker.cancel()
                await asyncio.gather(frame_worker, return_exceptions=True)
            if frames:
                frames.close()
            await portal.close()


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--base", default=os.getenv("THOTH_EDGE_URL", f"http://127.0.0.1:{os.getenv('THOTH_EDGE_PORT', '18000')}"))
    parser.add_argument("--control", action="store_true", help="Ask Ubuntu for remote mouse/keyboard permission")
    parser.add_argument("--agent", action="store_true", help="Enable volatile 1 FPS snapshots and agent input until a viewer takes control")
    asyncio.run(serve(parser.parse_args()))
