# -*- coding: utf-8 -*-
# SPDX-License-Identifier: MIT
# Copyright (c) 2026 Leonard Billeke
"""
qknla.clips -- reading data from Modo.

Every call used here was verified in Modo with probe commands, or comes
from production code of PassMonkey (another Modo kit by the same author).

Verified calls:
  item.type == 'actor'
  group.itemGraph('itemGroups').forward()
  item.internalItem                              raw item
  item.transforms                                transform sub-items
  lx.object.ActionClip(raw).Extents(0)           (first, last key) in seconds
  scene.Channels(name_or_layer, t)               action-scoped ChannelRead
  ChannelRead.Envelope / EvaluateF/I / IsInt
  Envelope.Enumerator -> Keyframe.First/Next

Two rules that are law here:

  1. The wrong getter on a raw ChannelRead is NOT a Python error.
     cr.String() on an integer channel walks off a pointer and takes Modo
     down with it. Therefore reads dispatch strictly on storageType, and
     unknown types are NOT read at all.

  2. lx.object.X(y) does not fail if y lacks the interface -- it returns
     a wrapper around nothing, and the first call crashes Modo.
     Calling test() after every cast is mandatory.

Deliberately NOT used:
  * channel.get(action=...)  -- the modo wrapper raised RecursionError for
    EVERY channel in some scenes. The raw SDK route is used instead.
  * ChannelRead.SetTime() for base curves -- it returns the action
    COMPOSITE including action layers. For the pure base curve we read
    the envelope. (SetTime IS used on purpose for composite sampling.)
  * ActionClip.SetActive() -- no live path may switch actions.
"""

import lx
import lxu.select

try:
    import modo
except Exception:
    modo = None


ACTOR_TYPE = 'actor'          # group type (GTYP), not an item type
GROUP_ITEM_TYPE = 'group'     # item type of actors
ACLIP_TYPE = 'actionclip'
APOSE_TYPE = 'actionpose'
SETUP_LAYER = 'setup'
ROT_ITEM_TYPE = 'rotation'
ORDER_CHAN = 'order'

# Storage dispatch: only these types are touched.
_ST_INT = ('integer', 'boolean')
_ST_STR = ('string',)
_ST_DBL = ('distance', 'angle', 'percent', 'float', 'time',
           'color1', 'light', 'force', 'speed', 'acceleration')


def _has_iface(obj):
    """test() is not optional -- see module docstring."""
    try:
        t = getattr(obj, 'test', None)
        return bool(t()) if callable(t) else obj is not None
    except Exception:
        return False


def _raw(item):
    return item.internalItem


def _ident(item):
    return lx.object.Item(_raw(item)).Ident()


def _scene():
    return lxu.select.SceneSelection().current()


def _clip_item(action_name):
    """The action item whose (unique) name is action_name, or None."""
    try:
        for it in modo.Scene().items(ACLIP_TYPE):
            if it.name == action_name:
                return it
    except Exception:
        pass
    return None


def ambiguous(action_name):
    """0.20: True when Modo cannot read the action by name -- Scene.Channels
    looks actions up by their base name, and two actions can share one
    (ProdA: '03_Montage_3' and '03_Montage' are both called '03_Montage';
    reading by name may give the other one). Such an action is read through
    its own item, which only works while it is the ACTIVE action."""
    it = _clip_item(action_name)
    if it is None:
        return False
    try:
        base = lx.object.Item(it.internalItem).Name()
    except Exception:
        return False
    n = 0
    for o in modo.Scene().items(ACLIP_TYPE):
        try:
            if lx.object.Item(o.internalItem).Name() == base:
                n += 1
        except Exception:
            pass
    return n != 1 or base != action_name


