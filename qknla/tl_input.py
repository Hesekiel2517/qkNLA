# SPDX-License-Identifier: MIT
# Copyright (c) 2026 Leonard Billeke -- qkTimeline
"""qkTimeline input -- one set of mouse and key mechanics for every timeline
of the qk kits (qkCamera Kit Shot Timeline, qkNLA, qkLiveBridge compositor,
qkCut). Pure Python: no Qt, no lx. Every view asks this module first and only
then does its own things.

Navigation as in Modo's Graph / Gradient Editor:
    wheel                      zoom around the mouse
    Cmd+Opt+drag (Ctrl+Alt)    zoom (horizontal drag)
    Opt+Shift+drag, middle     pan time and rows
    sideways wheel             pan time only
    wheel over the row headers scroll rows
    + / -                      zoom around the playhead
    A (F)  /  Shift+A          fit all / fit selection
Time, as Modo's Animate keys (only while the view has the focus):
    , .  Shift+Left/Right      one frame
    Left / Right               previous / next event (key, cut, edge, marker)
    Down / Up                  first / last event
    Shift+Up / Shift+Down      first / last frame of the range
    Space                      play / stop
Selection and edits:
    Shift+click  add/remove    Cmd+A all    Esc none
    Alt+drag body  slip        Shift while dragging  no snapping
    Del  delete   M  mute   Cmd+D  duplicate   Cmd+Shift+D  split at playhead

macOS: the physical Control key never reaches views embedded in Modo
(qkNLA TECHNICAL_NOTES); Command arrives as Qt's ControlModifier, Option as
AltModifier. So Modo's Ctrl+Alt+drag is Cmd+Opt+drag on the Mac.

The source lives in qk_Camera_Kit/dev/qkTimeline; sync.py copies it into each
kit under the kit's own name (all kits share Modo's Python).
"""

API = 1
VERSION = "1.0.0"

SHIFT, ALT, CMD = 1, 2, 4          # CMD = Qt ControlModifier (Command / Ctrl)

ZOOM_STEP = 1.15                   # per wheel notch / key press
ZOOM_DRAG = 0.01                   # factor exp(dx * ZOOM_DRAG) per pixel


def mods_of(qt_mods, QtCore):
    """Qt keyboard modifiers -> SHIFT | ALT | CMD."""
    Qt = QtCore.Qt
    m = 0
    if qt_mods & Qt.ShiftModifier:
        m |= SHIFT
    if qt_mods & Qt.AltModifier:
        m |= ALT
    if qt_mods & Qt.ControlModifier:
        m |= CMD
    return m


_KEYS = {"Key_Left": "left", "Key_Right": "right", "Key_Up": "up", "Key_Down": "down",
         "Key_Space": "space", "Key_Escape": "esc", "Key_Delete": "del",
         "Key_Backspace": "del", "Key_Plus": "+", "Key_Equal": "+", "Key_Minus": "-",
         "Key_Comma": ",", "Key_Period": ".", "Key_Home": "home", "Key_End": "end"}


def key_name(qt_key, QtCore):
    """Qt key code -> 'a' .. 'z', '0'..'9' or a name from _KEYS ('' if none)."""
    Qt = QtCore.Qt
    for attr, name in _KEYS.items():
        if qt_key == getattr(Qt, attr, None):
            return name
    if getattr(Qt, "Key_A") <= qt_key <= getattr(Qt, "Key_Z"):
        return chr(ord("a") + qt_key - Qt.Key_A)
    if getattr(Qt, "Key_0") <= qt_key <= getattr(Qt, "Key_9"):
        return chr(ord("0") + qt_key - Qt.Key_0)
    return ""


def wheel(dx, dy, mods=0, over_headers=False):
    """(action, value) for a wheel event. dx/dy: angle or pixel delta.
    zoom -> factor (>1 = in), pan_time -> delta, scroll_rows -> delta."""
    if not dx and not dy:
        return (None, 0)
    if abs(dx) > abs(dy):
        return ("pan_time", dx)
    if over_headers:
        return ("scroll_rows", dy)
    return ("zoom", ZOOM_STEP if dy > 0 else 1.0 / ZOOM_STEP)


