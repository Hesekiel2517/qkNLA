# -*- coding: utf-8 -*-
# SPDX-License-Identifier: MIT
# Copyright (c) 2026 Leonard Billeke
"""
qknla.compile -- strip stack -> keyframes in a target action.

ARCHITECTURE DECISION:
No live EvalModifier. Instead, COMPILE: on command, the stack is written
into a perfectly normal target action. Consequences:

  + No driven channels -> animators never key into the void; the biggest
    UX problem of NLA systems disappears completely.
  + Undo for free (fCMD_UNDO on the command).
  + FBX/Alembic for free (the result IS an action).
  + Tweak mode is trivial: edit the source action, recompile.
  - Not live. (In practice a recompile is a mouse-up away.)

WRITE ROUTES -- "We do NOT trust it -- we test it":

  A) TD SDK:  ch.set(value, time=t, key=True, action=<target>)
     Documented API; internally ChannelWrite.DoubleKey/IntegerKey. Every
     compile is still verified by reading back through the envelope
     route at several sample points.

  B) Fallback: SetActive(target) -> ch.set(v, time=t, key=True)
     -> edit.apply -> restore the previous state.
     Only valid in the command context, never in a live path.

  Route A is tried first; if its verify fails, route B overwrites the
  same keys and is verified in turn.
"""

import base64
import fnmatch
import json

import lx

from . import blend as B
from . import clips as C
from . import stack as S


def decode_strips_arg(text):
    """Decode 'b64:'-prefixed strings -- brace-safe transport through
    lx.eval (Base64(JSON))."""
    if text and text.startswith('b64:'):
        return base64.b64decode(text[4:].encode('ascii')).decode('utf-8')
    return text


# ----------------------------------------------------------------------
# Strip definitions (JSON <-> Strip)
# ----------------------------------------------------------------------

_MODES = {'replace': B.M_REPLACE, 'add': B.M_ADD, 'multiply': B.M_MULTIPLY,
          'subtract': B.M_SUBTRACT}
_XTRAP = {'none': B.X_NONE, 'hold': B.X_HOLD, 'loop': B.X_LOOP,
          'loop_offset': B.X_LOOP_OFFSET, 'loop+offset': B.X_LOOP_OFFSET}


def _build_time_map(sampler, base_speed, start_sec, offset_sec,
                    f0, f1, fps):
    """Cumulative trapezoid integral of the rigged speed over the compile
    range: local(t) = integral from start to t of base_speed*driver.
    A time-varying speed must NOT simply be multiplied -- without
    integration the content jumps whenever the speed changes."""
    import math as _m
    fa = int(_m.floor(start_sec * fps))
    fb = int(f1) + 2
    table = {}
    acc = 0.0
    v_prev = None
    for f in range(fa, fb + 1):
        try:
            v = float(sampler(f / fps)) * base_speed
        except Exception:
            v = base_speed
        if v_prev is None:
            table[f] = 0.0
        else:
            acc += (v_prev + v) * 0.5 / fps
            table[f] = acc
        v_prev = v

    def tm(t):
        f = int(round(t * fps))
        loc = table.get(f)
        return None if loc is None else loc + offset_sec
    return tm


def _resolve_speed_channel(d, strip_idx, problems, start_sec, offset_sec,
                           base_speed, f0, f1, fps):
    spec = d.get('speed_channel')
    if not spec or not str(spec).strip():
        return None
    item_name, _, chan_name = str(spec).rpartition(':')
    if not item_name or not chan_name:
        problems.append('strip %d: speed_channel %r -- format is '
                        '"Item:channel"' % (strip_idx, spec))
        return None
    try:
        sampler = C.evaluated_channel_sampler(item_name.strip(),
                                              chan_name.strip())
    except Exception as e:
        problems.append('strip %d: speed_channel %r cannot be resolved: %s'
                        % (strip_idx, spec, e))
        return None
    return _build_time_map(sampler, base_speed, start_sec, offset_sec,
                           f0, f1, fps)


def _resolve_weight_channel(spec, strip_idx, problems):
    """'Item:channel' -> sampler over the evaluated read. The channel may
    be driven by ANYTHING Modo knows (keys, schematic, expressions) -- the
    compile samples the result per frame. Errors -> warning + fallback to
    the static weight."""
    if not spec or not str(spec).strip():
        return None
    item_name, _, chan_name = str(spec).rpartition(':')
    if not item_name or not chan_name:
        problems.append('strip %d: weight_channel %r -- format is '
                        '"Item:channel"' % (strip_idx, spec))
        return None
    try:
        return C.evaluated_channel_sampler(item_name.strip(),
                                           chan_name.strip())
    except Exception as e:
        problems.append('strip %d: weight_channel %r cannot be resolved: %s'
                        % (strip_idx, spec, e))
        return None