def reader(action_name, time=0.0):
    """Action-scoped ChannelRead; action_name=None -> evaluated.
    Returns None instead of a wrapper-around-nothing if the interface
    is missing. 0.20: an action whose name is ambiguous (see ambiguous())
    is read through its own item -- the caller must have it active
    (compile_stack does)."""
    if action_name and action_name not in (SETUP_LAYER, 'edit'):
        it = _clip_item(action_name)
        if it is not None and ambiguous(action_name):
            try:
                c2 = lx.object.ChannelRead(lx.object.ActionClip(it.internalItem).Action(time))
                return c2 if _has_iface(c2) else None
            except Exception:
                return None
    try:
        cr = lx.object.ChannelRead(_scene().Channels(action_name, time))
    except Exception:
        return None
    return cr if _has_iface(cr) else None


def read_value(cr, raw, idx, storage):
    """One value, strictly by storage type. None = unknown/unreadable.
    The wrong getter crashes Modo -- so there is NO trial and error."""
    try:
        if storage in _ST_DBL:
            return cr.Double(raw, idx)
        if storage in _ST_INT:
            return cr.Integer(raw, idx)
        if storage in _ST_STR:
            return cr.String(raw, idx)
    except Exception:
        return None
    return None


# ----------------------------------------------------------------------
# Actor / Action
# ----------------------------------------------------------------------

def actors():
    # Actors are items of type 'group'; 'actor' is only their group type
    # (GTYP tag, returned by modo.item.Group.type) and NOT a registered
    # item type -- items('actor') raises LookupError. So: typed lookup of
    # all groups (cheap, the timeline polls this), then filter.
    try:
        groups = modo.Scene().iterItems(GROUP_ITEM_TYPE)
        return [g for g in groups if g.type == ACTOR_TYPE]
    except LookupError:
        return [i for i in modo.Scene().items() if i.type == ACTOR_TYPE]


def actor_by_name(name):
    for a in actors():
        if a.name == name:
            return a
    return None


def actor_members(actor):
    """(items, action_clips) of an actor. Poses are neither."""
    items, aclips = [], []
    for m in actor.itemGraph('itemGroups').forward():
        if m.type == APOSE_TYPE:
            continue
        (aclips if m.type == ACLIP_TYPE else items).append(m)
    return items, aclips


def clip_by_name(actor, name):
    for c in actor_members(actor)[1]:
        if c.name == name:
            return c
    return None


def clip_extents(aclip):
    """(t0, t1) in seconds -- first/last key. Raises on an empty action."""
    ac = lx.object.ActionClip(_raw(aclip))
    if not _has_iface(ac):
        raise RuntimeError('no ActionClip interface: %s' % aclip.name)
    return ac.Extents(0)


def is_driven(aclip):
    """A driven action carries 'state' + 'Driver' channels."""
    return any(c.name == 'Driver' for c in aclip.channels())


# ----------------------------------------------------------------------
# Channel inventory
# ----------------------------------------------------------------------

class ChanRef(object):
    __slots__ = ('key', 'raw', 'index', 'name', 'storage',
                 'owner_type', 'owner_name', 'mchan')

    def __init__(self, owner, chan):
        self.key = (_ident(owner), chan.index)
        self.raw = _raw(owner)
        self.index = chan.index
        self.name = chan.name
        self.storage = chan.storageType
        self.owner_type = owner.type
        self.owner_name = owner.name
        self.mchan = chan            # modo channel (for TD SDK writes)

    @property
    def addr(self):
        return '%s.%s' % (self.owner_name, self.name)


def _descendants(items):
    """The items plus all their children, grandchildren ... (no duplicates,
    order kept)."""
    out, seen = [], set()
    stack = list(items)
    while stack:
        it = stack.pop(0)
        k = _ident(it)
        if k in seen:
            continue
        seen.add(k)
        out.append(it)
        try:
            stack.extend(list(it.children()))
        except Exception:
            pass
    return out


def _has_keys_in(cr_list, raw, idx):
    for cr in cr_list:
        try:
            env = lx.object.Envelope(cr.Envelope(raw, idx))
        except Exception:
            continue
        if _has_iface(env) and _key_times(env):
            return True
    return False


