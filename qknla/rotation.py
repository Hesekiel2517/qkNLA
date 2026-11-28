# -*- coding: utf-8 -*-
# SPDX-License-Identifier: MIT
# Copyright (c) 2026 Leonard Billeke
"""
qknla.rotation -- quaternion math plus an offline Euler reference.

Pure Python, no SDK dependency, so it can be tested outside Modo.

Production use: the quaternion helpers (q_mul, q_conj, q_slerp, q_pow, ...)
are used by blend.blend_rotation. Euler <-> quaternion conversion inside
Modo is delegated to Modo's own math (clips.modo_euler_bridge).

Offline reference only: euler_to_quat / quat_to_euler. Modo's rotation
item has an 'order' channel with values like 'zxy'. The string is known;
the multiplication convention is not obvious:

    A) LTR : R = Rz * Rx * Ry   (first letter = leftmost matrix)
    B) RTL : R = Ry * Rx * Rz   (first letter = rightmost matrix)

Instead of guessing, the convention is set explicitly via set_convention().
Until then it is None and euler_to_quat() raises -- deliberately loud.
(Modo's own modo.Matrix4.fromEuler matches RTL with Hamilton quaternions.)
"""

import math

LTR = 'ltr'   # R = M[o0] * M[o1] * M[o2]
RTL = 'rtl'   # R = M[o2] * M[o1] * M[o0]

_CONVENTION = None


def set_convention(conv):
    """LTR or RTL."""
    global _CONVENTION
    if conv not in (LTR, RTL):
        raise ValueError('convention must be LTR or RTL, got %r' % (conv,))
    _CONVENTION = conv


def get_convention():
    return _CONVENTION


def _require_convention():
    if _CONVENTION is None:
        raise RuntimeError(
            'qknla.rotation: Euler convention not set. '
            'Call set_convention() first (offline reference only).')


# ----------------------------------------------------------------------
# Quaternion basics  (w, x, y, z)
# ----------------------------------------------------------------------

IDENTITY = (1.0, 0.0, 0.0, 0.0)


def q_mul(a, b):
    aw, ax, ay, az = a
    bw, bx, by, bz = b
    return (aw * bw - ax * bx - ay * by - az * bz,
            aw * bx + ax * bw + ay * bz - az * by,
            aw * by - ax * bz + ay * bw + az * bx,
            aw * bz + ax * by - ay * bx + az * bw)


def q_conj(q):
    w, x, y, z = q
    return (w, -x, -y, -z)


def q_norm(q):
    w, x, y, z = q
    n = math.sqrt(w * w + x * x + y * y + z * z)
    if n < 1e-12:
        return IDENTITY
    return (w / n, x / n, y / n, z / n)


def q_dot(a, b):
    return a[0] * b[0] + a[1] * b[1] + a[2] * b[2] + a[3] * b[3]


def q_neg(q):
    return (-q[0], -q[1], -q[2], -q[3])


def q_axis_angle(axis, angle):
    """axis: 0=X 1=Y 2=Z, angle in radians."""
    h = angle * 0.5
    s = math.sin(h)
    v = [0.0, 0.0, 0.0]
    v[axis] = s
    return (math.cos(h), v[0], v[1], v[2])


def q_slerp(a, b, t):
    """Shortest path. t in [0,1]."""
    a = q_norm(a)
    b = q_norm(b)
    d = q_dot(a, b)
    if d < 0.0:            # shortest path -- without this the rotation flips
        b = q_neg(b)
        d = -d
    if d > 0.9995:         # nearly parallel -> linear interpolation is enough
        r = tuple(a[i] + (b[i] - a[i]) * t for i in range(4))
        return q_norm(r)
    th0 = math.acos(max(-1.0, min(1.0, d)))
    th = th0 * t
    s0 = math.sin(th0)
    sa = math.sin(th0 - th) / s0
    sb = math.sin(th) / s0
    return q_norm(tuple(a[i] * sa + b[i] * sb for i in range(4)))


def q_pow(q, t):
    """q to the power of t -- the fraction t of a rotation.
    Equals slerp(identity, q, t)."""
    return q_slerp(IDENTITY, q, t)


def q_to_matrix(q):
    """3x3 as a tuple of rows."""
    w, x, y, z = q_norm(q)
    return (
        (1 - 2 * (y * y + z * z), 2 * (x * y - z * w), 2 * (x * z + y * w)),
        (2 * (x * y + z * w), 1 - 2 * (x * x + z * z), 2 * (y * z - x * w)),
        (2 * (x * z - y * w), 2 * (y * z + x * w), 1 - 2 * (x * x + y * y)),
    )


# ----------------------------------------------------------------------
# Euler  (angles in radians, like Modo's 'angle' channels)
# ----------------------------------------------------------------------

_AXIS = {'x': 0, 'y': 1, 'z': 2}


def _order_axes(order):
    o = str(order).strip().lower()
    if len(o) != 3 or set(o) != {'x', 'y', 'z'}:
        raise ValueError('bad rotation order: %r' % (order,))
    return [_AXIS[c] for c in o]


def euler_to_quat(rx, ry, rz, order, convention=None):
    """(rx,ry,rz) in radians, order e.g. 'zxy'."""
    conv = convention or _CONVENTION
    if conv is None:
        _require_convention()
    ang = (rx, ry, rz)
    axes = _order_axes(order)
    qs = [q_axis_angle(a, ang[a]) for a in axes]
    if conv == LTR:
        q = q_mul(q_mul(qs[0], qs[1]), qs[2])
    else:
        q = q_mul(q_mul(qs[2], qs[1]), qs[0])
    return q_norm(q)


def quat_to_euler(q, order, convention=None):
    """Inverse of euler_to_quat. Returns (rx, ry, rz) in radians."""
    conv = convention or _CONVENTION
    if conv is None:
        _require_convention()
    m = q_to_matrix(q)
    axes = _order_axes(order)
    # Matrix multiplication order, as in euler_to_quat
    seq = axes if conv == LTR else list(reversed(axes))
    a0, a1, a2 = seq

    # Standard decomposition for the sequence R = M[a0] * M[a1] * M[a2]
    # (Tait-Bryan, all three axes distinct)
    sign = 1.0 if (a1 - a0) % 3 == 1 else -1.0
    i, j, k = a0, a1, a2

    s = sign * m[i][k]
    s = max(-1.0, min(1.0, s))
    th1 = math.asin(s)
    if abs(s) < 1.0 - 1e-7:
        th0 = math.atan2(-sign * m[j][k], m[k][k])
        th2 = math.atan2(-sign * m[i][j], m[i][i])
    else:                                   # gimbal lock
        th0 = math.atan2(sign * m[k][j], m[j][j])
        th2 = 0.0

    out = [0.0, 0.0, 0.0]
    out[a0] = th0
    out[a1] = th1
    out[a2] = th2
    return (out[0], out[1], out[2])
