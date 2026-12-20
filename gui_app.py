#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
清华大学校园网自动登录工具 - 可视化图形界面 + Windows 系统托盘常驻

特性：
  - 零第三方 GUI 依赖（使用 Python 标准库 tkinter/ttk）
  - 实时展示在线状态、账号、IP、已用流量、在线时长、余额、在线设备数与重连次数
  - 可视化编辑配置（账号/密码显示隐藏切换、访问外网开关、检测间隔、ac_id、绕过代理、开机自启）
  - 实时彩色日志面板，支持一键清空与打开日志文件
  - 与 Windows 系统托盘深度整合：关闭窗口默认最小化到托盘继续监测，开机自启支持 --minimized 静默驻留
  - 监听休眠唤醒事件 (WM_POWERBROADCAST) 与单实例唤醒 (WM_APP_SHOW_GUI)
"""

from __future__ import annotations

import argparse
import ctypes
import json
import logging
import math
import os
import queue
import struct
import subprocess
import sys
import threading
import time
import tkinter as tk
from tkinter import messagebox, ttk
from typing import Callable, Optional

_SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
if _SCRIPT_DIR not in sys.path:
    sys.path.insert(0, _SCRIPT_DIR)

from tsinghua_auth import (
    AuthConfig,
    AutoLoginDaemon,
    BASE_DIR,
    DATA_DIR,
    DEFAULT_CONFIG_PATH,
    DaemonSnapshot,
    LOG_FILE,
    SingleInstanceLock,
    TRAY_WINDOW_CLASS,
    WM_APP_SHOW_GUI,
    format_bytes,
    format_duration,
    install_startup,
    is_startup_enabled,
    setup_logging,
    uninstall_startup,
)

ASSETS_DIR = os.path.join(DATA_DIR, "assets")

# 配色方案（清华紫 + 现代浅色卡片）
COLOR_BG = "#F4F5F9"
COLOR_CARD = "#FFFFFF"
COLOR_BORDER = "#E5E7EB"
COLOR_PRIMARY = "#660874"       # 清华紫
COLOR_PRIMARY_HOVER = "#7E168E"
COLOR_PRIMARY_LIGHT = "#F5ECF7"
COLOR_TEXT = "#1F2937"
COLOR_MUTED = "#6B7280"
COLOR_SUCCESS = "#16A34A"
COLOR_SUCCESS_BG = "#DCFCE7"
COLOR_WARN = "#D97706"
COLOR_WARN_BG = "#FEF3C7"
COLOR_ERROR = "#DC2626"
COLOR_ERROR_BG = "#FEE2E2"
COLOR_OFFLINE = "#64748B"
COLOR_OFFLINE_BG = "#E2E8F0"
COLOR_LOG_BG = "#111827"
COLOR_LOG_FG = "#E5E7EB"


def enable_windows_dpi_awareness() -> None:
    if sys.platform != "win32":
        return
    try:
        # Per-Monitor V2 DPI Awareness (Windows 10 1703+)
        ctypes.windll.user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4))
        return
    except Exception:
        pass
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(1)
    except Exception:
        try:
            ctypes.windll.user32.SetProcessDPIAware()
        except Exception:
            pass


def _create_circle_ico_bytes(
    fill_rgb: tuple[int, int, int],
    ring_rgb: tuple[int, int, int] = (255, 255, 255),
    size: int = 32,
) -> bytes:
    """用纯 Python 生成带抗锯齿边缘的 32-bit BGRA Windows .ico 文件字节。"""
    cx = (size - 1) / 2.0
    cy = (size - 1) / 2.0
    outer_r = size * 0.44
    inner_r = size * 0.34

    pixels = bytearray()
    for y in range(size - 1, -1, -1):
        for x in range(size):
            dist = math.hypot(x - cx, y - cy)
            if dist <= inner_r - 0.7:
                r, g, b, a = fill_rgb[0], fill_rgb[1], fill_rgb[2], 255
            elif dist <= inner_r + 0.7:
                t = max(0.0, min(1.0, (dist - (inner_r - 0.7)) / 1.4))
                r = int(fill_rgb[0] * (1 - t) + ring_rgb[0] * t)
                g = int(fill_rgb[1] * (1 - t) + ring_rgb[1] * t)
                b = int(fill_rgb[2] * (1 - t) + ring_rgb[2] * t)
                a = 255
            elif dist <= outer_r - 0.7:
                r, g, b, a = ring_rgb[0], ring_rgb[1], ring_rgb[2], 255
            elif dist <= outer_r + 0.7:
                t = max(0.0, min(1.0, (outer_r + 0.7 - dist) / 1.4))
                r, g, b, a = ring_rgb[0], ring_rgb[1], ring_rgb[2], int(255 * t)
            else:
                r, g, b, a = 0, 0, 0, 0
            pixels.extend((b, g, r, a))

    mask_row_bytes = ((size + 31) // 32) * 4
    and_mask = bytearray(mask_row_bytes * size)
    dib_header = struct.pack(
        "<IIIHHIIIIII",
        40,
        size,
        size * 2,
        1,
        32,
        0,
        len(pixels) + len(and_mask),
        0,
        0,
        0,
        0,
    )
    image_data = dib_header + bytes(pixels) + bytes(and_mask)
    icondir = struct.pack("<HHH", 0, 1, 1)
    width_byte = size if size < 256 else 0
    height_byte = size if size < 256 else 0
    entry = struct.pack(
        "<BBBBHHII",
        width_byte,
        height_byte,
        0,
        0,
        1,
        32,
        len(image_data),
        6 + 16,
    )
    return icondir + entry + image_data


def ensure_tray_icons() -> dict[str, str]:
    target_dir = ASSETS_DIR
    try:
        os.makedirs(target_dir, exist_ok=True)
    except OSError:
        import tempfile

        target_dir = os.path.join(tempfile.gettempdir(), "TsinghuaNetAutoLogin", "assets")
        os.makedirs(target_dir, exist_ok=True)

    palette = {
        "online": (34, 197, 94),
        "reconnecting": (245, 158, 11),
        "starting": (245, 158, 11),
        "error": (239, 68, 68),
        "offline": (148, 163, 184),
        "app": (102, 8, 116),
    }
    paths: dict[str, str] = {}
    for state, rgb in palette.items():
        path = os.path.join(target_dir, f"status_{state}.ico")
        if not os.path.exists(path):
            try:
                with open(path, "wb") as f:
                    f.write(_create_circle_ico_bytes(rgb))
            except OSError:
                pass
        paths[state] = path
    return paths


class QueueLogHandler(logging.Handler):
    """将日志推送到线程安全队列，供 Tkinter 日志面板实时渲染。"""

    def __init__(self, log_queue: "queue.Queue[tuple[int, str]]"):
        super().__init__()
        self.log_queue = log_queue
        self.setFormatter(
            logging.Formatter("%(asctime)s [%(levelname)s] %(message)s", datefmt="%H:%M:%S")
        )

    def emit(self, record: logging.LogRecord) -> None:
        try:
            msg = self.format(record)
            self.log_queue.put_nowait((record.levelno, msg))
        except Exception:
            pass


class Win32TrayBridge:
    """运行在独立线程的 Windows 系统托盘控制器（无 pywin32 时自动降级禁用）。"""

    def __init__(
        self,
        daemon: AutoLoginDaemon,
        logger: logging.Logger,
        icon_paths: dict[str, str],
        on_show_window: Callable[[], None],
        on_request_exit: Callable[[], None],
        on_startup_toggled: Callable[[], None],
    ):
        self.daemon = daemon
        self.logger = logger
        self.icon_paths = icon_paths
        self.on_show_window = on_show_window
        self.on_request_exit = on_request_exit
        self.on_startup_toggled = on_startup_toggled

        self.available = False
        self.hwnd: Optional[int] = None
        self._thread: Optional[threading.Thread] = None
        self._ready = threading.Event()
        self._notify_queue: "queue.Queue[tuple[str, str]]" = queue.Queue()
        self._tray_added = False
        self._hicons: dict[str, int] = {}

        self._win32api = None
        self._win32con = None
        self._win32gui = None
        self._wm_update = 0
        self._wm_notify = 0
        self._wm_quit_tray = 0

        if sys.platform == "win32":
            try:
                import win32api
                import win32con
                import win32gui

                self._win32api = win32api
                self._win32con = win32con
                self._win32gui = win32gui
                self.available = True
            except ImportError:
                self.available = False

    def start(self) -> bool:
        if not self.available:
            return False
        self._thread = threading.Thread(
            target=self._run_message_loop, name="Win32TrayThread", daemon=True
        )
        self._thread.start()
        self._ready.wait(timeout=3.0)
        return self.hwnd is not None

    def post_state_update(self) -> None:
        if self.hwnd and self._win32gui:
            try:
                self._win32gui.PostMessage(self.hwnd, self._wm_update, 0, 0)
            except Exception:
                pass

    def post_notification(self, title: str, message: str) -> None:
        if self.hwnd and self._win32gui:
            self._notify_queue.put((title, message))
            try:
                self._win32gui.PostMessage(self.hwnd, self._wm_notify, 0, 0)
            except Exception:
                pass

    def shutdown(self) -> None:
        if self.hwnd and self._win32gui:
            try:
                self._win32gui.PostMessage(self.hwnd, self._wm_quit_tray, 0, 0)
            except Exception:
                pass
        if self._thread and self._thread.is_alive():
            self._thread.join(timeout=3.0)

    def _run_message_loop(self) -> None:
        win32api = self._win32api
        win32con = self._win32con
        win32gui = self._win32gui
        assert win32api and win32con and win32gui

        WM_TRAYICON = win32con.WM_USER + 20
        self._wm_update = win32con.WM_USER + 21
        self._wm_notify = win32con.WM_USER + 22
        self._wm_quit_tray = win32con.WM_USER + 23
        WM_POWERBROADCAST = 0x0218
        PBT_APMRESUMESUSPEND = 0x0007
        PBT_APMRESUMEAUTOMATIC = 0x0012
        WM_TASKBARCREATED = win32gui.RegisterWindowMessage("TaskbarCreated")

        ID_STATUS = 1000
        ID_SHOW = 1001
        ID_CHECK = 1002
        ID_STARTUP = 1003
        ID_EXIT = 1004

        fallback_icon = win32gui.LoadIcon(0, win32con.IDI_APPLICATION)
        for state, path in self.icon_paths.items():
            if os.path.exists(path):
                try:
                    self._hicons[state] = win32gui.LoadImage(
                        0,
                        path,
                        win32con.IMAGE_ICON,
                        0,
                        0,
                        win32con.LR_LOADFROMFILE | win32con.LR_DEFAULTSIZE,
                    )
                    continue
                except Exception:
                    pass
            self._hicons[state] = fallback_icon

        def get_hicon(state: str) -> int:
            return self._hicons.get(state, self._hicons.get("starting", fallback_icon))

        def format_tooltip(snap: DaemonSnapshot) -> str:
            if snap.state == "online":
                tip = (
                    f"清华校园网自动登录 - 在线\n"
                    f"账号: {snap.username} | IP: {snap.ip}\n"
                    f"已用流量: {format_bytes(snap.sum_bytes)}"
                )
            elif snap.state == "reconnecting":
                tip = "清华校园网自动登录 - 正在自动重新登录..."
            elif snap.state == "error":
                tip = f"清华校园网自动登录 - 异常\n{snap.last_error or snap.summary}"
            elif snap.state == "offline":
                tip = "清华校园网自动登录 - 等待连接校园网..."
            else:
                tip = "清华校园网自动登录 - 运行中"
            return tip[:124]

        def add_or_update(add: bool = False) -> None:
            if not self.hwnd:
                return
            snap = self.daemon.get_snapshot()
            flags = win32gui.NIF_ICON | win32gui.NIF_MESSAGE | win32gui.NIF_TIP
            nid = (
                self.hwnd,
                0,
                flags,
                WM_TRAYICON,
                get_hicon(snap.state),
                format_tooltip(snap),
            )
            try:
                if add or not self._tray_added:
                    win32gui.Shell_NotifyIcon(win32gui.NIM_ADD, nid)
                    self._tray_added = True
                else:
                    win32gui.Shell_NotifyIcon(win32gui.NIM_MODIFY, nid)
            except Exception as e:
                self.logger.debug("更新托盘图标失败: %s", e)

        def show_balloon(title: str, message: str) -> None:
            if not self.hwnd or not self._tray_added:
                return
            snap = self.daemon.get_snapshot()
            flags = (
                win32gui.NIF_ICON
                | win32gui.NIF_MESSAGE
                | win32gui.NIF_TIP
                | win32gui.NIF_INFO
            )
            nid = (
                self.hwnd,
                0,
                flags,
                WM_TRAYICON,
                get_hicon(snap.state),
                format_tooltip(snap),
                message[:250],
                6000,
                title[:60],
                win32gui.NIIF_INFO,
            )
            try:
                win32gui.Shell_NotifyIcon(win32gui.NIM_MODIFY, nid)
            except Exception:
                pass

        def remove_tray() -> None:
            if self.hwnd and self._tray_added:
                try:
                    win32gui.Shell_NotifyIcon(win32gui.NIM_DELETE, (self.hwnd, 0))
                except Exception:
                    pass
                self._tray_added = False

        def show_menu() -> None:
            snap = self.daemon.get_snapshot()
            menu = win32gui.CreatePopupMenu()
            win32gui.AppendMenu(
                menu,
                win32con.MF_STRING | win32con.MF_GRAYED,
                ID_STATUS,
                f"状态: {snap.summary[:56]}",
            )
            win32gui.AppendMenu(menu, win32con.MF_SEPARATOR, 0, "")
            win32gui.AppendMenu(menu, win32con.MF_STRING, ID_SHOW, "打开设置界面")
            win32gui.SetMenuDefaultItem(menu, ID_SHOW, 0)
            win32gui.AppendMenu(menu, win32con.MF_STRING, ID_CHECK, "立即检查 / 重新登录")
            win32gui.AppendMenu(menu, win32con.MF_SEPARATOR, 0, "")
            startup_flags = win32con.MF_STRING | (
                win32con.MF_CHECKED if is_startup_enabled() else win32con.MF_UNCHECKED
            )
            win32gui.AppendMenu(menu, startup_flags, ID_STARTUP, "开机自动启动")
            win32gui.AppendMenu(menu, win32con.MF_SEPARATOR, 0, "")
            win32gui.AppendMenu(menu, win32con.MF_STRING, ID_EXIT, "完全退出")

            pos = win32gui.GetCursorPos()
            win32gui.SetForegroundWindow(self.hwnd)
            win32gui.TrackPopupMenu(
                menu,
                win32con.TPM_LEFTALIGN | win32con.TPM_BOTTOMALIGN,
                pos[0],
                pos[1],
                0,
                self.hwnd,
                None,
            )
            win32gui.PostMessage(self.hwnd, win32con.WM_NULL, 0, 0)
            win32gui.DestroyMenu(menu)

        def wnd_proc(hwnd, msg, wparam, lparam):
            if msg == WM_TASKBARCREATED:
                add_or_update(add=True)
                return 0
            if msg == self._wm_update:
                add_or_update(add=False)
                return 0
            if msg == self._wm_notify:
                while not self._notify_queue.empty():
                    try:
                        t, b = self._notify_queue.get_nowait()
                        show_balloon(t, b)
                    except queue.Empty:
                        break
                return 0
            if msg == WM_APP_SHOW_GUI:
                self.on_show_window()
                return 0
            if msg == WM_POWERBROADCAST:
                if wparam in (PBT_APMRESUMESUSPEND, PBT_APMRESUMEAUTOMATIC):
                    self.logger.info("检测到系统休眠/睡眠唤醒，1.5秒后立即检测校园网状态")

                    def _wake():
                        time.sleep(1.5)
                        self.daemon.trigger_check_now(clear_backoff=True)

                    threading.Thread(target=_wake, daemon=True).start()
                return 1
            if msg == WM_TRAYICON:
                if lparam == win32con.WM_RBUTTONUP:
                    show_menu()
                elif lparam in (win32con.WM_LBUTTONUP, win32con.WM_LBUTTONDBLCLK):
                    self.on_show_window()
                return 0
            if msg == win32con.WM_COMMAND:
                cmd = win32api.LOWORD(wparam)
                if cmd == ID_SHOW:
                    self.on_show_window()
                elif cmd == ID_CHECK:
                    self.logger.info("用户从托盘触发立即检查/重连")
                    self.daemon.trigger_check_now(clear_backoff=True)
                elif cmd == ID_STARTUP:
                    if is_startup_enabled():
                        ok, m = uninstall_startup()
                    else:
                        ok, m = install_startup()
                    self.logger.info("%s", m)
                    show_balloon("开机自启设置", m if ok else f"操作失败: {m}")
                    self.on_startup_toggled()
                elif cmd == ID_EXIT:
                    self.logger.info("用户从托盘菜单退出程序")
                    self.on_request_exit()
                return 0
            if msg in (win32con.WM_CLOSE, win32con.WM_ENDSESSION):
                # 外部发送 WM_CLOSE（如 停止自动登录.bat）时通知整个应用优雅退出
                self.on_request_exit()
                remove_tray()
                win32gui.DestroyWindow(hwnd)
                return 0
            if msg == self._wm_quit_tray:
                remove_tray()
                win32gui.DestroyWindow(hwnd)
                return 0
            if msg == win32con.WM_DESTROY:
                remove_tray()
                win32gui.PostQuitMessage(0)
                return 0
            return win32gui.DefWindowProc(hwnd, msg, wparam, lparam)

        wc = win32gui.WNDCLASS()
        hinst = win32api.GetModuleHandle(None)
        wc.hInstance = hinst
        wc.lpszClassName = TRAY_WINDOW_CLASS
        wc.lpfnWndProc = wnd_proc
        try:
            cls_atom = win32gui.RegisterClass(wc)
        except Exception:
            cls_atom = TRAY_WINDOW_CLASS

        self.hwnd = win32gui.CreateWindow(
            cls_atom,
            "TsinghuaNetAutoLogin",
            0,
            0,
            0,
            0,
            0,
            0,
            0,
            hinst,
            None,
        )
        add_or_update(add=True)
        self._ready.set()

        try:
            win32gui.PumpMessages()
        finally:
            remove_tray()
            self.hwnd = None


class TsinghuaAutoLoginGUI:
    """清华大学校园网自动登录可视化主窗口。"""

    def __init__(self, config_path: str = DEFAULT_CONFIG_PATH, start_minimized: bool = False):
        self.config_path = os.path.abspath(config_path)
        self.start_minimized = start_minimized
        self.logger = setup_logging(console=False)

        self.ui_events: "queue.Queue[tuple[str, object]]" = queue.Queue()
        self.log_queue: "queue.Queue[tuple[int, str]]" = queue.Queue()
        self._log_handler = QueueLogHandler(self.log_queue)
        self.logger.addHandler(self._log_handler)

        self._exiting = False
        self._minimized_hint_shown = False
        self._show_password = False
        self._last_rendered_snap: Optional[DaemonSnapshot] = None

        self.icon_paths = ensure_tray_icons()

        self.daemon = AutoLoginDaemon(
            config_path=self.config_path,
            logger=self.logger,
            on_state_change=self._on_daemon_state_change,
            on_notify=self._on_daemon_notify,
        )

        self.tray = Win32TrayBridge(
            daemon=self.daemon,
            logger=self.logger,
            icon_paths=self.icon_paths,
            on_show_window=lambda: self.ui_events.put(("show_window", None)),
            on_request_exit=lambda: self.ui_events.put(("exit_app", None)),
            on_startup_toggled=lambda: self.ui_events.put(("refresh_startup", None)),
        )

        self.root = tk.Tk()
        self._setup_window()
        self._setup_styles()
        self._build_ui()
        self._load_config_into_form()
        self._load_recent_log_file()
        self._render_snapshot(self.daemon.get_snapshot())
        self._fit_window_to_dpi()

    def _setup_window(self) -> None:
        self.root.title("清华大学校园网自动登录")
        self.root.configure(bg=COLOR_BG)

        if getattr(sys, "frozen", False):
            try:
                self.root.iconbitmap(sys.executable)
            except Exception:
                pass
        else:
            app_icon = self.icon_paths.get("app")
            if app_icon and os.path.exists(app_icon):
                try:
                    self.root.iconbitmap(app_icon)
                except Exception:
                    pass

        self.root.protocol("WM_DELETE_WINDOW", self._on_close_button)

    def _fit_window_to_dpi(self) -> None:
        """根据当前屏幕 DPI 与控件实际请求尺寸自适应窗口大小，避免高分屏裁切。"""
        self.root.update_idletasks()
        screen_w = self.root.winfo_screenwidth()
        screen_h = self.root.winfo_screenheight()
        req_w = self.root.winfo_reqwidth()
        req_h = self.root.winfo_reqheight()

        win_w = min(max(req_w + 36, 720), int(screen_w * 0.85))
        win_h = min(max(req_h + 24, 680), int(screen_h * 0.85))
        min_w = min(max(req_w, 640), int(screen_w * 0.80))
        min_h = min(max(req_h - 80, 580), int(screen_h * 0.78))

        pos_x = max(0, (screen_w - win_w) // 2)
        pos_y = max(0, (screen_h - win_h) // 2 - 20)
        self.root.minsize(min_w, min_h)
        self.root.geometry(f"{win_w}x{win_h}+{pos_x}+{pos_y}")

    def _setup_styles(self) -> None:
        style = ttk.Style(self.root)
        try:
            style.theme_use("clam")
        except Exception:
            pass

        default_font = ("Microsoft YaHei UI", 9)
        style.configure(".", font=default_font, background=COLOR_CARD, foreground=COLOR_TEXT)
        style.configure("TFrame", background=COLOR_CARD)
        style.configure("Bg.TFrame", background=COLOR_BG)
        style.configure("Card.TFrame", background=COLOR_CARD)
        style.configure("TLabel", background=COLOR_CARD, foreground=COLOR_TEXT)
        style.configure("Muted.TLabel", background=COLOR_CARD, foreground=COLOR_MUTED)
        style.configure("TCheckbutton", background=COLOR_CARD, foreground=COLOR_TEXT)
        style.map("TCheckbutton", background=[("active", COLOR_CARD)])

        style.configure(
            "TEntry",
            fieldbackground="#FFFFFF",
            bordercolor="#D1D5DB",
            lightcolor="#D1D5DB",
            darkcolor="#D1D5DB",
            padding=(8, 5),
        )

        style.configure(
            "Primary.TButton",
            background=COLOR_PRIMARY,
            foreground="#FFFFFF",
            borderwidth=0,
            padding=(14, 7),
            font=("Microsoft YaHei UI", 9, "bold"),
        )
        style.map(
            "Primary.TButton",
            background=[("active", COLOR_PRIMARY_HOVER), ("pressed", "#4D0658")],
            foreground=[("disabled", "#E5E7EB")],
        )

        style.configure(
            "Secondary.TButton",
            background="#F3F4F6",
            foreground=COLOR_TEXT,
            borderwidth=1,
            bordercolor="#D1D5DB",
            padding=(12, 6),
        )
        style.map(
            "Secondary.TButton",
            background=[("active", "#E5E7EB"), ("pressed", "#D1D5DB")],
        )

        style.configure(
            "Danger.TButton",
            background="#FEF2F2",
            foreground=COLOR_ERROR,
            borderwidth=1,
            bordercolor="#FECACA",
            padding=(12, 6),
        )
        style.map(
            "Danger.TButton",
            background=[("active", "#FEE2E2"), ("pressed", "#FECACA")],
        )

    def _make_card(self, parent: tk.Widget, pady: tuple[int, int] = (0, 12)) -> tk.Frame:
        outer = tk.Frame(
            parent,
            bg=COLOR_CARD,
            highlightbackground=COLOR_BORDER,
            highlightthickness=1,
            bd=0,
        )
        outer.pack(fill="x", pady=pady)
        return outer

    def _build_ui(self) -> None:
        dpi_scale = max(1.0, self.root.winfo_fpixels("1i") / 96.0)

        # 顶部清华紫标题栏条（自适应高度，不固定像素避免高 DPI 裁切）
        header = tk.Frame(self.root, bg=COLOR_PRIMARY)
        header.pack(fill="x")

        title_box = tk.Frame(header, bg=COLOR_PRIMARY)
        title_box.pack(side="left", padx=18, pady=12)
        tk.Label(
            title_box,
            text="清华大学校园网自动登录",
            bg=COLOR_PRIMARY,
            fg="#FFFFFF",
            font=("Microsoft YaHei UI", 13, "bold"),
        ).pack(anchor="w")

        self.lbl_header_host = tk.Label(
            header,
            text="auth4.tsinghua.edu.cn",
            bg=COLOR_PRIMARY,
            fg="#E9D5FF",
            font=("Consolas", 10),
        )
        self.lbl_header_host.pack(side="right", padx=18, pady=12)

        # 主体容器
        container = tk.Frame(self.root, bg=COLOR_BG)
        container.pack(fill="both", expand=True, padx=16, pady=14)

        # === 卡片 1：实时状态 ===
        status_card = self._make_card(container)
        top_row = tk.Frame(status_card, bg=COLOR_CARD)
        top_row.pack(fill="x", padx=16, pady=(14, 10))

        badge_wrap = tk.Frame(top_row, bg=COLOR_CARD)
        badge_wrap.pack(side="left", fill="x", expand=True)

        dot_sz = max(16, int(16 * dpi_scale))
        dot_pad = max(2, int(2 * dpi_scale))
        self.status_canvas = tk.Canvas(
            badge_wrap, width=dot_sz, height=dot_sz, bg=COLOR_CARD, highlightthickness=0
        )
        self.status_canvas.pack(side="left", padx=(0, 10), pady=4)
        self.status_dot = self.status_canvas.create_oval(
            dot_pad, dot_pad, dot_sz - dot_pad, dot_sz - dot_pad, fill=COLOR_WARN, outline=""
        )

        status_text_col = tk.Frame(badge_wrap, bg=COLOR_CARD)
        status_text_col.pack(side="left", fill="x", expand=True)

        self.lbl_status_title = tk.Label(
            status_text_col,
            text="正在初始化...",
            bg=COLOR_CARD,
            fg=COLOR_TEXT,
            font=("Microsoft YaHei UI", 12, "bold"),
            anchor="w",
        )
        self.lbl_status_title.pack(anchor="w")

        self.lbl_status_sub = tk.Label(
            status_text_col,
            text="准备检测校园网在线状态",
            bg=COLOR_CARD,
            fg=COLOR_MUTED,
            font=("Microsoft YaHei UI", 9),
            anchor="w",
        )
        self.lbl_status_sub.pack(anchor="w")

        btn_row = tk.Frame(top_row, bg=COLOR_CARD)
        btn_row.pack(side="right")

        self.btn_check_now = ttk.Button(
            btn_row,
            text="立即检查 / 登录",
            style="Primary.TButton",
            command=self._on_click_check_now,
        )
        self.btn_check_now.pack(side="left", padx=(0, 8))

        self.btn_logout = ttk.Button(
            btn_row,
            text="注销下线",
            style="Danger.TButton",
            command=self._on_click_logout,
        )
        self.btn_logout.pack(side="left")

        tk.Frame(status_card, bg=COLOR_BORDER, height=1).pack(fill="x", padx=16)

        # 状态指标网格 (2 行 x 4 列)
        metrics_grid = tk.Frame(status_card, bg=COLOR_CARD)
        metrics_grid.pack(fill="x", padx=16, pady=(10, 14))
        for col in range(4):
            metrics_grid.columnconfigure(col, weight=1, uniform="metric")

        self.metric_vars: dict[str, tk.StringVar] = {}
        metric_defs = [
            ("username", "当前账号", 0, 0),
            ("ip", "本机 IP", 0, 1),
            ("used_flow", "已用流量", 0, 2),
            ("used_time", "在线时长", 0, 3),
            ("balance", "账户余额", 1, 0),
            ("devices", "在线设备", 1, 1),
            ("login_count", "累计自动重连", 1, 2),
            ("last_check", "上次检测", 1, 3),
        ]
        for key, label_text, r, c in metric_defs:
            cell = tk.Frame(metrics_grid, bg=COLOR_CARD)
            cell.grid(row=r, column=c, sticky="w", padx=(0, 8), pady=4)
            tk.Label(
                cell,
                text=label_text,
                bg=COLOR_CARD,
                fg=COLOR_MUTED,
                font=("Microsoft YaHei UI", 8),
            ).pack(anchor="w")
            var = tk.StringVar(value="-")
            self.metric_vars[key] = var
            tk.Label(
                cell,
                textvariable=var,
                bg=COLOR_CARD,
                fg=COLOR_TEXT,
                font=("Microsoft YaHei UI", 10, "bold"),
            ).pack(anchor="w")

        # === 卡片 2：账号与监控配置 ===
        cfg_card = self._make_card(container)
        cfg_header = tk.Frame(cfg_card, bg=COLOR_CARD)
        cfg_header.pack(fill="x", padx=16, pady=(12, 8))
        tk.Label(
            cfg_header,
            text="账号与监控配置",
            bg=COLOR_CARD,
            fg=COLOR_TEXT,
            font=("Microsoft YaHei UI", 10, "bold"),
        ).pack(side="left")

        self.lbl_save_hint = tk.Label(
            cfg_header,
            text="",
            bg=COLOR_CARD,
            fg=COLOR_SUCCESS,
            font=("Microsoft YaHei UI", 9),
        )
        self.lbl_save_hint.pack(side="right")

        form = tk.Frame(cfg_card, bg=COLOR_CARD)
        form.pack(fill="x", padx=16, pady=(0, 10))
        form.columnconfigure(1, weight=1)
        form.columnconfigure(3, weight=1)

        self.var_username = tk.StringVar()
        self.var_password = tk.StringVar()
        self.var_host = tk.StringVar()
        self.var_ac_id = tk.StringVar()
        self.var_interval = tk.StringVar()
        self.var_external = tk.BooleanVar(value=True)
        self.var_bypass_proxy = tk.BooleanVar(value=True)
        self.var_notify = tk.BooleanVar(value=True)
        self.var_startup = tk.BooleanVar(value=is_startup_enabled())

        # 行 0：账号 / 密码
        tk.Label(form, text="校园网账号", bg=COLOR_CARD, fg=COLOR_TEXT).grid(
            row=0, column=0, sticky="w", pady=5, padx=(0, 8)
        )
        ttk.Entry(form, textvariable=self.var_username).grid(
            row=0, column=1, sticky="ew", pady=5, padx=(0, 14)
        )

        tk.Label(form, text="密码", bg=COLOR_CARD, fg=COLOR_TEXT).grid(
            row=0, column=2, sticky="w", pady=5, padx=(0, 8)
        )
        pwd_wrap = tk.Frame(form, bg=COLOR_CARD)
        pwd_wrap.grid(row=0, column=3, sticky="ew", pady=5)
        pwd_wrap.columnconfigure(0, weight=1)
        self.entry_password = ttk.Entry(pwd_wrap, textvariable=self.var_password, show="•")
        self.entry_password.grid(row=0, column=0, sticky="ew")
        self.btn_toggle_pwd = ttk.Button(
            pwd_wrap,
            text="显示",
            style="Secondary.TButton",
            width=5,
            command=self._toggle_password_visibility,
        )
        self.btn_toggle_pwd.grid(row=0, column=1, padx=(6, 0))

        # 行 1：认证地址 / 检测间隔 + ac_id
        tk.Label(form, text="认证地址", bg=COLOR_CARD, fg=COLOR_TEXT).grid(
            row=1, column=0, sticky="w", pady=5, padx=(0, 8)
        )
        ttk.Entry(form, textvariable=self.var_host).grid(
            row=1, column=1, sticky="ew", pady=5, padx=(0, 14)
        )

        tk.Label(form, text="检测间隔(秒)", bg=COLOR_CARD, fg=COLOR_TEXT).grid(
            row=1, column=2, sticky="w", pady=5, padx=(0, 8)
        )
        sub_row = tk.Frame(form, bg=COLOR_CARD)
        sub_row.grid(row=1, column=3, sticky="ew", pady=5)
        sub_row.columnconfigure(0, weight=1)
        sub_row.columnconfigure(2, weight=1)
        ttk.Entry(sub_row, textvariable=self.var_interval, width=7).grid(
            row=0, column=0, sticky="ew"
        )
        tk.Label(sub_row, text="ac_id", bg=COLOR_CARD, fg=COLOR_MUTED).grid(
            row=0, column=1, padx=(10, 6)
        )
        ttk.Entry(sub_row, textvariable=self.var_ac_id, width=7).grid(
            row=0, column=2, sticky="ew"
        )

        # 行 2：开关选项
        opts = tk.Frame(cfg_card, bg=COLOR_CARD)
        opts.pack(fill="x", padx=16, pady=(2, 8))
        ttk.Checkbutton(
            opts, text="允许访问外网（不勾选仅访问校内 @tsinghua）", variable=self.var_external
        ).grid(row=0, column=0, sticky="w", padx=(0, 18), pady=2)
        ttk.Checkbutton(
            opts, text="绕过系统代理直连认证网关", variable=self.var_bypass_proxy
        ).grid(row=0, column=1, sticky="w", pady=2)
        ttk.Checkbutton(
            opts, text="断线重连/异常时弹出托盘通知", variable=self.var_notify
        ).grid(row=1, column=0, sticky="w", padx=(0, 18), pady=2)
        ttk.Checkbutton(
            opts,
            text="Windows 开机自动后台启动",
            variable=self.var_startup,
            command=self._on_toggle_startup_checkbox,
        ).grid(row=1, column=1, sticky="w", pady=2)

        # 保存按钮行
        cfg_actions = tk.Frame(cfg_card, bg=COLOR_CARD)
        cfg_actions.pack(fill="x", padx=16, pady=(2, 12))
        ttk.Button(
            cfg_actions,
            text="保存配置并应用",
            style="Primary.TButton",
            command=self._on_save_config,
        ).pack(side="left")
        ttk.Button(
            cfg_actions,
            text="还原当前配置",
            style="Secondary.TButton",
            command=self._load_config_into_form,
        ).pack(side="left", padx=(8, 0))
        if self.tray.available:
            ttk.Button(
                cfg_actions,
                text="最小化到托盘",
                style="Secondary.TButton",
                command=self._hide_to_tray,
            ).pack(side="right")

        # === 卡片 3：实时运行日志 ===
        log_card = tk.Frame(
            container,
            bg=COLOR_CARD,
            highlightbackground=COLOR_BORDER,
            highlightthickness=1,
            bd=0,
        )
        log_card.pack(fill="both", expand=True)

        log_header = tk.Frame(log_card, bg=COLOR_CARD)
        log_header.pack(fill="x", padx=16, pady=(10, 6))
        tk.Label(
            log_header,
            text="实时运行日志",
            bg=COLOR_CARD,
            fg=COLOR_TEXT,
            font=("Microsoft YaHei UI", 10, "bold"),
        ).pack(side="left")

        ttk.Button(
            log_header,
            text="打开日志文件",
            style="Secondary.TButton",
            command=self._open_log_file,
        ).pack(side="right")
        ttk.Button(
            log_header,
            text="清空显示",
            style="Secondary.TButton",
            command=self._clear_log_view,
        ).pack(side="right", padx=(0, 6))

        log_wrap = tk.Frame(log_card, bg=COLOR_LOG_BG)
        log_wrap.pack(fill="both", expand=True, padx=16, pady=(0, 14))

        self.txt_log = tk.Text(
            log_wrap,
            bg=COLOR_LOG_BG,
            fg=COLOR_LOG_FG,
            insertbackground="#FFFFFF",
            font=("Consolas", 9),
            relief="flat",
            wrap="word",
            state="disabled",
            height=9,
            padx=10,
            pady=8,
        )
        scroll = ttk.Scrollbar(log_wrap, orient="vertical", command=self.txt_log.yview)
        self.txt_log.configure(yscrollcommand=scroll.set)
        scroll.pack(side="right", fill="y")
        self.txt_log.pack(side="left", fill="both", expand=True)

        self.txt_log.tag_configure("INFO", foreground="#D1FAE5")
        self.txt_log.tag_configure("WARNING", foreground="#FDE68A")
        self.txt_log.tag_configure("ERROR", foreground="#FCA5A5")

        # 底部状态栏
        footer = tk.Frame(self.root, bg=COLOR_BG)
        footer.pack(fill="x", padx=16, pady=(0, 10))
        tk.Label(
            footer,
            text="提示：点击右上角关闭按钮将自动隐藏到系统托盘继续守护；如需彻底结束请点击右侧“完全退出”。",
            bg=COLOR_BG,
            fg=COLOR_MUTED,
            font=("Microsoft YaHei UI", 8),
        ).pack(side="left")
        ttk.Button(
            footer,
            text="完全退出",
            style="Secondary.TButton",
            command=self._exit_application,
        ).pack(side="right")

    def _toggle_password_visibility(self) -> None:
        self._show_password = not self._show_password
        self.entry_password.configure(show="" if self._show_password else "•")
        self.btn_toggle_pwd.configure(text="隐藏" if self._show_password else "显示")

    def _load_config_into_form(self) -> None:
        try:
            cfg = AuthConfig.from_file(self.config_path)
        except Exception as e:
            self.logger.error("读取配置失败: %s", e)
            return
        self.var_username.set("" if cfg.username == "your_username" else cfg.username)
        self.var_password.set("" if cfg.password == "your_password" else cfg.password)
        self.var_host.set(cfg.auth_host)
        self.var_ac_id.set(cfg.ac_id)
        self.var_interval.set(str(cfg.check_interval_seconds))
        self.var_external.set(cfg.domain != "@tsinghua")
        self.var_bypass_proxy.set(cfg.bypass_system_proxy)
        self.var_notify.set(cfg.show_notifications)
        self.var_startup.set(is_startup_enabled())
        self.lbl_header_host.configure(text=cfg.auth_host)

    def _on_save_config(self) -> None:
        username = self.var_username.get().strip()
        password = self.var_password.get()
        host = self.var_host.get().strip() or "auth4.tsinghua.edu.cn"
        ac_id = self.var_ac_id.get().strip() or "auto"
        try:
            interval = int(self.var_interval.get().strip())
            if interval < 5:
                raise ValueError("检测间隔不能小于 5 秒")
        except ValueError as e:
            messagebox.showwarning("参数无效", f"请输入有效的检测间隔（至少 5 秒）：{e}", parent=self.root)
            return

        if not username or not password:
            messagebox.showwarning("配置不完整", "账号和密码不能为空。", parent=self.root)
            return

        # 保留现有 JSON 中的高级字段（如 retry_interval_seconds 等）
        raw: dict[str, object] = {}
        try:
            if os.path.exists(self.config_path):
                with open(self.config_path, "r", encoding="utf-8-sig") as f:
                    raw = json.load(f)
        except Exception:
            raw = {}

        raw.update(
            {
                "auth_host": host,
                "username": username,
                "password": password,
                "domain": "" if self.var_external.get() else "@tsinghua",
                "ac_id": ac_id,
                "check_interval_seconds": interval,
                "bypass_system_proxy": bool(self.var_bypass_proxy.get()),
                "show_notifications": bool(self.var_notify.get()),
            }
        )
        raw.setdefault("retry_interval_seconds", 12)
        raw.setdefault("auth_error_backoff_seconds", 300)
        raw.setdefault("timeout_seconds", 8)

        try:
            os.makedirs(os.path.dirname(os.path.abspath(self.config_path)), exist_ok=True)
            with open(self.config_path, "w", encoding="utf-8") as f:
                json.dump(raw, f, ensure_ascii=False, indent=2)
                f.write("\n")
        except OSError as e:
            messagebox.showerror("保存失败", f"写入配置文件失败：{e}", parent=self.root)
            return

        self.lbl_header_host.configure(text=host)
        self.lbl_save_hint.configure(text="已保存并立即生效", fg=COLOR_SUCCESS)
        self.root.after(3500, lambda: self.lbl_save_hint.configure(text=""))
        self.logger.info("已在界面保存配置 (账号: %s, 服务器: %s)", username, host)
        self.daemon.trigger_check_now(clear_backoff=True)

    def _on_toggle_startup_checkbox(self) -> None:
        want = self.var_startup.get()
        if want:
            ok, msg = install_startup()
        else:
            ok, msg = uninstall_startup()
        self.logger.info("%s", msg)
        if not ok:
            messagebox.showerror("开机自启设置失败", msg, parent=self.root)
        self.var_startup.set(is_startup_enabled())

    def _on_click_check_now(self) -> None:
        self.logger.info("用户点击“立即检查 / 登录”")
        self.daemon.trigger_check_now(clear_backoff=True)

    def _on_click_logout(self) -> None:
        if not messagebox.askyesno(
            "确认注销",
            "确定要注销当前设备的校园网登录吗？\n（注意：后台自动登录将在下一个检测周期重新上线，如需保持断开请先退出程序。）",
            parent=self.root,
        ):
            return

        def _do_logout():
            ok, msg = self.daemon.client.logout()
            self.logger.info("%s", msg)
            self.ui_events.put(("logout_done", (ok, msg)))

        threading.Thread(target=_do_logout, daemon=True).start()

    def _open_log_file(self) -> None:
        try:
            os.makedirs(os.path.dirname(LOG_FILE), exist_ok=True)
            if not os.path.exists(LOG_FILE):
                with open(LOG_FILE, "a", encoding="utf-8"):
                    pass
            subprocess.Popen(["notepad.exe", LOG_FILE])
        except Exception as e:
            messagebox.showerror("打开失败", f"无法打开日志文件：{e}", parent=self.root)

    def _clear_log_view(self) -> None:
        self.txt_log.configure(state="normal")
        self.txt_log.delete("1.0", "end")
        self.txt_log.configure(state="disabled")

    def _append_log_line(self, level: int, text: str) -> None:
        tag = "INFO"
        if level >= logging.ERROR:
            tag = "ERROR"
        elif level >= logging.WARNING:
            tag = "WARNING"

        self.txt_log.configure(state="normal")
        self.txt_log.insert("end", text + "\n", tag)
        # 限制日志显示行数，防止长期运行内存增长
        line_count = int(self.txt_log.index("end-1c").split(".")[0])
        if line_count > 350:
            self.txt_log.delete("1.0", f"{line_count - 300}.0")
        self.txt_log.see("end")
        self.txt_log.configure(state="disabled")

    def _load_recent_log_file(self) -> None:
        if not os.path.exists(LOG_FILE):
            return
        try:
            with open(LOG_FILE, "r", encoding="utf-8", errors="replace") as f:
                lines = f.readlines()[-40:]
            for raw in lines:
                line = raw.rstrip("\r\n")
                if not line:
                    continue
                lvl = logging.INFO
                if "[ERROR]" in line:
                    lvl = logging.ERROR
                elif "[WARNING]" in line:
                    lvl = logging.WARNING
                self._append_log_line(lvl, line)
        except Exception:
            pass

    def _render_snapshot(self, snap: DaemonSnapshot) -> None:
        state_map = {
            "online": (COLOR_SUCCESS, "校园网在线（正常）", f"当前通过 {self.daemon.config.auth_host} 认证在线"),
            "reconnecting": (COLOR_WARN, "正在自动重新登录...", "检测到登录失效，正在重新发起认证"),
            "offline": (COLOR_OFFLINE, "等待连接校园网...", snap.last_error or "暂无法访问认证服务器，接入后将自动登录"),
            "error": (COLOR_ERROR, "认证异常", snap.last_error or snap.summary),
            "starting": (COLOR_WARN, "正在初始化...", "准备检测校园网在线状态"),
        }
        dot_color, title, sub = state_map.get(snap.state, (COLOR_OFFLINE, snap.state, snap.summary))
        self.status_canvas.itemconfig(self.status_dot, fill=dot_color)
        self.lbl_status_title.configure(text=title, fg=dot_color if snap.state in ("online", "error") else COLOR_TEXT)
        self.lbl_status_sub.configure(text=sub[:86])

        self.metric_vars["username"].set(snap.username or self.daemon.config.full_username or "-")
        self.metric_vars["ip"].set(snap.ip or "-")
        self.metric_vars["used_flow"].set(
            format_bytes(snap.sum_bytes) if snap.state == "online" else "-"
        )
        self.metric_vars["used_time"].set(
            format_duration(snap.sum_seconds) if snap.state == "online" else "-"
        )
        self.metric_vars["balance"].set(
            f"{snap.balance:.2f} 元" if snap.state == "online" else "-"
        )
        self.metric_vars["devices"].set(
            f"{snap.device_total} 台" if snap.device_total and snap.state == "online" else "-"
        )
        self.metric_vars["login_count"].set(f"{snap.login_count} 次")
        self.metric_vars["last_check"].set(
            time.strftime("%H:%M:%S", time.localtime(snap.last_check_time))
            if snap.last_check_time
            else "尚未检测"
        )

    def _on_daemon_state_change(self, snap: DaemonSnapshot) -> None:
        self.ui_events.put(("state", snap))
        self.tray.post_state_update()

    def _on_daemon_notify(self, title: str, message: str) -> None:
        self.tray.post_notification(title, message)

    def _hide_to_tray(self) -> None:
        if not self.tray.available:
            self.root.iconify()
            return
        self.root.withdraw()
        if not self._minimized_hint_shown:
            self._minimized_hint_shown = True
            self.tray.post_notification(
                "清华校园网自动登录仍在后台运行",
                "程序已最小化到系统托盘持续守护，双击托盘图标可重新打开界面。",
            )

    def _show_window(self) -> None:
        try:
            self.root.deiconify()
            self.root.state("normal")
            self.root.lift()
            self.root.attributes("-topmost", True)
            self.root.after(120, lambda: self.root.attributes("-topmost", False))
            self.root.focus_force()
            self.var_startup.set(is_startup_enabled())
        except Exception:
            pass

    def _on_close_button(self) -> None:
        if self.tray.available:
            self._hide_to_tray()
        else:
            self._exit_application()

    def _exit_application(self) -> None:
        if self._exiting:
            return
        self._exiting = True
        self.logger.removeHandler(self._log_handler)
        self.daemon.stop()
        self.tray.shutdown()
        try:
            self.root.quit()
            self.root.destroy()
        except Exception:
            pass

    def _poll_queues(self) -> None:
        if self._exiting:
            return
        while True:
            try:
                ev, payload = self.ui_events.get_nowait()
            except queue.Empty:
                break
            if ev == "state" and isinstance(payload, DaemonSnapshot):
                self._render_snapshot(payload)
            elif ev == "show_window":
                self._show_window()
            elif ev == "refresh_startup":
                self.var_startup.set(is_startup_enabled())
            elif ev == "logout_done":
                ok, msg = payload  # type: ignore[misc]
                if ok:
                    messagebox.showinfo("注销成功", msg, parent=self.root)
                else:
                    messagebox.showwarning("注销结果", msg, parent=self.root)
            elif ev == "exit_app":
                self._exit_application()
                return

        while True:
            try:
                lvl, line = self.log_queue.get_nowait()
            except queue.Empty:
                break
            self._append_log_line(lvl, line)

        # 仅在状态快照变化时刷新界面，保持待机 CPU 接近 0%
        snap = self.daemon.get_snapshot()
        if snap != self._last_rendered_snap:
            self._render_snapshot(snap)
            self._last_rendered_snap = snap
        self.root.after(200, self._poll_queues)

    def run(self) -> int:
        self.tray.start()
        self.daemon.start_in_background()
        # 仅在已配置账号密码时允许启动直接最小化，首次使用直接显示设置界面方便填写账号密码
        if self.start_minimized and self.tray.available and self.daemon.config.has_credentials:
            self.root.withdraw()
        self.root.after(150, self._poll_queues)
        try:
            self.root.mainloop()
        finally:
            if not self._exiting:
                self._exit_application()
        return 0


def main(argv: Optional[list[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="清华大学校园网自动登录可视化界面")
    parser.add_argument(
        "config_pos", nargs="?", default=None, help="可选配置文件路径"
    )
    parser.add_argument(
        "--config", default=None, help="配置文件路径 (默认 config.json)"
    )
    parser.add_argument(
        "--minimized",
        action="store_true",
        help="启动后直接最小化到系统托盘（适合开机自启）",
    )
    args = parser.parse_args(argv)
    config_path = args.config or args.config_pos or DEFAULT_CONFIG_PATH

    enable_windows_dpi_awareness()

    lock = SingleInstanceLock()
    if not lock.acquire():
        # 已有实例运行：尝试唤起已有实例的主窗口
        if sys.platform == "win32":
            import ctypes.wintypes as wt

            user32 = ctypes.windll.user32
            user32.FindWindowW.argtypes = [wt.LPCWSTR, wt.LPCWSTR]
            user32.FindWindowW.restype = wt.HWND
            user32.PostMessageW.argtypes = [wt.HWND, wt.UINT, wt.WPARAM, wt.LPARAM]
            user32.PostMessageW.restype = wt.BOOL
            hwnd = user32.FindWindowW(TRAY_WINDOW_CLASS, None)
            if hwnd and not args.minimized:
                user32.PostMessageW(hwnd, WM_APP_SHOW_GUI, 0, 0)
        return 0

    try:
        app = TsinghuaAutoLoginGUI(
            config_path=config_path, start_minimized=args.minimized
        )
        return app.run()
    finally:
        lock.release()


if __name__ == "__main__":
    raise SystemExit(main())
