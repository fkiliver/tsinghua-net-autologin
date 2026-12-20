#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
将清华大学校园网自动登录工具打包为 Windows 单文件独立 EXE（无需 Python 环境）。

用法：
    python build_exe.py
输出：
    e:\自动登录\清华校园网自动登录.exe  (同时保留在 dist\清华校园网自动登录.exe)
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
EXE_NAME = "清华校园网自动登录"
BUILD_DIR = os.path.join(BASE_DIR, "build")
DIST_DIR = os.path.join(BASE_DIR, "dist")
ICON_PATH = os.path.join(BUILD_DIR, "app_icon.ico")


def generate_app_icon(path: str) -> str:
    """生成高清晰度多尺寸清华紫应用图标 (.ico)。"""
    os.makedirs(os.path.dirname(path), exist_ok=True)
    try:
        from PIL import Image, ImageDraw, ImageFont

        size = 256
        img = Image.new("RGBA", (size, size), (0, 0, 0, 0))
        draw = ImageDraw.Draw(img)

        # 圆角矩形清华紫背景 + 柔和渐变高光环
        draw.rounded_rectangle(
            [14, 14, size - 14, size - 14],
            radius=56,
            fill=(102, 8, 116, 255),
            outline=(150, 56, 168, 255),
            width=6,
        )

        # 中央简洁 Wi-Fi / 网络信号弧线 + 圆点
        cx, cy = size // 2, int(size * 0.68)
        for radius, width in ((110, 18), (74, 18), (38, 18)):
            bbox = [cx - radius, cy - radius, cx + radius, cy + radius]
            draw.arc(bbox, start=222, end=318, fill=(255, 255, 255, 255), width=width)
        dot_r = 16
        draw.ellipse(
            [cx - dot_r, cy - dot_r + 12, cx + dot_r, cy + dot_r + 12],
            fill=(74, 222, 128, 255),  # 在线翠绿圆点
        )

        img.save(
            path,
            format="ICO",
            sizes=[(16, 16), (24, 24), (32, 32), (48, 48), (64, 64), (128, 128), (256, 256)],
        )
        return path
    except Exception:
        # 无 Pillow 时使用 gui_app 内置纯 Python 图标生成器
        sys.path.insert(0, BASE_DIR)
        from gui_app import _create_circle_ico_bytes

        with open(path, "wb") as f:
            f.write(_create_circle_ico_bytes((102, 8, 116), (255, 255, 255), size=32))
        return path


def main() -> int:
    icon_file = generate_app_icon(ICON_PATH)
    print(f"已生成应用图标: {icon_file}")

    cmd = [
        sys.executable,
        "-m",
        "PyInstaller",
        "--noconfirm",
        "--clean",
        "--onefile",
        "--windowed",
        "--name",
        EXE_NAME,
        "--icon",
        icon_file,
        "--distpath",
        DIST_DIR,
        "--workpath",
        os.path.join(BUILD_DIR, "work"),
        "--specpath",
        BUILD_DIR,
        "--hidden-import",
        "win32api",
        "--hidden-import",
        "win32con",
        "--hidden-import",
        "win32gui",
        "--exclude-module",
        "PIL",
        "--exclude-module",
        "numpy",
        "--exclude-module",
        "scipy",
        "--exclude-module",
        "pandas",
        "--exclude-module",
        "matplotlib",
        "--exclude-module",
        "pytest",
        "--exclude-module",
        "unittest",
        "--exclude-module",
        "pydoc",
        "--exclude-module",
        "doctest",
        os.path.join(BASE_DIR, "gui_app.py"),
    ]

    print("开始打包单文件 EXE ...")
    proc = subprocess.run(cmd, cwd=BASE_DIR)
    if proc.returncode != 0:
        print(f"打包失败，退出码: {proc.returncode}")
        return proc.returncode

    built_exe = os.path.join(DIST_DIR, f"{EXE_NAME}.exe")
    if not os.path.exists(built_exe):
        print(f"未找到产物: {built_exe}")
        return 1

    target_exe = os.path.join(BASE_DIR, f"{EXE_NAME}.exe")
    shutil.copy2(built_exe, target_exe)
    size_mb = os.path.getsize(target_exe) / (1024 * 1024)
    print(f"打包成功! 单文件 EXE 已输出到: {target_exe} ({size_mb:.2f} MB)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
