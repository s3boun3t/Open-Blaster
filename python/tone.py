# SPDX-License-Identifier: GPL-2.0-only
"""Native tone generation, with a single owner per reusable producer."""
import ctypes as ct
from functools import lru_cache
from pathlib import Path
from hashlib import sha256

STEREO = ("FL", "FR")
SURROUND = ("FL", "FR", "FC", "LFE", "RL", "RR")
LAYOUTS = (STEREO, SURROUND)
MAX_START = (1 << 64) - 1
FRAMES = 240


def arguments(layout, channel, start):
    if layout not in LAYOUTS:
        raise ValueError("Invalid layout")
    if type(start) is not int or not 0 <= start <= MAX_START:
        raise ValueError("Invalid start")
    if channel is None:
        return -1, 0
    index = layout.index(channel)
    if start > MAX_START - FRAMES + 1:
        raise ValueError("Frame range overflow")
    return index, 80 if channel == "LFE" else 440


@lru_cache(maxsize=1)
def load(path):
    path = Path(path)
    if path.is_symlink() or not path.is_file() or sha256(path.read_bytes()).hexdigest() != "@NATIVE_SHA256@":
        raise OSError("Unverified tone library")
    lib = ct.CDLL(str(path))
    abi = lib["ob_tone_abi_v1"]
    abi.argtypes = ()
    abi.restype = ct.c_uint32
    if abi() != 0x00010000:
        raise OSError("Unexpected tone ABI")
    if tuple(map(ct.sizeof, (ct.c_uint32, ct.c_int32, ct.c_uint64, ct.c_size_t, ct.c_void_p))) != (4, 4, 8, 8, 8):
        raise OSError("Unqualified scalar ABI")
    fill = lib["ob_tone_fill_v1"]
    fill.argtypes = (ct.c_uint32, ct.c_int32, ct.c_uint32, ct.c_uint64,
                     ct.POINTER(ct.c_uint8), ct.c_size_t)
    fill.restype = ct.c_int
    probe = (ct.c_uint8 * 960)()
    if fill(2, 1, 440, 1200, probe, len(probe)) or bytes(probe[:8]) != bytes((0, 0, 0, 0, 0, 0, 7, 0)):
        raise OSError("Tone ABI active probe failed")
    if fill(2, -1, 0, 1200, probe, len(probe)) or any(probe):
        raise OSError("Tone ABI silence probe failed")
    return fill


class NativeTone:
    def __init__(self, path=Path(__file__).with_name("pipewire_writer.so")):
        self.fill = load(path)
        self.buffers = {layout: bytearray(2 * len(layout) * FRAMES) for layout in LAYOUTS}
        self.views = {layout: (ct.c_uint8 * len(data)).from_buffer(data)
                      for layout, data in self.buffers.items()}

    def __call__(self, layout, channel, start):
        # A silent block is already the result of Python's zero initialization.
        # Avoid a ctypes round trip when there is no mathematical work.
        if channel is None:
            if layout not in LAYOUTS or type(start) is not int or not 0 <= start <= MAX_START:
                raise ValueError("Invalid layout or start")
            return bytearray(len(self.buffers[layout]))
        index, frequency = arguments(layout, channel, start)
        data = self.buffers[layout]
        status = self.fill(len(layout), index, frequency, start, self.views[layout], len(data))
        if status:
            raise OSError(-status, "Tone generation failed")
        return data