def keyed_items(action_names):
    """0.20: every item of the scene (with its transform items) that has at
    least one keyed channel in one of the actions -- whether it is in an
    actor or not. Rigs whose animation sits on children of the actor items
    (or outside any actor) need this."""
    crs = [cr for cr in (reader(n, 0.0) for n in action_names) if cr is not None]
    out = []
    if not crs:
        return out
    for it in _scene_items():
        targets = [it]
        try:
            targets.extend(list(it.transforms))
        except Exception:
            pass
        hit = False
        for tgt in targets:
            try:
                raw = _raw(tgt)
                li = lx.object.Item(raw)
                n = li.ChannelCount()
            except Exception:
                continue
            for idx in range(n):
                # only channels qkNLA can blend: gradient channels (radGrad,
                # colorRange ...) always carry an "envelope" of one key
                try:
                    st = li.ChannelStorageType(idx)
                except Exception:
                    st = None
                if st not in _ST_DBL and st not in _ST_INT:
                    continue
                if _has_keys_in(crs, raw, idx):
                    hit = True
                    break
            if hit:
                break
        if hit:
            out.append(it)
    return out


def _scene_items():
    try:
        return list(modo.Scene().items())
    except Exception:
        return []


def actor_channels(actor, scope="actor", action_names=()):
    """
    (chanrefs, rot_groups) -- items PLUS their transform sub-items.
    The curves live on the translation/rotation/scale items, not on the
    mesh itself.

    0.20 scope: "actor" = the actor's items (as before), "deep" = plus all
    their descendants, "keyed" = actor items plus every item with keys in
    one of `action_names` (wherever it sits in the scene).
    """
    items, _ = actor_members(actor)
    if scope == "deep":
        items = _descendants(items)
    elif scope == "keyed":
        have = set(_ident(i) for i in items)
        items = list(items) + [i for i in keyed_items(action_names) if _ident(i) not in have]
    refs, groups = [], []

    for it in items:
        targets = [it]
        try:
            targets.extend(list(it.transforms))
        except Exception:
            pass

        for tgt in targets:
            by_name = {}
            for ch in tgt.channels():
                if ch.index is None:
                    continue
                r = ChanRef(tgt, ch)
                refs.append(r)
                by_name[ch.name] = r

            if tgt.type == ROT_ITEM_TYPE:
                need = ('rot.X', 'rot.Y', 'rot.Z')
                if all(n in by_name for n in need):
                    order = 'zxy'
                    try:
                        order = str(tgt.channel(ORDER_CHAN).get())
                    except Exception:
                        pass
                    groups.append((by_name['rot.X'].key,
                                   by_name['rot.Y'].key,
                                   by_name['rot.Z'].key,
                                   order))
    return refs, groups


def setup_values(refs):
    """Rest pose from the setup layer."""
    cr = reader(SETUP_LAYER, 0.0)
    out = {}
    if cr is None:
        return out
    for r in refs:
        v = read_value(cr, r.raw, r.index, r.storage)
        if v is not None:
            out[r.key] = v
    return out


# ----------------------------------------------------------------------
# Curves of an action  (= automatic channel mask)
# ----------------------------------------------------------------------

def _key_times(env):
    try:
        kf = lx.object.Keyframe(env.Enumerator())
        if not _has_iface(kf):
            return []
        kf.First()
    except Exception:
        return []
    times = []
    for _ in range(8192):
        try:
            times.append(kf.GetTime())
            kf.Next()
        except Exception:
            break
    return times


def action_curves(action_name, refs):
    """{chan_key: callable(t)->value} only for channels this action really
    animates (envelope + at least one key)."""
    cr = reader(action_name, 0.0)
    curves = {}
    if cr is None:
        return curves

    for r in refs:
        try:
            env = lx.object.Envelope(cr.Envelope(r.raw, r.index))
        except Exception:
            continue
        if not _has_iface(env) or not _key_times(env):
            continue
        if env.IsInt():
            curves[r.key] = (lambda e: (lambda t: e.EvaluateI(t)))(env)
        else:
            curves[r.key] = (lambda e: (lambda t: e.EvaluateF(t)))(env)
    return curves


def channel_kinds(refs):
    from . import blend as B
    return {r.key: B.kind_of(r.storage) for r in refs}


# ----------------------------------------------------------------------
# Diagnostics
# ----------------------------------------------------------------------

