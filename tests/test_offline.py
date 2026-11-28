# -*- coding: utf-8 -*-
"""
Offline tests for qkNLA -- run without Modo:

    python3 tests/test_offline.py [path/to/python3kit/extra/Python/Scripts]

The optional SDK path enables the Euler-bridge test, which loads Modo's own
modo/mathutils.py (pure Python) with a minimal lx stub.
"""

import importlib.util
import math
import os
import sys
import types

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, '..'))

from qknla import blend as B          # noqa: E402
from qknla import edit as E           # noqa: E402
from qknla import rotation as R       # noqa: E402
from qknla import stack as S          # noqa: E402

FPS = 30.0
FAILS = []


def check(name, cond, detail=''):
    print('%-4s %s %s' % ('ok' if cond else 'FAIL', name, detail))
    if not cond:
        FAILS.append(name)


# ----------------------------------------------------------------------
# Split: both halves must reproduce the original strip exactly
# ----------------------------------------------------------------------

SRC_IN, SRC_OUT = 0.0, 2.0            # a 60-frame source action


def curve(t):
    return math.sin(t * 2.3) + 0.4 * t    # non-symmetric, non-periodic


def to_strip(d):
    """Strip dict (frames) -> engine Strip (seconds), like compile.py."""
    return S.Strip(
        name=d.get('action', 'A'), track=int(d.get('track', 0)),
        start=float(d.get('start', 0)) / FPS, src_in=SRC_IN, src_out=SRC_OUT,
        speed=float(d.get('speed', 1.0)), reverse=bool(d.get('reverse')),
        trim_in=float(d.get('trim_in', 0)) / FPS,
        trim_out=float(d.get('trim_out', 0)) / FPS,
        offset=float(d.get('offset', 0)) / FPS,
        curves={'c': curve})


def placement(d):
    st = to_strip(d)
    return st.start * FPS, (st.end - st.start) * FPS


def sample(strips, frames):
    out = []
    for f in frames:
        v = S.evaluate(strips, f / FPS, {'c': 0.0}, {'c': B.K_ADD}, fps=FPS)
        out.append(v.get('c'))
    return out


def split_case(label, d, playhead):
    f0, dur = placement(d)
    frames = range(int(f0), int(f0 + dur) + 1)
    ref = sample([to_strip(d)], frames)
    left = dict(d)
    right = E.split_strip(left, playhead, f0, dur)
    left['track'], right['track'] = 0, 1      # avoid same-time tie-breaks
    got = sample([to_strip(left), to_strip(right)], frames)
    err = max(abs(a - b) for a, b in zip(ref, got)
              if a is not None and b is not None)
    missing = sum(1 for a, b in zip(ref, got) if (a is None) != (b is None))
    check('split %s' % label, err < 1e-9 and missing == 0,
          '(max err %.2e, coverage gaps %d)' % (err, missing))


split_case('forward', {'start': 10}, 30)
split_case('forward trim+slip', {'start': 10, 'trim_in': 6, 'trim_out': 4,
                                 'offset': 3}, 27)
split_case('forward 2x speed', {'start': 0, 'speed': 2.0}, 12)
split_case('reversed', {'start': 10, 'reverse': True}, 30)
split_case('reversed trim+slip', {'start': 10, 'reverse': True, 'trim_in': 6,
                                  'trim_out': 4, 'offset': 3}, 27)

check('split blocked for loop_offset',
      not E.can_split({'extrapolation': 'loop_offset'}, 20, 0, 60))
check('split blocked for time warp',
      not E.can_split({'speed_channel': 'Ctrl:tempo'}, 20, 0, 60))


# ----------------------------------------------------------------------
# loop_offset: no one-frame pops at cycle boundaries (float rounding)
# ----------------------------------------------------------------------

pops = 0
for fps in (24.0, 25.0, 30.0, 60.0):
    for cyc in (5, 7, 12, 24, 25, 30, 33):
        span = cyc / fps
        lin = lambda t: t / span                  # +1.0 per cycle
        st = S.Strip(name='w', start=1.0, src_in=0.0, src_out=span,
                     extrapolation=B.X_LOOP_OFFSET, duration=10.0,
                     curves={'z': lin}, deltas={'z': 1.0})
        prev = None
        for f in range(int(fps) + 1, int(fps * 11)):
            v = S.evaluate([st], f / fps, {'z': 0.0}, {'z': B.K_ADD},
                           fps=fps)['z']
            if prev is not None and abs(v - prev - 1.0 / cyc) > 1e-6:
                pops += 1
            prev = v
check('loop_offset continuous at cycle boundaries', pops == 0,
      '(%d pops)' % pops)


# ----------------------------------------------------------------------
# Rotation: subtract must undo add
# ----------------------------------------------------------------------

