#!/usr/bin/env python3
"""Turn a freshly generated BDS world into a Flat world: set level.dat Generator=2
(little-endian Bedrock NBT) and drop generated chunks so they regenerate flat."""
import shutil, struct, sys
from pathlib import Path

def read_tag(b, i, t):
    if t == 1: return b[i], i + 1
    if t == 2: return struct.unpack_from("<h", b, i)[0], i + 2
    if t == 3: return struct.unpack_from("<i", b, i)[0], i + 4
    if t == 4: return struct.unpack_from("<q", b, i)[0], i + 8
    if t == 5: return struct.unpack_from("<f", b, i)[0], i + 4
    if t == 6: return struct.unpack_from("<d", b, i)[0], i + 8
    if t == 8:
        n = struct.unpack_from("<H", b, i)[0]; return b[i + 2:i + 2 + n].decode("utf-8", "replace"), i + 2 + n
    if t in (7, 11, 12):
        n = struct.unpack_from("<i", b, i)[0]; size = {7: 1, 11: 4, 12: 8}[t]; return None, i + 4 + n * size
    if t == 9:
        et, n = b[i], struct.unpack_from("<i", b, i + 1)[0]; i += 5
        for _ in range(n): _, i = read_tag(b, i, et)
        return None, i
    if t == 10:
        out = {}
        while True:
            ct = b[i]; i += 1
            if ct == 0: return out, i
            n = struct.unpack_from("<H", b, i)[0]; name = b[i + 2:i + 2 + n].decode(); i += 2 + n
            start = i; val, i = read_tag(b, i, ct); out[name] = (ct, start, val)
    raise ValueError(f"tag {t}")

def main(world):
    world = Path(world)
    raw = bytearray((world / "level.dat").read_bytes())
    body = raw[8:]
    root, _ = read_tag(body, 3 + struct.unpack_from("<H", body, 1)[0], 10)
    t, off, val = root["Generator"]
    assert t == 3, "Generator is not an Int tag"
    struct.pack_into("<i", body, off, 2)
    raw[8:] = body
    (world / "level.dat").write_bytes(raw)
    for old in ("db", "level.dat_old"):
        p = world / old
        shutil.rmtree(p) if p.is_dir() else p.unlink(missing_ok=True)
    (world / "db").mkdir()
    print(f"Generator {val} -> 2 (flat); chunks cleared")

if __name__ == "__main__":
    main(sys.argv[1])
