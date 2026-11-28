# -*- coding: utf-8 -*-
# SPDX-License-Identifier: MIT
# Copyright (c) 2026 Leonard Billeke
"""
qknla.stack -- evaluation of the strip stack. Pure Python, no SDK.

The separation is deliberate: clips.py fetches data from Modo and hands
over callables; stack.py only does the math. That keeps the whole blend
logic testable outside Modo (see tests/).

A channel key is any hashable object. clips.py uses
(item_ident, chan_index); the tests use strings.
"""

from . import blend as B


class RotGroup(object):
    """One rotation item: three angle channels plus rotation order."""

    __slots__ = ('kx', 'ky', 'kz', 'order')

    def __init__(self, kx, ky, kz, order):
        self.kx = kx
        self.ky = ky
        self.kz = kz
        self.order = order

    def keys(self):
        return (self.kx, self.ky, self.kz)


class Strip(object):
    """
    One clip on the timeline. All times in seconds.

    curves : {chan_key: callable(clip_time) -> float/int}
             Only channels the clip actually animates (= has an envelope).
             That is our automatic channel mask.
    """

    __slots__ = ('name', 'track', 'start', 'src_in', 'src_out', 'speed',
                 'weight', 'blend_in', 'blend_out', 'mode', 'extrapolation',
                 'mute', 'curves', 'trim_in', 'trim_out', 'offset',
                 'deltas', 'reverse', 'weight_curve', 'duration',
                 'weight_fn', 'time_map')

    def __init__(self, name='strip', track=0, start=0.0, src_in=0.0, src_out=1.0,
                 speed=1.0, weight=1.0, blend_in=0.0, blend_out=0.0,
                 mode=B.M_REPLACE, extrapolation=B.X_NONE, mute=False, curves=None,
                 trim_in=0.0, trim_out=0.0, offset=0.0, deltas=None,
                 reverse=False, weight_curve=None, duration=None,
                 weight_fn=None, time_map=None):
        self.name = name
        self.track = track
        self.start = start
        self.src_in = src_in
        self.src_out = src_out
        self.speed = speed
        self.weight = weight
        self.blend_in = blend_in
        self.blend_out = blend_out
        self.mode = mode
        self.extrapolation = extrapolation
        self.mute = mute
        self.curves = curves or {}
        self.trim_in = trim_in
        self.trim_out = trim_out
        self.offset = offset
        # {chan_key: end-start delta of the source curve} -- only relevant
        # for X_LOOP_OFFSET. Closed channels (delta 0) are simply absent.
        self.deltas = deltas or {}
        self.reverse = reverse
        # Free timeline duration in SECONDS (loop modes only);
        # None = a single window.
        self.duration = duration
        # [(frame, weight), ...] sorted, or None. Overrides the static
        # weight when set (like Blender's animatable influence).
        self.weight_curve = weight_curve
        # callable(t)->float: RIGGABLE weight from an evaluated Modo
        # channel -- takes precedence over the curve and the static value.
        # Blender's pattern (driver on NLA influence), with a compile backend.
        self.weight_fn = weight_fn
        # callable(t)->local_seconds (integral of a rigged speed) or
        # None = static (t-start)*speed. Like Blender's animated strip time.
        self.time_map = time_map

    def weight_at(self, t, fps):
        """Rig channel > breakpoint curve > static weight."""
        if self.weight_fn is not None:
            try:
                return max(0.0, min(1.0, float(self.weight_fn(t))))
            except Exception:
                pass
        wc = self.weight_curve
        if not wc:
            return self.weight
        f = t * fps
        if f <= wc[0][0]:
            return wc[0][1]
        if f >= wc[-1][0]:
            return wc[-1][1]
        for i in range(len(wc) - 1):
            f0, w0 = wc[i]
            f1, w1 = wc[i + 1]
            if f0 <= f <= f1:
                if f1 - f0 < 1e-9:
                    return w1
                a = (f - f0) / (f1 - f0)
                return w0 + (w1 - w0) * a
        return self.weight

    @property
    def is_loop(self):
        return self.extrapolation in (B.X_LOOP, B.X_LOOP_OFFSET)

    @property
    def end(self):
        """End on the timeline. Loop modes: free duration. Otherwise:
        one trimmed window / speed."""
        if self.is_loop and self.duration is not None:
            return self.start + max(self.duration, 1e-9)
        span = (self.src_out - self.src_in
                - max(0.0, self.trim_in) - max(0.0, self.trim_out))
        span = max(span, 1e-9)
        if abs(self.speed) < 1e-9:
            return self.start
        return self.start + span / abs(self.speed)


