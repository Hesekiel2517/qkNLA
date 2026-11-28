# -*- coding: utf-8 -*-
# SPDX-License-Identifier: MIT
# Copyright (c) 2026 Leonard Billeke
"""
qknla.timeline -- After-Effects-style timeline as a Qt widget.

DIVISION OF LABOUR (the command-context rule):
  * READS  (actors, actions, extents, fps, Modo time) directly via
    modo/clips.
  * WRITES exclusively via lx.eval('qknla.*') -- SetActive/set called
    from Qt callbacks silently do nothing or fail.
  * JSON passed to lx.eval is ALWAYS Base64-encoded ('b64:' prefix) --
    brace-safe.

Interaction (the '?' button in the UI shows the full list):
  Drag body              move strip (snapping) / change track
  Drag edge              trim (loop modes: duration)
  Cmd+drag edge          tempo (speed)
  Alt+drag edge          blend_in / blend_out
  Alt+drag body          slip
  Double-click           tweak mode (edit the source action)
  M / Shift+R / Del      mute / reverse / delete
  Cmd+Shift+D            split at the playhead
  Right-click            context menu
  Navigation (0.19, the qk kits' common one, tl_input -- as in Modo's
  Graph Editor): wheel zoom, Cmd+Opt+drag zoom, Opt+Shift+drag or MMB pan,
  A/F fit, Shift+A fit selection, , . frame, arrows previous/next edge
  Click/drag in ruler    set Modo time / scrub
"""

import base64
import json
import traceback

import lx

from qknla import edit as E
from qknla import tl_input as TL

try:                                   # Modo 17: Qt 6
    from PySide6 import QtWidgets, QtCore, QtGui
except ImportError:                    # Modo 16: Qt 5
    from PySide2 import QtWidgets, QtCore, QtGui


def _evpos(ev):
    """Event position as QPointF. Qt 6: position(); Qt 5: localPos()
    for mouse events, posF() for older wheel events."""
    for name in ('position', 'localPos', 'posF'):
        f = getattr(ev, name, None)
        if f is not None:
            return f()
    return QtCore.QPointF(ev.pos())


def _exec(obj, *args):
    """QDialog/QMenu exec: exec() in PySide6, exec_() in PySide2."""
    f = getattr(obj, 'exec', None) or getattr(obj, 'exec_')
    return f(*args)

RULER_H = 26
TRACK_H = 34
LABEL_W = 26     # left column for track mute buttons
STRIP_PAD = 4
EDGE_GRIP = 7
MIN_TRACKS = 3

COL_BG = QtGui.QColor('#2b2b2b')
COL_TRACK_A = QtGui.QColor('#323232')
COL_TRACK_B = QtGui.QColor('#373737')
COL_GRID = QtGui.QColor('#454545')
COL_RULER = QtGui.QColor('#242424')
COL_TEXT = QtGui.QColor('#c8c8c8')
COL_STRIP = QtGui.QColor('#4f7ca6')
COL_STRIP_ADD = QtGui.QColor('#6f9e5a')
COL_STRIP_MUL = QtGui.QColor('#a0764f')
COL_SEL = QtGui.QColor('#e8a33d')
COL_BLEND = QtGui.QColor(255, 255, 255, 46)
COL_PLAYHEAD = QtGui.QColor('#d94f4f')

MODES = ('replace', 'add', 'multiply', 'subtract')
XTRAPS = ('none', 'hold', 'loop', 'loop_offset')
WEIGHTS = (1.0, 0.75, 0.5, 0.25)


def _log(msg):
    try:
        lx.out('[qkNLA ui] %s' % msg)
    except Exception:
        pass


def _cmd(mods):
    # Command (Mac) or Ctrl (Win/Linux) -- what Modo passes through.
    # The physical Control key on Mac is swallowed by the host.
    return bool(mods & QtCore.Qt.ControlModifier)


def _opt(mods):
    return bool(mods & QtCore.Qt.AltModifier)


def _shift(mods):
    return bool(mods & QtCore.Qt.ShiftModifier)


def _b64(text):
    return 'b64:' + base64.b64encode(text.encode('utf-8')).decode('ascii')


# ----------------------------------------------------------------------
# Scene reads (direct)
# ----------------------------------------------------------------------

class SceneIO(object):

    def __init__(self):
        self.fps = 30.0
        self.actor_name = ''
        self.extents = {}          # action -> (t0, t1) sec
        self.keytimes = {}         # action -> [t, ...] sec

    def get_extents(self, action_name):
        """Extents with lazy loading: if the action is missing from the
        cache, load it right away -- makes the one-frame-strip bug
        structurally impossible."""
        if action_name not in self.extents and action_name:
            self.ensure_action_meta(self.actor_name, action_name)
        return self.extents.get(action_name, (0.0, 0.0))

    def refresh_fps(self):
        try:
            from qknla import clips as C
            self.fps = C.fps()
        except Exception:
            pass
        return self.fps

    def actors(self):
        try:
            from qknla import clips as C
            return [a.name for a in C.actors()]
        except Exception:
            _log(traceback.format_exc())
            return []

    def actions(self, actor_name):
        try:
            from qknla import clips as C
            a = C.actor_by_name(actor_name)
            if a is None:
                return []
            return [c.name for c in C.actor_members(a)[1]]
        except Exception:
            return []

    def refresh_extents(self, actor_name):
        self.extents = {}
        self.keytimes = {}
        try:
            from qknla import clips as C
            a = C.actor_by_name(actor_name)
            if a is None:
                return
            refs, _g = C.actor_channels(a)
            for aclip in C.actor_members(a)[1]:
                try:
                    self.extents[aclip.name] = C.clip_extents(aclip)
                except Exception:
                    self.extents[aclip.name] = (0.0, 0.0)
                try:
                    self.keytimes[aclip.name] = C.action_key_times(
                        aclip.name, refs)
                except Exception:
                    self.keytimes[aclip.name] = []
        except Exception:
            _log(traceback.format_exc())

    def ensure_action_meta(self, actor_name, action_name):
        """(Re)load extents + key times of ONE action. Every failing step
        is logged (diagnostics for the one-frame case), and a cache entry
        is ALWAYS written so painting does not retrigger it endlessly."""
        self.extents.setdefault(action_name, (0.0, 0.0))
        try:
            from qknla import clips as C
            a = C.actor_by_name(actor_name)
            if a is None:
                _log('ensure_meta: actor %r not found (action %r)'
                     % (actor_name, action_name))
                return
            aclip = C.clip_by_name(a, action_name)
            if aclip is None:
                _log('ensure_meta: action %r not in actor %r -- stale '
                     'name in stored strips?' % (action_name, actor_name))
                return
            refs, _g = C.actor_channels(a)
            try:
                self.extents[action_name] = C.clip_extents(aclip)
            except Exception as e:
                self.extents[action_name] = (0.0, 0.0)
                _log('ensure_meta: Extents(%r) raised: %s' % (action_name, e))
            try:
                self.keytimes[action_name] = C.action_key_times(
                    action_name, refs)
            except Exception:
                self.keytimes[action_name] = []
        except Exception:
            _log(traceback.format_exc())

    def load_strips(self, actor_name):
        try:
            from qknla import clips as C, compile as CP
            a = C.actor_by_name(actor_name)
            if a is None:
                return []
            raw = CP.load_strips(a)
            return json.loads(raw) if raw else []
        except Exception:
            _log(traceback.format_exc())
            return []

    def tweak_state(self, actor_name):
        try:
            from qknla import clips as C, compile as CP
            a = C.actor_by_name(actor_name)
            return CP.tweak_state(a) if a is not None else None
        except Exception:
            return None

    def channel_groups(self, actor_name):
        try:
            from qknla import clips as C
            a = C.actor_by_name(actor_name)
            return C.actor_channel_groups(a) if a is not None else []
        except Exception:
            _log(traceback.format_exc())
            return []

    def modo_frame(self):
        try:
            v = lx.eval('select.time ?')
            if v is not None:
                return float(v) * self.fps
        except Exception:
            pass
        return None

    def set_modo_frame(self, frame):
        try:
            lx.eval('select.time %f 0 0' % (frame / self.fps))
        except Exception:
            pass


# ----------------------------------------------------------------------
# Strip geometry
# ----------------------------------------------------------------------