def stray_animation(actor, refs, t_probe=1.0):
    """Channels that look animated when evaluated, but have an envelope in
    NONE of the actor's actions -- keys at scene level.

    Actor-wide rather than per action: a channel that is simply animated
    by ANOTHER action is not a stray (the evaluated state contains the
    currently active action)."""
    in_any = set()
    for aclip in actor_members(actor)[1]:
        in_any.update(action_curves(aclip.name, refs).keys())

    ev0 = reader(None, 0.0)
    ev1 = reader(None, t_probe)
    stray = []
    if ev0 is None or ev1 is None:
        return stray
    for r in refs:
        if r.key in in_any or r.storage not in _ST_DBL:
            continue
        a = read_value(ev0, r.raw, r.index, r.storage)
        b = read_value(ev1, r.raw, r.index, r.storage)
        if a is not None and b is not None and abs(a - b) > 1e-9:
            stray.append(r)
    return stray


def fps():
    """Scene frame rate (same query modo.Scene.fps uses)."""
    for q in ('time.fpsCustom ?',):
        try:
            v = lx.eval(q)
            if v:
                f = float(v)
                if f > 0:
                    return f
        except Exception:
            pass
    return 30.0


# ----------------------------------------------------------------------
# Euler <-> quaternion via MODO'S OWN implementation
# ----------------------------------------------------------------------

_BRIDGE_CHECKED = set()
_BRIDGE_PROBE = (0.3, 0.2, 0.1)     # distinct angles -> order-sensitive


def modo_euler_bridge():
    """
    (to_quat, from_quat) for blend.blend_rotation.

    The Euler convention is delegated to modo.Matrix4.fromEuler / asEuler
    instead of being re-implemented -- the pattern used by Yoshiaki
    Tazaki's YT Bridge. There is no convention question left, only
    Modo's own truth.

    PITFALLS (modo.mathutils as shipped with Modo 17.1):
      * modo.Quaternion is indexed (x, y, z, w) -- q[3] is w. Our tuples
        are (w, x, y, z). Converted here, in exactly one place.
      * Quaternion.fromMatrix4() transposes its input, but
        Quaternion.toMatrix3() returns the UN-transposed layout, and
        Matrix3.asEuler() does not transpose. Decoding with
        q.toMatrix3().asEuler() therefore yields the INVERSE rotation.
        Wrapping the result in a Matrix4 makes asEuler() transpose it
        back, which round-trips exactly.

    Each rotation order is round-trip-checked once per session; a
    mismatch raises instead of silently baking wrong rotations.
    """
    def to_quat(xyz, order):
        m4 = modo.Matrix4.fromEuler(tuple(xyz), order=str(order).lower())
        q = modo.Quaternion()
        q.fromMatrix4(m4)
        return (q[3], q[0], q[1], q[2])          # -> (w, x, y, z)

    def from_quat(q_wxyz, order):
        w, x, y, z = q_wxyz
        q = modo.Quaternion([x, y, z, w])         # modo: (x, y, z, w)
        m4 = modo.Matrix4(q.toMatrix3())
        e = m4.asEuler(order=str(order).lower())
        return (e[0], e[1], e[2])

    def checked_from_quat(q_wxyz, order):
        o = str(order).lower()
        if o not in _BRIDGE_CHECKED:
            back = from_quat(to_quat(_BRIDGE_PROBE, o), o)
            err = max(abs(a - b) for a, b in zip(back, _BRIDGE_PROBE))
            if err > 1e-6:
                raise RuntimeError(
                    'Euler bridge round-trip failed for order %r: %r -> %r. '
                    'modo.mathutils behaves differently than expected -- '
                    'rotations would be wrong, compile aborted.'
                    % (o, _BRIDGE_PROBE, back))
            _BRIDGE_CHECKED.add(o)
        return from_quat(q_wxyz, o)

    return (to_quat, checked_from_quat)


TWO_PI = 6.283185307179586
PI = 3.141592653589793