R.set_convention(R.RTL)
rest = (0.1, -0.2, 0.05)
clip = (0.6, 0.3, -0.4)
base = (0.2, 0.1, 0.3)
added = B.blend_rotation(base, clip, rest, 0.7, B.M_ADD, 'zxy')
back = B.blend_rotation(added, clip, rest, 0.7, B.M_SUBTRACT, 'zxy')
err = max(abs(a - b) for a, b in zip(back, base))
check('rotation add then subtract returns base', err < 1e-9, '(err %.2e)' % err)


# ----------------------------------------------------------------------
# Euler bridge against Modo's own modo.mathutils (optional)
# ----------------------------------------------------------------------

def load_modo_mathutils(scripts_dir):
    lx = types.ModuleType('lx')

    class _Obj(object):
        class Unknown(object):
            pass

        class Matrix(object):
            pass
    lx.object = _Obj
    lxu = types.ModuleType('lxu')
    lxu.vector = types.ModuleType('lxu.vector')
    lxu.select = types.ModuleType('lxu.select')
    sys.modules.update({'lx': lx, 'lxu': lxu, 'lxu.vector': lxu.vector,
                        'lxu.select': lxu.select})
    path = os.path.join(scripts_dir, 'modo', 'mathutils.py')
    spec = importlib.util.spec_from_file_location('modo_mathutils', path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


sdk = sys.argv[1] if len(sys.argv) > 1 else os.environ.get('QKNLA_SDK')
if sdk and os.path.isfile(os.path.join(sdk, 'modo', 'mathutils.py')):
    mu = load_modo_mathutils(sdk)
    sys.modules['modo'] = mu              # clips.py only needs the math
    from qknla import clips as C          # noqa: E402
    to_q, from_q = C.modo_euler_bridge()
    worst = 0.0
    for order in ('xyz', 'xzy', 'yxz', 'yzx', 'zxy', 'zyx'):
        for e in ((0.5, 0, 0), (0, 0.5, 0), (0, 0, 0.5),
                  (0.3, 0.2, 0.1), (-1.1, 0.4, 0.9)):
            back = from_q(to_q(e, order), order)
            worst = max(worst, max(abs(a - b) for a, b in zip(back, e)))
    check('euler bridge round-trip (modo.mathutils)', worst < 1e-9,
          '(max err %.2e)' % worst)
    # The quaternion must agree with the offline reference (RTL, Hamilton)
    qm = to_q((0.3, 0.2, 0.1), 'zxy')
    qr = R.euler_to_quat(0.3, 0.2, 0.1, 'zxy', R.RTL)
    d = min(max(abs(a - b) for a, b in zip(qm, qr)),
            max(abs(a + b) for a, b in zip(qm, qr)))
    check('modo quaternion == reference RTL', d < 1e-9, '(err %.2e)' % d)
else:
    print('skip euler bridge test (pass the SDK Scripts path to enable)')

# --- 0.20: time table and per-channel thinning (compile.py, lx stubbed) ---
if 'lx' not in sys.modules:
    sys.modules['lx'] = types.ModuleType('lx')
    lxu = types.ModuleType('lxu')
    lxu.select = types.ModuleType('lxu.select')
    sys.modules['lxu'] = lxu
    sys.modules['lxu.select'] = lxu.select
from qknla import compile as CP       # noqa: E402

rows = CP._parse_time_table([[10, 2.0], [0, 0.0], [20, 2.5]], 10.0)
check('time table sorted, frames -> seconds', rows == [(0.0, 0.0), (1.0, 2.0), (2.0, 2.5)], str(rows))
tf = CP._table_fn(rows, 0.5)
check('time table linear, relative to window start',
      abs(tf(0.5) - 0.5) < 1e-12 and abs(tf(1.5) - 1.75) < 1e-12, '%r %r' % (tf(0.5), tf(1.5)))
check('time table runs on past its ends',
      abs(tf(3.0) - 2.5) < 1e-12 and abs(tf(-1.0) - (-2.5)) < 1e-12, '%r %r' % (tf(3.0), tf(-1.0)))
ser = [(f, 0.1 * f) for f in range(11)]                       # linear
check('thin: linear channel -> 2 keys', CP._thin(ser, set(range(11))) == [ser[0], ser[-1]])
ser = [(f, 5.0) for f in range(11)]
check('thin: constant channel -> 2 keys', len(CP._thin(ser, set(range(11)))) == 2)
ser = [(f, 0.0 if f < 5 else 1.0) for f in range(11)]
kept = [f for f, _v in CP._thin(ser, set(range(11)))]
check('thin: step keeps both sides', 4 in kept and 5 in kept, str(kept))

print()
print('%d FAIL(s)' % len(FAILS) if FAILS else 'all tests passed')
sys.exit(1 if FAILS else 0)
