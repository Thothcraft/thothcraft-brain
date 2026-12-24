#!/usr/bin/env python3
"""thoth-vnc: VNC server for the live GNOME/Wayland session via mutter D-Bus.

Captures the primary monitor through org.gnome.Mutter.ScreenCast (PipeWire)
and injects input through a linked org.gnome.Mutter.RemoteDesktop session —
the same mechanism gnome-remote-desktop uses, but as a plain user process.

Protocol: RFB 3.8, VNC-auth security, raw encoding with 64x64 tile diffing.
"""

import argparse
import os
import socket
import struct
import http.server
import json
import threading
import zlib
import time

import gi

gi.require_version('Gst', '1.0')
from gi.repository import Gio, Gst, GLib  # noqa: E402

TILE = 64
FPS_CAP = 15

# ---------------------------------------------------------------- mutter ----

SESSION_BUS = None


def call(dest, path, iface, method, params=None, reply=None):
    return SESSION_BUS.call_sync(
        dest, path, iface, method, params,
        GLib.VariantType.new(reply) if reply else None,
        Gio.DBusCallFlags.NONE, -1, None)


class MutterSession:
    """Linked ScreenCast + RemoteDesktop session pair."""

    def __init__(self):
        # RemoteDesktop session first (not started); its SessionId links the
        # screencast session that mutter will start on our behalf.
        self.rd_path = call(
            'org.gnome.Mutter.RemoteDesktop',
            '/org/gnome/Mutter/RemoteDesktop',
            'org.gnome.Mutter.RemoteDesktop', 'CreateSession',
            None, '(o)').unpack()[0]
        self.session_id = call(
            'org.gnome.Mutter.RemoteDesktop', self.rd_path,
            'org.freedesktop.DBus.Properties', 'Get',
            GLib.Variant(
                '(ss)', ('org.gnome.Mutter.RemoteDesktop.Session',
                         'SessionId')),
            '(v)').unpack()[0]

        self.node_id = None
        SESSION_BUS.signal_subscribe(
            'org.gnome.Mutter.ScreenCast',
            'org.gnome.Mutter.ScreenCast.Stream', 'PipeWireStreamAdded',
            None, None, 0, self._on_stream)

        self.sc_path = call(
            'org.gnome.Mutter.ScreenCast',
            '/org/gnome/Mutter/ScreenCast',
            'org.gnome.Mutter.ScreenCast', 'CreateSession',
            GLib.Variant('(a{sv})', ({
                'remote-desktop-session-id':
                    GLib.Variant('s', self.session_id)},)),
            '(o)').unpack()[0]
        self.stream_path = call(
            'org.gnome.Mutter.ScreenCast', self.sc_path,
            'org.gnome.Mutter.ScreenCast.Session', 'RecordMonitor',
            GLib.Variant('(sa{sv})',
                         ('', {'cursor-mode': GLib.Variant('u', 2)})),
            '(o)').unpack()[0]
        call('org.gnome.Mutter.RemoteDesktop', self.rd_path,
             'org.gnome.Mutter.RemoteDesktop.Session', 'Start')

    def _on_stream(self, conn, sender, path, iface, signame, params):
        if signame == 'PipeWireStreamAdded':
            self.node_id = params.unpack()[0]

    def wait_node(self, timeout=8):
        ctx = GLib.MainContext.default()
        t0 = time.time()
        while self.node_id is None and time.time() - t0 < timeout:
            ctx.iteration(False)
            time.sleep(0.02)
        if self.node_id is None:
            raise RuntimeError('no PipeWire stream from mutter')
        return self.node_id

    def stop(self):
        for dest, path, iface in (
                ('org.gnome.Mutter.RemoteDesktop', self.rd_path,
                 'org.gnome.Mutter.RemoteDesktop.Session'),
                ('org.gnome.Mutter.ScreenCast', self.sc_path,
                 'org.gnome.Mutter.ScreenCast.Session')):
            try:
                call(dest, path, iface, 'Stop')
            except Exception:
                pass

    def ping(self):
        call('org.gnome.Mutter.RemoteDesktop', self.rd_path,
             'org.freedesktop.DBus.Properties', 'Get',
             GLib.Variant(
                 '(ss)', ('org.gnome.Mutter.RemoteDesktop.Session',
                          'SessionId')),
             '(v)')

    # -- input --
    def pointer_move(self, x, y):
        call('org.gnome.Mutter.RemoteDesktop', self.rd_path,
             'org.gnome.Mutter.RemoteDesktop.Session',
             'NotifyPointerMotionAbsolute',
             GLib.Variant('(sdd)', (self.stream_path, float(x), float(y))))

    _X11_TO_EVDEV_BUTTON = {1: 0x110, 2: 0x112, 3: 0x111, 8: 0x113, 9: 0x114}

    def pointer_button(self, button, pressed):
        button = self._X11_TO_EVDEV_BUTTON.get(button, button)
        call('org.gnome.Mutter.RemoteDesktop', self.rd_path,
             'org.gnome.Mutter.RemoteDesktop.Session',
             'NotifyPointerButton', GLib.Variant('(ib)', (button, pressed)))

    def pointer_scroll(self, axis, steps):
        call('org.gnome.Mutter.RemoteDesktop', self.rd_path,
             'org.gnome.Mutter.RemoteDesktop.Session',
             'NotifyPointerAxisDiscrete',
             GLib.Variant('(ui)', (axis, steps)))

    def key(self, keysym, pressed):
        call('org.gnome.Mutter.RemoteDesktop', self.rd_path,
             'org.gnome.Mutter.RemoteDesktop.Session',
             'NotifyKeyboardKeysym', GLib.Variant('(ub)', (keysym, pressed)))