def unwrap_series(values):
    """
    Euler continuity over a frame series: keeps consecutive angles within
    +-pi of each other, so Modo never interpolates across a +-360 degree
    flip. Same anti-flip step as the YT Bridge quaternion paste.
    """
    if not values:
        return values
    out = [values[0]]
    for v in values[1:]:
        prev = out[-1]
        while v - prev > PI:
            v -= TWO_PI
        while prev - v > PI:
            v += TWO_PI
        out.append(v)
    return out


# ----------------------------------------------------------------------
# Modo action layers: detection + composite sampling
# ----------------------------------------------------------------------
# Verified in Modo:
#   ChannelRead (SetTime/Double)  -> base + action layers  (composite)
#   Envelope.EvaluateF            -> base curve only
# The difference IS the layer. This also holds for INACTIVE actions.

def layer_delta(action_name, refs, curves=None):
    """max |composite - base| over the animated channels at 3 sample times.
    > 0 means: this action carries Modo action layers (or something else
    modulates the read). 0 means: no layers."""
    if curves is None:
        curves = action_curves(action_name, refs)
    if not curves:
        return 0.0
    cr = reader(action_name, 0.0)
    if cr is None:
        return 0.0
    by_key = {r.key: r for r in refs}
    # Derive the sample times from the key range of the first channel
    ts = (0.0, 0.25, 0.5)
    try:
        for r in refs:
            if r.key in curves:
                env = lx.object.Envelope(cr.Envelope(r.raw, r.index))
                kt = _key_times(env)
                if len(kt) >= 2:
                    ts = (kt[0], (kt[0] + kt[-1]) * 0.5, kt[-1])
                break
    except Exception:
        pass
    worst = 0.0
    for t in ts:
        try:
            cr.SetTime(t)
        except Exception:
            return worst
        for key, curve in curves.items():
            r = by_key.get(key)
            if r is None or r.storage not in _ST_DBL:
                continue
            try:
                comp = cr.Double(r.raw, r.index)
                base = curve(t)
                worst = max(worst, abs(comp - float(base)))
            except Exception:
                pass
    return worst


def action_is_active(aclip):
    try:
        ac = lx.object.ActionClip(_raw(aclip))
        return bool(_has_iface(ac) and ac.Active())
    except Exception:
        return False


def action_curves_composite(action_name, refs):
    """{chan_key: callable(t)} via a SetTime reader -- includes Modo action
    layers. Channel mask: envelope channels PLUS channels that only a layer
    animates (IsAnimated without an envelope).
    Time cache: all closures of one action share one reader; SetTime only
    runs when the time changes -- the stack asks for many channels at the
    same time per frame."""
    cr = reader(action_name, 0.0)
    curves = {}
    if cr is None:
        return curves
    state = {'t': None}

    def make(raw, idx, storage):
        def f(t):
            if state['t'] != t:
                cr.SetTime(t)
                state['t'] = t
            return read_value(cr, raw, idx, storage)
        return f

    base_keys = set(action_curves(action_name, refs).keys())
    for r in refs:
        if r.storage not in _ST_DBL and r.storage not in _ST_INT:
            continue
        wanted = r.key in base_keys
        if not wanted:
            try:
                wanted = bool(cr.IsAnimated(r.raw, r.index))
            except Exception:
                wanted = False
        if wanted:
            curves[r.key] = make(r.raw, r.index, r.storage)
    return curves


def action_statics(action_name, items=None):
    """0.20: values an action holds WITHOUT keys -- a channel changed while
    the action was active, but not keyed (ProdA: rig offsets, visibility).
    [(item, channel name, storage, value)] for every channel whose value in
    the action differs from the setup action and that has no keyed envelope
    there. items: the items to look at (default: the whole scene, with
    their transform items)."""
    cra = reader(action_name, 0.0)
    crs = reader(SETUP_LAYER, 0.0)
    out = []
    if cra is None or crs is None:
        return out
    seen = set()
    for it in (items if items is not None else _scene_items()):
        targets = [it]
        try:
            targets.extend(list(it.transforms))
        except Exception:
            pass
        for tgt in targets:
            k = _ident(tgt)
            if k in seen:
                continue
            seen.add(k)
            raw = _raw(tgt)
            try:
                li = lx.object.Item(raw)
                n = li.ChannelCount()
            except Exception:
                continue
            for idx in range(n):
                try:
                    st = li.ChannelStorageType(idx)
                except Exception:
                    continue
                if st not in _ST_DBL and st not in _ST_INT:
                    continue
                try:
                    env = lx.object.Envelope(cra.Envelope(raw, idx))
                    if _has_iface(env) and _key_times(env):
                        continue
                except Exception:
                    pass
                a = read_value(cra, raw, idx, st)
                b = read_value(crs, raw, idx, st)
                if a is None or b is None:
                    continue
                if abs(float(a) - float(b)) > 1e-9:
                    out.append((tgt, li.ChannelName(idx), st, a))
    return out


