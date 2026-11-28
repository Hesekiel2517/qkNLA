# python
# SPDX-License-Identifier: MIT
# Copyright (c) 2026 Leonard Billeke
"""
qknla_commands.py -- Modo commands for qkNLA
============================================

WHY COMMANDS:
SetActive(...) and channel.set(...) fail or silently do nothing when they
are called directly from Qt callbacks of a custom view. In the COMMAND
context exactly these operations work. So everything that writes runs as
a command; the timeline view only calls lx.eval().

Commands:
  qknla.diagnose  [actor:{name}]
      Inventory: actions, extents, driven state, channel count, stray
      animation, action-layer delta, active state.

  qknla.compile   actor:{name} target:{action} [strips:{json|b64:...}]
                  [f0:] [f1:] [keys:{dense|sparse}] [scope:{actor|deep|keyed}]
                  [store:{true|false}]
      Evaluates the strip stack and writes keyframes into the target
      action (created if missing). Without strips: recompile from the
      definition stored on the actor. Result in qknla.bridge.LAST_RESULT
      and in the Event Log.

  qknla.storeStrips actor:{name} strips:{json|b64:...}
      Store the strip definition on the actor without compiling.

  qknla.tweak     actor:{name} action:{source}
  qknla.tweakDone actor:{name} [target:{action}]
      Tweak mode: make a source action active for editing, then restore
      the previous state and recompile.
"""

import traceback

import lx
import lxu.command


def _log(msg):
    lx.out('[qkNLA] %s' % msg)


class CmdDiagnose(lxu.command.BasicCommand):

    def __init__(self):
        lxu.command.BasicCommand.__init__(self)
        self.dyna_Add('actor', lx.symbol.sTYPE_STRING)
        self.basic_SetFlags(0, lx.symbol.fCMDARG_OPTIONAL)

    def basic_Execute(self, msg, flags):
        from qknla import bridge, __version__
        _log('qkNLA %s' % __version__)
        bridge.LAST_OK = None
        bridge.LAST_ERROR = None
        try:
            from qknla import clips as C
            name = self.dyna_String(0, '') if self.dyna_IsSet(0) else ''

            targets = C.actors() if not name else \
                [a for a in C.actors() if a.name == name]
            if not targets:
                _log('no actor found (%r)' % name)
                bridge.LAST_OK = False
                return

            for actor in targets:
                _log('ACTOR "%s"' % actor.name)
                refs, groups = C.actor_channels(actor)
                _log('  %d channels, %d rotation groups (orders: %s)'
                     % (len(refs), len(groups),
                        sorted(set(g[3] for g in groups)) or '-'))

                for aclip in C.actor_members(actor)[1]:
                    try:
                        t0, t1 = C.clip_extents(aclip)
                        ext = '%.3f..%.3fs' % (t0, t1)
                    except Exception as e:
                        ext = 'empty (no keys)' \
                            if 'FAILED' in str(e) else 'extents error: %s' % e
                    curves = C.action_curves(aclip.name, refs)
                    driven = '  [DRIVEN]' if C.is_driven(aclip) else ''
                    active = C.action_is_active(aclip)
                    try:
                        delta = C.layer_delta(aclip.name, refs, curves)
                    except Exception:
                        delta = -1.0
                    layer = ''
                    if delta > 1e-7:
                        layer = '  [LAYER \u0394%.4g]' % delta
                    _log('  ACTION "%s"  %s  %d channels animated  active=%s%s%s'
                         % (aclip.name, ext, len(curves),
                            'YES' if active else 'no', layer, driven))

                # Actor-wide: channels that live in NONE of the actions
                for r in C.stray_animation(actor, refs)[:6]:
                    _log('  ! %s is animated, but in NONE of the actor\'s '
                         'actions (keys on scene level)' % r.addr)
            bridge.LAST_OK = True
        except Exception:
            bridge.LAST_OK = False
            bridge.LAST_ERROR = traceback.format_exc()
            for line in bridge.LAST_ERROR.splitlines():
                _log(line)


lx.bless(CmdDiagnose, 'qknla.diagnose')