def press(button, mods=0):
    """Navigation drags that start on a press, else None (the view decides).
    button: 'left', 'middle', 'right'."""
    if button == "middle":
        return "pan"
    if button == "left":
        if mods & ALT and mods & SHIFT and not mods & CMD:
            return "pan"
        if mods & ALT and mods & CMD:
            return "zoom_drag"
    return None


def zoom_drag_factor(dx_pixels):
    """Zoom factor for a horizontal zoom drag since the press (right = in)."""
    import math
    return math.exp(dx_pixels * ZOOM_DRAG)


def key(name, mods=0):
    """Common action for a key, or None (the view's own keys)."""
    s, a, c = bool(mods & SHIFT), bool(mods & ALT), bool(mods & CMD)
    if a:
        return None
    if c:
        if name == "a" and not s:
            return "select_all"
        if name == "d":
            return "split" if s else "duplicate"
        return None
    table = {
        ("a", False): "fit_all", ("f", False): "fit_all", ("a", True): "fit_selected",
        ("+", False): "zoom_in", ("+", True): "zoom_in", ("-", False): "zoom_out",
        (",", False): "frame_prev", (".", False): "frame_next",
        ("left", True): "frame_prev", ("right", True): "frame_next",
        ("left", False): "event_prev", ("right", False): "event_next",
        ("down", False): "event_first", ("up", False): "event_last",
        ("up", True): "range_first", ("down", True): "range_last",
        ("home", False): "range_first", ("end", False): "range_last",
        ("space", False): "play", ("esc", False): "select_none",
        ("del", False): "delete", ("m", False): "mute",
    }
    return table.get((name, s))


def select_mode(mods):
    """'toggle' (Shift: add / remove) or 'set'."""
    return "toggle" if mods & SHIFT else "set"


def is_slip(mods):
    return bool(mods & ALT) and not mods & (SHIFT | CMD)


def no_snap(mods):
    return bool(mods & SHIFT)


def step_event(times, now, direction, eps=1e-4):
    """Previous (-1) / next (+1) time in `times` from `now`, or None."""
    if direction < 0:
        prev = [t for t in times if t < now - eps]
        return max(prev) if prev else None
    nxt = [t for t in times if t > now + eps]
    return min(nxt) if nxt else None


def zoom_span(t0, t1, at, factor):
    """New (t0, t1) after zooming by `factor` (>1 = in) around time `at`."""
    k = 1.0 / factor
    return (at - (at - t0) * k, at + (t1 - at) * k)


HELP_HTML = (
    "<b>Navigation</b> (as in Modo's Graph Editor)<br>"
    "Wheel zoom &nbsp; Cmd+Opt+drag (Win: Ctrl+Alt) zoom &nbsp; Opt+Shift+drag or middle-drag pan &nbsp;"
    " sideways wheel pans time &nbsp; wheel over the row names scrolls rows &nbsp; + / &minus; zoom at the playhead<br>"
    "A or F fit all &nbsp; Shift+A fit selection &nbsp; double-click the ruler fit all &nbsp; click / drag the ruler set time<br>"
    "<b>Time</b> (with the focus here)<br>"
    ", . or Shift+&larr;/&rarr; one frame &nbsp; &larr;/&rarr; previous / next event (key, cut, edge) &nbsp;"
    " &darr;/&uarr; first / last event &nbsp; Shift+&uarr;/&darr; first / last frame &nbsp; Space play<br>"
    "<b>Selection, edits</b><br>"
    "Shift+click add / remove &nbsp; Cmd+A all &nbsp; Esc none &nbsp; Alt+drag slip &nbsp; Shift while dragging: no snapping"
    " &nbsp; Del delete &nbsp; M mute &nbsp; Cmd+D duplicate &nbsp; Cmd+Shift+D split")