def curve_extents(action_name, refs):
    """0.20: (t0, t1) of the first / last key over the given channels of an
    action, or None -- when ActionClip.Extents() fails or is empty."""
    cr = reader(action_name, 0.0)
    if cr is None:
        return None
    lo = hi = None
    for r in refs:
        try:
            env = lx.object.Envelope(cr.Envelope(r.raw, r.index))
        except Exception:
            continue
        if not _has_iface(env):
            continue
        ts = _key_times(env)
        if ts:
            lo = min(ts) if lo is None else min(lo, min(ts))
            hi = max(ts) if hi is None else max(hi, max(ts))
    return None if lo is None else (lo, hi)


def action_key_times(action_name, refs):
    """Sorted, unique key times (s) over all base channels of the action
    -- for the key ticks in the timeline."""
    cr = reader(action_name, 0.0)
    if cr is None:
        return []
    times = set()
    for r in refs:
        try:
            env = lx.object.Envelope(cr.Envelope(r.raw, r.index))
            if _has_iface(env):
                for t in _key_times(env):
                    times.add(round(t, 5))
        except Exception:
            continue
    return sorted(times)


def actor_channel_groups(actor):
    """[(item_name, [chan_name, ...]), ...] -- for the mask dialog.
    Grouped by owner item (position/rotation/scale/...), only channels
    with a storage type we can blend."""
    from . import blend as B
    refs, _g = actor_channels(actor)
    groups = {}
    order = []
    _XFRM = ('translation', 'rotation', 'scale')
    for r in refs:
        if B.kind_of(r.storage) == B.K_SKIP:
            continue
        # Transform items: only pos./rot./scl. -- 'type'/'matrix' etc. are
        # not useful mask targets and clutter the tree.
        if r.owner_type in _XFRM and not r.name.startswith(
                ('pos.', 'rot.', 'scl.')):
            continue
        if r.owner_name not in groups:
            groups[r.owner_name] = []
            order.append(r.owner_name)
        groups[r.owner_name].append(r.name)
    return [(name, groups[name]) for name in order]


def evaluated_channel_sampler(item_name, chan_name):
    """callable(t) -> float for ANY channel in the scene, evaluated
    (incl. all rig drivers, expressions, keys). A fresh reader per time --
    the verified route.
    Raises with a clear message if the item/channel does not exist."""
    it = None
    for cand in modo.Scene().items():
        if cand.name == item_name:
            it = cand
            break
    if it is None:
        raise LookupError('item "%s" not found' % item_name)

    targets = [it]
    try:
        targets.extend(list(it.transforms))
    except Exception:
        pass
    ref = None
    for tgt in targets:
        for ch in tgt.channels():
            if ch.name == chan_name and ch.index is not None:
                ref = ChanRef(tgt, ch)
                break
        if ref:
            break
    if ref is None:
        raise LookupError('channel "%s" not found on "%s" (nor on its '
                          'transforms)' % (chan_name, item_name))
    if ref.storage not in _ST_DBL and ref.storage not in _ST_INT:
        raise TypeError('channel "%s.%s" has storage %r -- not readable as '
                        'a driver' % (item_name, chan_name, ref.storage))

    def f(t):
        cr = reader(None, t)
        if cr is None:
            return 0.0
        v = read_value(cr, ref.raw, ref.index, ref.storage)
        return float(v) if v is not None else 0.0
    return f