class CmdCompile(lxu.command.BasicCommand):

    def __init__(self):
        lxu.command.BasicCommand.__init__(self)
        self.dyna_Add('actor', lx.symbol.sTYPE_STRING)
        self.dyna_Add('target', lx.symbol.sTYPE_STRING)
        self.dyna_Add('strips', lx.symbol.sTYPE_STRING)
        self.basic_SetFlags(2, lx.symbol.fCMDARG_OPTIONAL)
        self.dyna_Add('f0', lx.symbol.sTYPE_INTEGER)
        self.basic_SetFlags(3, lx.symbol.fCMDARG_OPTIONAL)
        self.dyna_Add('f1', lx.symbol.sTYPE_INTEGER)
        self.basic_SetFlags(4, lx.symbol.fCMDARG_OPTIONAL)
        self.dyna_Add('keys', lx.symbol.sTYPE_STRING)
        self.basic_SetFlags(5, lx.symbol.fCMDARG_OPTIONAL)
        # 0.20: which items (actor / + descendants / every keyed item) and
        # whether the strips are stored on the actor
        self.dyna_Add('scope', lx.symbol.sTYPE_STRING)
        self.basic_SetFlags(6, lx.symbol.fCMDARG_OPTIONAL)
        self.dyna_Add('store', lx.symbol.sTYPE_BOOLEAN)
        self.basic_SetFlags(7, lx.symbol.fCMDARG_OPTIONAL)

    def cmd_Flags(self):
        return lx.symbol.fCMD_UNDO

    def basic_Execute(self, msg, flags):
        from qknla import bridge, __version__
        _log('qkNLA %s' % __version__)
        bridge.LAST_OK = None
        bridge.LAST_ERROR = None
        bridge.LAST_RESULT = None
        try:
            from qknla import compile as CP

            actor = self.dyna_String(0, '')
            target = self.dyna_String(1, '')
            strips = self.dyna_String(2, '') if self.dyna_IsSet(2) else ''
            f0 = self.dyna_Int(3, -1) if self.dyna_IsSet(3) else None
            f1 = self.dyna_Int(4, -1) if self.dyna_IsSet(4) else None
            if f0 is not None and f0 < 0:
                f0 = None
            if f1 is not None and f1 < 0:
                f1 = None

            keys_mode = self.dyna_String(5, 'dense') if self.dyna_IsSet(5) \
                else 'dense'
            scope = self.dyna_String(6, 'actor') if self.dyna_IsSet(6) else 'actor'
            store = self.dyna_Bool(7, True) if self.dyna_IsSet(7) else True
            res = CP.compile_stack(actor, strips, target, f0, f1, log=_log,
                                   keys_mode=keys_mode, scope=scope, store=store)
            bridge.LAST_RESULT = res
            bridge.LAST_OK = bool(res.get('ok'))
            _log('DONE: ok=%s route=%s %d channels / %d keys'
                 % (res['ok'], res['route'], res['channels'], res['keys']))
        except Exception:
            bridge.LAST_OK = False
            bridge.LAST_ERROR = traceback.format_exc()
            for line in bridge.LAST_ERROR.splitlines():
                _log(line)


lx.bless(CmdCompile, 'qknla.compile')


class CmdStoreStrips(lxu.command.BasicCommand):
    """Store the strip definition on the actor without compiling --
    the timeline UI calls this after every edit."""

    def __init__(self):
        lxu.command.BasicCommand.__init__(self)
        self.dyna_Add('actor', lx.symbol.sTYPE_STRING)
        self.dyna_Add('strips', lx.symbol.sTYPE_STRING)

    def cmd_Flags(self):
        return lx.symbol.fCMD_UNDO

    def basic_Execute(self, msg, flags):
        from qknla import bridge
        bridge.LAST_OK = None
        bridge.LAST_ERROR = None
        try:
            from qknla import clips as C, compile as CP
            actor = C.actor_by_name(self.dyna_String(0, ''))
            if actor is None:
                raise RuntimeError('actor not found')
            raw = CP.decode_strips_arg(self.dyna_String(1, ''))
            CP.store_strips(actor, raw, _log)
            bridge.LAST_OK = True
        except Exception:
            bridge.LAST_OK = False
            bridge.LAST_ERROR = traceback.format_exc()
            for line in bridge.LAST_ERROR.splitlines():
                _log(line)


lx.bless(CmdStoreStrips, 'qknla.storeStrips')


