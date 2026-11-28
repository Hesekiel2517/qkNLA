# -*- coding: utf-8 -*-
# SPDX-License-Identifier: MIT
# Copyright (c) 2026 Leonard Billeke
"""
qknla.edit -- pure-Python edit operations on strip dicts (no Qt, no SDK),
so they can be verified offline against the evaluation engine.
"""


def can_split(s, playhead, f0, dur):
    """True if strip dict s can be split losslessly at frame playhead.
    (f0, dur) is the strip's placement on the timeline in frames."""
    if playhead is None:
        return False
    xt = str(s.get('extrapolation', 'none')).lower()
    if xt in ('loop', 'loop_offset'):
        return False        # splitting a loop window is ambiguous
    if s.get('speed_channel'):
        return False        # time warp: the integral restarts per strip
    return f0 + 0.5 < playhead < f0 + dur - 0.5


def split_strip(s, playhead, f0, dur):
    """Split strip dict s at frame playhead. Modifies s in place (left
    half) and returns the new right half.

    Forward strips: left gets more trim_out, right gets more trim_in and
    starts at the playhead. Reversed strips play the END of the window
    first, so the trims swap sides. Blend ramps stay at the outer ends
    (in on the left, out on the right). Both halves sample the same
    source, so the cut is lossless."""
    ph = float(playhead)
    speed = abs(float(s.get('speed', 1.0))) or 1.0
    cut_src = (ph - f0) * speed          # source frames left of the cut
    rest_src = dur * speed - cut_src     # source frames right of the cut

    right = dict(s)
    if s.get('reverse'):
        s['trim_in'] = round(float(s.get('trim_in', 0)) + rest_src)
        right['trim_out'] = round(float(right.get('trim_out', 0)) + cut_src)
    else:
        s['trim_out'] = round(float(s.get('trim_out', 0)) + rest_src)
        right['trim_in'] = round(float(right.get('trim_in', 0)) + cut_src)
    s['blend_out'] = 0
    right['start'] = round(ph)
    right['blend_in'] = 0
    return right