def _parse_weight_curve(raw):
    """[[frame, weight], ...] -> sorted list of tuples, or None.
    Weight clamped to [0,1]."""
    if not raw:
        return None
    try:
        pts = [(float(f), max(0.0, min(1.0, float(w)))) for f, w in raw]
    except Exception:
        return None
    pts.sort(key=lambda p: p[0])
    return pts or None


def _parse_time_table(raw, fps):
    """0.20: [[scene_frame, source_seconds], ...] -> sorted [(t, src)] in
    seconds, or None. A strip with a table plays its action at exactly
    these source times (qkCamera Kit retime: speed curves, reverse,
    freeze). Between rows linear, outside the end rows run on."""
    if not raw:
        return None
    try:
        rows = sorted((float(f) / fps, float(s)) for f, s in raw)
    except Exception:
        return None
    return rows if len(rows) >= 1 else None


def _table_fn(rows, base):
    """callable(t) -> source time - base, linear in t."""
    import bisect as _b
    ts = [r[0] for r in rows]

    def f(t):
        if len(rows) == 1:
            return rows[0][1] - base
        if t <= ts[0]:
            i = 1
        elif t >= ts[-1]:
            i = len(ts) - 1
        else:
            i = max(1, _b.bisect_right(ts, t))
        (t0, s0), (t1, s1) = rows[i - 1], rows[i]
        w = (t - t0) / (t1 - t0) if t1 - t0 > 1e-12 else 0.0
        return s0 + (s1 - s0) * w - base
    return f


def _json_has_warp(text):
    """True if any strip in the JSON uses a speed_channel (time warp)."""
    try:
        data = json.loads(text)
    except Exception:
        return False
    return isinstance(data, list) and any(
        isinstance(d, dict) and str(d.get('speed_channel') or '').strip()
        for d in data)


