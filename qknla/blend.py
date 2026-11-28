# -*- coding: utf-8 -*-
# SPDX-License-Identifier: MIT
# Copyright (c) 2026 Leonard Billeke
"""
qknla.blend -- blending clip values. Pure Python, no SDK.

Rules (taken from how other DCCs do it, not invented):

  * The REST REFERENCE is the setup action. Additive means:
        res = prev + (clip(t) - setup) * w
    Blender does the same with the channel default; Modo's setup layer is
    the exact equivalent and is readable.

  * SCALE-LIKE CHANNELS ('percent', e.g. scl.X) are MULTIPLICATIVE:
        res = prev * (clip/setup) ** w
    Otherwise 1.5 + 1.5 would give 3.0 instead of 2.25 (Maya's default
    for scale is multiply as well).

  * DISCRETE CHANNELS (integer, boolean) are NEVER interpolated; they
    always behave as an override -- even in additive strips.
    (Maya does the same: booleans/enums are always override.)

  * ROTATIONS are blended as triples via quaternions, never per
    component. A strip that only animates rot.Y yields the pose
    euler(setup.X, clip.Y, setup.Z) -- the clip pose wins as a whole.
    This matches Modo's own override-layer behaviour.
"""

import math

from . import rotation as R

# --- Channel kinds (from channel.storageType) ---
K_ADD = 'add'        # distance, float          -> additive
K_MUL = 'mul'        # percent (scale)          -> multiplicative
K_ANG = 'angle'      # angle (rotation)         -> quaternion, groups only
K_DIS = 'discrete'   # integer, boolean         -> override, no lerp
K_SKIP = 'skip'      # matrix4, unknown         -> leave alone

_STORAGE = {
    'distance': K_ADD,
    'float': K_ADD,
    'percent': K_MUL,
    'angle': K_ANG,
    'integer': K_DIS,
    'boolean': K_DIS,
}


def kind_of(storage_type):
    return _STORAGE.get(storage_type, K_SKIP)


# --- Blend modes ---
M_REPLACE = 0
M_ADD = 1
M_MULTIPLY = 2
M_SUBTRACT = 3

_EPS = 1e-9


# ----------------------------------------------------------------------
# Scalars
# ----------------------------------------------------------------------

def blend_scalar(prev, val, setup, w, mode, kind):
    """One channel value. w in [0,1]."""
    if w <= _EPS:
        return prev

    if kind == K_DIS:
        # Never interpolate. Threshold instead of a ramp.
        return val if w >= 0.5 else prev

    if mode == M_REPLACE:
        return prev + (val - prev) * w

    if mode == M_MULTIPLY or (mode == M_ADD and kind == K_MUL):
        # Scale-like: ratio to the rest value, raised to the power of w.
        if abs(setup) < _EPS:
            return prev + (val - setup) * w      # rest is 0 -> fall back to additive
        ratio = val / setup
        if ratio <= 0.0:
            return prev + (val - setup) * w      # sign change -> additive
        return prev * (ratio ** w)

    if mode == M_SUBTRACT:
        if kind == K_MUL:
            if abs(setup) < _EPS:
                return prev - (val - setup) * w
            ratio = val / setup
            if ratio <= 0.0:
                return prev - (val - setup) * w
            return prev * (ratio ** (-w))
        return prev - (val - setup) * w

    # M_ADD, not scale-like
    return prev + (val - setup) * w


# ----------------------------------------------------------------------
# Rotations (triples)
# ----------------------------------------------------------------------

def blend_rotation(prev_xyz, clip_xyz, setup_xyz, w, mode, order, bridge=None):
    """
    All angles in radians. Returns (rx, ry, rz).

    bridge = (to_quat, from_quat) or None.
      to_quat(xyz, order)  -> (w, x, y, z)
      from_quat(q, order)  -> (rx, ry, rz)
    Inside Modo, clips.modo_euler_bridge() is injected -- Modo's OWN
    Euler convention via modo.Matrix4.fromEuler/asEuler (don't guess,
    delegate). Without a bridge the reference implementation from
    rotation.py is used (offline tests; requires set_convention).
    """
    if w <= _EPS:
        return prev_xyz

    if bridge is None:
        to_quat = lambda xyz, o: R.euler_to_quat(xyz[0], xyz[1], xyz[2], order=o)
        from_quat = lambda q, o: R.quat_to_euler(q, o)
    else:
        to_quat, from_quat = bridge

    q_prev = to_quat(prev_xyz, order)
    q_clip = to_quat(clip_xyz, order)

    if mode == M_REPLACE:
        q = R.q_slerp(q_prev, q_clip, w)
    else:
        # Additive: delta against the rest pose, fraction w of it, applied
        # on top of prev. Subtract applies the inverse of that fraction.
        q_setup = to_quat(setup_xyz, order)
        delta = R.q_pow(R.q_mul(R.q_conj(q_setup), q_clip), w)
        if mode == M_SUBTRACT:
            delta = R.q_conj(delta)
        q = R.q_mul(q_prev, delta)

    return from_quat(q, order)