def is_loop(s):
    return str(s.get('extrapolation', 'none')).lower() in ('loop', 'loop_offset')


def clip_window_frames(s, io):
    """Length of ONE pass (trimmed window / speed), in frames."""
    t0, t1 = io.get_extents(s.get('action', ''))
    trim = (max(0.0, float(s.get('trim_in', 0)))
            + max(0.0, float(s.get('trim_out', 0)))) / max(io.fps, 1.0)
    span = max((t1 - t0) - trim, 1.0 / max(io.fps, 1.0))
    speed = abs(float(s.get('speed', 1.0))) or 1.0
    return span * io.fps / speed


def strip_frames(s, io):
    """(start_frame, duration_frames). In loop modes the duration can be
    dragged freely ('duration'); otherwise = one trimmed window."""
    start = float(s.get('start', 0))
    win = clip_window_frames(s, io)
    if is_loop(s):
        dur = float(s.get('duration', win))
        dur = max(dur, 1.0)
        return start, dur
    return start, win


# ----------------------------------------------------------------------
# Canvas
# ----------------------------------------------------------------------

class TimelineCanvas(QtWidgets.QWidget):

    stripsEdited = QtCore.Signal(bool)     # True = drag end / action done
    tweakRequested = QtCore.Signal(int)    # strip index

    def __init__(self, io, parent=None):
        super().__init__(parent)
        self.io = io
        self.strips = []               # list of strip dicts (shared reference!)
        self.sel = -1
        self.sel_set = set()
        self._rubber = None
        self.work = None            # (f0, f1) work area or None
        self._workdrag = None
        self.px = 14.0                 # pixels per frame
        self.off = -4.0                # left edge in frames
        self.playhead = None
        self._drag = None
        self._pan = None
        self._scrub = False
        self._zoomdrag = None
        self.actor_name = ''     # maintained by the widget (for dialogs)
        self.setMouseTracking(True)
        self.setFocusPolicy(QtCore.Qt.StrongFocus)
        self.setMinimumHeight(RULER_H + MIN_TRACKS * TRACK_H + 8)

    # ---------- Geometry ----------
    def f2x(self, f):
        return LABEL_W + (f - self.off) * self.px

    def x2f(self, x):
        return (x - LABEL_W) / self.px + self.off

    def muted_tracks(self):
        """Tracks whose strips are ALL mute=True (at least one strip present)."""
        per = {}
        for s in self.strips:
            t = int(s.get('track', 0))
            per.setdefault(t, []).append(bool(s.get('mute')))
        return {t for t, ms in per.items() if ms and all(ms)}

    def n_tracks(self):
        mx = max([int(s.get('track', 0)) for s in self.strips] or [0])
        return max(MIN_TRACKS, mx + 2)

    def strip_rect(self, s):
        f0, dur = strip_frames(s, self.io)
        y = RULER_H + int(s.get('track', 0)) * TRACK_H + STRIP_PAD
        return QtCore.QRectF(self.f2x(f0), y, max(dur * self.px, 6),
                             TRACK_H - 2 * STRIP_PAD)

    def hit(self, pos):
        """(index, zone) -- zone: 'body' | 'right' | 'left' | None"""
        for i in range(len(self.strips) - 1, -1, -1):
            r = self.strip_rect(self.strips[i])
            if r.contains(pos):
                if pos.x() >= r.right() - EDGE_GRIP:
                    return i, 'right'
                if pos.x() <= r.left() + EDGE_GRIP:
                    return i, 'left'
                return i, 'body'
        return -1, None

    # ---------- Painting ----------
    def paintEvent(self, ev):
        p = QtGui.QPainter(self)
        p.fillRect(self.rect(), COL_BG)
        w, h = self.width(), self.height()
        nt = self.n_tracks()

        muted = self.muted_tracks()
        for t in range(nt):
            y = RULER_H + t * TRACK_H
            p.fillRect(0, y, w, TRACK_H,
                       COL_TRACK_A if t % 2 == 0 else COL_TRACK_B)
        # Label column + mute buttons (after the tracks, drawn on top)
        p.fillRect(0, RULER_H, LABEL_W, h - RULER_H, COL_RULER)
        for t in range(nt):
            y = RULER_H + t * TRACK_H
            on = t in muted
            p.setPen(QtGui.QPen(QtGui.QColor('#d94f4f') if on
                                else QtGui.QColor('#5a5a5a'), 1))
            p.setBrush(QtGui.QColor('#3a2323') if on else QtGui.QColor('#333333'))
            p.drawRoundedRect(4, y + 8, LABEL_W - 8, TRACK_H - 16, 3, 3)
            p.setPen(COL_TEXT if on else QtGui.QColor('#888888'))
            p.drawText(QtCore.QRectF(4, y + 8, LABEL_W - 8, TRACK_H - 16),
                       QtCore.Qt.AlignCenter, 'M')

        # Frame grid + ruler (right of the label column)
        p.fillRect(0, 0, w, RULER_H, COL_RULER)
        p.setClipRect(LABEL_W, 0, w - LABEL_W, h)
        step = 1
        while step * self.px < 46:
            step *= 2 if (step % 3 or step < 4) else 2.5
            step = int(step) or 1
        f = int(self.x2f(0) // step * step)
        p.setPen(COL_GRID)
        while self.f2x(f) < w:
            x = self.f2x(f)
            p.drawLine(int(x), RULER_H, int(x), h)
            p.setPen(COL_TEXT)
            p.drawText(int(x) + 3, RULER_H - 8, str(int(f)))
            p.setPen(COL_GRID)
            f += step
        p.setClipping(False)

        # Strips
        for i, s in enumerate(self.strips):
            self._paint_strip(p, s, i in self.sel_set or i == self.sel)

        if self._rubber is not None:
            r = self._rubber.normalized()
            p.setPen(QtGui.QPen(COL_SEL, 1, QtCore.Qt.DashLine))
            p.setBrush(QtGui.QColor(232, 163, 61, 26))
            p.drawRect(r)

        # Work area in the ruler
        wa = self.work if self._workdrag is None else \
            (min(self._workdrag), max(self._workdrag))
        if wa is not None:
            x0, x1 = self.f2x(wa[0]), self.f2x(wa[1])
            p.fillRect(QtCore.QRectF(x0, 2, max(x1 - x0, 2), RULER_H - 4),
                       QtGui.QColor(232, 163, 61, 60))
            p.setPen(QtGui.QPen(COL_SEL, 1))
            p.drawRect(QtCore.QRectF(x0, 2, max(x1 - x0, 2), RULER_H - 4))

        # Playhead
        if self.playhead is not None:
            x = self.f2x(self.playhead)
            p.setPen(QtGui.QPen(COL_PLAYHEAD, 2))
            p.drawLine(int(x), 0, int(x), h)

        # Drag overlay: what is happening right now, next to the mouse
        d = self._drag
        if d and d.get('moved') and d.get('pos') is not None \
                and 0 <= d['i'] < len(self.strips):
            label = self._drag_label(d, self.strips[d['i']])
            if label:
                fm = p.fontMetrics()
                tw = fm.horizontalAdvance(label) + 14
                th = fm.height() + 8
                bx = min(d['pos'].x() + 16, w - tw - 4)
                by = max(RULER_H + 2, d['pos'].y() - th - 8)
                rect = QtCore.QRectF(bx, by, tw, th)
                p.setPen(QtGui.QPen(COL_SEL, 1))
                p.setBrush(QtGui.QColor(20, 20, 20, 235))
                p.drawRoundedRect(rect, 4, 4)
                p.setPen(COL_TEXT)
                p.drawText(rect, QtCore.Qt.AlignCenter, label)

    def _paint_strip(self, p, s, selected):
        r = self.strip_rect(s)
        mode = str(s.get('mode', 'replace')).lower()
        if s.get('color'):
            col = QtGui.QColor(s.get('color'))
        else:
            col = QtGui.QColor(COL_STRIP_ADD if mode == 'add' else
                               COL_STRIP_MUL if mode in ('multiply', 'subtract')
                               else COL_STRIP)
        if s.get('mute'):
            col.setAlpha(80)
        path = QtGui.QPainterPath()
        path.addRoundedRect(r, 5, 5)
        p.fillPath(path, col)

        # Blend ramps
        fps = self.io.fps
        bi = float(s.get('blend_in', 0)) * self.px
        bo = float(s.get('blend_out', 0)) * self.px
        p.setPen(QtCore.Qt.NoPen)
        p.setBrush(COL_BLEND)
        if bi > 1:
            tri = QtGui.QPolygonF([r.bottomLeft(),
                                   QtCore.QPointF(r.left() + min(bi, r.width()), r.top()),
                                   r.topLeft()])
            p.drawPolygon(tri)
        if bo > 1:
            tri = QtGui.QPolygonF([r.bottomRight(),
                                   QtCore.QPointF(r.right() - min(bo, r.width()), r.top()),
                                   r.topRight()])
            p.drawPolygon(tri)

        # Weight ramp as a curve inside the bar (only when animated)
        wc = s.get('weight_curve')
        if wc and not s.get('mute'):
            try:
                pts = sorted((float(f), max(0.0, min(1.0, float(wv))))
                             for f, wv in wc)
            except Exception:
                pts = []
            if pts:
                p.save()
                p.setClipRect(r)
                poly = QtGui.QPolygonF()
                def wy(wv):
                    return r.bottom() - 3 - wv * (r.height() - 6)
                poly.append(QtCore.QPointF(r.left(), wy(pts[0][1])))
                for f, wv in pts:
                    poly.append(QtCore.QPointF(self.f2x(f), wy(wv)))
                poly.append(QtCore.QPointF(r.right(), wy(pts[-1][1])))
                p.setPen(QtGui.QPen(QtGui.QColor(255, 255, 255, 170), 1.4))
                p.setBrush(QtCore.Qt.NoBrush)
                p.drawPolyline(poly)
                p.setBrush(QtGui.QColor(255, 255, 255, 200))
                p.setPen(QtCore.Qt.NoPen)
                for f, wv in pts:
                    p.drawEllipse(QtCore.QPointF(self.f2x(f), wy(wv)), 2, 2)
                p.restore()

        # Key ticks: source key times at their remapped position (a
        # slimmed-down AE twirl-down -- makes strips readable)
        kts = self.io.keytimes.get(s.get('action', ''), ())
        if s.get('speed_channel'):
            kts = ()          # warp: a static tick remap would be a lie
        if kts and not s.get('mute'):
            t0, _t1 = self.io.get_extents(s.get('action', ''))
            speed = abs(float(s.get('speed', 1.0))) or 1.0
            f_start = float(s.get('start', 0))
            fps = self.io.fps
            win_in = t0 + max(0.0, float(s.get('trim_in', 0))) / fps
            off = float(s.get('offset', 0)) / fps
            p.setPen(QtGui.QPen(QtGui.QColor(255, 255, 255, 110), 1))
            y1 = r.bottom() - 2
            y0 = max(r.top() + 2, y1 - 6)
            for kt in kts:
                x = self.f2x(f_start + (kt - win_in - off) * fps / speed)
                if r.left() + 1 <= x <= r.right() - 1:
                    p.drawLine(int(x), int(y0), int(x), int(y1))

        p.setPen(QtGui.QPen(COL_SEL if selected else QtGui.QColor('#1e1e1e'),
                            2 if selected else 1))
        p.setBrush(QtCore.Qt.NoBrush)
        p.drawPath(path)

        label = s.get('action', '?')
        extra = []
        if mode != 'replace':
            extra.append(mode)
        wgt = float(s.get('weight', 1.0))
        if wgt < 0.999:
            extra.append('w=%.2f' % wgt)
        spd = float(s.get('speed', 1.0))
        if abs(spd - 1.0) > 1e-6:
            extra.append('%gx' % spd)
        xt = str(s.get('extrapolation', 'none')).lower()
        if xt != 'none':
            extra.append(xt)
        if s.get('reverse'):
            extra.append('rev')
        if s.get('speed_channel'):
            extra.append('v=rig')
        if s.get('weight_channel'):
            extra.append('w=rig')
        elif s.get('weight_curve'):
            extra.append('w~')
        if s.get('channels'):
            extra.append('mask')
        if s.get('trim_in') or s.get('trim_out'):
            extra.append('trim')
        if s.get('offset'):
            extra.append('slip %+d' % int(s.get('offset', 0)))
        if s.get('mute'):
            extra.append('MUTE')
        if extra:
            label += '  (' + ', '.join(extra) + ')'
        p.setPen(COL_TEXT if not s.get('mute') else QtGui.QColor('#888888'))
        p.drawText(r.adjusted(7, 0, -4, 0),
                   QtCore.Qt.AlignVCenter | QtCore.Qt.AlignLeft, label)

    # ---------- Interaction ----------
    def _track_bounds(self, i, track, f0, dur):
        """(left, right) in frames: allowed range between the neighbours
        on the same track. Same-track overlap is forbidden -- overlap =
        crossfade lives on TWO tracks (Blender model)."""
        lo, hi = float('-inf'), float('inf')
        for j, o in enumerate(self.strips):
            if j == i or int(o.get('track', 0)) != track:
                continue
            of0, odur = strip_frames(o, self.io)
            if of0 + odur <= f0 + 1e-6:
                lo = max(lo, of0 + odur)
            elif of0 >= f0 + dur - 1e-6:
                hi = min(hi, of0)
            else:
                # already overlapping (legacy data): nearest edge as the limit
                if f0 < of0:
                    hi = min(hi, of0)
                else:
                    lo = max(lo, of0 + odur)
        return lo, hi

    def _toggle_track_mute(self, track):
        rows = [s for s in self.strips if int(s.get('track', 0)) == track]
        if not rows:
            return
        new_state = not all(s.get('mute') for s in rows)
        for s in rows:
            s['mute'] = new_state
        self.stripsEdited.emit(True)
        self.update()

    def _snap_start(self, prop, dur, skip_i, skip=None):
        """Snap the start OR end edge to the playhead, frame 0 and other
        strips' edges (threshold ~7px). Cmd+drag disables snapping."""
        skips = skip or {skip_i}
        cands = [0.0]
        if self.playhead is not None:
            cands.append(float(self.playhead))
        for j, o in enumerate(self.strips):
            if j in skips:
                continue
            f0, du = strip_frames(o, self.io)
            cands += [f0, f0 + du]
        thr = 7.0 / self.px
        best = None
        for c in cands:
            for cand in (c, c - dur):
                dlt = abs(prop - cand)
                if dlt < thr and (best is None or dlt < best[0]):
                    best = (dlt, cand)
        return round(best[1]) if best else round(prop)

    def _drag_label(self, d, s):
        z, alt = d['zone'], d['alt']
        if z == 'body' and d.get('group'):
            return 'Start %d  \u00b7  %d Strips' % (int(s.get('start', 0)),
                                                    len(d['group']))
        if z == 'body' and alt:
            return 'Slip %+d f' % int(s.get('offset', 0))
        if z == 'body':
            f0, dur = strip_frames(s, self.io)
            return 'Start %d  \u00b7  %df  \u00b7  Track %d' % (
                int(f0), int(round(dur)), int(s.get('track', 0)))
        if z == 'right' and alt:
            return 'Blend-Out %d f' % int(s.get('blend_out', 0))
        if z == 'right' and is_loop(s):
            return 'Duration %d f' % int(s.get('duration', 0))
        if z == 'right' and d.get('ctrl'):
            return 'Tempo %gx' % float(s.get('speed', 1.0))
        if z == 'right':
            return 'Trim-Out %d f' % int(s.get('trim_out', 0))
        if z == 'left' and alt:
            return 'Blend-In %d f' % int(s.get('blend_in', 0))
        if z == 'left':
            return 'Trim-In %d f  \u00b7  Start %d' % (
                int(s.get('trim_in', 0)), int(s.get('start', 0)))
        return ''

    def _scrub_to(self, x):
        f = round(self.x2f(x))
        if f != self.playhead:
            self.playhead = f
            self.io.set_modo_frame(f)
            self.update()

    def mousePressEvent(self, ev):
        mods = ev.modifiers()
        # 0.19: the qk timelines' common navigation (tl_input, as in Modo's
        # Graph Editor): Cmd+Opt+drag zoom (Modo's Ctrl+Alt -- the physical
        # Control key never reaches the view on the Mac), Opt+Shift+drag or
        # middle drag pan.
        btn = {QtCore.Qt.LeftButton: 'left',
               QtCore.Qt.MiddleButton: 'middle'}.get(ev.button(), 'right')
        nav = TL.press(btn, TL.mods_of(mods, QtCore))
        if nav == 'zoom_drag':
            self._zoomdrag = {'x': _evpos(ev).x(),
                              'anchor_f': self.x2f(_evpos(ev).x()),
                              'px0': self.px}
            self.setCursor(QtCore.Qt.SizeHorCursor)
            return
        if nav == 'pan':
            self._pan = (_evpos(ev).x(), self.off)
            self.setCursor(QtCore.Qt.ClosedHandCursor)
            return
        pos = _evpos(ev)
        if ev.button() == QtCore.Qt.LeftButton and pos.x() < LABEL_W \
                and pos.y() > RULER_H:
            t = int((pos.y() - RULER_H) // TRACK_H)
            self._toggle_track_mute(t)
            return
        if ev.button() == QtCore.Qt.LeftButton and pos.y() <= RULER_H:
            if _opt(mods):
                # Alt+drag in the ruler = work area (Alt+click clears it)
                self._workdrag = [self.x2f(pos.x()), self.x2f(pos.x())]
                return
            self._scrub = True
            self._scrub_to(pos.x())
            return
        i, zone = self.hit(pos)
        if ev.button() == QtCore.Qt.LeftButton:
            if i < 0:
                if not _shift(mods):
                    self.sel_set.clear()
                self.sel = -1
                self._rubber = QtCore.QRectF(pos, pos)
                self.update()
                return
            if _shift(mods):
                if i in self.sel_set and len(self.sel_set) > 1:
                    self.sel_set.discard(i)
                    self.sel = next(iter(self.sel_set))
                    self.update()
                    return
                self.sel_set.add(i)
            elif i not in self.sel_set:
                self.sel_set = {i}
            self.sel = i
        else:
            self.sel = i
            if i >= 0:
                self.sel_set = {i}
        if i >= 0 and ev.button() == QtCore.Qt.LeftButton:
            s = self.strips[i]
            f0, dur = strip_frames(s, self.io)
            alt = bool(ev.modifiers() & QtCore.Qt.AltModifier)
            group = None
            if zone == 'body' and not alt and len(self.sel_set) > 1 \
                    and i in self.sel_set:
                group = {j: (float(self.strips[j].get('start', 0)),
                             int(self.strips[j].get('track', 0)))
                         for j in self.sel_set if 0 <= j < len(self.strips)}
            self._drag = {
                'group': group,
                'i': i, 'zone': zone, 'alt': alt,
                'fx': self.x2f(pos.x()), 'y': pos.y(),
                'start0': float(s.get('start', 0)), 'dur0': dur,
                'track0': int(s.get('track', 0)),
                'speed0': float(s.get('speed', 1.0)) or 1.0,
                'bi0': float(s.get('blend_in', 0)),
                'bo0': float(s.get('blend_out', 0)),
                'ti0': max(0.0, float(s.get('trim_in', 0))),
                'to0': max(0.0, float(s.get('trim_out', 0))),
                'off0': float(s.get('offset', 0)),
                'ctrl': bool(ev.modifiers() & QtCore.Qt.ControlModifier),
                'moved': False,
            }
        self.update()

    def mouseMoveEvent(self, ev):
        pos = _evpos(ev)
        if self._zoomdrag is not None:
            z = self._zoomdrag
            dx = pos.x() - z['x']
            # right = in, left = out (like Modo). ~400px -> factor e.
            factor = pow(2.718281828, dx / 400.0)
            self.px = max(1.5, min(120.0, z['px0'] * factor))
            self.off = z['anchor_f'] - (z['x'] - LABEL_W) / self.px
            self.update()
            return
        if self._pan is not None:
            x0, off0 = self._pan
            self.off = off0 - (pos.x() - x0) / self.px
            self.update()
            return
        if self._scrub:
            self._scrub_to(pos.x())
            return
        if self._workdrag is not None:
            self._workdrag[1] = self.x2f(pos.x())
            self.update()
            return
        if self._rubber is not None:
            self._rubber = QtCore.QRectF(self._rubber.topLeft(), pos)
            self.update()
            return
        if self._drag is None:
            if pos.y() <= RULER_H:
                self.setCursor(QtCore.Qt.PointingHandCursor)
                return
            i, zone = self.hit(pos)
            if zone in ('left', 'right'):
                self.setCursor(QtCore.Qt.SizeHorCursor)
            else:
                self.setCursor(QtCore.Qt.ArrowCursor)
            return

        d = self._drag
        d['pos'] = pos
        s = self.strips[d['i']]
        df = self.x2f(pos.x()) - d['fx']
        if abs(df) > 0.01 or abs(pos.y() - d['y']) > 4:
            d['moved'] = True

        speed = d['speed0']
        if d['zone'] == 'body' and d['alt']:
            # SLIP: content follows the mouse, window stays (AE Alt+drag)
            s['offset'] = round(d['off0'] - df * speed)
        elif d['zone'] == 'body' and d.get('group'):
            # GROUP drag: all selected strips by the same delta; the anchor
            # snaps against unselected strips. No abutment clamp here --
            # a single drag untangles if needed.
            prop = d['start0'] + df
            if _cmd(ev.modifiers()) or TL.no_snap(TL.mods_of(ev.modifiers(), QtCore)):
                anchor = round(prop)
            else:
                anchor = self._snap_start(prop, d['dur0'], d['i'],
                                          skip=set(d['group']))
            dF = anchor - round(d['start0'])
            tr = int((pos.y() - RULER_H) // TRACK_H)
            tr = max(0, min(tr, self.n_tracks() - 1))
            dT = tr - d['track0']
            nt = self.n_tracks()
            for j, (s0, t0) in d['group'].items():
                if not (0 <= j < len(self.strips)):
                    continue
                o = self.strips[j]
                o['start'] = round(s0) + dF
                o['track'] = max(0, min(t0 + dT, nt - 1))
        elif d['zone'] == 'body':
            prop = d['start0'] + df
            if _cmd(ev.modifiers()) or TL.no_snap(TL.mods_of(ev.modifiers(), QtCore)):
                s['start'] = round(prop)          # Shift / Cmd+drag = no snapping
            else:
                s['start'] = self._snap_start(prop, d['dur0'], d['i'])
            tr = int((pos.y() - RULER_H) // TRACK_H)
            tr = max(0, min(tr, self.n_tracks() - 1))
            s['track'] = tr
            f0 = float(s['start'])
            lo, hi = self._track_bounds(d['i'], tr, f0, d['dur0'])
            if f0 < lo:
                s['start'] = round(lo)
            elif f0 + d['dur0'] > hi:
                s['start'] = round(hi - d['dur0'])
        elif d['zone'] == 'right' and d['alt']:
            s['blend_out'] = max(0, round(d['bo0'] - df))
        elif d['zone'] == 'right' and is_loop(s):
            # LOOP DURATION, dragged freely (number of repetitions)
            new_dur = max(1.0, d['dur0'] + df)
            _lo, hi = self._track_bounds(d['i'], int(s.get('track', 0)),
                                         d['start0'], 0.0)
            if hi < 1e17:
                new_dur = min(new_dur, hi - d['start0'])
            s['duration'] = round(new_dur)
        elif d['zone'] == 'right' and d['ctrl']:
            # Tempo (old edge semantics, now on Cmd/Ctrl)
            new_dur = max(1.0, d['dur0'] + df)
            _lo, hi = self._track_bounds(d['i'], int(s.get('track', 0)),
                                         d['start0'], 0.0)
            new_dur = min(new_dur, hi - d['start0'])
            s['speed'] = round(d['speed0'] * d['dur0'] / max(new_dur, 1.0), 4)
        elif d['zone'] == 'right':
            # TRIM end: edge to the left = more cropping; growing is
            # clamped at the right neighbour
            to = max(0, round(d['to0'] - df * speed))
            _lo, hi = self._track_bounds(d['i'], int(s.get('track', 0)),
                                         d['start0'], 0.0)
            src_max = (hi - d['start0']) * speed
            win0 = d['dur0'] * speed + d['to0'] + d['ti0']
            # window width in source frames must not exceed src_max
            to = max(to, round(win0 - d['ti0'] - src_max)) if src_max < 1e17 \
                else to
            s['trim_out'] = max(0, to)
        elif d['zone'] == 'left' and d['alt']:
            s['blend_in'] = max(0, round(d['bi0'] + df))
        elif d['zone'] == 'left':
            # TRIM start: edge moves, content stays in place; growing is
            # clamped at the left neighbour
            ti = max(0, round(d['ti0'] + df * speed))
            lo, _hi = self._track_bounds(d['i'], int(s.get('track', 0)),
                                         d['start0'] + d['dur0'], 0.0)
            if lo > float('-inf'):
                ti_min = round(d['ti0'] + (lo - d['start0']) * speed)
                ti = max(ti, max(0, ti_min))
            s['trim_in'] = ti
            s['start'] = round(d['start0'] + (ti - d['ti0']) / speed)
        self.update()

    def mouseReleaseEvent(self, ev):
        if self._zoomdrag is not None and ev.button() == QtCore.Qt.LeftButton:
            self._zoomdrag = None
            self.setCursor(QtCore.Qt.ArrowCursor)
            return
        if self._pan is not None and ev.button() == QtCore.Qt.LeftButton:
            self._pan = None
            self.setCursor(QtCore.Qt.ArrowCursor)
            return
        if self._scrub and ev.button() == QtCore.Qt.LeftButton:
            self._scrub = False
            return
        if self._workdrag is not None and ev.button() == QtCore.Qt.LeftButton:
            a, b = self._workdrag
            self._workdrag = None
            if abs(b - a) < 1.0:
                self.work = None
            else:
                self.work = (int(round(min(a, b))), int(round(max(a, b))))
            self.update()
            return
        if self._rubber is not None and ev.button() == QtCore.Qt.LeftButton:
            r = self._rubber.normalized()
            self._rubber = None
            for j, o in enumerate(self.strips):
                if self.strip_rect(o).intersects(r):
                    self.sel_set.add(j)
            self.sel = next(iter(self.sel_set)) if self.sel_set else -1
            self.update()
            return
        if self._pan is not None and ev.button() == QtCore.Qt.MiddleButton:
            self._pan = None
            return
        if self._drag is not None:
            moved = self._drag['moved']
            self._drag = None
            if moved:
                self.stripsEdited.emit(True)
        self.update()

    def mouseDoubleClickEvent(self, ev):
        if _evpos(ev).y() <= RULER_H:
            self.fit_all()
            return
        # AE logic: double-click opens the source (tweak). Mute is on M.
        i, _z = self.hit(_evpos(ev))
        if i >= 0:
            self.sel = i
            self.tweakRequested.emit(i)
            self.update()

    def wheelEvent(self, ev):
        # 0.19 (tl_input): the wheel zooms, sideways pans the time
        ad = ev.angleDelta()
        act, v = TL.wheel(ad.x(), ad.y(), TL.mods_of(ev.modifiers(), QtCore))
        if act == 'zoom':
            self._zoom_about(self.x2f(_evpos(ev).x()), v)
        elif act == 'pan_time':
            self.off += (-v / 120.0) * (24.0 / self.px)
            self.update()

    def _selected(self):
        sel = sorted(j for j in self.sel_set if 0 <= j < len(self.strips))
        if not sel and 0 <= self.sel < len(self.strips):
            sel = [self.sel]
        return sel

    def _edges(self, only=None):
        out = set()
        for j, s in enumerate(self.strips):
            if only is not None and j not in only:
                continue
            f0, dur = strip_frames(s, self.io)
            out.update((float(f0), float(f0 + dur)))
        return sorted(out)

    def _goto(self, f):
        f = int(round(f))
        self.playhead = f
        self.io.set_modo_frame(f)
        self.update()

    def _nav_key(self, act):
        """0.19: the qk timelines' common keys (tl_input). True when handled."""
        ph = self.playhead if self.playhead is not None else self.x2f(self.width() / 2)
        if act == 'fit_all':
            self.fit_all()
        elif act == 'fit_selected':
            e = self._edges(set(self._selected()))
            if not e:
                self.fit_all()
                return True
            lo, hi = e[0], e[-1]
            pad = (hi - lo) * 0.06 + 1
            avail = max(self.width() - LABEL_W - 8, 40)
            self.px = max(1.5, min(120.0, avail / max(hi - lo + 2 * pad, 1)))
            self.off = lo - pad
        elif act in ('zoom_in', 'zoom_out'):
            self._zoom_about(ph, TL.ZOOM_STEP if act == 'zoom_in' else 1 / TL.ZOOM_STEP)
        elif act in ('frame_prev', 'frame_next'):
            if self.playhead is not None:
                self._goto(self.playhead + (1 if act == 'frame_next' else -1))
        elif act in ('event_prev', 'event_next'):
            f = TL.step_event(self._edges(), ph, 1 if act == 'event_next' else -1, eps=0.5)
            if f is not None:
                self._goto(f)
        elif act in ('event_first', 'event_last'):
            e = self._edges()
            if e:
                self._goto(e[0] if act == 'event_first' else e[-1])
        elif act in ('range_first', 'range_last'):
            lo, hi = self._content_range()
            self._goto(lo if act == 'range_first' else hi)
        elif act == 'play':
            try:
                lx.eval('anim.play')
            except Exception:
                pass
        elif act == 'select_all':
            self.sel_set = set(range(len(self.strips)))
            self.sel = 0 if self.strips else -1
        elif act == 'select_none':
            self.sel_set.clear()
            self.sel = -1
        elif act == 'split':
            if self._can_split(self.sel):
                self._split(self.sel)
            return True
        else:
            return False          # delete, mute, duplicate: below
        self.update()
        return True

    def _zoom_about(self, frame, factor):
        """Zoom about a frame position (the anchor stays in place)."""
        anchor_x = self.f2x(frame)
        self.px = max(1.5, min(120.0, self.px * factor))
        self.off = frame - (anchor_x - LABEL_W) / self.px
        self.update()

    def _content_range(self):
        if not self.strips:
            return 0.0, 30.0
        lo = min(float(s.get('start', 0)) for s in self.strips)
        hi = max(strip_frames(s, self.io)[0] + strip_frames(s, self.io)[1]
                 for s in self.strips)
        return lo, max(hi, lo + 1)

    def fit_all(self):
        lo, hi = self._content_range()
        pad = (hi - lo) * 0.06 + 1
        lo -= pad
        hi += pad
        avail = max(self.width() - LABEL_W - 8, 40)
        self.px = max(1.5, min(120.0, avail / max(hi - lo, 1)))
        self.off = lo
        self.update()

    def keyPressEvent(self, ev):
        k = ev.key()
        act = TL.key(TL.key_name(k, QtCore), TL.mods_of(ev.modifiers(), QtCore))
        if act and self._nav_key(act):
            return
        if k in (QtCore.Qt.Key_Plus, QtCore.Qt.Key_Equal, QtCore.Qt.Key_Period):
            self._zoom_about(self.playhead if self.playhead is not None
                             else self.x2f(self.width() / 2), 1.25)
            return
        if k in (QtCore.Qt.Key_Minus, QtCore.Qt.Key_Comma):
            self._zoom_about(self.playhead if self.playhead is not None
                             else self.x2f(self.width() / 2), 1 / 1.25)
            return
        if k == QtCore.Qt.Key_F:
            self.fit_all()
            return
        if k in (QtCore.Qt.Key_Left, QtCore.Qt.Key_Right) \
                and self.playhead is not None:
            step = 1
            f = self.playhead + (step if k == QtCore.Qt.Key_Right else -step)
            self.playhead = f
            self.io.set_modo_frame(f)
            self.update()
            return
        if k in (QtCore.Qt.Key_Home, QtCore.Qt.Key_End):
            lo, hi = self._content_range()
            f = lo if k == QtCore.Qt.Key_Home else hi
            self.playhead = round(f)
            self.io.set_modo_frame(round(f))
            self.update()
            return
        selected = sorted(j for j in self.sel_set
                          if 0 <= j < len(self.strips))
        if not selected and 0 <= self.sel < len(self.strips):
            selected = [self.sel]
        if ev.key() == QtCore.Qt.Key_R and _shift(ev.modifiers()) and selected:   # 0.19: Shift+R
            for j in selected:
                self.strips[j]['reverse'] = \
                    not self.strips[j].get('reverse', False)
            self.stripsEdited.emit(True)
            self.update()
        elif False:   # 0.19: split moved to Cmd+Shift+D (tl_input); S is free
            self._split(self.sel)
        elif ev.key() == QtCore.Qt.Key_M and selected:
            target = not all(self.strips[j].get('mute') for j in selected)
            for j in selected:
                self.strips[j]['mute'] = target
            self.stripsEdited.emit(True)
            self.update()
        elif ev.key() in (QtCore.Qt.Key_Delete, QtCore.Qt.Key_Backspace) \
                and selected:
            for j in reversed(selected):
                del self.strips[j]
            self.sel = -1
            self.sel_set.clear()
            self.stripsEdited.emit(True)
            self.update()
        elif ev.key() == QtCore.Qt.Key_A and _cmd(ev.modifiers()):
            self.sel_set = set(range(len(self.strips)))
            self.sel = 0 if self.strips else -1
            self.update()
        else:
            super().keyPressEvent(ev)

    def _mask_dialog(self, i):
        try:
            self._mask_dialog_impl(i)
        except Exception:
            _log('Mask-Dialog:\n' + traceback.format_exc())

    def _mask_dialog_impl(self, i):
        s = self.strips[i]
        groups = self.io.channel_groups(self.actor_name)
        if not groups:
            _log('Channel Mask: no channels found (actor %r)'
                 % self.actor_name)
            return
        cur = set(s.get('channels') or [])

        dlg = QtWidgets.QDialog(self)
        dlg.setWindowTitle('Channel Mask \u2014 %s' % s.get('action', ''))
        dlg.resize(320, 440)
        lay = QtWidgets.QVBoxLayout(dlg)
        info = QtWidgets.QLabel('Which channels should this strip drive?\n'
                                'Nothing checked = ALL (no mask).')
        info.setStyleSheet('color:#9a9a9a; font-size:11px;')
        lay.addWidget(info)

        tree = QtWidgets.QTreeWidget()
        tree.setHeaderHidden(True)
        lay.addWidget(tree, 1)

        def pat_matches(pats, addr):
            import fnmatch
            return any(fnmatch.fnmatch(addr, p) for p in pats)

        item_nodes = []
        for owner, chans in groups:
            node = QtWidgets.QTreeWidgetItem(tree, [owner])
            node.setFlags(node.flags() | QtCore.Qt.ItemIsUserCheckable
                          | QtCore.Qt.ItemIsAutoTristate)
            node.setExpanded(True)
            for ch in chans:
                leaf = QtWidgets.QTreeWidgetItem(node, [ch])
                leaf.setFlags(leaf.flags() | QtCore.Qt.ItemIsUserCheckable)
                addr = '%s.%s' % (owner, ch)
                on = (not cur) or pat_matches(cur, addr)
                leaf.setCheckState(0, QtCore.Qt.Checked if on
                                   else QtCore.Qt.Unchecked)
                leaf.setData(0, QtCore.Qt.UserRole, (owner, ch))
            item_nodes.append(node)

        btns = QtWidgets.QDialogButtonBox(
            QtWidgets.QDialogButtonBox.Ok | QtWidgets.QDialogButtonBox.Cancel)
        row = QtWidgets.QHBoxLayout()
        b_all = QtWidgets.QPushButton('All')
        b_none = QtWidgets.QPushButton('None')
        def _set_all(state):
            for n in item_nodes:
                for k in range(n.childCount()):
                    n.child(k).setCheckState(0, state)
        b_all.clicked.connect(lambda: _set_all(QtCore.Qt.Checked))
        b_none.clicked.connect(lambda: _set_all(QtCore.Qt.Unchecked))
        row.addWidget(b_all)
        row.addWidget(b_none)
        row.addStretch(1)
        lay.addLayout(row)
        lay.addWidget(btns)
        btns.accepted.connect(dlg.accept)
        btns.rejected.connect(dlg.reject)

        if _exec(dlg) != QtWidgets.QDialog.Accepted:
            return

        # Collect the result; if ALL are checked -> no mask
        checked, total = [], 0
        for n in item_nodes:
            for k in range(n.childCount()):
                leaf = n.child(k)
                total += 1
                if leaf.checkState(0) == QtCore.Qt.Checked:
                    owner, ch = leaf.data(0, QtCore.Qt.UserRole)
                    checked.append('%s.%s' % (owner, ch))
        if not checked or len(checked) == total:
            s.pop('channels', None)
        else:
            # Compact: collapse complete items into 'Owner.*'
            pats, covered = [], set()
            for owner, chans in groups:
                addrs = ['%s.%s' % (owner, c) for c in chans]
                if all(a in checked for a in addrs):
                    pats.append('%s.*' % owner)
                    covered.update(addrs)
            for a in checked:
                if a not in covered:
                    pats.append(a)
            s['channels'] = pats
        self.stripsEdited.emit(True)
        self.update()

    def _weight_ramp_dialog(self, i):
        s = self.strips[i]
        f0, dur = strip_frames(s, self.io)
        cur = s.get('weight_curve')
        default = '%d:%.2f, %d:%.2f' % (int(f0), 0.0, int(f0 + dur), 1.0)
        if cur:
            default = ', '.join('%g:%g' % (f, w) for f, w in cur)
        try:
            txt, ok = QtWidgets.QInputDialog.getText(
                self, 'Weight Ramp',
                'Breakpoints "frame:weight", comma-separated\n'
                '(e.g. %d:0, %d:1) -- empty = static weight:'
                % (int(f0), int(f0 + dur)), text=default)
        except Exception:
            return
        if not ok:
            return
        pts = []
        for tok in txt.split(','):
            tok = tok.strip()
            if not tok:
                continue
            try:
                fr, wv = tok.split(':')
                pts.append([float(fr), max(0.0, min(1.0, float(wv)))])
            except Exception:
                pass
        if pts:
            s['weight_curve'] = pts
        else:
            s.pop('weight_curve', None)
        self.stripsEdited.emit(True)
        self.update()

    def _can_split(self, i):
        if not (0 <= i < len(self.strips)) or self.playhead is None:
            return False
        s = self.strips[i]
        f0, dur = strip_frames(s, self.io)
        return E.can_split(s, self.playhead, f0, dur)

    def _split(self, i):
        """Split the strip at the playhead (math in qknla.edit, lossless
        for forward and reversed strips)."""
        s = self.strips[i]
        f0, dur = strip_frames(s, self.io)
        right = E.split_strip(s, self.playhead, f0, dur)
        self.strips.insert(i + 1, right)
        self.sel = i + 1
        self.sel_set = {i + 1}
        self.stripsEdited.emit(True)
        self.update()

    def contextMenuEvent(self, ev):
        i, _z = self.hit(QtCore.QPointF(ev.pos()))
        if i < 0:
            return
        self.sel = i
        s = self.strips[i]
        m = QtWidgets.QMenu(self)

        a_mute = m.addAction('Mute')
        a_mute.setCheckable(True)
        a_mute.setChecked(bool(s.get('mute', False)))

        mm = m.addMenu('Mode')
        for mo in MODES:
            a = mm.addAction(mo)
            a.setCheckable(True)
            a.setChecked(str(s.get('mode', 'replace')).lower() == mo)
            a.setData(('mode', mo))
        mx = m.addMenu('Extrapolation')
        for xt in XTRAPS:
            a = mx.addAction(xt)
            a.setCheckable(True)
            a.setChecked(str(s.get('extrapolation', 'none')).lower() == xt)
            a.setData(('extrapolation', xt))
        mw = m.addMenu('Weight')
        for wv in WEIGHTS:
            a = mw.addAction('%g' % wv)
            a.setCheckable(True)
            a.setChecked(abs(float(s.get('weight', 1.0)) - wv) < 1e-6)
            a.setData(('weight', wv))
        a_rev = m.addAction('Reverse')
        a_rev.setCheckable(True)
        a_rev.setChecked(bool(s.get('reverse', False)))
        a_wramp = m.addAction('Weight Ramp\u2026')
        a_wdrv = m.addAction('Weight Channel (Rig)\u2026')
        a_sdrv = m.addAction('Speed Channel (Rig)\u2026')
        a_color = m.addAction('Color\u2026')
        a_mask = m.addAction('Channel Mask\u2026')
        m.addSeparator()
        a_split = m.addAction('Split at Playhead')
        a_split.setEnabled(self._can_split(i))
        a_del = m.addAction('Delete')

        chosen = _exec(m, ev.globalPos())
        if chosen is None:
            return
        targets = sorted(j for j in (self.sel_set or {i})
                         if 0 <= j < len(self.strips))
        if i not in targets:
            targets = [i]
        if chosen is a_rev:
            for j in targets:
                self.strips[j]['reverse'] = \
                    not self.strips[j].get('reverse', False)
            self.stripsEdited.emit(True); self.update(); return
        if chosen is a_wramp:
            self._weight_ramp_dialog(i); return
        if chosen is a_sdrv:
            cur = s.get('speed_channel', '')
            try:
                txt, ok = QtWidgets.QInputDialog.getText(
                    self, 'Speed Channel (Rig)',
                    'Driving tempo factor as "Item:channel"\n'
                    '(1.0 = nominal; it is INTEGRATED over time --\n'
                    'may be keyed/rigged). Empty = static tempo:',
                    text=cur)
            except Exception:
                return
            if not ok:
                return
            if txt.strip():
                s['speed_channel'] = txt.strip()
            else:
                s.pop('speed_channel', None)
            self.stripsEdited.emit(True)
            self.update()
            return
        if chosen is a_wdrv:
            cur = s.get('weight_channel', '')
            try:
                txt, ok = QtWidgets.QInputDialog.getText(
                    self, 'Weight Channel (Rig)',
                    'Driving channel as "Item:channel"\n'
                    '(e.g. NLA_Ctrl:blendA -- a user channel on a locator;\n'
                    'may be keyed, rigged or driven by an expression).\n'
                    'Empty = static weight:', text=cur)
            except Exception:
                return
            if not ok:
                return
            if txt.strip():
                s['weight_channel'] = txt.strip()
            else:
                s.pop('weight_channel', None)
            self.stripsEdited.emit(True)
            self.update()
            return
        if chosen is a_color:
            try:
                init = QtGui.QColor(s.get('color', '#4f7ca6'))
                c = QtWidgets.QColorDialog.getColor(init, self, 'Strip Color')
            except Exception:
                return
            if c.isValid():
                for j in targets:
                    self.strips[j]['color'] = c.name()
                self.stripsEdited.emit(True); self.update()
            return
        if chosen is a_mask:
            self._mask_dialog(i)
            return
        if chosen is a_split:
            self._split(i)
            return
        if chosen is a_mute:
            target = not all(self.strips[j].get('mute') for j in targets)
            for j in targets:
                self.strips[j]['mute'] = target
        elif chosen is a_del:
            for j in reversed(targets):
                del self.strips[j]
            self.sel = -1
            self.sel_set.clear()
        elif chosen.data():
            k, v = chosen.data()
            for j in targets:
                sj = self.strips[j]
                sj[k] = v
                if k == 'extrapolation':
                    if v in ('loop', 'loop_offset') and 'duration' not in sj:
                        sj['duration'] = round(clip_window_frames(sj, self.io))
                    elif v not in ('loop', 'loop_offset'):
                        sj.pop('duration', None)
        self.stripsEdited.emit(True)
        self.update()


# ----------------------------------------------------------------------
# Main widget
# ----------------------------------------------------------------------

class TimelineWidget(QtWidgets.QWidget):

    def __init__(self, parent=None):
        super().__init__(parent)
        self.io = SceneIO()
        self._build()
        self.refresh(full=True)

        self._timer = QtCore.QTimer(self)
        self._timer.setInterval(400)
        self._timer.timeout.connect(self._tick)
        self._timer.start()
        self._tickcount = 0
        self._known_actors = None

    # ---------- UI ----------
    def _build(self):
        v = QtWidgets.QVBoxLayout(self)
        v.setContentsMargins(6, 6, 6, 6)
        v.setSpacing(4)

        top = QtWidgets.QHBoxLayout()
        top.setSpacing(6)
        self.cbActor = QtWidgets.QComboBox()
        self.cbActor.currentTextChanged.connect(self._actor_changed)
        self.edTarget = QtWidgets.QLineEdit('NLA_Result')
        self.edTarget.setFixedWidth(130)
        self.btnAdd = QtWidgets.QToolButton()
        self.btnAdd.setText('+ Strip')
        self.btnAdd.setPopupMode(QtWidgets.QToolButton.InstantPopup)
        self.btnCompile = QtWidgets.QPushButton('Compile')
        self.btnCompile.clicked.connect(lambda: self._compile(force=True))
        self.chkAuto = QtWidgets.QCheckBox('Auto')
        self.chkAuto.setChecked(True)
        self.chkAuto.setToolTip('Compile automatically after every edit')
        btnHelp = QtWidgets.QToolButton()
        btnHelp.setText('?')
        btnHelp.setToolTip('All shortcuts')
        btnHelp.clicked.connect(self._show_help)
        btnFit = QtWidgets.QToolButton()
        btnFit.setText('Fit')
        btnFit.setToolTip('Fit all (F key)')
        btnFit.clicked.connect(lambda: self.canvas.fit_all())
        btnRefresh = QtWidgets.QToolButton()
        btnRefresh.setText('\u21bb')
        btnRefresh.setToolTip('Re-read the scene')
        btnRefresh.clicked.connect(lambda: self.refresh(full=True))

        top.addWidget(QtWidgets.QLabel('Actor'))
        top.addWidget(self.cbActor, 1)
        top.addWidget(QtWidgets.QLabel('Target'))
        top.addWidget(self.edTarget)
        top.addWidget(self.btnAdd)
        top.addWidget(self.btnCompile)
        btnSeq = QtWidgets.QToolButton()
        btnSeq.setText('Seq')
        btnSeq.setToolTip('Lay strips out in sequence with overlap crossfades')
        btnSeq.clicked.connect(self._sequence)
        top.addWidget(btnSeq)
        top.addWidget(self.chkAuto)
        top.addWidget(btnFit)
        top.addWidget(btnHelp)
        top.addWidget(btnRefresh)
        v.addLayout(top)

        self.banner = QtWidgets.QWidget()
        bl = QtWidgets.QHBoxLayout(self.banner)
        bl.setContentsMargins(8, 3, 8, 3)
        self.bannerLabel = QtWidgets.QLabel('')
        self.bannerLabel.setStyleSheet('color:#1e1e1e; font-weight:bold;')
        btnDone = QtWidgets.QPushButton('Done')
        btnDone.setFixedWidth(70)
        btnDone.clicked.connect(self._tweak_done)
        bl.addWidget(self.bannerLabel, 1)
        bl.addWidget(btnDone)
        self.banner.setStyleSheet('background:#e8a33d; border-radius:3px;')
        self.banner.hide()
        v.addWidget(self.banner)

        self.canvas = TimelineCanvas(self.io)
        self.canvas.stripsEdited.connect(self._edited)
        self.canvas.tweakRequested.connect(self._tweak_start)
        v.addWidget(self.canvas, 1)

        self.status = QtWidgets.QLabel('')
        self.status.setStyleSheet('color:#9a9a9a; font-size:11px;')
        v.addWidget(self.status)

        hint = QtWidgets.QLabel(
            'Drag: move \u00b7 Shift/marquee: select \u00b7 '
            'Right-click: menu \u00b7 ? = all shortcuts')
        hint.setStyleSheet('color:#6f6f6f; font-size:10px;')
        v.addWidget(hint)

    # ---------- Data ----------
    def refresh(self, full=False):
        actor = self.cbActor.currentText()
        if full:
            self.io.refresh_fps()
            names = self.io.actors()
            self.cbActor.blockSignals(True)
            self.cbActor.clear()
            self.cbActor.addItems(names)
            if actor in names:
                self.cbActor.setCurrentText(actor)
            self.cbActor.blockSignals(False)
            actor = self.cbActor.currentText()
        self.canvas.actor_name = actor or ''
        self.io.actor_name = actor or ''
        if actor:
            self.io.refresh_extents(actor)
            self.canvas.strips = self.io.load_strips(actor)
            self._rebuild_add_menu(actor)
        self.canvas.update()
        self._update_banner()
        self._set_status('ready \u00b7 %d strip(s)' % len(self.canvas.strips))

    def _rebuild_add_menu(self, actor):
        menu = QtWidgets.QMenu(self.btnAdd)
        target = self.edTarget.text().strip()
        for name in self.io.actions(actor):
            if name == target:
                continue
            act = menu.addAction(name)
            act.triggered.connect(
                lambda _=False, n=name: self._add_strip(n))
        self.btnAdd.setMenu(menu)

    def _actor_changed(self, _txt):
        self.refresh(full=False)

    def _add_strip(self, action_name):
        # Fetch this action's extents right away -> the strip gets its
        # correct length immediately instead of 1 frame until the next refresh.
        self.io.ensure_action_meta(self.cbActor.currentText(), action_name)
        used = set()
        ph = self.canvas.playhead or 0
        for s in self.canvas.strips:
            f0, dur = strip_frames(s, self.io)
            if f0 <= ph <= f0 + dur:
                used.add(int(s.get('track', 0)))
        track = 0
        while track in used:
            track += 1
        self.canvas.strips.append({
            'action': action_name, 'track': track,
            'start': int(self.canvas.playhead or 0),
            'speed': 1.0, 'weight': 1.0,
            'blend_in': 0, 'blend_out': 0,
            'mode': 'replace', 'extrapolation': 'none', 'mute': False,
        })
        self.canvas.sel = len(self.canvas.strips) - 1
        self.canvas.sel_set = {self.canvas.sel}
        self._edited(True)
        self.canvas.update()

    # ---------- Commands (writes only via lx.eval) ----------
    def _edited(self, final):
        if not final:
            return
        self._store()
        if self.chkAuto.isChecked():
            self._compile(force=False)

    def _strips_json(self):
        return json.dumps(self.canvas.strips)

    def _store(self):
        actor = self.cbActor.currentText()
        if not actor:
            return
        try:
            lx.eval('qknla.storeStrips actor:{%s} strips:{%s}'
                    % (actor, _b64(self._strips_json())))
        except Exception:
            _log(traceback.format_exc())
            self._set_status('Storing failed -- see Event Log', True)

    def _compile(self, force):
        actor = self.cbActor.currentText()
        target = self.edTarget.text().strip()
        if not actor or not target:
            self._set_status('Actor/target missing', True)
            return
        if not self.canvas.strips:
            self._set_status('no strips', True)
            return
        try:
            extra = ''
            if self.canvas.work is not None:
                extra = ' f0:{%d} f1:{%d}' % self.canvas.work
            lx.eval('qknla.compile actor:{%s} target:{%s} strips:{%s}%s'
                    % (actor, target, _b64(self._strips_json()), extra))
        except Exception:
            _log(traceback.format_exc())
            self._set_status('Compile call failed -- see Event Log', True)
            return
        try:
            from qknla import bridge
            res = bridge.LAST_RESULT
            if bridge.LAST_OK and res:
                self._set_status(
                    'OK \u00b7 %d channels / %d keys \u00b7 route %s \u00b7 '
                    'frames %d..%d' % (res['channels'], res['keys'],
                                      res['route'], res['frames'][0],
                                      res['frames'][1]))
            else:
                self._set_status('Compile failed -- see Event Log', True)
        except Exception:
            self._set_status('Status unknown -- see Event Log', True)

    def _show_help(self):
        text = (
            'NAVIGATION (as in every qk timeline, like Modo\'s Graph Editor)\n'
            '  Wheel / Cmd+Opt+drag Zoom (anchored under the mouse)\n'
            '  Opt+Shift+drag / MMB Pan;  sideways wheel: pan\n'
            '  + / -               Zoom at the playhead\n'
            '  A or F / Shift+A    Fit all / fit selection (also double-click ruler)\n'
            '  Click/drag ruler    Set time / scrub\n'
            '  Alt+drag ruler      Work area (Alt+click removes it)\n'
            '  , .  Shift+\u2190 \u2192   One frame\n'
            '  \u2190 \u2192  \u2193 \u2191        Previous / next strip edge, first / last\n'
            '  Shift+\u2191 \u2193  Home/End  Start / end;  Space play\n\n'
            'SELECTION\n'
            '  Click / Shift       Select / extend\n'
            '  Drag a marquee      Multi-select   Cmd+A: all\n\n'
            'STRIPS\n'
            '  Drag                Move (Shift or Cmd: no snapping)\n'
            '  Edge                Trim -- loop modes: duration\n'
            '  Cmd+edge            Tempo\n'
            '  Alt+edge/Alt+drag   Blend / slip\n'
            '  Double-click        Edit source (tweak)\n'
            '  M / Shift+R / Del   Mute / reverse / delete\n'
            '  Cmd+Shift+D         Split at the playhead\n'
            '  M button (left)     Mute whole track\n\n'
            'The work area limits the compile to f0..f1.')
        try:
            QtWidgets.QMessageBox.information(self, 'qkNLA Timeline', text)
        except Exception:
            _log(text)

    def _sequence(self):
        strips = self.canvas.strips
        if len(strips) < 2:
            self._set_status('Sequence needs at least 2 strips', True)
            return
        ov, ok = 10, True
        try:
            ov, ok = QtWidgets.QInputDialog.getInt(
                self, 'Sequence', 'Overlap (Frames):', 10, 0, 9999)
        except Exception:
            pass
        if not ok:
            return
        pool = sorted(j for j in self.canvas.sel_set
                      if 0 <= j < len(strips))
        if len(pool) < 2:
            pool = list(range(len(strips)))
        order = sorted(pool, key=lambda i: float(strips[i].get('start', 0)))
        prev_end = None
        for n, i in enumerate(order):
            s = strips[i]
            f0, dur = strip_frames(s, self.io)
            if n == 0:
                s['start'] = round(f0)
            else:
                s['start'] = round(prev_end - ov)
                s['blend_in'] = int(ov)
            s['track'] = n % 2
            prev_end = s['start'] + dur
        self._edited(True)
        self.canvas.update()
        self._set_status('Sequence: %d strips, %d frames overlap'
                         % (len(order), ov))

    def _tweak_start(self, i):
        actor = self.cbActor.currentText()
        if not actor or not (0 <= i < len(self.canvas.strips)):
            return
        name = self.canvas.strips[i].get('action', '')
        try:
            lx.eval('qknla.tweak actor:{%s} action:{%s}' % (actor, name))
        except Exception:
            _log(traceback.format_exc())
            self._set_status('Tweak failed -- see Event Log', True)
            return
        self._update_banner()
        self._set_status('Tweak: "%s" -- edit it in Modo, then press Done' % name)

    def _tweak_done(self):
        actor = self.cbActor.currentText()
        target = self.edTarget.text().strip()
        if not actor:
            return
        try:
            lx.eval('qknla.tweakDone actor:{%s} target:{%s}' % (actor, target))
        except Exception:
            _log(traceback.format_exc())
            self._set_status('tweakDone failed -- see Event Log', True)
            return
        self._update_banner()
        self.refresh(full=False)
        self._set_status('Tweak finished -- recompiled')

    def _update_banner(self):
        st = self.io.tweak_state(self.cbActor.currentText())
        if st:
            self.bannerLabel.setText('EDITING: %s  \u2014 source action is '
                                     'active; NLA result paused'
                                     % st.get('action', '?'))
            self.banner.show()
        else:
            self.banner.hide()

    def _set_status(self, text, err=False):
        self.status.setText(text)
        self.status.setStyleSheet(
            'color:%s; font-size:11px;' % ('#d9822b' if err else '#9a9a9a'))

    # ---------- Playhead ----------
    def _tick(self):
        if not self.canvas._scrub:
            f = self.io.modo_frame()
            if f is not None and f != self.canvas.playhead:
                self.canvas.playhead = f
                self.canvas.update()
        # Scene-change detection: compare the actor list every ~2 s, so
        # the refresh button is a fallback rather than a requirement.
        self._tickcount += 1
        if self._tickcount % 5 == 0:
            self._update_banner()
            names = self.io.actors()
            if names != self._known_actors:
                self._known_actors = names
                self.refresh(full=True)
                return
            # Undo sync: if the stored tag differs from our state (e.g.
            # after a Modo undo), reload the strips -- otherwise the next
            # drag would overwrite the undone state.
            actor = self.cbActor.currentText()
            if actor and self.canvas._drag is None \
                    and self.canvas._rubber is None:
                stored = self.io.load_strips(actor)
                if stored != self.canvas.strips:
                    self.canvas.strips = stored
                    self.canvas.sel = -1
                    self.canvas.sel_set.clear()
                    self.canvas.update()
                    self._set_status('changed externally (undo?) -- reloaded')