def strips_from_json(text, actor, refs, fps, f0=None, f1=None,
                     build_warp=True):
    """
    JSON -> [Strip]. Times in the JSON are in FRAMES (user friendly),
    internally seconds (Modo's unit -- extents and key times are seconds).

    [{"action": "ClipA", "track": 0, "start": 0,
      "speed": 1.0, "weight": 1.0, "blend_in": 0, "blend_out": 0,
      "mode": "replace", "extrapolation": "none", "mute": false}, ...]

    build_warp=False skips the speed_channel integration tables (they
    sample the evaluated scene once per frame and are only needed once
    the final frame range is known).
    """
    data = json.loads(text)
    if not isinstance(data, list):
        raise ValueError('strips JSON must be a list')

    strips, problems = [], []
    for i, d in enumerate(data):
        name = d.get('action', '')
        aclip = C.clip_by_name(actor, name)
        if aclip is None:
            problems.append('strip %d: action "%s" not in actor' % (i, name))
            continue
        if C.is_driven(aclip):
            problems.append('strip %d: "%s" is a driven action -- please '
                            'un-drive it (one driver per action item '
                            'collides with strip instances)' % (i, name))

        try:
            t0, t1 = C.clip_extents(aclip)
        except Exception as e:
            t0 = t1 = None
            ext_err = e
        if t0 is None or t1 - t0 <= 1e-9:
            # 0.20: Extents() fails on some actions (ProdA) -- the keys say
            ext = C.curve_extents(name, refs)
            if ext is not None and ext[1] - ext[0] > 1e-9:
                t0, t1 = ext
                problems.append('note: "%s" length from its keys (%.3f..%.3f s)'
                                % (name, t0, t1))
            elif t0 is None:
                problems.append('strip %d: extents not readable (%s)' % (i, ext_err))
                continue
        table = _parse_time_table(d.get('time_map'), fps)
        if table is not None:
            # the window must hold every source time the table asks for
            # (handles before / after the keys run on held curves)
            t0 = min(t0, min(r[1] for r in table))
            t1 = max(t1, max(r[1] for r in table))
        if t1 - t0 <= 1e-9:
            problems.append('strip %d: "%s" has no curve length (extents '
                            '%.3f..%.3f). Is the animation on the scene '
                            'level instead of in the action? '
                            '(qknla.diagnose shows this)' % (i, name, t0, t1))

        curves = C.action_curves(name, refs)
        delta = 0.0
        try:
            delta = C.layer_delta(name, refs, curves)
        except Exception:
            pass
        if delta > 1e-7:
            # Modo action layers detected -> composite sampling, so the
            # strip delivers what the viewport shows (not the silent base).
            comp = C.action_curves_composite(name, refs)
            if comp:
                curves = comp
                problems.append('note: "%s" carries Modo action layers '
                                '(\u0394max %.4g) -- composite sampling active'
                                % (name, delta))
        # Channel mask: fnmatch patterns against 'Owner.chan' (e.g.
        # 'Position*', '*.rot.*'). Empty/missing = all channels.
        mask = d.get('channels') or []
        if mask:
            by_key = {r.key: r for r in refs}
            def _hit(k):
                addr = by_key[k].addr if k in by_key else ''
                return any(fnmatch.fnmatch(addr, pat) for pat in mask)
            before = len(curves)
            curves = {k: v for k, v in curves.items() if _hit(k)}
            if not curves and before:
                problems.append('strip %d: mask %s filters out ALL %d '
                                'channels' % (i, mask, before))

        # Loop offset: end-start delta per channel (additive/angle channels
        # only; closed cycles give 0 and are dropped)
        deltas = {}
        xt = _XTRAP.get(str(d.get('extrapolation', 'none')).lower(), B.X_NONE)
        if xt == B.X_LOOP_OFFSET and t1 - t0 > 1e-9:
            kinds = C.channel_kinds(refs)
            w_in = t0 + max(0.0, float(d.get('trim_in', 0))) / fps
            w_out = t1 - max(0.0, float(d.get('trim_out', 0))) / fps
            if w_out - w_in <= 1e-9:
                w_in, w_out = t0, t1
            for k, curve in curves.items():
                if kinds.get(k) not in (B.K_ADD, B.K_ANG):
                    continue
                try:
                    dv = float(curve(w_out)) - float(curve(w_in))
                except Exception:
                    continue
                if abs(dv) > 1e-9:
                    deltas[k] = dv
            if deltas:
                problems.append('note: "%s" loop_offset accumulates %d '
                                'channel(s) per cycle' % (name, len(deltas)))

        if not curves:
            problems.append('strip %d: "%s" animates no actor channel'
                            % (i, name))

        strips.append(S.Strip(
            name='%d:%s' % (i, name),
            track=int(d.get('track', 0)),
            start=float(d.get('start', 0)) / fps,
            src_in=t0, src_out=t1,
            speed=float(d.get('speed', 1.0)),
            weight=float(d.get('weight', 1.0)),
            blend_in=float(d.get('blend_in', 0)) / fps,
            blend_out=float(d.get('blend_out', 0)) / fps,
            mode=_MODES.get(str(d.get('mode', 'replace')).lower(), B.M_REPLACE),
            extrapolation=_XTRAP.get(str(d.get('extrapolation', 'none')).lower(), B.X_NONE),
            mute=bool(d.get('mute', False)),
            curves=curves,
            trim_in=max(0.0, float(d.get('trim_in', 0))) / fps,
            trim_out=max(0.0, float(d.get('trim_out', 0))) / fps,
            offset=float(d.get('offset', 0)) / fps,
            deltas=deltas,
            reverse=bool(d.get('reverse', False)),
            weight_curve=_parse_weight_curve(d.get('weight_curve')),
            weight_fn=_resolve_weight_channel(d.get('weight_channel'),
                                              i, problems),
            time_map=(_table_fn(table, t0) if table is not None else
                      _resolve_speed_channel(
                          d, i, problems,
                          float(d.get('start', 0)) / fps,
                          float(d.get('offset', 0)) / fps,
                          float(d.get('speed', 1.0)) or 1.0,
                          f0 if f0 is not None else 0,
                          f1 if f1 is not None else 10000, fps) if build_warp else None),
            duration=(float(d['duration']) / fps
                      if d.get('duration') is not None else None),
        ))
    return strips, problems


# ----------------------------------------------------------------------
# Evaluate the stack over a frame range
# ----------------------------------------------------------------------

def sparse_frames(strips, refs, f0, f1, fps):
    """Frames at the REMAPPED source key times of all active strips plus
    strip/blend boundaries. Result: editable target curves instead of a
    frame-by-frame bake. Between keys Modo interpolates -- inside blend
    zones this approximates the exact stack math."""
    frames = set()
    for s in strips:
        if s.mute or abs(s.speed) < 1e-9:
            continue
        if s.time_map is not None:
            for tt in (s.start, s.end):
                fr = tt * fps
                if f0 - 0.5 <= fr <= f1 + 0.5:
                    frames.add(int(round(fr)))
            # 0.20: the frames around every source key time the map passes
            # (the refine loop adds what interpolation misses)
            name = s.name.split(':', 1)[1]
            kts = C.action_key_times(name, refs)
            if kts:
                import bisect as _b
                prev = None
                for f in range(int(f0), int(f1) + 1):
                    loc = s.time_map(f / fps)
                    if loc is None:
                        prev = None
                        continue
                    cur = s.src_in + loc
                    if prev is not None:
                        lo, hi = min(prev, cur), max(prev, cur)
                        i0 = _b.bisect_left(kts, lo - 1e-6)
                        if i0 < len(kts) and kts[i0] <= hi + 1e-6:
                            frames.add(f - 1)
                            frames.add(f)
                        elif abs(cur - prev) < 1e-9:
                            pass
                    prev = cur
            continue
        name = s.name.split(':', 1)[1]
        kts = C.action_key_times(name, refs)
        span = (s.src_out - s.src_in) / abs(s.speed)
        reps = 1
        if s.extrapolation in (B.X_LOOP, B.X_LOOP_OFFSET) and span > 1e-9:
            reps = int((f1 / fps - s.start) / span) + 2
        win_in = s.src_in + max(0.0, s.trim_in)
        for rep in range(max(1, reps)):
            for kt in kts:
                t = s.start + rep * span + (kt - win_in - s.offset) / s.speed
                fr = t * fps
                if f0 - 0.5 <= fr <= f1 + 0.5:
                    frames.add(int(round(fr)))
        for t in (s.start, s.end,
                  s.start + s.blend_in, s.end - s.blend_out):
            fr = t * fps
            if f0 - 0.5 <= fr <= f1 + 0.5:
                frames.add(int(round(fr)))
    frames.add(int(f0))
    frames.add(int(f1))
    return sorted(frames)


