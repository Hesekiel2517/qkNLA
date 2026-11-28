# -*- coding: utf-8 -*-
# SPDX-License-Identifier: MIT
# Copyright (c) 2026 Leonard Billeke
"""
qknla.bridge -- result hand-off between commands and their callers.

Modo commands cannot return Python objects, but they share the process
with their caller. Commands store their result here; callers (the
timeline view) read it right after lx.eval().
"""

LAST_OK = None        # True/False/None
LAST_ERROR = None     # traceback string
LAST_RESULT = None    # dict of the last compile/diagnose
VERBOSE = False
