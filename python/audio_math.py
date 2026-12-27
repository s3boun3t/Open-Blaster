# SPDX-License-Identifier: GPL-2.0-only
"""Pure gain and balance calculations for the audio backend."""
import math


def scaled_gains(gains, percent):
    peak = max(gains)
    # PipeWire's linear gains are the cube of the PulseAudio/WirePlumber scale.
    requested = (round(percent * 65536 / 100) / 65536) ** 3
    return tuple(requested * (gain / peak if peak else 1.) for gain in gains)


def confirmed_gains(actual, expected):
    return len(actual) == len(expected) and all(
        abs(math.cbrt(left) - math.cbrt(right)) <= .01 for left, right in zip(actual, expected)
    )


def stereo_balance(gains):
    if gains is None or max(gains) == 0:
        return None
    left, right = map(math.cbrt, gains)
    return round(100 * (right - left) / max(left, right))


def route_gains(peak, balance):
    # Preserve the PulseAudio PA_VOLUME_NORM rounding and cubic curve used by
    # SBC's per-channel path. The destination remains the ACP Route, as in wpctl.
    volumes = (peak * (100 - max(0, balance)) / 100, peak * (100 + min(0, balance)) / 100)
    return tuple((round(gain * 65536) / 65536) ** 3 for gain in volumes)