def _thin(series, fset):
    """0.20: support frames of ONE channel -- the frames of `fset` where the
    channel bends (second difference above noise), plus its first and last
    frame. A constant or linear stretch needs no keys inside it; the
    tangents and the refine loop take care of the rest."""
    if len(series) <= 2:
        return list(series)
    vals = [v for _f, v in series]
    span = max(vals) - min(vals)
    if span <= 1e-9:
        return [series[0], series[-1]]
    tol = 1e-7 + 1e-6 * span
    keep = [series[0]]
    for i in range(1, len(series) - 1):
        f, v = series[i]
        if f not in fset:
            continue
        d2 = series[i - 1][1] - 2.0 * v + series[i + 1][1]
        if abs(d2) > tol:
            keep.append(series[i])
    keep.append(series[-1])
    return keep


def evaluate_range(strips, refs, rot_groups_raw, f0, f1, fps, solo=None, log=None,
                   frames=None):
    """{chan_key: [(frame, value), ...]} -- touched channels only."""
    setup = C.setup_values(refs)
    kinds = C.channel_kinds(refs)

    # Euler <-> quaternion via Modo's own implementation (YT Bridge
    # pattern); no convention question, no lock needed.
    bridge = C.modo_euler_bridge()

    groups = [S.RotGroup(kx, ky, kz, order)
              for (kx, ky, kz, order) in rot_groups_raw]

    samples = {}
    frame_iter = frames if frames is not None else range(int(f0), int(f1) + 1)
    for f in frame_iter:
        t = f / fps
        out = S.evaluate(strips, t, setup, kinds, groups, solo=solo,
                         euler_bridge=bridge, fps=fps)
        for key, v in out.items():
            samples.setdefault(key, []).append((f, v))

    # Euler continuity: unwrap rotation series so Modo never interpolates
    # across a +-360 degree jump between two keys.
    rot_keys = set()
    for g in groups:
        rot_keys.update(g.keys())
    for key in rot_keys:
        if key in samples:
            frames = [f for f, _v in samples[key]]
            vals = C.unwrap_series([v for _f, v in samples[key]])
            samples[key] = list(zip(frames, vals))

    return samples


# ----------------------------------------------------------------------
# Writing
# ----------------------------------------------------------------------

def _write_route_a(samples, refs_by_key, target, fps, log):
    """TD SDK: ch.set(v, time, key=True, action=target). Raises on error."""
    n = 0
    for key, series in samples.items():
        r = refs_by_key[key]
        ch = r.mchan
        as_int = r.storage in ('integer', 'boolean')
        for f, v in series:
            val = int(round(v)) if as_int else float(v)
            ch.set(val, time=f / fps, key=True, action=target)
            n += 1
    log('route A: %d keys via ch.set(action=%r)' % (n, target))
    return n


def _active_action_name(actor):
    """Name of the actor's currently active action, or None."""
    for aclip in C.actor_members(actor)[1]:
        try:
            ac = lx.object.ActionClip(aclip.internalItem)
            if C._has_iface(ac) and ac.Active():
                return aclip.name
        except Exception:
            pass
    return None


def _write_route_b(samples, refs_by_key, target, fps, actor, log):
    """Fallback: activate the target action, key normally, restore state.
    Only valid in the command context."""
    prev = _active_action_name(actor)
    tclip = C.clip_by_name(actor, target)
    if tclip is None:
        raise RuntimeError('target action "%s" not in actor' % target)

    lx.object.ActionClip(tclip.internalItem).SetActive(1)
    try:
        n = 0
        for key, series in samples.items():
            r = refs_by_key[key]
            ch = r.mchan
            as_int = r.storage in ('integer', 'boolean')
            for f, v in series:
                val = int(round(v)) if as_int else float(v)
                ch.set(val, time=f / fps, key=True)
                n += 1
        # Sets without action= land in the edit layer -- without
        # edit.apply they never reach the action (verified in Modo).
        try:
            lx.eval('edit.apply')
        except Exception as e:
            log('! edit.apply: %s' % e)
        log('route B: %d keys via SetActive+set+apply' % n)
        return n
    finally:
        try:
            if prev:
                pclip = C.clip_by_name(actor, prev)
                if pclip is not None:
                    lx.object.ActionClip(pclip.internalItem).SetActive(1)
            else:
                lx.object.ActionClip(tclip.internalItem).SetActive(0)
        except Exception as e:
            log('! state restore: %s' % e)