# ----------------------------------------------------------------------
# Time remapping of a strip
# ----------------------------------------------------------------------

X_NONE = 0      # outside: strip contributes nothing
X_HOLD = 1      # outside: first/last value is held
X_LOOP = 2      # outside: clip repeats
X_LOOP_OFFSET = 3   # repeats, and accumulates each channel's end-start
                    # delta per cycle (root motion)

def window_local(local, src_in, src_out, trim_in=0.0, trim_out=0.0,
                 extrapolation=X_NONE, reverse=False):
    """Core of the time remap: 'local' (seconds from window start, incl.
    offset -- static OR from a speed integral) -> (clip_time, wraps).
    (None, 0) = outside/inactive. Loops run over the TRIMMED window;
    wraps counts window cycles (for loop_offset deltas)."""
    span = src_out - src_in
    if span <= _EPS:
        return src_in, 0
    win_in = src_in + max(0.0, trim_in)
    win_out = src_out - max(0.0, trim_out)
    if win_out - win_in <= _EPS:
        win_out = win_in + _EPS
    if reverse:
        local = (win_out - win_in) - local
    tl = win_in + local

    if extrapolation in (X_LOOP, X_LOOP_OFFSET):
        wspan = win_out - win_in
        rel = tl - win_in
        wraps = int(math.floor(rel / wspan))
        rem = rel - wraps * wspan
        # floor() and the remainder must agree. At an exact cycle boundary
        # float rounding can put them one cycle apart (e.g. 4.0/0.8 -> 5,
        # but 4.0 % 0.8 -> 0.79999), which made loop_offset pop by one
        # full cycle for a frame. Snap to the start of the next cycle.
        if rem >= wspan - _EPS:
            wraps += 1
            rem -= wspan
        if rem < 0.0:
            rem = 0.0
        return win_in + rem, wraps

    if src_in - _EPS <= tl <= src_out + _EPS:
        return tl, 0
    if extrapolation == X_HOLD:
        return (src_in if tl < src_in else src_out), 0
    return None, 0


def local_time(t, start, src_in, src_out, speed, extrapolation,
               trim_in=0.0, trim_out=0.0, offset=0.0, reverse=False,
               duration=None):
    """
    Scene time -> clip time. None = strip inactive.
    All times in seconds (Modo's internal unit).

    trim_in/out : crop the WINDOW (AE-style edge trim)
    offset      : SLIP -- shifts the content inside the window; may reach
                  into the trimmed-off reserve. Overflow beyond the FULL
                  source is handled by the extrapolation.
    """
    span = src_out - src_in
    if span <= _EPS:
        return src_in                      # single-key clip: constant
    if abs(speed) < _EPS:
        return src_in

    # Loop modes with free duration: silent outside [start, start+duration]
    if extrapolation in (X_LOOP, X_LOOP_OFFSET) and duration is not None:
        if t < start - _EPS or t > start + duration + _EPS:
            return None

    local = (t - start) * speed + offset
    tl, _w = window_local(local, src_in, src_out, trim_in, trim_out,
                          extrapolation, reverse)
    return tl


def loop_wraps(t, start, src_in, src_out, speed,
               trim_in=0.0, offset=0.0, trim_out=0.0, reverse=False):
    """Number of full cycles at scene time t (0 in the first pass,
    negative before the strip). Legacy helper -- the engine uses the
    wraps returned by window_local()."""
    span = src_out - src_in
    if span <= _EPS or abs(speed) < _EPS:
        return 0
    win_in = src_in + max(0.0, trim_in)
    win_out = src_out - max(0.0, trim_out)
    local = (t - start) * speed + offset
    if reverse:
        local = (win_out - win_in) - local
    tl = win_in + local
    return int(math.floor((tl - src_in) / span))


def strip_weight(t, start, end, weight, blend_in, blend_out, extrapolation):
    """Weight of the strip at scene time t, including blend in/out."""
    if t < start - _EPS or t > end + _EPS:
        if extrapolation == X_NONE:
            return 0.0
        # HOLD/LOOP: strip stays active, but the blend ramps no longer apply
        return max(0.0, min(1.0, weight))

    w = weight
    if blend_in > _EPS and t < start + blend_in:
        w *= (t - start) / blend_in
    if blend_out > _EPS and t > end - blend_out:
        w *= (end - t) / blend_out
    return max(0.0, min(1.0, w))