def _sample(s, key, tl, wraps):
    """Curve value incl. loop-offset accumulation."""
    v = s.curves[key](tl)
    if wraps and key in s.deltas:
        v = v + wraps * s.deltas[key]
    return v


def evaluate(strips, t, setup, kinds, rot_groups=(), solo=None,
             euler_bridge=None, fps=30.0):
    """
    Evaluate the stack at scene time t.

    setup   : {chan_key: rest_value}   -- from the setup action
    kinds   : {chan_key: B.K_*}        -- from channel.storageType
    solo    : strip name or None. If set, only this strip counts.

    Returns {chan_key: value} -- only channels touched by at least one
    strip. Channels without a contribution are NOT written, so their
    original values stay untouched.
    """
    active = []
    for s in strips:
        if s.mute:
            continue
        if solo is not None and s.name != solo:
            continue
        base_w = s.weight_at(t, fps)
        w = B.strip_weight(t, s.start, s.end, base_w,
                           s.blend_in, s.blend_out, s.extrapolation)
        if w <= 1e-9:
            continue
        if s.is_loop and s.duration is not None and \
                (t < s.start - 1e-9 or t > s.start + s.duration + 1e-9):
            continue
        if s.time_map is not None:
            local = s.time_map(t)
            if local is None:
                continue
        else:
            local = (t - s.start) * s.speed + s.offset
        tl, wraps_w = B.window_local(local, s.src_in, s.src_out,
                                     s.trim_in, s.trim_out,
                                     s.extrapolation, s.reverse)
        if tl is None:
            continue
        wraps = wraps_w if (s.extrapolation == B.X_LOOP_OFFSET
                            and s.deltas) else 0
        active.append((s, w, tl, wraps))

    if not active:
        return {}

    # Lower tracks first -- later ones win. Same track: the later start
    # wins (overlap = crossfade, no separate transition strip).
    active.sort(key=lambda a: (a[0].track, a[0].start))

    rot_keys = set()
    for g in rot_groups:
        rot_keys.update(g.keys())

    out = {}

    # --- Scalar + discrete channels -------------------------------------
    for s, w, tl, wraps in active:
        for key, curve in s.curves.items():
            if key in rot_keys:
                continue
            kind = kinds.get(key, B.K_SKIP)
            if kind == B.K_SKIP:
                continue
            rest = setup.get(key, 0.0)
            prev = out.get(key, rest)
            out[key] = B.blend_scalar(prev, _sample(s, key, tl, wraps),
                                      rest, w, s.mode, kind)

    # --- Rotations as triples --------------------------------------------
    for g in rot_groups:
        keys = g.keys()
        touched = [s for s, _w, _tl, _n in active
                   if any(k in s.curves for k in keys)]
        if not touched:
            continue

        rest = tuple(setup.get(k, 0.0) for k in keys)
        cur = rest

        for s, w, tl, wraps in active:
            if not any(k in s.curves for k in keys):
                continue
            # Missing components come from the rest pose, not from cur --
            # otherwise lower strips would be counted twice.
            clip = tuple(_sample(s, k, tl, wraps) if k in s.curves else rest[i]
                         for i, k in enumerate(keys))
            cur = B.blend_rotation(cur, clip, rest, w, s.mode, g.order,
                                   bridge=euler_bridge)

        for i, k in enumerate(keys):
            out[k] = cur[i]

    return out