def _clear_target(samples, refs_by_key, target, actor, log):
    """Clear the old curves of the target action.

    Verified in Modo: Clear() on an envelope from a READ context raises
    NOACCESS -- read objects grant no write access. Strategy:

      1. Envelope from the WRITE context (ChannelWrite(ActionClip.Action)),
         Clear() there. Envelope() is 'get or create' per the SDK docs.
      2. Fallback: delete keys one by one via the Keyframe interface.
      3. Last resort: do nothing. Keys at the same frame time overwrite
         each other cleanly (verified: 2 runs -> still exactly 3 keys);
         only SURPLUS old keys outside the new range would remain ->
         warning.
    """
    tclip = C.clip_by_name(actor, target)
    if tclip is None:
        return
    cw = None
    try:
        raw_ac = lx.object.ActionClip(tclip.internalItem)
        cr_t = raw_ac.Action(0.0)
        c = lx.object.ChannelWrite(cr_t)
        if C._has_iface(c):
            cw = c
    except Exception:
        cw = None

    # Capture ALL curves of the target action (it is a build artifact
    # and belongs entirely to the compile) -- otherwise masked channels
    # would keep their old keys.
    refs_all = list(refs_by_key.values())
    existing = set(C.action_curves(target, refs_all).keys())
    to_clear = existing | set(samples.keys())

    cleared = kdel = failed = 0
    for key in to_clear:
        r = refs_by_key.get(key)
        if r is None:
            continue
        env = None
        if cw is not None:
            try:
                e = lx.object.Envelope(cw.Envelope(r.raw, r.index))
                if C._has_iface(e):
                    env = e
            except Exception:
                env = None
        if env is None:
            failed += 1
            continue
        # 1) Clear in the write context
        try:
            env.Clear()
            cleared += 1
            continue
        except Exception:
            pass
        # 2) Delete keys one by one
        try:
            kf = lx.object.Keyframe(env.Enumerator())
            n = 0
            while n < 8192:
                try:
                    kf.First()
                    kf.Delete()
                    n += 1
                except Exception:
                    break
            if n:
                kdel += 1
            else:
                failed += 1
        except Exception:
            failed += 1

    if cleared or kdel:
        log('target action cleared: %d via Clear, %d via key delete'
            % (cleared, kdel))
    if failed:
        log('WARNING: %d curve(s) could not be cleared -- identical frames '
            'are overwritten, old keys OUTSIDE the range remain' % failed)


_SLOPE_STATE = {'status': None}   # None (untested) | 'ok' | 'fail'


def _set_slope(kf, side, slope):
    """Set a key tangent. Signatures from the lx module of Modo 17.1:
        SetSlopeType(integer type, integer side)
        SetSlope(float slope, integer side)
    The slope type is switched to DIRECT first -- otherwise Modo's auto
    tangents recompute the slope. The very first call is verified by
    read-back (GetSlope); if that fails, slopes are disabled for the
    session and the refine loop densifies instead."""
    status = _SLOPE_STATE['status']
    if status == 'fail':
        return False
    try:
        kf.SetSlopeType(lx.symbol.iSLOPE_DIRECT, side)
        kf.SetSlope(float(slope), side)
    except Exception:
        if status is None:
            _SLOPE_STATE['status'] = 'fail'
        return False
    if status is None:
        try:
            ok = abs(kf.GetSlope(side) - slope) < 1e-5
        except Exception:
            ok = False
        _SLOPE_STATE['status'] = 'ok' if ok else 'fail'
        return ok
    return True