# ----------------------------------------------------------------- frames ---

class FrameGrabber:
    """Pulls BGRx frames from the PipeWire stream via GStreamer."""

    def __init__(self, node_id):
        Gst.init(None)
        self.width = self.height = 0
        self._lock = threading.Lock()
        self._frame = None
        self._seq = 0
        self.pipe = Gst.parse_launch(
            f'pipewiresrc path={node_id} ! videoconvert ! '
            'video/x-raw,format=BGRx ! '
            'appsink name=s emit-signals=true max-buffers=1 drop=true')
        sink = self.pipe.get_by_name('s')
        sink.connect('new-sample', self._on_sample)
        self.pipe.set_state(Gst.State.PLAYING)

    def _on_sample(self, sink):
        sample = sink.emit('pull-sample')
        if sample is None:
            return Gst.FlowReturn.OK
        st = sample.get_caps().get_structure(0)
        w, h = st.get_value('width'), st.get_value('height')
        buf = sample.get_buffer()
        ok, m = buf.map(Gst.MapFlags.READ)
        if ok:
            with self._lock:
                self._frame = bytes(m.data[:m.size])
                self.width, self.height = w, h
                self._seq += 1
            buf.unmap(m)
        return Gst.FlowReturn.OK

    def frame(self):
        with self._lock:
            return self._frame, self.width, self.height, self._seq

    def stop(self):
        self.pipe.set_state(Gst.State.NULL)


# ------------------------------------------------------------------- RFB ----

def _des_key(password):
    # VNC auth: key = password[:8] zero-padded, bits of each byte reversed.
    key = bytearray(8)
    for i, b in enumerate(password[:8].encode('latin-1', 'replace')):
        key[i] = int('{:08b}'.format(b)[::-1], 2)
    return bytes(key)


# Minimal DES (encrypt only) — needed for the RFB "VNC authentication"
# challenge/response so no external crypto dependency is required.
_DES_IP = (
    58, 50, 42, 34, 26, 18, 10, 2, 60, 52, 44, 36, 28, 20, 12, 4,
    62, 54, 46, 38, 30, 22, 14, 6, 64, 56, 48, 40, 32, 24, 16, 8,
    57, 49, 41, 33, 25, 17, 9, 1, 59, 51, 43, 35, 27, 19, 11, 3,
    61, 53, 45, 37, 29, 21, 13, 5, 63, 55, 47, 39, 31, 23, 15, 7)