def _set_active_action(actor, name, on=True):
    from qknla import clips as C
    aclip = C.clip_by_name(actor, name)
    if aclip is None:
        raise RuntimeError('action "%s" not in actor' % name)
    lx.object.ActionClip(aclip.internalItem).SetActive(1 if on else 0)


def _active_action_name(actor):
    from qknla import clips as C
    for aclip in C.actor_members(actor)[1]:
        if C.action_is_active(aclip):
            return aclip.name
    return None


class CmdTweak(lxu.command.BasicCommand):
    """Make a strip's source action active for editing (tweak mode).
    Remembers the previously active action as a tag on the actor -- so it
    even survives save/load. Leave with qknla.tweakDone."""

    def __init__(self):
        lxu.command.BasicCommand.__init__(self)
        self.dyna_Add('actor', lx.symbol.sTYPE_STRING)
        self.dyna_Add('action', lx.symbol.sTYPE_STRING)

    def cmd_Flags(self):
        return lx.symbol.fCMD_UNDO

    def basic_Execute(self, msg, flags):
        from qknla import bridge
        bridge.LAST_OK = None
        bridge.LAST_ERROR = None
        try:
            from qknla import clips as C, compile as CP
            actor = C.actor_by_name(self.dyna_String(0, ''))
            if actor is None:
                raise RuntimeError('actor not found')
            name = self.dyna_String(1, '')
            if C.clip_by_name(actor, name) is None:
                raise RuntimeError('action "%s" not in actor' % name)
            st = CP.tweak_state(actor)
            prev = st['prev'] if st else _active_action_name(actor)
            _set_active_action(actor, name, True)
            CP.set_tweak_state(actor, {'action': name, 'prev': prev})
            _log('TWEAK: "%s" active -- edit it, then run qknla.tweakDone '
                 '(previously active: %s)' % (name, prev or '-'))
            bridge.LAST_OK = True
        except Exception:
            bridge.LAST_OK = False
            bridge.LAST_ERROR = traceback.format_exc()
            for line in bridge.LAST_ERROR.splitlines():
                _log(line)


lx.bless(CmdTweak, 'qknla.tweak')


class CmdTweakDone(lxu.command.BasicCommand):
    """Leave tweak mode: restore the previously active action, clear the
    tag, recompile (stored strips) into the target."""

    def __init__(self):
        lxu.command.BasicCommand.__init__(self)
        self.dyna_Add('actor', lx.symbol.sTYPE_STRING)
        self.dyna_Add('target', lx.symbol.sTYPE_STRING)
        self.basic_SetFlags(1, lx.symbol.fCMDARG_OPTIONAL)

    def cmd_Flags(self):
        return lx.symbol.fCMD_UNDO

    def basic_Execute(self, msg, flags):
        from qknla import bridge
        bridge.LAST_OK = None
        bridge.LAST_ERROR = None
        try:
            from qknla import clips as C, compile as CP
            actor = C.actor_by_name(self.dyna_String(0, ''))
            if actor is None:
                raise RuntimeError('actor not found')
            st = CP.tweak_state(actor)
            if st is None:
                _log('no tweak active -- nothing to do')
                bridge.LAST_OK = True
                return
            cur = st.get('action')
            prev = st.get('prev')
            try:
                if prev and C.clip_by_name(actor, prev) is not None:
                    _set_active_action(actor, prev, True)
                elif cur and C.clip_by_name(actor, cur) is not None:
                    _set_active_action(actor, cur, False)
            finally:
                CP.set_tweak_state(actor, None)
            _log('TWEAK finished (active: %s)' % (prev or '-'))
            target = self.dyna_String(1, '') if self.dyna_IsSet(1) else ''
            if target and CP.load_strips(actor):
                res = CP.compile_stack(actor.name, '', target, None, None,
                                       log=_log)
                bridge.LAST_RESULT = res
                bridge.LAST_OK = bool(res.get('ok'))
            else:
                bridge.LAST_OK = True
        except Exception:
            bridge.LAST_OK = False
            bridge.LAST_ERROR = traceback.format_exc()
            for line in bridge.LAST_ERROR.splitlines():
                _log(line)


lx.bless(CmdTweakDone, 'qknla.tweakDone')