def _apply_slopes(samples, dense, refs_by_key, target, actor, fps, log):
    """Tangents on the written keys: slope = central difference of the
    DENSE reference result (value/second). Fixes the auto-tangent ripple.
    The refine loop, which measures the real curve afterwards, remains
    the safety net."""
    tclip = C.clip_by_name(actor, target)
    if tclip is None:
        return
    try:
        cw = lx.object.ChannelWrite(
            lx.object.ActionClip(tclip.internalItem).Action(0.0))
        if not C._has_iface(cw):
            return
    except Exception:
        return

    side_in = lx.symbol.iENVSIDE_IN
    side_out = lx.symbol.iENVSIDE_OUT
    dmap_all = {k: dict(ser) for k, ser in dense.items()}
    total = 0

    for key in samples:
        r = refs_by_key.get(key)
        if r is None or r.storage in ('integer', 'boolean'):
            continue
        dmap = dmap_all.get(key)
        if not dmap:
            continue
        try:
            env = lx.object.Envelope(cw.Envelope(r.raw, r.index))
            if not C._has_iface(env):
                continue
            kf = lx.object.Keyframe(env.Enumerator())
            kf.First()
        except Exception:
            continue
        for _n in range(8192):
            try:
                f = int(round(kf.GetTime() * fps))
            except Exception:
                break
            va, vb = dmap.get(f - 1), dmap.get(f + 1)
            vc = dmap.get(f)
            slope = None
            if va is not None and vb is not None:
                slope = (vb - va) * fps * 0.5
            elif vb is not None and vc is not None:
                slope = (vb - vc) * fps
            elif va is not None and vc is not None:
                slope = (vc - va) * fps
            if slope is not None:
                if _set_slope(kf, side_in, float(slope)):
                    _set_slope(kf, side_out, float(slope))
                    total += 1
            try:
                kf.Next()
            except Exception:
                break
    if _SLOPE_STATE['status'] == 'fail':
        log('tangents: SetSlope not usable -- the refine loop densifies '
            'instead')
    elif total:
        log('tangents set: %d keys' % total)


def _refine_sparse(samples, dense, refs_by_key, refs, target, fps, log,
                   rounds=3, rel_tol=0.004, max_per_round=8):
    """Sparse densification as a FEEDBACK LOOP: read the target curve back
    via the verified envelope route, compare it against the reference
    result at ALL dense frames, and write the largest deviations as extra
    keys. Measures Modo's real interpolation instead of modelling it --
    fixes auto-tangent overshoot in blend zones."""
    total = 0
    worst_after = 0.0
    for rnd in range(rounds):
        curves = C.action_curves(target, refs)
        added = 0
        worst_after = 0.0
        for key, series in dense.items():
            cur = curves.get(key)
            r = refs_by_key.get(key)
            if cur is None or r is None:
                continue
            have = set(f for f, _v in samples.get(key, []))
            vals = [v for _f, v in series]
            span = (max(vals) - min(vals)) if vals else 0.0
            tol = max(1e-5, rel_tol * span)
            errs = []
            for f, want in series:
                if f in have:
                    continue
                try:
                    got = float(cur(f / fps))
                except Exception:
                    continue
                e = abs(got - float(want))
                worst_after = max(worst_after, e / tol if tol else 0.0)
                if e > tol:
                    errs.append((e, f, want))
            if not errs:
                continue
            errs.sort(reverse=True)
            picked = []
            as_int = r.storage in ('integer', 'boolean')
            for e, f, want in errs:
                if len(picked) >= max_per_round:
                    break
                if any(abs(f - pf) <= 1 for pf in picked):
                    continue
                val = int(round(want)) if as_int else float(want)
                r.mchan.set(val, time=f / fps, key=True, action=target)
                picked.append(f)
                ser = samples.setdefault(key, [])
                ser.append((f, want))
                ser.sort(key=lambda x: x[0])
            added += len(picked)
        total += added
        if not added:
            break
    if total:
        log('sparse densified: %d extra keys in %d round(s)'
            % (total, rnd + 1))
    return samples