_DES_FP = (
    40, 8, 48, 16, 56, 24, 64, 32, 39, 7, 47, 15, 55, 23, 63, 31,
    38, 6, 46, 14, 54, 22, 62, 30, 37, 5, 45, 13, 53, 21, 61, 29,
    36, 4, 44, 12, 52, 20, 60, 28, 35, 3, 43, 11, 51, 19, 59, 27,
    34, 2, 42, 10, 50, 18, 58, 26, 33, 1, 41, 9, 49, 17, 57, 25)
_DES_E = (
    32, 1, 2, 3, 4, 5, 4, 5, 6, 7, 8, 9, 8, 9, 10, 11, 12, 13,
    12, 13, 14, 15, 16, 17, 16, 17, 18, 19, 20, 21, 20, 21, 22, 23,
    24, 25, 24, 25, 26, 27, 28, 29, 28, 29, 30, 31, 32, 1)
_DES_P = (
    16, 7, 20, 21, 29, 12, 28, 17, 1, 15, 23, 26, 5, 18, 31, 10,
    2, 8, 24, 14, 32, 27, 3, 9, 19, 13, 30, 6, 22, 11, 4, 25)
_DES_PC1 = (
    57, 49, 41, 33, 25, 17, 9, 1, 58, 50, 42, 34, 26, 18,
    10, 2, 59, 51, 43, 35, 27, 19, 11, 3, 60, 52, 44, 36,
    63, 55, 47, 39, 31, 23, 15, 7, 62, 54, 46, 38, 30, 22,
    14, 6, 61, 53, 45, 37, 29, 21, 13, 5, 28, 20, 12, 4)
_DES_PC2 = (
    14, 17, 11, 24, 1, 5, 3, 28, 15, 6, 21, 10,
    23, 19, 12, 4, 26, 8, 16, 7, 27, 20, 13, 2,
    41, 52, 31, 37, 47, 55, 30, 40, 51, 45, 33, 48,
    44, 49, 39, 56, 34, 53, 46, 42, 50, 36, 29, 32)
_DES_SHIFTS = (1, 1, 2, 2, 2, 2, 2, 2, 1, 2, 2, 2, 2, 2, 2, 1)
_DES_S = (
    (14, 4, 13, 1, 2, 15, 11, 8, 3, 10, 6, 12, 5, 9, 0, 7,
     0, 15, 7, 4, 14, 2, 13, 1, 10, 6, 12, 11, 9, 5, 3, 8,
     4, 1, 14, 8, 13, 6, 2, 11, 15, 12, 9, 7, 3, 10, 5, 0,
     15, 12, 8, 2, 4, 9, 1, 7, 5, 11, 3, 14, 10, 0, 6, 13),
    (15, 1, 8, 14, 6, 11, 3, 4, 9, 7, 2, 13, 12, 0, 5, 10,
     3, 13, 4, 7, 15, 2, 8, 14, 12, 0, 1, 10, 6, 9, 11, 5,
     0, 14, 7, 11, 10, 4, 13, 1, 5, 8, 12, 6, 9, 3, 2, 15,
     13, 8, 10, 1, 3, 15, 4, 2, 11, 6, 7, 12, 0, 5, 14, 9),
    (10, 0, 9, 14, 6, 3, 15, 5, 1, 13, 12, 7, 11, 4, 2, 8,
     13, 7, 0, 9, 3, 4, 6, 10, 2, 8, 5, 14, 12, 11, 15, 1,
     13, 6, 4, 9, 8, 15, 3, 0, 11, 1, 2, 12, 5, 10, 14, 7,
     1, 10, 13, 0, 6, 9, 8, 7, 4, 15, 14, 3, 11, 5, 2, 12),
    (7, 13, 14, 3, 0, 6, 9, 10, 1, 2, 8, 5, 11, 12, 4, 15,
     13, 8, 11, 5, 6, 15, 0, 3, 4, 7, 2, 12, 1, 10, 14, 9,
     10, 6, 9, 0, 12, 11, 7, 13, 15, 1, 3, 14, 5, 2, 8, 4,
     3, 15, 0, 6, 10, 1, 13, 8, 9, 4, 5, 11, 12, 7, 2, 14),
    (2, 12, 4, 1, 7, 10, 11, 6, 8, 5, 3, 15, 13, 0, 14, 9,
     14, 11, 2, 12, 4, 7, 13, 1, 5, 0, 15, 10, 3, 9, 8, 6,
     4, 2, 1, 11, 10, 13, 7, 8, 15, 9, 12, 5, 6, 3, 0, 14,
     11, 8, 12, 7, 1, 14, 2, 13, 6, 15, 0, 9, 10, 4, 5, 3),
    (12, 1, 10, 15, 9, 2, 6, 8, 0, 13, 3, 4, 14, 7, 5, 11,
     10, 15, 4, 2, 7, 12, 9, 5, 6, 1, 13, 14, 0, 11, 3, 8,
     9, 14, 15, 5, 2, 8, 12, 3, 7, 0, 4, 10, 1, 13, 11, 6,
     4, 3, 2, 12, 9, 5, 15, 10, 11, 14, 1, 7, 6, 0, 8, 13),
    (4, 11, 2, 14, 15, 0, 8, 13, 3, 12, 9, 7, 5, 10, 6, 1,
     13, 0, 11, 7, 4, 9, 1, 10, 14, 3, 5, 12, 2, 15, 8, 6,
     1, 4, 11, 13, 12, 3, 7, 14, 10, 15, 6, 8, 0, 5, 9, 2,
     6, 11, 13, 8, 1, 4, 10, 7, 9, 5, 0, 15, 14, 2, 3, 12),
    (13, 2, 8, 4, 6, 15, 11, 1, 10, 9, 3, 14, 5, 0, 12, 7,
     1, 15, 13, 8, 10, 3, 7, 4, 12, 5, 6, 11, 0, 14, 9, 2,
     7, 11, 4, 1, 9, 12, 14, 2, 0, 6, 10, 13, 15, 3, 5, 8,
     2, 1, 14, 7, 4, 10, 8, 13, 15, 12, 9, 0, 3, 5, 6, 11))


