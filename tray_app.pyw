#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
兼容入口：直接启动可视化界面与系统托盘常驻程序 (gui_app.py)。
"""

from __future__ import annotations

import os
import sys

_SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
if _SCRIPT_DIR not in sys.path:
    sys.path.insert(0, _SCRIPT_DIR)

from gui_app import main

if __name__ == "__main__":
    raise SystemExit(main())