def _verify(samples, refs_by_key, target, fps, log, tol=1e-4):
    """Read back via the VERIFIED envelope route and compare against the
    computed values. (ok, worst, details)"""
    refs = list(refs_by_key.values())
    curves = C.action_curves(target, refs)
    worst, bad = 0.0, []

    for key, series in samples.items():
        cur = curves.get(key)
        r = refs_by_key[key]
        if cur is None:
            bad.append('%s: no curve in target action' % r.addr)
            continue
        # Samples: start, middle, end
        for f, want in (series[0], series[len(series) // 2], series[-1]):
            got = cur(f / fps)
            d = abs(float(got) - float(want))
            worst = max(worst, d)
            if d > tol:
                bad.append('%s @f%d: expected %.6f, got %.6f'
                           % (r.addr, f, want, got))

    ok = not bad
    log('verify: %s (max. deviation %.2e)' % ('OK' if ok else 'FAILED', worst))
    for b in bad[:8]:
        log('   ! %s' % b)
    return ok, worst, bad


# ----------------------------------------------------------------------
# Strip persistence on the actor (item tag)
# ----------------------------------------------------------------------

TAG_ID = 'QKNL'


def store_strips(actor, strips_json, log):
    """Store the definition as a tag on the actor group. Read-back verify
    -- no write is trusted without reading it back."""
    json.loads(strips_json)                       # only store valid JSON
    actor.setTag(TAG_ID, strips_json)
    back = (actor.getTags() or {}).get(TAG_ID)
    if back != strips_json:
        raise RuntimeError('strip tag read-back mismatch (setTag/getTags)')
    log('strips stored on actor (tag %s, %d chars)'
        % (TAG_ID, len(strips_json)))


def load_strips(actor):
    """Stored definition or None."""
    val = (actor.getTags() or {}).get(TAG_ID)
    return val if val and val.strip() else None


TWEAK_TAG = 'QKTW'


def tweak_state(actor):
    """{'action': source_name, 'prev': previously_active_or_None} or None."""
    val = (actor.getTags() or {}).get(TWEAK_TAG)
    if not val or not val.strip():
        return None
    try:
        return json.loads(val)
    except Exception:
        return None


def set_tweak_state(actor, state):
    """state=None clears the tag (written as an empty string)."""
    actor.setTag(TWEAK_TAG, json.dumps(state) if state else '')


# ----------------------------------------------------------------------
# Public entry point
# ----------------------------------------------------------------------

def ensure_target_action(actor, target, log):
    """Create the target action via Modo's own route: group.layer, the
    command Modo's UI uses for "New Action" (grpType:actr). Other
    candidates are tried as a fallback; EVERY attempt is verified via
    clip_by_name -- try and check instead of guessing."""
    for gtype in ('actr', 'action', 'actor'):
        try:
            lx.eval('group.layer group:{%s} name:{%s} transfer:false '
                    'grpType:%s' % (actor.name, target, gtype))
        except Exception:
            continue
        if C.clip_by_name(actor, target) is not None:
            log('target action "%s" created (group.layer grpType:%s)'
                % (target, gtype))
            return True
    return False


def _problem_line(p):
    """Notes are informational, everything else is a warning."""
    if p.startswith('note: '):
        return 'NOTE: %s' % p[6:]
    return 'WARNING: %s' % p


def compile_stack(actor_name, strips_json, target, f0=None, f1=None, log=None,
                  keys_mode='dense', scope='actor', store=True, precise=False):
    """
    The complete pipeline. Returns a result dict for bridge/log.
    Creates the target action if it does not exist yet.
    """
    log = log or (lambda m: lx.out('[qkNLA] %s' % m))

    actor = C.actor_by_name(actor_name)
    if actor is None:
        raise RuntimeError('actor "%s" not found' % actor_name)

    strips_json = decode_strips_arg(strips_json or '')
    stored = load_strips(actor) if store else None
    if not strips_json or not strips_json.strip():
        if not stored:
            raise RuntimeError('no strips passed and none stored on the '
                               'actor -- compile once with strips:{...}, '
                               'after that the short form is enough')
        strips_json = stored
        log('strips loaded from actor (recompile)')
    active_at_start = _active_layer()      # 0.20: group.layer activates the new action
    if C.clip_by_name(actor, target) is None:
        ensure_target_action(actor, target, log)
        if active_at_start and _active_layer() != active_at_start:
            _activate(active_at_start)
    if C.clip_by_name(actor, target) is None:
        names = [c.name for c in C.actor_members(actor)[1]]
        hint = ''
        tnorm = target.replace('_', ' ').strip().lower()
        for n in names:
            if n.replace('_', ' ').strip().lower() == tnorm:
                hint = ' -- did you mean "%s"? (space/underscore)' % n
                break
        raise RuntimeError('target action "%s" does not exist. Existing '
                           'actions: %s%s' % (target, names, hint))

    fps = C.fps()
    # 0.20: which items: the actor's (default), plus descendants, or every
    # item keyed in one of the source actions
    try:
        src_names = [d.get('action', '') for d in json.loads(strips_json)
                     if isinstance(d, dict)]
    except Exception:
        src_names = []
    # 0.20: a source action Modo cannot read by name (shared base name) is
    # read while it is active -- possible with one such source only
    amb = sorted(set(n for n in src_names if C.ambiguous(n)))
    prev_active = None
    if amb:
        if len(set(src_names)) != 1:
            raise RuntimeError('action(s) %s share their name with another action -- '
                               'Modo cannot read them by name; rename them or compile '
                               'them alone' % amb)
        prev_active = _active_layer()
        _activate(C._clip_item(amb[0]).id)
        log('note: "%s" shares its name with another action -- read while active' % amb[0])
    try:
        refs, rot_groups = C.actor_channels(actor, scope, src_names)
        refs_by_key = {r.key: r for r in refs}
        if scope != 'actor':
            log('scope %s: %d channels on %d items' % (
                scope, len(refs), len(set(r.key[0] for r in refs))))
        statics_from = (src_names[0] if scope == 'keyed' and len(set(src_names)) == 1
                        else None)
        return _compile_inner(actor, strips_json, stored, target, f0, f1, log, keys_mode,
                              store, fps, refs, rot_groups, refs_by_key, prev_active,
                              statics_from, precise)
    finally:
        if prev_active:
            try:
                _activate(prev_active)
            except Exception:
                pass


def _active_layer():
    try:
        return lx.eval('layer.active ? type:actr') or None
    except Exception:
        return None


def _activate(ident):
    lx.eval('layer.active {%s} type:actr' % ident)


def _compile_inner(actor, strips_json, stored, target, f0, f1, log, keys_mode,
                   store, fps, refs, rot_groups, refs_by_key, prev_active, statics_from=None,
                   precise=False):
    # Time-warp tables sample the evaluated scene once per frame, so they
    # are only built once the final frame range is known.
    range_given = f0 is not None and f1 is not None
    _has_warp = _json_has_warp(strips_json)
    strips, problems = strips_from_json(
        strips_json, actor, refs, fps,
        f0 if range_given else None, f1 if range_given else None,
        build_warp=range_given)
    for p in problems:
        log(_problem_line(p))
    if not strips:
        raise RuntimeError('no usable strips')

    # The target action must not be a source
    for s in strips:
        if s.name.split(':', 1)[1] == target:
            raise RuntimeError('target action "%s" is also a strip source'
                               % target)

    if f0 is None:
        f0 = min(s.start for s in strips) * fps
    if f1 is None:
        f1 = max(s.end for s in strips) * fps
    f0, f1 = int(round(f0)), int(round(f1))
    if _has_warp and not range_given:
        # Build the warp tables for the FINAL range
        strips, p2 = strips_from_json(strips_json, actor, refs, fps, f0, f1)
        for p in p2:
            if p not in problems:
                problems.append(p)
                log(_problem_line(p))
    if _has_warp:
        for s in strips:
            if s.time_map is not None:
                log('time warp active: %s (integral over f%d..f%d)'
                    % (s.name, f0, f1))
    log('range: frame %d..%d @ %g fps, %d strip(s)'
        % (f0, f1, fps, len(strips)))

    sparse = str(keys_mode).lower() == 'sparse'
    dense = evaluate_range(strips, refs, rot_groups, f0, f1, fps, log=log)
    if sparse:
        fset = set(sparse_frames(strips, refs, f0, f1, fps))
        samples = {k: _thin(ser, fset) for k, ser in dense.items()}
        samples = {k: ser for k, ser in samples.items() if ser}
        log('sparse keys: %d support frames (source key times + '
            'boundaries), densification follows after writing' % len(fset))
    else:
        samples = dense
    nchan = len(samples)
    nkeys = sum(len(v) for v in samples.values())
    log('stack evaluated: %d channels, %d keys' % (nchan, nkeys))
    if not samples:
        raise RuntimeError('stack yields nothing -- all strips muted/empty?')

    statics = C.action_statics(statics_from) if statics_from else []
    if prev_active:
        _activate(prev_active)        # reading is done -- write as usual
    _clear_target(samples, refs_by_key, target, actor, log)

    route = 'A'
    try:
        _write_route_a(samples, refs_by_key, target, fps, log)
        if sparse:
            _apply_slopes(samples, dense, refs_by_key, target, actor, fps, log)
            # 0.20 precise: every frame within 1e-4 of the channel's range
            # (qkCamera Kit bakes renders that must match the viewport)
            samples = _refine_sparse(samples, dense, refs_by_key, refs,
                                     target, fps, log,
                                     **(dict(rounds=8, rel_tol=1e-4, max_per_round=48)
                                        if precise else {}))
            _apply_slopes(samples, dense, refs_by_key, target, actor, fps, log)
        ok, worst, bad = _verify(samples, refs_by_key, target, fps, log)
    except Exception as e:
        log('route A raised: %s' % e)
        ok = False

    if not ok:
        log('-> fallback route B (SetActive in command context)')
        route = 'B'
        _write_route_b(samples, refs_by_key, target, fps, actor, log)
        ok, worst, bad = _verify(samples, refs_by_key, target, fps, log)

    # 0.20: values the source action holds without keys (scope keyed, one
    # source): set them in the target too, otherwise the result shows the
    # setup value there
    if ok and statics_from:
        st = statics
        nset = 0
        for tgt, cname, storage, v in st:
            try:
                ch = tgt.channel(cname)
                ch.set(int(round(v)) if storage in ('integer', 'boolean') else float(v),
                       action=target)
                nset += 1
            except Exception as e:
                log('WARNING: static value %s.%s not set: %s' % (tgt.name, cname, e))
        log('static values of "%s": %d of %d set in the target' % (statics_from, nset, len(st)))
    if ok and store and strips_json != stored:
        try:
            store_strips(actor, strips_json, log)
        except Exception as e:
            log('WARNING: strips could not be stored: %s' % e)

    return {'ok': ok, 'route': route, 'channels': nchan, 'keys': nkeys,
            'frames': (f0, f1), 'fps': fps, 'problems': problems,
            'worst': worst, 'bad': bad[:8]}