def _permute(block, table, nbits):
    out = 0
    for pos in table:
        out = (out << 1) | ((block >> (nbits - pos)) & 1)
    return out


def _des_round_keys(key8):
    k = _permute(int.from_bytes(key8, 'big'), _DES_PC1, 64)
    c, d = k >> 28, k & 0x0FFFFFFF
    keys = []
    for shift in _DES_SHIFTS:
        c = ((c << shift) | (c >> (28 - shift))) & 0x0FFFFFFF
        d = ((d << shift) | (d >> (28 - shift))) & 0x0FFFFFFF
        keys.append(_permute((c << 28) | d, _DES_PC2, 56))
    return keys


def _des_f(r, k):
    r = _permute(r, _DES_E, 32) ^ k
    out = 0
    for i in range(8):
        chunk = (r >> (42 - 6 * i)) & 0x3F
        row = ((chunk & 0x20) >> 4) | (chunk & 1)
        out = (out << 4) | _DES_S[i][(row << 4) | ((chunk >> 1) & 0xF)]
    return _permute(out, _DES_P, 32)


def _des_ecb(key, block):
    keys = _des_round_keys(key)
    b = _permute(int.from_bytes(block, 'big'), _DES_IP, 64)
    l, r = b >> 32, b & 0xFFFFFFFF
    for k in keys:
        l, r = r, l ^ _des_f(r, k)
    out = _permute((r << 32) | l, _DES_FP, 64)
    return out.to_bytes(8, 'big')


# DES self-test: key 0123456789ABCDEF, "Now is t" -> 3FA40E8A984D4815
assert _des_ecb(bytes.fromhex('0123456789abcdef'),
                b'Now is t') == bytes.fromhex('3fa40e8a984d4815'), 'DES impl broken'


