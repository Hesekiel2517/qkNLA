# -*- coding: utf-8 -*-
"""
Headless UI smoke test for the timeline canvas -- runs without Modo, with
either PySide6 (Modo 17) or PySide2 (Modo 16):

    QT_QPA_PLATFORM=offscreen python tests/test_ui_headless.py

Sends synthetic mouse/wheel/key events and checks that drags, zoom, split
and the context menu work with the installed Qt binding.
"""
import os
import sys
import types

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, '..'))

lx = types.ModuleType('lx')
lx.out = lambda *a: None
lx.eval = lambda *a: None
sys.modules['lx'] = lx

from qknla import timeline as T          # noqa: E402

QtCore, QtGui, QtWidgets = T.QtCore, T.QtGui, T.QtWidgets
BINDING = QtCore.__name__.split('.')[0]
FAILS = []


def check(name, cond, detail=''):
    print('%-4s %s %s' % ('ok' if cond else 'FAIL', name, detail))
    if not cond:
        FAILS.append(name)


class FakeIO(T.SceneIO):
    """SceneIO without a scene: two 2-second actions."""
    def __init__(self):
        T.SceneIO.__init__(self)
        self.extents = {'A': (0.0, 2.0), 'B': (0.0, 2.0)}
        self.keytimes = {'A': [0.0, 1.0, 2.0], 'B': [0.0, 2.0]}
        self.frame = 0

    def ensure_action_meta(self, actor, action):
        self.extents.setdefault(action, (0.0, 2.0))

    def modo_frame(self):
        return self.frame

    def set_modo_frame(self, f):
        self.frame = f

    def channel_groups(self, actor):
        return [('Position (Body)', ['pos.X', 'pos.Y'])]


app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
cv = T.TimelineCanvas(FakeIO())
cv.resize(1200, 200)
cv.strips = [{'action': 'A', 'track': 0, 'start': 0},
             {'action': 'B', 'track': 1, 'start': 80}]
cv.playhead = 30
cv.show()
app.processEvents()
NB = QtCore.Qt.NoButton
LB = QtCore.Qt.LeftButton
NM = QtCore.Qt.NoModifier


def mouse(kind, x, y, button=LB, buttons=LB, mods=NM):
    p = QtCore.QPointF(x, y)
    ev = QtGui.QMouseEvent(kind, p, cv.mapToGlobal(p.toPoint()), button,
                           buttons, mods)
    QtWidgets.QApplication.sendEvent(cv, ev)


def strip_center(i):
    f0, dur = T.strip_frames(cv.strips[i], cv.io)
    tr = cv.strips[i]['track']
    return cv.f2x(f0 + dur / 2.0), T.RULER_H + tr * T.TRACK_H + T.TRACK_H / 2.0


errors = []
_hook = sys.excepthook
sys.excepthook = lambda *a: errors.append(a)

# paint
cv.repaint()
app.processEvents()
check('paint', not errors)

# drag strip A by 10 frames
x, y = strip_center(0)
mouse(QtCore.QEvent.MouseButtonPress, x, y)
mouse(QtCore.QEvent.MouseMove, x + 10 * cv.px, y, NB, LB)
mouse(QtCore.QEvent.MouseButtonRelease, x + 10 * cv.px, y, LB, NB)
check('drag moves strip', cv.strips[0]['start'] == 10 and not errors,
      '(start=%r)' % cv.strips[0]['start'])

# ruler click sets time
mouse(QtCore.QEvent.MouseButtonPress, cv.f2x(42), 8)
mouse(QtCore.QEvent.MouseButtonRelease, cv.f2x(42), 8, LB, NB)
check('ruler click sets Modo time', cv.io.frame == 42, '(frame=%r)' % cv.io.frame)

# 0.19: the plain wheel zooms (qk timelines, as in Modo's Graph Editor)
px0 = cv.px
p = QtCore.QPointF(400, 100)
wev = QtGui.QWheelEvent(p, cv.mapToGlobal(p.toPoint()), QtCore.QPoint(0, 0),
                        QtCore.QPoint(0, 120), NB, NM,
                        QtCore.Qt.NoScrollPhase, False)
QtWidgets.QApplication.sendEvent(cv, wev)
check('wheel zooms in', cv.px > px0 and not errors, '(px %.1f -> %.1f)' % (px0, cv.px))

