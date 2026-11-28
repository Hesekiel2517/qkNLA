# python
# SPDX-License-Identifier: MIT
# Copyright (c) 2026 Leonard Billeke
"""
qknla_view.py -- custom view "qkNLA Timeline"
==============================================

Embedding pattern taken 1:1 from PassMonkey's category view (verified in
production -- do not change without reason):
  * lxifc.CustomView, customview_Init(pane):
      CustomPane.GetParent -> lx.getQWidget; we do NOT parent ourselves.
  * Strong references in _LIVE_WIDGETS (otherwise the GC collects the widget).
  * Error while building -> visible error widget instead of an empty panel.
  * lx.bless only when not headless.
  * PySide6 (Modo 17) or PySide2 (Modo 16).
"""

import traceback

import lx
import lxifc

SERVERNAME = 'qkNLA Timeline'

try:
    try:
        from PySide6 import QtWidgets          # Modo 17
    except ImportError:
        from PySide2 import QtWidgets          # Modo 16
    _QT_OK = True
    _QT_ERR = None
except Exception:
    _QT_OK = False
    _QT_ERR = traceback.format_exc()

_LIVE_WIDGETS = []


def _log(msg):
    try:
        lx.out('[qkNLA view] %s' % msg)
    except Exception:
        pass


def _build_widget():
    from qknla.timeline import TimelineWidget
    return TimelineWidget()


def _init_pane(owner, pane, label):
    if pane is None:
        _log('%s: pane is None' % label)
        return False
    if not _QT_OK:
        _log('PySide6/PySide2 missing:\n%s' % _QT_ERR)
        return False
    try:
        custom_pane = lx.object.CustomPane(pane)
        if not custom_pane.test():
            _log('%s: CustomPane.test() False' % label)
            return False
        parent = lx.getQWidget(custom_pane.GetParent())
        if parent is None:
            _log('%s: lx.getQWidget None' % label)
            return False
    except Exception:
        _log('%s parent:\n%s' % (label, traceback.format_exc()))
        return False

    try:
        widget = _build_widget()
        _LIVE_WIDGETS.append(widget)
    except Exception:
        tb = traceback.format_exc()
        _log('%s build:\n%s' % (label, tb))
        try:
            last = tb.strip().splitlines()[-1]
        except Exception:
            last = 'unknown error'
        widget = QtWidgets.QWidget()
        wl = QtWidgets.QVBoxLayout(widget)
        wl.setContentsMargins(10, 10, 10, 10)
        m = QtWidgets.QLabel(
            'qkNLA Timeline could not be built.\n\n%s\n\n'
            'See the Event Log for the full traceback.' % last)
        m.setWordWrap(True)
        m.setStyleSheet('color:#d9822b; font-size:12px;')
        wl.addWidget(m)
        wl.addStretch(1)
        _LIVE_WIDGETS.append(widget)

    try:
        layout = QtWidgets.QVBoxLayout()
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)
        layout.addWidget(widget)
        parent.setLayout(layout)
        owner._qk_widget = widget
        _log('%s OK' % label)
        return True
    except Exception:
        _log('%s parenting:\n%s' % (label, traceback.format_exc()))
        return False


def _cleanup_pane(owner, label):
    try:
        w = getattr(owner, '_qk_widget', None)
        owner._qk_widget = None
        if w is not None and w in _LIVE_WIDGETS:
            _LIVE_WIDGETS.remove(w)
    except Exception:
        _log('%s cleanup:\n%s' % (label, traceback.format_exc()))


class QkNlaTimelineView(lxifc.CustomView):

    def customview_Init(self, pane):
        return _init_pane(self, pane, 'customview_Init[timeline]')

    def customview_Cleanup(self, pane):
        _cleanup_pane(self, 'customview_Cleanup[timeline]')


try:
    if not lx.service.Platform().IsHeadless():
        try:
            lx.bless(QkNlaTimelineView, SERVERNAME)
            _log('server "%s" registered' % SERVERNAME)
        except Exception:
            _log('bless failed:\n%s' % traceback.format_exc())
except Exception:
    _log('bless guard:\n%s' % traceback.format_exc())