class SessionManager:
    """Owns the mutter session + grabber and recreates them when mutter drops
    the session (display blank/reconfigure) instead of killing VNC clients."""

    def __init__(self):
        self._lock = threading.Lock()
        self.session = None
        self.grabber = None
        self._ensure()

    def _ensure(self):
        if self.session is not None:
            return
        s = MutterSession()
        node = s.wait_node()
        if self.grabber:
            self.grabber.stop()
        self.grabber = FrameGrabber(node)
        self.session = s
        print(f'pipewire node {node}', flush=True)

    def _drop(self, sess):
        with self._lock:
            if self.session is sess:
                self.session = None
        try:
            sess.stop()
        except Exception:
            pass

    def input(self, name, *args):
        """Run a session method; resurrect a dropped session and retry once."""
        for attempt in (0, 1):
            with self._lock:
                self._ensure()
                sess = self.session
            try:
                return getattr(sess, name)(*args)
            except Exception as e:
                dead = 'does not exist' in str(e) or 'UnknownMethod' in str(e)
                if not dead or attempt:
                    raise
                self._drop(sess)
                print(f'mutter session dropped ({e}); recreating', flush=True)

    def frame(self):
        return self.grabber.frame() if self.grabber else (None, 0, 0, 0)


def _png(frame, w, h, scale=1):
    """BGRx framebuffer -> PNG bytes. scale>1 subsamples for cheap previews."""
    if scale > 1:
        w2, h2 = w // scale, h // scale
        rgb = bytearray()
        for y in range(h2):
            row = frame[y * scale * w * 4:(y * scale + 1) * w * 4]
            rr = bytearray(w * 3)
            rr[0::3], rr[1::3], rr[2::3] = row[2::4], row[1::4], row[0::4]
            out = bytearray(w2 * 3)
            out[0::3] = rr[0::3 * scale]
            out[1::3] = rr[1::3 * scale]
            out[2::3] = rr[2::3 * scale]
            rgb += out
        w, h = w2, h2
    else:
        rgb = bytearray(w * h * 3)
        rgb[0::3], rgb[1::3], rgb[2::3] = frame[2::4], frame[1::4], frame[0::4]
    def chunk(t, d):
        return struct.pack('>I', len(d)) + t + d + struct.pack('>I', zlib.crc32(t + d))
    stride = w * 3
    raw = b''.join(b'\x00' + bytes(rgb[y * stride:(y + 1) * stride])
                   for y in range(h))
    return (b'\x89PNG\r\n\x1a\n' +
            chunk(b'IHDR', struct.pack('>IIBBBBB', w, h, 8, 2, 0, 0, 0)) +
            chunk(b'IDAT', zlib.compress(bytes(raw), 4)) +
            chunk(b'IEND', b''))


class ControlHandler(http.server.BaseHTTPRequestHandler):
    """Computer-use API: GET /frame.png (screenshot), POST /input (inject).
    `mgr` is bound in serve()."""
    mgr = None

    def log_message(self, *a):
        pass

    def _json(self):
        try:
            return json.loads(self.rfile.read(
                int(self.headers.get('Content-Length', 0))))
        except Exception:
            return {}

    def do_GET(self):
        path, _, qs = self.path.partition('?')
        if path == '/frame.png':
            frame, w, h, _ = self.mgr.frame()
            if frame is None:
                self.send_error(503, 'no frame yet')
                return
            scale = 1
            for part in qs.split('&'):
                if part.startswith('scale='):
                    try:
                        scale = max(1, min(4, int(part[6:])))
                    except ValueError:
                        pass
            body = _png(frame, w, h, scale)
            self.send_response(200)
            self.send_header('Content-Type', 'image/png')
            self.send_header('Content-Length', str(len(body)))
            self.send_header('Cache-Control', 'no-store')
            self.end_headers()
            self.wfile.write(body)
        elif path == '/screen':
            _, w, h, _ = self.mgr.frame()
            if not w:
                self.send_error(503, 'no frame yet')
                return
            body = json.dumps({'width': w, 'height': h}).encode()
            self.send_response(200)
            self.send_header('Content-Type', 'application/json')
            self.send_header('Content-Length', str(len(body)))
            self.end_headers()
            self.wfile.write(body)
        else:
            self.send_error(404)

    def do_POST(self):
        if self.path.split('?')[0] != '/input':
            self.send_error(404)
            return
        d = self._json()
        op = d.get('op')
        try:
            if op == 'move':
                self.mgr.input('pointer_move', d['x'], d['y'])
            elif op == 'button':
                self.mgr.input('pointer_button', int(d.get('button', 1)),
                               bool(d.get('pressed', True)))
            elif op == 'click':
                b = int(d.get('button', 1))
                self.mgr.input('pointer_move', d['x'], d['y'])
                self.mgr.input('pointer_button', b, True)
                time.sleep(0.04)
                self.mgr.input('pointer_button', b, False)
            elif op == 'scroll':
                self.mgr.input('pointer_scroll', int(d.get('axis', 0)),
                               int(d.get('steps', 1)))
            elif op == 'key':
                self.mgr.input('key', int(d['keysym']), bool(d.get('pressed', True)))
            elif op == 'type':
                for ch in str(d.get('text', ''))[:2000]:
                    self.mgr.input('key', ord(ch), True)
                    self.mgr.input('key', ord(ch), False)
            else:
                self.send_error(400, 'unknown op')
                return
        except Exception as e:
            self.send_error(500, str(e))
            return
        self.send_response(200)
        self.send_header('Content-Type', 'application/json')
        self.end_headers()
        self.wfile.write(b'{"ok": true}')