# 0.19: Opt+Shift+drag pans
off0 = cv.off
AS = QtCore.Qt.AltModifier | QtCore.Qt.ShiftModifier
mouse(QtCore.QEvent.MouseButtonPress, 600, 100, LB, LB, AS)
mouse(QtCore.QEvent.MouseMove, 500, 100, NB, LB, AS)
mouse(QtCore.QEvent.MouseButtonRelease, 500, 100, LB, NB, AS)
check('Opt+Shift+drag pans', cv.off > off0 and not errors, '(off %.1f -> %.1f)' % (off0, cv.off))

# 0.19: Cmd+Opt+drag zooms
px0 = cv.px
CA = QtCore.Qt.AltModifier | QtCore.Qt.ControlModifier
mouse(QtCore.QEvent.MouseButtonPress, 500, 100, LB, LB, CA)
mouse(QtCore.QEvent.MouseMove, 600, 100, NB, LB, CA)
mouse(QtCore.QEvent.MouseButtonRelease, 600, 100, LB, NB, CA)
check('Cmd+Opt+drag zooms', cv.px > px0 and not errors, '(px %.1f -> %.1f)' % (px0, cv.px))

# 0.19: '.' steps one frame (it zoomed before)
cv.playhead = 30
QtWidgets.QApplication.sendEvent(cv, QtGui.QKeyEvent(QtCore.QEvent.KeyPress, QtCore.Qt.Key_Period, NM, '.'))
check('. steps a frame', cv.playhead == 31 and cv.io.frame == 31, '(playhead=%r)' % cv.playhead)

# split with S at the playhead
cv.playhead = 30
cv.sel, cv.sel_set = 0, {0}
n0 = len(cv.strips)
kev = QtGui.QKeyEvent(QtCore.QEvent.KeyPress, QtCore.Qt.Key_S, NM, 's')
QtWidgets.QApplication.sendEvent(cv, kev)
check('S no longer splits (0.19)', len(cv.strips) == n0, '(%d strips)' % len(cv.strips))
CS = QtCore.Qt.ControlModifier | QtCore.Qt.ShiftModifier
kev = QtGui.QKeyEvent(QtCore.QEvent.KeyPress, QtCore.Qt.Key_D, CS, 'D')
QtWidgets.QApplication.sendEvent(cv, kev)
check('Cmd+Shift+D splits strip', len(cv.strips) == n0 + 1 and not errors,
      '(%d -> %d strips)' % (n0, len(cv.strips)))

# 0.19: Shift+R reverses, R alone does nothing
cv.sel, cv.sel_set = 0, {0}
r0 = bool(cv.strips[0].get('reverse'))
QtWidgets.QApplication.sendEvent(cv, QtGui.QKeyEvent(QtCore.QEvent.KeyPress, QtCore.Qt.Key_R, NM, 'r'))
check('R alone does nothing', bool(cv.strips[0].get('reverse')) == r0)
QtWidgets.QApplication.sendEvent(cv, QtGui.QKeyEvent(QtCore.QEvent.KeyPress, QtCore.Qt.Key_R, QtCore.Qt.ShiftModifier, 'R'))
check('Shift+R reverses', bool(cv.strips[0].get('reverse')) != r0)

# context menu: the real exec()/exec_() runs; a timer closes the popup
shown = []


def _close_popup():
    w = QtWidgets.QApplication.activePopupWidget()
    if w is not None:
        shown.append(type(w).__name__)
        w.close()


QtCore.QTimer.singleShot(300, _close_popup)
x, y = strip_center(0)
p = QtCore.QPoint(int(x), int(y))
cev = QtGui.QContextMenuEvent(QtGui.QContextMenuEvent.Mouse, p,
                              cv.mapToGlobal(p))
QtWidgets.QApplication.sendEvent(cv, cev)
name = 'exec' if hasattr(QtWidgets.QMenu, 'exec') else 'exec_'
check('context menu opens and closes via %s()' % name, shown == ['QMenu'] and not errors)

sys.excepthook = _hook
for e in errors:
    import traceback
    traceback.print_exception(*e)
print()
print('[%s %s, Qt %s] %s' % (BINDING, getattr(sys.modules[BINDING], '__version__', '?'),
                             QtCore.qVersion(),
                             '%d FAIL(s)' % len(FAILS) if FAILS else 'all UI tests passed'))
sys.exit(1 if FAILS else 0)
