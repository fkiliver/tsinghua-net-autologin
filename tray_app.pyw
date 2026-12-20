#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
清华大学校园网自动登录 - Windows 系统托盘常驻程序

双击启动或在开机自启中由 pythonw.exe 无黑框运行：
  - 系统托盘实时显示状态圆点（绿=在线 / 黄=重连中 / 红=认证异常 / 灰=等待校园网）
  - 右键菜单：立即检查/登录、查看详细状态、编辑配置、打开日志、一键开关开机自启、退出
  - 自动监听电脑休眠唤醒 (WM_POWERBROADCAST) 并即时重检重连
  - 自动监听任务栏重启 (TaskbarCreated) 防止图标丢失
"""

from __future__ import annotations

import math
import os
import queue
import struct
import subprocess
import sys
import threading
import time
from typing import Optional

_SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
if _SCRIPT_DIR not in sys.path:
    sys.path.insert(0, _SCRIPT_DIR)

from tsinghua_auth import (
    AutoLoginDaemon,
    BASE_DIR,
    DEFAULT_CONFIG_PATH,
    DaemonSnapshot,
    LOG_FILE,
    SingleInstanceLock,
    format_bytes,
    format_duration,
    install_startup,
    is_startup_enabled,
    setup_logging,
    uninstall_startup,
)

ASSETS_DIR = os.path.join(BASE_DIR, "assets")
TRAY_WINDOW_CLASS = "TsinghuaAutoLoginTrayWnd"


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

    # DIB 像素按从底到顶存储，每像素 B, G, R, A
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

    # AND mask（每行按 4 字节对齐），透明像素置 1
    mask_row_bytes = ((size + 31) // 32) * 4
    and_mask = bytearray(mask_row_bytes * size)

    # BITMAPINFOHEADER (40 bytes), height = size * 2 (XOR + AND)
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

    # ICONDIR (6 bytes) + ICONDIRENTRY (16 bytes)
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
    os.makedirs(ASSETS_DIR, exist_ok=True)
    palette = {
        "online": (34, 197, 94),       # 翠绿
        "reconnecting": (245, 158, 11),  # 琥珀黄
        "starting": (245, 158, 11),
        "error": (239, 68, 68),        # 警示红
        "offline": (148, 163, 184),    # 灰蓝
    }
    paths: dict[str, str] = {}
    for state, rgb in palette.items():
        path = os.path.join(ASSETS_DIR, f"status_{state}.ico")
        if not os.path.exists(path):
            try:
                with open(path, "wb") as f:
                    f.write(_create_circle_ico_bytes(rgb))
            except OSError:
                pass
        paths[state] = path
    return paths


def _run_headless_fallback(config_path: str) -> int:
    logger = setup_logging(console=False)
    logger.warning("当前环境未安装 pywin32，自动切换为无界面纯后台守护模式。")
    daemon = AutoLoginDaemon(config_path=config_path, logger=logger)
    daemon.run_forever()
    return 0


def run_tray_app(config_path: str = DEFAULT_CONFIG_PATH) -> int:
    try:
        import win32api
        import win32con
        import win32gui
    except ImportError:
        return _run_headless_fallback(config_path)

    logger = setup_logging(console=False)
    instance_lock = SingleInstanceLock()
    if not instance_lock.acquire():
        # 已有实例运行：向已有实例发送提示或静默退出
        logger.info("检测到自动登录托盘程序已在运行中，本次重复启动已忽略。")
        return 0

    WM_TRAYICON = win32con.WM_USER + 20
    WM_APP_UPDATE_STATE = win32con.WM_USER + 21
    WM_APP_NOTIFY = win32con.WM_USER + 22
    WM_POWERBROADCAST = 0x0218
    PBT_APMRESUMESUSPEND = 0x0007
    PBT_APMRESUMEAUTOMATIC = 0x0012
    WM_TASKBARCREATED = win32gui.RegisterWindowMessage("TaskbarCreated")

    ID_STATUS_HEADER = 1000
    ID_CHECK_NOW = 1001
    ID_SHOW_DETAIL = 1002
    ID_OPEN_CONFIG = 1003
    ID_OPEN_LOG = 1004
    ID_TOGGLE_STARTUP = 1005
    ID_EXIT = 1006

    icon_paths = ensure_tray_icons()

    class TrayController:
        def __init__(self) -> None:
            self.hwnd: Optional[int] = None
            self.hicons: dict[str, int] = {}
            self.notify_queue: "queue.Queue[tuple[str, str]]" = queue.Queue()
            self.tray_added = False
            self.daemon = AutoLoginDaemon(
                config_path=config_path,
                logger=logger,
                on_state_change=self._on_daemon_state_change,
                on_notify=self._on_daemon_notify,
            )

        def _load_icons(self) -> None:
            fallback = win32gui.LoadIcon(0, win32con.IDI_APPLICATION)
            for state, path in icon_paths.items():
                if os.path.exists(path):
                    try:
                        hicon = win32gui.LoadImage(
                            0,
                            path,
                            win32con.IMAGE_ICON,
                            0,
                            0,
                            win32con.LR_LOADFROMFILE | win32con.LR_DEFAULTSIZE,
                        )
                        self.hicons[state] = hicon
                        continue
                    except Exception:
                        pass
                self.hicons[state] = fallback

        def _get_hicon(self, state: str) -> int:
            return self.hicons.get(
                state,
                self.hicons.get("starting")
                or win32gui.LoadIcon(0, win32con.IDI_APPLICATION),
            )

        def _format_tooltip(self, snap: DaemonSnapshot) -> str:
            # Windows NOTIFYICONDATA.szTip 上限 127 字符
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
                tip = "清华校园网自动登录 - 正在启动..."
            return tip[:124]

        def _add_or_update_tray(self, add: bool = False) -> None:
            if not self.hwnd:
                return
            snap = self.daemon.get_snapshot()
            flags = win32gui.NIF_ICON | win32gui.NIF_MESSAGE | win32gui.NIF_TIP
            nid = (
                self.hwnd,
                0,
                flags,
                WM_TRAYICON,
                self._get_hicon(snap.state),
                self._format_tooltip(snap),
            )
            try:
                if add or not self.tray_added:
                    win32gui.Shell_NotifyIcon(win32gui.NIM_ADD, nid)
                    self.tray_added = True
                else:
                    win32gui.Shell_NotifyIcon(win32gui.NIM_MODIFY, nid)
            except Exception as e:
                logger.debug("更新托盘图标失败: %s", e)

        def _show_balloon(self, title: str, message: str) -> None:
            if not self.hwnd or not self.tray_added:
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
                self._get_hicon(snap.state),
                self._format_tooltip(snap),
                message[:250],
                8000,
                title[:60],
                win32gui.NIIF_INFO,
            )
            try:
                win32gui.Shell_NotifyIcon(win32gui.NIM_MODIFY, nid)
            except Exception as e:
                logger.debug("弹出托盘气泡通知失败: %s", e)

        def _remove_tray(self) -> None:
            if self.hwnd and self.tray_added:
                try:
                    win32gui.Shell_NotifyIcon(win32gui.NIM_DELETE, (self.hwnd, 0))
                except Exception:
                    pass
                self.tray_added = False

        def _on_daemon_state_change(self, _snap: DaemonSnapshot) -> None:
            if self.hwnd:
                try:
                    win32gui.PostMessage(self.hwnd, WM_APP_UPDATE_STATE, 0, 0)
                except Exception:
                    pass

        def _on_daemon_notify(self, title: str, message: str) -> None:
            self.notify_queue.put((title, message))
            if self.hwnd:
                try:
                    win32gui.PostMessage(self.hwnd, WM_APP_NOTIFY, 0, 0)
                except Exception:
                    pass

        def _show_detail_dialog(self) -> None:
            snap = self.daemon.get_snapshot()
            cfg = self.daemon.config
            last_check = (
                time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(snap.last_check_time))
                if snap.last_check_time
                else "尚未检查"
            )
            last_login = (
                time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(snap.last_login_time))
                if snap.last_login_time
                else "本次运行尚未触发重连"
            )
            state_label = {
                "online": "在线（正常）",
                "reconnecting": "正在重新登录...",
                "offline": "未接入校园网（等待重连）",
                "error": "认证异常（等待冷却重试）",
                "starting": "初始化中...",
            }.get(snap.state, snap.state)

            lines = [
                f"当前状态：{state_label}",
                f"认证服务器：{cfg.auth_host}",
                f"账号：{snap.username or cfg.full_username}",
                f"当前 IP：{snap.ip or '未知'}",
            ]
            if snap.state == "online":
                lines.extend(
                    [
                        f"已用流量：{format_bytes(snap.sum_bytes)}",
                        f"在线时长：{format_duration(snap.sum_seconds)}",
                        f"账户余额：{snap.balance:.2f} 元",
                    ]
                )
                if snap.device_total:
                    lines.append(f"在线设备数：{snap.device_total} 台")
            if snap.last_error:
                lines.append(f"最近异常：{snap.last_error}")

            lines.extend(
                [
                    "",
                    f"检测间隔：每 {cfg.check_interval_seconds} 秒",
                    f"上次检测：{last_check}",
                    f"上次自动重连：{last_login}",
                    f"累计自动重连：{snap.login_count} 次",
                    f"开机自动启动：{'已开启' if is_startup_enabled() else '未开启'}",
                ]
            )
            text = "\n".join(lines)

            def _popup():
                win32api.MessageBox(
                    0,
                    text,
                    "清华大学校园网自动登录 - 运行状态",
                    win32con.MB_OK | win32con.MB_ICONINFORMATION | win32con.MB_SETFOREGROUND,
                )

            threading.Thread(target=_popup, daemon=True).start()

        def _open_file_in_notepad(self, path: str) -> None:
            try:
                if not os.path.exists(path):
                    os.makedirs(os.path.dirname(path), exist_ok=True)
                    with open(path, "a", encoding="utf-8"):
                        pass
                subprocess.Popen(["notepad.exe", path])
            except Exception as e:
                logger.error("打开文件 %s 失败: %s", path, e)

        def _toggle_startup(self) -> None:
            if is_startup_enabled():
                ok, msg = uninstall_startup()
            else:
                ok, msg = install_startup()
            logger.info("%s", msg)
            self._show_balloon("开机自启设置", msg if ok else f"操作失败: {msg}")

        def _show_context_menu(self) -> None:
            snap = self.daemon.get_snapshot()
            menu = win32gui.CreatePopupMenu()

            win32gui.AppendMenu(
                menu,
                win32con.MF_STRING | win32con.MF_GRAYED,
                ID_STATUS_HEADER,
                f"状态: {snap.summary[:60]}",
            )
            win32gui.AppendMenu(menu, win32con.MF_SEPARATOR, 0, "")
            win32gui.AppendMenu(menu, win32con.MF_STRING, ID_CHECK_NOW, "立即检查 / 重新登录")
            win32gui.AppendMenu(menu, win32con.MF_STRING, ID_SHOW_DETAIL, "查看详细状态")
            win32gui.AppendMenu(menu, win32con.MF_STRING, ID_OPEN_CONFIG, "编辑配置文件 (config.json)")
            win32gui.AppendMenu(menu, win32con.MF_STRING, ID_OPEN_LOG, "查看运行日志")
            win32gui.AppendMenu(menu, win32con.MF_SEPARATOR, 0, "")

            startup_flags = win32con.MF_STRING | (
                win32con.MF_CHECKED if is_startup_enabled() else win32con.MF_UNCHECKED
            )
            win32gui.AppendMenu(menu, startup_flags, ID_TOGGLE_STARTUP, "开机自动启动")
            win32gui.AppendMenu(menu, win32con.MF_SEPARATOR, 0, "")
            win32gui.AppendMenu(menu, win32con.MF_STRING, ID_EXIT, "退出")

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

        def _on_command(self, cmd_id: int) -> None:
            if cmd_id == ID_CHECK_NOW:
                logger.info("用户手动触发立即检查/重连")
                self.daemon.trigger_check_now(clear_backoff=True)
            elif cmd_id == ID_SHOW_DETAIL:
                self._show_detail_dialog()
            elif cmd_id == ID_OPEN_CONFIG:
                self._open_file_in_notepad(config_path)
            elif cmd_id == ID_OPEN_LOG:
                self._open_file_in_notepad(LOG_FILE)
            elif cmd_id == ID_TOGGLE_STARTUP:
                self._toggle_startup()
            elif cmd_id == ID_EXIT:
                logger.info("用户从托盘菜单退出程序")
                win32gui.DestroyWindow(self.hwnd)

        def _wnd_proc(self, hwnd, msg, wparam, lparam):
            if msg == WM_TASKBARCREATED:
                self._add_or_update_tray(add=True)
                return 0
            if msg == WM_APP_UPDATE_STATE:
                self._add_or_update_tray(add=False)
                return 0
            if msg == WM_APP_NOTIFY:
                while not self.notify_queue.empty():
                    try:
                        title, body = self.notify_queue.get_nowait()
                        self._show_balloon(title, body)
                    except queue.Empty:
                        break
                return 0
            if msg == WM_POWERBROADCAST:
                if wparam in (PBT_APMRESUMESUSPEND, PBT_APMRESUMEAUTOMATIC):
                    logger.info("收到系统休眠/睡眠唤醒事件，1.5秒后立即检查校园网登录状态")

                    def _delayed_wake():
                        time.sleep(1.5)
                        self.daemon.trigger_check_now(clear_backoff=True)

                    threading.Thread(target=_delayed_wake, daemon=True).start()
                return 1
            if msg == WM_TRAYICON:
                if lparam == win32con.WM_RBUTTONUP:
                    self._show_context_menu()
                elif lparam == win32con.WM_LBUTTONDBLCLK:
                    self._show_detail_dialog()
                return 0
            if msg == win32con.WM_COMMAND:
                self._on_command(win32api.LOWORD(wparam))
                return 0
            if msg in (win32con.WM_CLOSE, win32con.WM_ENDSESSION):
                self.daemon.stop()
                self._remove_tray()
                if msg == win32con.WM_CLOSE:
                    win32gui.DestroyWindow(hwnd)
                return 0
            if msg == win32con.WM_DESTROY:
                self.daemon.stop()
                self._remove_tray()
                win32gui.PostQuitMessage(0)
                return 0
            return win32gui.DefWindowProc(hwnd, msg, wparam, lparam)

        def run(self) -> int:
            self._load_icons()
            wc = win32gui.WNDCLASS()
            hinst = win32api.GetModuleHandle(None)
            wc.hInstance = hinst
            wc.lpszClassName = TRAY_WINDOW_CLASS
            wc.lpfnWndProc = self._wnd_proc

            try:
                class_atom = win32gui.RegisterClass(wc)
            except Exception:
                class_atom = TRAY_WINDOW_CLASS

            self.hwnd = win32gui.CreateWindow(
                class_atom,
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
            self._add_or_update_tray(add=True)
            self.daemon.start_in_background()

            try:
                win32gui.PumpMessages()
            finally:
                self.daemon.stop()
                self._remove_tray()
            return 0

    try:
        return TrayController().run()
    finally:
        instance_lock.release()


if __name__ == "__main__":
    cfg_arg = sys.argv[1] if len(sys.argv) > 1 else DEFAULT_CONFIG_PATH
    raise SystemExit(run_tray_app(cfg_arg))