def _serve_http(port):
    http.server.ThreadingHTTPServer(('0.0.0.0', port), ControlHandler).serve_forever()


class RfbClient(threading.Thread):
    def __init__(self, conn, addr, mgr, password):
        super().__init__(daemon=True)
        self.conn, self.addr = conn, addr
        self.mgr = mgr
        self.password = password
        self.last_frame = None
        self.w = self.h = 0
        self.last_buttons = 0
        self.alive = True
        self.pending_dirty = False  # new frame arrived since last update
        self._send_lock = threading.Lock()

    # -- io helpers --
    def _read(self, n):
        data = b''
        while len(data) < n:
            chunk = self.conn.recv(n - len(data))
            if not chunk:
                raise ConnectionError('closed')
            data += chunk
        return data

    def _send(self, data):
        with self._send_lock:
            self.conn.sendall(data)

    def run(self):
        try:
            self._serve()
        except (ConnectionError, OSError, struct.error):
            pass
        except Exception as e:
            print(f'client {self.addr} error: {e!r}', flush=True)
        finally:
            try:
                self.conn.close()
            except OSError:
                pass
            print(f'client {self.addr} disconnected', flush=True)

    def _serve(self):
        self.conn.settimeout(30)
        self._send(b'RFB 003.008\n')
        self._read(12)  # client version
        self._send(struct.pack('>BB', 1, 2))  # one security type: VNC auth
        self._read(1)
        challenge = struct.pack('>QQ', int(time.time()) & 0xFFFFFFFFFFFFFFFF,
                                id(self) & 0xFFFFFFFFFFFFFFFF)
        self._send(challenge)
        resp = self._read(16)
        expect = _des_ecb(_des_key(self.password), challenge[:8]) + \
            _des_ecb(_des_key(self.password), challenge[8:])
        if resp != expect:
            self._send(struct.pack('>I', 1) +
                       struct.pack('>I', 10) + b'auth failed')
            return
        self._send(struct.pack('>I', 0))  # SecurityResult ok
        self._read(1)  # ClientInit shared flag
        self.mgr.input('ping')   # resurrect a dropped mutter session

        # wait for first frame to learn resolution
        t0 = time.time()
        while time.time() - t0 < 8:
            frame, w, h, _ = self.mgr.frame()
            if frame:
                break
            time.sleep(0.05)
        else:
            return
        self.w, self.h = w, h
        self.last_frame = bytes(w * h * 4)
        # ServerInit: width, height, pixel-format (32bpp BGRx), name
        name = b'thoth-edge-brain'
        self._send(struct.pack('>HH', w, h) +
                   struct.pack('>BBBBHHHBBBxxx',
                               32, 24, 0, 1, 255, 255, 255, 16, 8, 0) +
                   struct.pack('>I', len(name)) + name)

        self.conn.settimeout(60)
        while self.alive:
            try:
                mtype = self._read(1)[0]
            except socket.timeout:
                continue  # idle client: stay connected
            if mtype == 0:    # SetPixelFormat
                self._read(19)
            elif mtype == 2:  # SetEncodings
                n = struct.unpack('>xH', self._read(3))[0]
                self._read(4 * n)
            elif mtype == 3:  # FramebufferUpdateRequest
                hdr = self._read(9)
                inc, x, y, w, h = struct.unpack('>BHHHH', hdr)
                self._send_update(x, y, w, h, incremental=bool(inc))
            elif mtype == 4:  # KeyEvent
                down, key = struct.unpack('>BxxI', self._read(7))
                self.mgr.input('key', key, bool(down))
            elif mtype == 5:  # PointerEvent
                mask, x, y = struct.unpack('>BHH', self._read(5))
                self._pointer(mask, x, y)
            elif mtype == 6:  # ClientCutText
                self._read(3)
                n = struct.unpack('>I', self._read(4))[0]
                self._read(n)
            else:             # unknown: bail
                return

    def _pointer(self, mask, x, y):
        self.mgr.input('pointer_move', x, y)
        # buttons 1-3 (left/middle/right) on mask bits 0-2
        for bit, button in ((0, 1), (1, 2), (2, 3)):
            cur, prev = mask & (1 << bit), self.last_buttons & (1 << bit)
            if cur != prev:
                self.mgr.input('pointer_button', button, bool(cur))
        # wheel: bits 3-6 fire-and-release
        if mask & 0x08 and not self.last_buttons & 0x08:
            self.mgr.input('pointer_scroll', 0, -1)
        if mask & 0x10 and not self.last_buttons & 0x10:
            self.mgr.input('pointer_scroll', 0, 1)
        if mask & 0x20 and not self.last_buttons & 0x20:
            self.mgr.input('pointer_scroll', 1, -1)
        if mask & 0x40 and not self.last_buttons & 0x40:
            self.mgr.input('pointer_scroll', 1, 1)
        self.last_buttons = mask

    def _send_update(self, x, y, w, h, incremental):
        frame, fw, fh, _ = self.mgr.frame()
        if frame is None or fw != self.w or fh != self.h:
            return
        w = min(w, fw)
        h = min(h, fh)
        stride = fw * 4
        if not incremental or not self.last_frame:
            dirty = [(tx, ty)
                     for ty in range(y, min(y + h, fh), TILE)
                     for tx in range(x, min(x + w, fw), TILE)]
        else:
            dirty = []
            last = self.last_frame
            for ty in range(y, min(y + h, fh), TILE):
                th = min(TILE, fh - ty)
                band = frame[ty * stride:(ty + th) * stride]
                if band == last[ty * stride:(ty + th) * stride]:
                    continue
                for tx in range(x, min(x + w, fw), TILE):
                    tw = min(TILE, fw - tx)
                    base = ty * stride + tx * 4
                    trow = tw * 4
                    for row in range(th):
                        off = base + row * stride
                        if frame[off:off + trow] != last[off:off + trow]:
                            dirty.append((tx, ty))
                            break
        out = bytearray()
        for tx, ty in dirty:
            tw = min(TILE, fw - tx)
            th = min(TILE, fh - ty)
            out += struct.pack('>HHHHi', tx, ty, tw, th, 0)
            for row in range(th):
                off = ty * stride + row * stride + tx * 4
                out += frame[off:off + tw * 4]
        self._send(struct.pack('>BxH', 0, len(dirty)) + bytes(out))
        self.last_frame = frame


def serve(port, password):
    mgr = SessionManager()
    ControlHandler.mgr = mgr
    threading.Thread(target=_serve_http, args=(port + 1,), daemon=True).start()
    print(f'control api on :{port + 1} (/frame.png, /input)', flush=True)

    srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    srv.bind(('0.0.0.0', port))
    srv.listen(4)
    print(f'VNC listening on :{port}', flush=True)
    try:
        while True:
            conn, addr = srv.accept()
            print(f'client {addr} connected', flush=True)
            RfbClient(conn, addr, mgr, password).start()
    finally:
        if mgr.session:
            mgr.session.stop()


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--port', type=int, default=5900)
    ap.add_argument('--password',
                    default=os.environ.get('THOTH_VNC_PASSWORD'),
                    required='THOTH_VNC_PASSWORD' not in os.environ)
    args = ap.parse_args()

    global SESSION_BUS
    SESSION_BUS = Gio.bus_get_sync(Gio.BusType.SESSION, None)
    serve(args.port, args.password)


if __name__ == '__main__':
    main()
