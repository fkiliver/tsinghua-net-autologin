#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
清华大学校园网自动登录与断线重连守护工具 (auth4.tsinghua.edu.cn / Srun4K)

纯 Python 标准库实现，零外部依赖。
协议严格对齐 auth4.tsinghua.edu.cn 现网前端逻辑：
  - /cgi-bin/rad_user_info  检测在线状态
  - /srun_portal_pc         自动获取 ac_id 与客户端 IP
  - /cgi-bin/get_challenge  获取动态 challenge token
  - /cgi-bin/srun_portal    提交加密认证请求 (HMAC-MD5 + XXTEA/xEncode + 自定义 Base64 + SHA1)
"""

from __future__ import annotations

import argparse
import base64
import ctypes
import dataclasses
import hashlib
import hmac
import json
import logging
from logging.handlers import RotatingFileHandler
import os
import re
import shutil
import signal
import ssl
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from typing import Any, Callable, Optional

if sys.platform == "win32":
    import winreg


APP_NAME = "TsinghuaNetAutoLogin"
STARTUP_REG_PATH = r"Software\Microsoft\Windows\CurrentVersion\Run"
SINGLE_INSTANCE_MUTEX = "Global\\TsinghuaAuth4AutoLoginMutex_v1"
TRAY_WINDOW_CLASS = "TsinghuaAutoLoginTrayWnd"
WM_APP_SHOW_GUI = 0x8001

def _resolve_base_dir() -> str:
    if getattr(sys, "frozen", False):
        return os.path.dirname(os.path.abspath(sys.executable))
    return os.path.dirname(os.path.abspath(__file__))


def _resolve_data_dir(base_dir: str) -> str:
    """优先使用程序所在目录（绿色便携模式）；若无写权限则回退到 LocalAppData。"""
    try:
        os.makedirs(os.path.join(base_dir, "logs"), exist_ok=True)
        probe = os.path.join(base_dir, "logs", ".write_probe")
        with open(probe, "w", encoding="utf-8") as f:
            f.write("")
        os.remove(probe)
        return base_dir
    except OSError:
        local_app = os.environ.get("LOCALAPPDATA") or os.path.expanduser("~")
        fallback = os.path.join(local_app, APP_NAME)
        os.makedirs(fallback, exist_ok=True)
        return fallback


BASE_DIR = _resolve_base_dir()
DATA_DIR = _resolve_data_dir(BASE_DIR)
DEFAULT_CONFIG_PATH = os.path.join(DATA_DIR, "config.json")
LOG_DIR = os.path.join(DATA_DIR, "logs")
LOG_FILE = os.path.join(LOG_DIR, "autologin.log")

USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/131.0.0.0 Safari/537.36"
)

# 清华 auth4.tsinghua.edu.cn 现网 lang.js 错误码映射
ERROR_MESSAGES: dict[str, str] = {
    "E2531": "用户不存在",
    "E2532": "两次认证间隔太短，需等待10秒后重试",
    "E2533": "密码错误次数超过限制，需等待5分钟后重试",
    "E2553": "账号或密码错误",
    "E2601": "非专用客户端限制",
    "E2606": "用户被禁用",
    "E2611": "当前设备非该账号绑定设备",
    "E2616": "用户已欠费",
    "E2620": "在线设备数量已达上限",
    "E2806": "找不到符合条件的产品",
    "E2807": "找不到符合条件的计费策略",
    "E2808": "找不到符合条件的控制策略",
    "E2833": "IP不在DHCP表中，需要重新获取IP地址",
    "E2840": "校内地址不允许访问外网",
    "E2841": "IP地址绑定错误",
    "E2842": "当前IP无需认证可直接上网",
    "E2843": "IP地址不在IP表中",
    "E2844": "IP地址在黑名单中",
    "E2901": "第三方认证接口返回错误（通常为账号或密码错误）",
    "ip_already_online_error": "当前IP已经在线",
    "not_online_error": "当前未登录或登录已失效",
}

# 遇到以下错误码时说明账号/密码/账户状态异常，拉长重试间隔防止触发封禁
CREDENTIAL_OR_ACCOUNT_ERRORS = {
    "E2531",
    "E2533",
    "E2553",
    "E2606",
    "E2611",
    "E2616",
    "E2844",
    "E2901",
}

STD_B64_ALPHABET = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/"
SRUN_B64_ALPHABET = "LVoJPiCN2R8G90yg+hmFHuacZ1OWMnrsSTXkYpUq/3dlbfKwv6xztjI7DeBE45QA"
SRUN_B64_TRANS = str.maketrans(STD_B64_ALPHABET, SRUN_B64_ALPHABET)


def setup_logging(log_file: str = LOG_FILE, console: bool = True) -> logging.Logger:
    os.makedirs(os.path.dirname(log_file), exist_ok=True)
    logger = logging.getLogger("tsinghua_auth")
    if logger.handlers:
        return logger
    logger.setLevel(logging.INFO)
    fmt = logging.Formatter(
        "%(asctime)s [%(levelname)s] %(message)s", datefmt="%Y-%m-%d %H:%M:%S"
    )
    file_handler = RotatingFileHandler(
        log_file, maxBytes=2 * 1024 * 1024, backupCount=3, encoding="utf-8"
    )
    file_handler.setFormatter(fmt)
    logger.addHandler(file_handler)

    if console and sys.stdout is not None:
        stream_handler = logging.StreamHandler(sys.stdout)
        stream_handler.setFormatter(fmt)
        logger.addHandler(stream_handler)

    return logger


def format_bytes(num_bytes: float | int) -> str:
    try:
        val = float(num_bytes)
    except (TypeError, ValueError):
        return "0 B"
    units = ["B", "KB", "MB", "GB", "TB"]
    idx = 0
    while val >= 1000.0 and idx < len(units) - 1:
        val /= 1000.0
        idx += 1
    return f"{val:.2f} {units[idx]}"


def format_duration(seconds: float | int) -> str:
    try:
        total = max(0, int(seconds))
    except (TypeError, ValueError):
        return "0秒"
    days, rem = divmod(total, 86400)
    hours, rem = divmod(rem, 3600)
    minutes, secs = divmod(rem, 60)
    parts = []
    if days:
        parts.append(f"{days}天")
    if hours:
        parts.append(f"{hours}小时")
    if minutes:
        parts.append(f"{minutes}分")
    if secs or not parts:
        parts.append(f"{secs}秒")
    return "".join(parts)


class SrunCrypto:
    """深澜 Srun4K 认证加密算法实现（与 auth4.tsinghua.edu.cn Portal.js 逐字节一致）。"""

    @staticmethod
    def _str_to_uint32_list(text: str, include_length: bool) -> list[int]:
        length = len(text)
        result: list[int] = []
        for i in range(0, length, 4):
            val = ord(text[i]) & 0xFF
            if i + 1 < length:
                val |= (ord(text[i + 1]) & 0xFF) << 8
            if i + 2 < length:
                val |= (ord(text[i + 2]) & 0xFF) << 16
            if i + 3 < length:
                val |= (ord(text[i + 3]) & 0xFF) << 24
            result.append(val & 0xFFFFFFFF)
        if include_length:
            result.append(length & 0xFFFFFFFF)
        return result

    @staticmethod
    def _uint32_list_to_bytes(words: list[int], include_length: bool) -> bytes:
        d = len(words)
        c = (d - 1) << 2
        if include_length:
            m = words[d - 1]
            if m < c - 3 or m > c:
                return b""
            c = m
        buf = bytearray()
        for word in words:
            buf.append(word & 0xFF)
            buf.append((word >> 8) & 0xFF)
            buf.append((word >> 16) & 0xFF)
            buf.append((word >> 24) & 0xFF)
        return bytes(buf[:c]) if include_length else bytes(buf)

    @classmethod
    def xencode(cls, msg: str, key: str) -> bytes:
        if msg == "":
            return b""
        v = cls._str_to_uint32_list(msg, True)
        k = cls._str_to_uint32_list(key, False)
        while len(k) < 4:
            k.append(0)
        n = len(v) - 1
        z = v[n]
        y = v[0]
        c = 0x86014019 | 0x183639A0  # 0x9E3779B9
        q = 6 + 52 // (n + 1)
        d = 0
        while q > 0:
            q -= 1
            d = (d + c) & 0xFFFFFFFF
            e = (d >> 2) & 3
            for p in range(n):
                y = v[p + 1]
                m = (z >> 5) ^ ((y << 2) & 0xFFFFFFFF)
                m = (m + (((y >> 3) ^ ((z << 4) & 0xFFFFFFFF)) ^ (d ^ y))) & 0xFFFFFFFF
                m = (m + (k[(p & 3) ^ e] ^ z)) & 0xFFFFFFFF
                z = v[p] = (v[p] + m) & 0xFFFFFFFF
            y = v[0]
            m = (z >> 5) ^ ((y << 2) & 0xFFFFFFFF)
            m = (m + (((y >> 3) ^ ((z << 4) & 0xFFFFFFFF)) ^ (d ^ y))) & 0xFFFFFFFF
            m = (m + (k[(n & 3) ^ e] ^ z)) & 0xFFFFFFFF
            z = v[n] = (v[n] + m) & 0xFFFFFFFF
        return cls._uint32_list_to_bytes(v, False)

    @staticmethod
    def custom_b64encode(data: bytes) -> str:
        return base64.b64encode(data).decode("ascii").translate(SRUN_B64_TRANS)

    @staticmethod
    def hmac_md5(password: str, token: str) -> str:
        return hmac.new(
            token.encode("utf-8"), password.encode("utf-8"), hashlib.md5
        ).hexdigest()

    @classmethod
    def encode_user_info(
        cls,
        username: str,
        password: str,
        ip: str,
        ac_id: str,
        token: str,
        enc_ver: str = "srun_bx1",
    ) -> str:
        info_obj = {
            "username": username,
            "password": password,
            "ip": ip,
            "acid": str(ac_id),
            "enc_ver": enc_ver,
        }
        info_json = json.dumps(info_obj, separators=(",", ":"), ensure_ascii=False)
        encrypted = cls.xencode(info_json, token)
        return "{SRBX1}" + cls.custom_b64encode(encrypted)

    @staticmethod
    def calc_chksum(
        token: str,
        username: str,
        hmd5: str,
        ac_id: str,
        ip: str,
        n: int,
        type_val: int,
        info_encoded: str,
    ) -> str:
        chkstr = (
            f"{token}{username}"
            f"{token}{hmd5}"
            f"{token}{ac_id}"
            f"{token}{ip}"
            f"{token}{n}"
            f"{token}{type_val}"
            f"{token}{info_encoded}"
        )
        return hashlib.sha1(chkstr.encode("utf-8")).hexdigest()


@dataclasses.dataclass
class AuthConfig:
    auth_host: str = "auth4.tsinghua.edu.cn"
    username: str = ""
    password: str = ""
    domain: str = ""
    ac_id: str = "auto"
    check_interval_seconds: int = 15
    retry_interval_seconds: int = 12
    auth_error_backoff_seconds: int = 300
    timeout_seconds: int = 8
    bypass_system_proxy: bool = True
    show_notifications: bool = True

    @classmethod
    def from_file(cls, path: str) -> "AuthConfig":
        if not os.path.exists(path):
            parent_dir = os.path.dirname(os.path.abspath(path))
            os.makedirs(parent_dir, exist_ok=True)
            example_path = os.path.join(parent_dir, "config.example.json")
            if os.path.exists(example_path):
                shutil.copyfile(example_path, path)
            else:
                default_data = {
                    "auth_host": "auth4.tsinghua.edu.cn",
                    "username": "",
                    "password": "",
                    "domain": "",
                    "ac_id": "auto",
                    "check_interval_seconds": 15,
                    "retry_interval_seconds": 12,
                    "auth_error_backoff_seconds": 300,
                    "timeout_seconds": 8,
                    "bypass_system_proxy": True,
                    "show_notifications": True,
                }
                with open(path, "w", encoding="utf-8") as f:
                    json.dump(default_data, f, ensure_ascii=False, indent=2)
                    f.write("\n")
        with open(path, "r", encoding="utf-8-sig") as f:
            raw = json.load(f)

        host = str(raw.get("auth_host", "auth4.tsinghua.edu.cn")).strip()
        host = re.sub(r"^https?://", "", host, flags=re.IGNORECASE).strip("/")

        domain = str(raw.get("domain", "")).strip()
        if domain and not domain.startswith("@"):
            domain = "@" + domain

        ac_id = str(raw.get("ac_id", "auto")).strip() or "auto"

        return cls(
            auth_host=host or "auth4.tsinghua.edu.cn",
            username=str(raw.get("username", "")).strip(),
            password=str(raw.get("password", "")),
            domain=domain,
            ac_id=ac_id,
            check_interval_seconds=max(5, int(raw.get("check_interval_seconds", 15))),
            retry_interval_seconds=max(11, int(raw.get("retry_interval_seconds", 12))),
            auth_error_backoff_seconds=max(
                30, int(raw.get("auth_error_backoff_seconds", 300))
            ),
            timeout_seconds=max(3, int(raw.get("timeout_seconds", 8))),
            bypass_system_proxy=bool(raw.get("bypass_system_proxy", True)),
            show_notifications=bool(raw.get("show_notifications", True)),
        )

    @property
    def full_username(self) -> str:
        return f"{self.username}{self.domain}"

    @property
    def has_credentials(self) -> bool:
        return bool(
            self.username
            and self.password
            and self.username != "your_username"
            and self.password != "your_password"
        )


@dataclasses.dataclass
class OnlineStatus:
    reachable: bool
    is_online: bool
    username: str = ""
    ip: str = ""
    domain: str = ""
    sum_bytes: int = 0
    sum_seconds: int = 0
    balance: float = 0.0
    device_total: str = ""
    error_code: str = ""
    error_message: str = ""
    raw: dict[str, Any] = dataclasses.field(default_factory=dict)


@dataclasses.dataclass
class LoginResult:
    success: bool
    already_online: bool = False
    is_credential_error: bool = False
    error_code: str = ""
    message: str = ""
    ip: str = ""
    ac_id: str = ""
    raw: dict[str, Any] = dataclasses.field(default_factory=dict)


class _NoRedirectHandler(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def parse_jsonp(text: str) -> dict[str, Any]:
    stripped = text.strip()
    if stripped.startswith("{") and stripped.endswith("}"):
        return json.loads(stripped)
    start = stripped.find("(")
    end = stripped.rfind(")")
    if start != -1 and end > start:
        return json.loads(stripped[start + 1 : end])
    raise ValueError(f"无法解析 JSONP 响应: {stripped[:200]}")


def translate_srun_error(res: dict[str, Any]) -> tuple[str, str]:
    """提取并翻译深澜错误码与中文提示。"""
    ecode = str(res.get("ecode", "") or "").strip()
    error = str(res.get("error", "") or "").strip()
    error_msg = str(res.get("error_msg", "") or "").strip()
    ploy_msg = str(res.get("ploy_msg", "") or "").strip()

    combined = " ".join(x for x in [ecode, error, error_msg, ploy_msg] if x)
    # 尝试提取形如 E2553 / E2620 / E2901 的错误码
    m = re.search(r"\b(E\d{4})\b", combined)
    code = m.group(1) if m else (ecode if ecode and ecode != "0" else error)

    if "LdapBindError" in combined or "ldapFirstEntryError" in combined:
        return "E2901", "账号或密码错误 (LDAP校验失败)"
    if code in ERROR_MESSAGES:
        detail = ERROR_MESSAGES[code]
        if error_msg and error_msg not in (code, detail):
            return code, f"{detail} ({error_msg})"
        return code, detail
    if error_msg in ERROR_MESSAGES:
        return error_msg, ERROR_MESSAGES[error_msg]
    if error in ERROR_MESSAGES:
        return error, ERROR_MESSAGES[error]

    fallback = error_msg or ploy_msg or error or "未知认证响应"
    return code or "UNKNOWN", fallback


class TsinghuaAuthClient:
    """清华大学校园网 auth4.tsinghua.edu.cn HTTP 客户端。"""

    def __init__(self, config: AuthConfig, logger: Optional[logging.Logger] = None):
        self.config = config
        self.logger = logger or logging.getLogger("tsinghua_auth")
        self._last_ac_id: str = "1"
        self._preferred_scheme: str = "https"

        # 构造直连 opener（绕过系统代理，防止代理软件导致无法访问校园网网关）
        self._ssl_ctx = ssl.create_default_context()
        self._ssl_ctx_unverified = ssl._create_unverified_context()

    def _build_opener(
        self, follow_redirects: bool = True, verify_ssl: bool = True
    ) -> urllib.request.OpenerDirector:
        handlers: list[Any] = []
        if self.config.bypass_system_proxy:
            handlers.append(urllib.request.ProxyHandler({}))
        handlers.append(
            urllib.request.HTTPSHandler(
                context=self._ssl_ctx if verify_ssl else self._ssl_ctx_unverified
            )
        )
        if not follow_redirects:
            handlers.append(_NoRedirectHandler())
        return urllib.request.build_opener(*handlers)

    def _http_get(
        self,
        url: str,
        params: Optional[dict[str, Any]] = None,
        follow_redirects: bool = True,
        timeout: Optional[int] = None,
    ) -> tuple[str, int, dict[str, str], str]:
        if params:
            query = urllib.parse.urlencode(params)
            sep = "&" if "?" in url else "?"
            url = f"{url}{sep}{query}"

        req = urllib.request.Request(
            url,
            headers={
                "User-Agent": USER_AGENT,
                "Accept": "*/*",
                "Cache-Control": "no-cache",
                "Pragma": "no-cache",
            },
        )
        eff_timeout = timeout or self.config.timeout_seconds

        def _do_request(verify_ssl: bool):
            opener = self._build_opener(
                follow_redirects=follow_redirects, verify_ssl=verify_ssl
            )
            try:
                with opener.open(req, timeout=eff_timeout) as resp:
                    final_url = resp.geturl()
                    status = getattr(resp, "status", 200)
                    headers = dict(resp.headers.items())
                    body = resp.read().decode("utf-8", errors="replace")
                    return final_url, status, headers, body
            except urllib.error.HTTPError as e:
                if not follow_redirects and e.code in (301, 302, 303, 307, 308):
                    headers = dict(e.headers.items())
                    body = ""
                    try:
                        body = e.read().decode("utf-8", errors="replace")
                    except Exception:
                        pass
                    return url, e.code, headers, body
                raise

        try:
            return _do_request(verify_ssl=True)
        except urllib.error.URLError as e:
            if isinstance(e.reason, ssl.SSLError) and url.startswith("https://"):
                self.logger.debug("HTTPS 证书校验异常，尝试兼容模式重连: %s", e)
                return _do_request(verify_ssl=False)
            raise

    def _request_auth_api(
        self, path: str, params: Optional[dict[str, Any]] = None
    ) -> tuple[str, str]:
        """向 auth4.tsinghua.edu.cn 发起请求，HTTPS 失败时自动回退 HTTP。"""
        schemes = (
            ["https", "http"]
            if self._preferred_scheme == "https"
            else ["http", "https"]
        )
        last_err: Optional[Exception] = None
        for scheme in schemes:
            url = f"{scheme}://{self.config.auth_host}{path}"
            try:
                final_url, _, _, body = self._http_get(url, params=params)
                self._preferred_scheme = scheme
                return final_url, body
            except Exception as e:
                last_err = e
        assert last_err is not None
        raise last_err

    def _jsonp_call(self, path: str, params: dict[str, Any]) -> dict[str, Any]:
        ts_ms = int(time.time() * 1000)
        cb = f"jQuery1124{ts_ms}_{ts_ms}"
        req_params = {"callback": cb, **params, "_": ts_ms}
        _, body = self._request_auth_api(path, params=req_params)
        return parse_jsonp(body)

    def check_online(self) -> OnlineStatus:
        """通过 /cgi-bin/rad_user_info 查询当前是否已认证在线。"""
        try:
            data = self._jsonp_call("/cgi-bin/rad_user_info", {})
        except Exception as e:
            return OnlineStatus(
                reachable=False,
                is_online=False,
                error_code="NETWORK_UNREACHABLE",
                error_message=f"无法连接认证服务器 {self.config.auth_host}: {e}",
            )

        err = str(data.get("error", "") or "").strip()
        user_name = str(data.get("user_name", "") or "").strip()

        if err == "ok" and user_name:
            return OnlineStatus(
                reachable=True,
                is_online=True,
                username=user_name,
                ip=str(data.get("online_ip", "") or ""),
                domain=str(data.get("domain", "") or ""),
                sum_bytes=int(data.get("sum_bytes", 0) or 0),
                sum_seconds=int(data.get("sum_seconds", 0) or 0),
                balance=float(data.get("user_balance", 0.0) or 0.0),
                device_total=str(data.get("online_device_total", "") or ""),
                raw=data,
            )

        code, msg = translate_srun_error(data)
        return OnlineStatus(
            reachable=True,
            is_online=False,
            ip=str(data.get("online_ip", "") or data.get("client_ip", "") or ""),
            error_code=code,
            error_message=msg,
            raw=data,
        )

    @staticmethod
    def _extract_ac_id_from_text(text: str) -> Optional[str]:
        for pattern in (
            r"ac_id=(\d+)",
            r"index_(\d+)\.html",
            r"acid\s*:\s*['\"](\d+)['\"]",
        ):
            m = re.search(pattern, text)
            if m:
                return m.group(1)
        return None

    @staticmethod
    def _extract_ip_from_portal_html(html: str) -> str:
        m = re.search(r"\bip\s*:\s*['\"]([0-9a-fA-F\.:]+)['\"]", html)
        return m.group(1) if m else ""

    def discover_portal_params(self) -> tuple[str, str]:
        """自动探测当前网络环境的 ac_id 与本机认证 IP。"""
        ac_id: Optional[str] = None
        client_ip: str = ""

        if self.config.ac_id and self.config.ac_id.lower() != "auto":
            ac_id = self.config.ac_id
        else:
            # 1) 未认证状态下探测校园网 AC 重定向（如无线网不同接入区域的 ac_id）
            try:
                _, code, headers, body = self._http_get(
                    "http://www.tsinghua.edu.cn/",
                    follow_redirects=False,
                    timeout=min(3, self.config.timeout_seconds),
                )
                location = headers.get("Location") or headers.get("location") or ""
                if self.config.auth_host.lower() in location.lower():
                    ac_id = self._extract_ac_id_from_text(location)
                if not ac_id and self.config.auth_host.lower() in body.lower():
                    ac_id = self._extract_ac_id_from_text(body)
            except Exception:
                pass

            # 2) 直接访问 auth4.tsinghua.edu.cn 入口页解析重定向 / meta refresh 中的 ac_id
            if not ac_id:
                try:
                    final_url, body = self._request_auth_api("/")
                    ac_id = self._extract_ac_id_from_text(
                        final_url
                    ) or self._extract_ac_id_from_text(body)
                except Exception as e:
                    self.logger.debug("探测入口页 ac_id 失败: %s", e)

        if not ac_id:
            ac_id = self._last_ac_id or "1"

        # 3) 请求 /srun_portal_pc 读取 CONFIG 中的精确 acid 与 ip
        try:
            _, portal_html = self._request_auth_api(
                "/srun_portal_pc", params={"ac_id": ac_id, "theme": "pro"}
            )
            html_ac_id = self._extract_ac_id_from_text(portal_html)
            if html_ac_id and (
                not self.config.ac_id or self.config.ac_id.lower() == "auto"
            ):
                ac_id = html_ac_id
            client_ip = self._extract_ip_from_portal_html(portal_html)
        except Exception as e:
            self.logger.debug("读取 srun_portal_pc CONFIG 失败: %s", e)

        self._last_ac_id = ac_id
        return ac_id, client_ip

    def get_challenge(self, username: str, ip: str = "") -> tuple[str, str]:
        """调用 /cgi-bin/get_challenge 获取动态 token 与服务器识别的 client_ip。"""
        res = self._jsonp_call(
            "/cgi-bin/get_challenge", {"username": username, "ip": ip}
        )
        if res.get("error") != "ok" or not res.get("challenge"):
            code, msg = translate_srun_error(res)
            raise RuntimeError(f"获取 challenge 失败 [{code}]: {msg}")
        token = str(res["challenge"])
        resolved_ip = str(res.get("client_ip") or res.get("online_ip") or ip or "")
        return token, resolved_ip

    def login(self) -> LoginResult:
        """执行完整清华大学校园网登录流程。"""
        if (
            not self.config.username
            or not self.config.password
            or self.config.username == "your_username"
            or self.config.password == "your_password"
        ):
            return LoginResult(
                success=False,
                is_credential_error=True,
                error_code="CONFIG_EMPTY",
                message="请先在 config.json 中填写你的校园网账号和密码",
            )

        full_username = self.config.full_username
        password = self.config.password

        try:
            ac_id, ip = self.discover_portal_params()
            token, resolved_ip = self.get_challenge(full_username, ip=ip)

            # 若初次请求未带 IP，拿到服务器返回的真实 client_ip 后再用精确 IP 拿一次 token，确保严格匹配
            if not ip and resolved_ip:
                ip = resolved_ip
                token, resolved_ip = self.get_challenge(full_username, ip=ip)
            elif resolved_ip:
                ip = resolved_ip

            n = 200
            type_val = 1
            hmd5 = SrunCrypto.hmac_md5(password, token)
            info_encoded = SrunCrypto.encode_user_info(
                username=full_username,
                password=password,
                ip=ip,
                ac_id=ac_id,
                token=token,
                enc_ver="srun_bx1",
            )
            chksum = SrunCrypto.calc_chksum(
                token=token,
                username=full_username,
                hmd5=hmd5,
                ac_id=ac_id,
                ip=ip,
                n=n,
                type_val=type_val,
                info_encoded=info_encoded,
            )

            params = {
                "action": "login",
                "username": full_username,
                "password": "{MD5}" + hmd5,
                "os": "Windows 10",
                "name": "Windows",
                "double_stack": 0,
                "chksum": chksum,
                "info": info_encoded,
                "ac_id": ac_id,
                "ip": ip,
                "n": n,
                "type": type_val,
            }
            res = self._jsonp_call("/cgi-bin/srun_portal", params)
        except Exception as e:
            return LoginResult(
                success=False,
                error_code="REQUEST_ERROR",
                message=f"登录请求异常: {e}",
            )

        err = str(res.get("error", "") or "").strip()
        suc_msg = str(res.get("suc_msg", "") or "").strip()
        ploy_msg = str(res.get("ploy_msg", "") or "").strip()

        if err == "ok":
            already = suc_msg == "ip_already_online_error"
            detail = "当前IP已在线" if already else "登录成功"
            if ploy_msg and not ploy_msg.startswith("E0000"):
                detail = f"{detail} ({ploy_msg})"
            return LoginResult(
                success=True,
                already_online=already,
                message=detail,
                ip=str(res.get("client_ip") or res.get("online_ip") or ip),
                ac_id=ac_id,
                raw=res,
            )

        code, msg = translate_srun_error(res)
        if code == "ip_already_online_error" or code == "E2842":
            return LoginResult(
                success=True,
                already_online=True,
                error_code=code,
                message=msg,
                ip=ip,
                ac_id=ac_id,
                raw=res,
            )

        return LoginResult(
            success=False,
            is_credential_error=(code in CREDENTIAL_OR_ACCOUNT_ERRORS),
            error_code=code,
            message=msg,
            ip=ip,
            ac_id=ac_id,
            raw=res,
        )

    def logout(self) -> tuple[bool, str]:
        """手动注销当前 IP（仅在用户主动调用 --logout 时使用）。"""
        status = self.check_online()
        ac_id, ip = self.discover_portal_params()
        target_ip = status.ip or ip
        target_user = status.username or self.config.full_username
        try:
            res = self._jsonp_call(
                "/cgi-bin/srun_portal",
                {
                    "action": "logout",
                    "username": target_user,
                    "ip": target_ip,
                    "ac_id": ac_id,
                },
            )
        except Exception as e:
            return False, f"注销请求失败: {e}"
        if res.get("error") == "ok":
            return True, f"注销成功 (IP: {target_ip})"
        code, msg = translate_srun_error(res)
        return False, f"注销失败 [{code}]: {msg}"


@dataclasses.dataclass
class DaemonSnapshot:
    state: str = "starting"  # starting | online | reconnecting | offline | error
    summary: str = "正在初始化..."
    username: str = ""
    ip: str = ""
    domain: str = ""
    sum_bytes: int = 0
    sum_seconds: int = 0
    balance: float = 0.0
    device_total: str = ""
    last_check_time: float = 0.0
    last_login_time: float = 0.0
    login_count: int = 0
    last_error: str = ""
    next_retry_at: float = 0.0


class AutoLoginDaemon:
    """后台持续监测并自动重连的守护引擎。"""

    def __init__(
        self,
        config_path: str = DEFAULT_CONFIG_PATH,
        logger: Optional[logging.Logger] = None,
        on_state_change: Optional[Callable[[DaemonSnapshot], None]] = None,
        on_notify: Optional[Callable[[str, str], None]] = None,
    ):
        self.config_path = os.path.abspath(config_path)
        self.logger = logger or setup_logging()
        self.on_state_change = on_state_change
        self.on_notify = on_notify

        self._lock = threading.RLock()
        self._stop_event = threading.Event()
        self._wake_event = threading.Event()
        self._thread: Optional[threading.Thread] = None

        self._config_mtime: float = 0.0
        self.config = self._load_config()
        self.client = TsinghuaAuthClient(self.config, logger=self.logger)
        self.snapshot = DaemonSnapshot(username=self.config.username)

        self._last_login_attempt_ts: float = 0.0
        self._backoff_until_ts: float = 0.0
        self._consecutive_unreachable: int = 0

    def _load_config(self) -> AuthConfig:
        cfg = AuthConfig.from_file(self.config_path)
        try:
            self._config_mtime = os.path.getmtime(self.config_path)
        except OSError:
            self._config_mtime = 0.0
        return cfg

    def _reload_config_if_changed(self) -> bool:
        try:
            mtime = os.path.getmtime(self.config_path)
        except OSError:
            return False
        if mtime != self._config_mtime:
            try:
                new_cfg = AuthConfig.from_file(self.config_path)
                self.config = new_cfg
                self.client = TsinghuaAuthClient(self.config, logger=self.logger)
                self._config_mtime = mtime
                # 用户更新配置后立刻重置凭据退避，方便改完密码马上生效
                self._backoff_until_ts = 0.0
                self.logger.info(
                    "检测到 config.json 已更新，已重新加载配置 (账号: %s, 服务器: %s)",
                    self.config.full_username,
                    self.config.auth_host,
                )
                return True
            except Exception as e:
                self.logger.error("重新加载 config.json 失败: %s", e)
        return False

    def get_snapshot(self) -> DaemonSnapshot:
        with self._lock:
            return dataclasses.replace(self.snapshot)

    def _update_snapshot(self, **kwargs: Any) -> None:
        with self._lock:
            prev_state = self.snapshot.state
            for k, v in kwargs.items():
                setattr(self.snapshot, k, v)
            snap = dataclasses.replace(self.snapshot)
        if self.on_state_change and (
            snap.state != prev_state or "summary" in kwargs or "ip" in kwargs
        ):
            try:
                self.on_state_change(snap)
            except Exception:
                pass

    def _notify(self, title: str, message: str) -> None:
        if self.config.show_notifications and self.on_notify:
            try:
                self.on_notify(title, message)
            except Exception:
                pass

    def trigger_check_now(self, clear_backoff: bool = False) -> None:
        if clear_backoff:
            self._backoff_until_ts = 0.0
        self._wake_event.set()

    def check_and_ensure_online(self, force_login_check: bool = False) -> bool:
        """执行一次检测；如已失效则自动登录。返回当前是否在线。"""
        self._reload_config_if_changed()
        now = time.time()

        status = self.client.check_online()

        if not status.reachable:
            self._consecutive_unreachable += 1
            if self._consecutive_unreachable in (1, 5) or (
                self._consecutive_unreachable % 30 == 0
            ):
                self.logger.warning(
                    "无法访问 %s（可能尚未连接校园网或网络切换中），将持续等待重试: %s",
                    self.config.auth_host,
                    status.error_message,
                )
            self._update_snapshot(
                state="offline",
                summary="等待连接校园网...",
                last_check_time=now,
                last_error=status.error_message,
            )
            return False

        self._consecutive_unreachable = 0

        if status.is_online:
            prev_state = self.get_snapshot().state
            if prev_state != "online":
                self.logger.info(
                    "当前校园网在线 | 账号: %s | IP: %s | 已用流量: %s | 在线时长: %s",
                    status.username,
                    status.ip,
                    format_bytes(status.sum_bytes),
                    format_duration(status.sum_seconds),
                )
            self._backoff_until_ts = 0.0
            self._update_snapshot(
                state="online",
                summary=f"在线 ({status.username} | {status.ip})",
                username=status.username,
                ip=status.ip,
                domain=status.domain,
                sum_bytes=status.sum_bytes,
                sum_seconds=status.sum_seconds,
                balance=status.balance,
                device_total=status.device_total,
                last_check_time=now,
                last_error="",
                next_retry_at=0.0,
            )
            return True

        # 已连上校园网，但当前未认证 / 登录已失效
        if not self.config.has_credentials:
            self._update_snapshot(
                state="error",
                summary="请先配置校园网账号和密码",
                last_check_time=now,
                last_error="尚未填写账号或密码，请在主界面输入后点击“保存配置并应用”",
            )
            return False

        if not force_login_check and now < self._backoff_until_ts:
            remain = int(self._backoff_until_ts - now)
            self._update_snapshot(
                state="error",
                summary=f"认证异常，{remain}秒后重试",
                last_check_time=now,
                next_retry_at=self._backoff_until_ts,
            )
            return False

        # 避免触发深澜 E2532 (两次认证间隔不足10秒)
        since_last_attempt = now - self._last_login_attempt_ts
        if since_last_attempt < self.config.retry_interval_seconds:
            wait_sec = self.config.retry_interval_seconds - since_last_attempt
            self.logger.info("距离上次认证过近，等待 %.1f 秒后发起登录...", wait_sec)
            if self._stop_event.wait(wait_sec):
                return False

        self.logger.info(
            "检测到登录已失效 (%s)，正在使用账号 %s 自动登录 %s ...",
            status.error_message,
            self.config.full_username,
            self.config.auth_host,
        )
        self._update_snapshot(
            state="reconnecting",
            summary="登录失效，正在自动重新登录...",
            last_check_time=time.time(),
        )

        self._last_login_attempt_ts = time.time()
        result = self.client.login()

        if result.success:
            # 登录后短暂停顿再查一次 rad_user_info 拿到完整流量/IP信息
            time.sleep(0.6)
            post = self.client.check_online()
            snap = self.get_snapshot()
            new_count = snap.login_count + (0 if result.already_online else 1)
            final_ip = post.ip or result.ip
            final_user = post.username or self.config.username
            self.logger.info(
                "自动登录成功! | 账号: %s | IP: %s | ac_id: %s | 详情: %s",
                final_user,
                final_ip,
                result.ac_id,
                result.message,
            )
            self._backoff_until_ts = 0.0
            self._update_snapshot(
                state="online",
                summary=f"在线 ({final_user} | {final_ip})",
                username=final_user,
                ip=final_ip,
                domain=post.domain,
                sum_bytes=post.sum_bytes,
                sum_seconds=post.sum_seconds,
                balance=post.balance,
                device_total=post.device_total,
                last_check_time=time.time(),
                last_login_time=time.time(),
                login_count=new_count,
                last_error="",
                next_retry_at=0.0,
            )
            self._notify(
                "清华校园网已自动重连",
                f"账号 {final_user} 登录成功\nIP: {final_ip}",
            )
            return True

        # 登录失败处理
        if result.is_credential_error:
            backoff = self.config.auth_error_backoff_seconds
            self._backoff_until_ts = time.time() + backoff
            self.logger.error(
                "自动登录失败 [%s]: %s。为避免账号被锁定，将冷却 %d 秒（修改 config.json 后会立即重试）",
                result.error_code,
                result.message,
                backoff,
            )
            self._notify(
                "清华校园网登录失败",
                f"[{result.error_code}] {result.message}\n请检查 config.json 中的账号或密码",
            )
        elif result.error_code == "E2620":
            backoff = 60
            self._backoff_until_ts = time.time() + backoff
            self.logger.error(
                "自动登录失败 [E2620]: %s。60秒后重试", result.message
            )
            self._notify("清华校园网登录失败", f"在线设备数已达上限 ({result.message})")
        else:
            backoff = self.config.retry_interval_seconds
            self._backoff_until_ts = time.time() + backoff
            self.logger.warning(
                "自动登录未成功 [%s]: %s，%d 秒后重试",
                result.error_code,
                result.message,
                backoff,
            )

        self._update_snapshot(
            state="error",
            summary=f"登录失败: {result.message}",
            last_check_time=time.time(),
            last_error=f"[{result.error_code}] {result.message}",
            next_retry_at=self._backoff_until_ts,
        )
        return False

    def _compute_sleep_seconds(self) -> float:
        snap = self.get_snapshot()
        if snap.state == "online":
            return float(self.config.check_interval_seconds)
        if snap.state == "offline":
            # 校园网未接入时采用温和退避：5s -> 10s -> 15s
            return float(
                min(self.config.check_interval_seconds, max(5, self._consecutive_unreachable * 3))
            )
        if self._backoff_until_ts > time.time():
            return min(
                float(self.config.check_interval_seconds),
                max(2.0, self._backoff_until_ts - time.time()),
            )
        return float(self.config.retry_interval_seconds)

    def run_forever(self) -> None:
        self.logger.info(
            "清华校园网自动登录守护已启动 | 服务器: %s | 账号: %s | 检测间隔: %ds",
            self.config.auth_host,
            self.config.full_username,
            self.config.check_interval_seconds,
        )
        last_wall_clock = time.time()

        while not self._stop_event.is_set():
            force_check = self._wake_event.is_set()
            self._wake_event.clear()

            try:
                self.check_and_ensure_online(force_login_check=force_check)
            except Exception as e:
                self.logger.exception("监测循环出现未预期异常: %s", e)

            sleep_sec = self._compute_sleep_seconds()
            # 以 1 秒为步长等待，既能立即响应 stop/wake 事件，又能迅速感知电脑休眠唤醒
            deadline = time.monotonic() + sleep_sec
            while not self._stop_event.is_set() and not self._wake_event.is_set():
                now_wall = time.time()
                if now_wall - last_wall_clock > 10.0:
                    self.logger.info("检测到系统时间跳跃（可能刚从休眠/睡眠唤醒），立即检测登录状态")
                    last_wall_clock = now_wall
                    break
                last_wall_clock = now_wall

                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    break
                self._wake_event.wait(timeout=min(1.0, remaining))

        self.logger.info("清华校园网自动登录守护已停止")

    def start_in_background(self) -> threading.Thread:
        if self._thread and self._thread.is_alive():
            return self._thread
        self._stop_event.clear()
        self._thread = threading.Thread(
            target=self.run_forever, name="TsinghuaAutoLoginThread", daemon=True
        )
        self._thread.start()
        return self._thread

    def stop(self) -> None:
        self._stop_event.set()
        self._wake_event.set()
        if self._thread and self._thread.is_alive():
            self._thread.join(timeout=5.0)


class SingleInstanceLock:
    """Windows 单实例互斥锁，防止重复启动多个后台实例。"""

    def __init__(self, mutex_name: str = SINGLE_INSTANCE_MUTEX):
        self.mutex_name = mutex_name
        self._handle = None

    def acquire(self) -> bool:
        if sys.platform != "win32":
            return True
        kernel32 = ctypes.windll.kernel32
        kernel32.SetLastError(0)
        handle = kernel32.CreateMutexW(None, False, self.mutex_name)
        last_err = kernel32.GetLastError()
        ERROR_ALREADY_EXISTS = 183
        if last_err == ERROR_ALREADY_EXISTS:
            if handle:
                kernel32.CloseHandle(handle)
            return False
        self._handle = handle
        return True

    def release(self) -> None:
        if sys.platform == "win32" and self._handle:
            ctypes.windll.kernel32.CloseHandle(self._handle)
            self._handle = None


def get_pythonw_executable() -> str:
    exe_dir = os.path.dirname(sys.executable)
    pythonw = os.path.join(exe_dir, "pythonw.exe")
    if os.path.exists(pythonw):
        return pythonw
    return sys.executable


def get_startup_command() -> str:
    if getattr(sys, "frozen", False):
        return f'"{os.path.abspath(sys.executable)}" --minimized'
    pythonw = get_pythonw_executable()
    gui_script = os.path.join(BASE_DIR, "gui_app.py")
    if os.path.exists(gui_script):
        return f'"{pythonw}" "{gui_script}" --minimized'
    tray_script = os.path.join(BASE_DIR, "tray_app.pyw")
    if os.path.exists(tray_script):
        return f'"{pythonw}" "{tray_script}" --minimized'
    return f'"{pythonw}" "{os.path.abspath(__file__)}" --daemon --no-console'


def is_startup_enabled() -> bool:
    if sys.platform != "win32":
        return False
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, STARTUP_REG_PATH, 0, winreg.KEY_READ) as key:
            val, _ = winreg.QueryValueEx(key, APP_NAME)
            return bool(val)
    except FileNotFoundError:
        return False
    except OSError:
        return False


def install_startup() -> tuple[bool, str]:
    if sys.platform != "win32":
        return False, "仅支持在 Windows 上设置开机自启"
    cmd = get_startup_command()
    try:
        with winreg.OpenKey(
            winreg.HKEY_CURRENT_USER, STARTUP_REG_PATH, 0, winreg.KEY_SET_VALUE
        ) as key:
            winreg.SetValueEx(key, APP_NAME, 0, winreg.REG_SZ, cmd)
        return True, f"已开启开机自启 (注册表 HKCU\\...\\Run\\{APP_NAME} -> {cmd})"
    except OSError as e:
        return False, f"设置开机自启失败: {e}"


def uninstall_startup() -> tuple[bool, str]:
    if sys.platform != "win32":
        return False, "仅支持在 Windows 上取消开机自启"
    try:
        with winreg.OpenKey(
            winreg.HKEY_CURRENT_USER, STARTUP_REG_PATH, 0, winreg.KEY_SET_VALUE
        ) as key:
            winreg.DeleteValue(key, APP_NAME)
        return True, f"已取消开机自启 ({APP_NAME})"
    except FileNotFoundError:
        return True, "当前未配置开机自启，无需取消"
    except OSError as e:
        return False, f"取消开机自启失败: {e}"


def find_tray_window() -> int:
    if sys.platform != "win32":
        return 0
    import ctypes.wintypes as wt

    user32 = ctypes.windll.user32
    user32.FindWindowW.argtypes = [wt.LPCWSTR, wt.LPCWSTR]
    user32.FindWindowW.restype = wt.HWND
    hwnd = user32.FindWindowW(TRAY_WINDOW_CLASS, None)
    return int(hwnd or 0)


def show_running_gui_window() -> bool:
    if sys.platform != "win32":
        return False
    import ctypes.wintypes as wt

    hwnd = find_tray_window()
    if not hwnd:
        return False
    user32 = ctypes.windll.user32
    user32.PostMessageW.argtypes = [wt.HWND, wt.UINT, wt.WPARAM, wt.LPARAM]
    user32.PostMessageW.restype = wt.BOOL
    return bool(user32.PostMessageW(hwnd, WM_APP_SHOW_GUI, 0, 0))


def start_tray_background(
    config_path: str = DEFAULT_CONFIG_PATH, minimized: bool = False
) -> tuple[bool, str]:
    if sys.platform != "win32":
        return False, "图形界面与系统托盘模式仅支持 Windows"
    if find_tray_window():
        if not minimized and show_running_gui_window():
            return True, "清华大学校园网自动登录工具已在运行，已为您唤出可视化主界面。"
        return True, "清华大学校园网自动登录工具已在后台运行（请查看右下角系统托盘图标）。"

    pythonw = get_pythonw_executable()
    gui_script = os.path.join(BASE_DIR, "gui_app.py")
    target_script = (
        gui_script if os.path.exists(gui_script) else os.path.join(BASE_DIR, "tray_app.pyw")
    )
    if not os.path.exists(target_script):
        return False, f"未找到界面程序文件: {target_script}"

    creationflags = (
        getattr(subprocess, "DETACHED_PROCESS", 0x00000008)
        | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0x00000200)
        | getattr(subprocess, "CREATE_BREAKAWAY_FROM_JOB", 0x01000000)
    )
    cmd = [pythonw, target_script, "--config", os.path.abspath(config_path)]
    if minimized:
        cmd.append("--minimized")
    try:
        subprocess.Popen(
            cmd,
            cwd=BASE_DIR,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            close_fds=True,
            creationflags=creationflags,
        )
    except OSError:
        fallback_flags = (
            getattr(subprocess, "DETACHED_PROCESS", 0x00000008)
            | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0x00000200)
        )
        subprocess.Popen(
            cmd,
            cwd=BASE_DIR,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            close_fds=True,
            creationflags=fallback_flags,
        )

    for _ in range(35):
        if find_tray_window():
            if minimized:
                return True, "已在后台启动清华大学校园网自动登录工具（最小化到系统托盘）。"
            return True, "已启动清华大学校园网自动登录可视化界面（同时常驻系统托盘）。"
        time.sleep(0.15)
    return True, "已发送启动请求，请查看主窗口、系统托盘图标或 logs/autologin.log。"


def stop_tray_background() -> tuple[bool, str]:
    if sys.platform != "win32":
        return False, "仅支持在 Windows 上停止托盘程序"
    import ctypes.wintypes as wt

    hwnd = find_tray_window()
    if not hwnd:
        return True, "当前未检测到正在运行的后台托盘实例。"

    user32 = ctypes.windll.user32
    user32.PostMessageW.argtypes = [wt.HWND, wt.UINT, wt.WPARAM, wt.LPARAM]
    user32.PostMessageW.restype = wt.BOOL
    WM_CLOSE = 0x0010
    if not user32.PostMessageW(hwnd, WM_CLOSE, 0, 0):
        return False, "发送退出信号失败，请在右下角托盘图标右键点击“退出”。"

    for _ in range(40):
        if not find_tray_window():
            return True, "已安全退出后台托盘程序。"
        time.sleep(0.15)
    return False, "已发送退出信号，但程序仍在收尾退出中，请稍候查看。"


def print_status(config_path: str) -> int:
    cfg = AuthConfig.from_file(config_path)
    client = TsinghuaAuthClient(cfg, logger=setup_logging(console=False))
    st = client.check_online()
    print("=" * 56)
    print(f"认证服务器 : {cfg.auth_host}")
    print(f"配置账号   : {cfg.full_username}")
    print(f"后台守护   : {'运行中 (系统托盘)' if find_tray_window() else '未运行'}")
    print(f"开机自启   : {'已开启' if is_startup_enabled() else '未开启'}")
    print("-" * 56)
    if not st.reachable:
        print(f"网络状态   : 无法连接认证服务器 ({st.error_message})")
        print("=" * 56)
        return 2
    if st.is_online:
        print("登录状态   : 在线 (正常)")
        print(f"当前账号   : {st.username}")
        print(f"当前 IP    : {st.ip}")
        print(f"访问域     : {st.domain or '默认'}")
        print(f"已用流量   : {format_bytes(st.sum_bytes)}")
        print(f"在线时长   : {format_duration(st.sum_seconds)}")
        if st.device_total:
            print(f"在线设备数 : {st.device_total} 台")
        print(f"账户余额   : {st.balance:.2f} 元")
        print("=" * 56)
        return 0
    print(f"登录状态   : 离线 / 已失效 ({st.error_message})")
    if st.ip:
        print(f"当前 IP    : {st.ip}")
    print("=" * 56)
    return 1


def main(argv: Optional[list[str]] = None) -> int:
    parser = argparse.ArgumentParser(
        description="清华大学校园网 (auth4.tsinghua.edu.cn) 自动登录与后台守护工具"
    )
    parser.add_argument(
        "--config", default=DEFAULT_CONFIG_PATH, help="配置文件路径 (默认 config.json)"
    )
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--daemon", action="store_true", help="后台持续运行监测（默认）")
    mode.add_argument("--once", action="store_true", help="立即检查一次，若失效则自动登录")
    mode.add_argument("--status", action="store_true", help="查看当前校园网登录状态")
    mode.add_argument("--login", action="store_true", help="强制执行一次登录请求")
    mode.add_argument("--logout", action="store_true", help="注销当前设备登录")
    mode.add_argument("--install-startup", action="store_true", help="设置 Windows 开机自启")
    mode.add_argument("--uninstall-startup", action="store_true", help="取消 Windows 开机自启")
    mode.add_argument("--start-gui", action="store_true", help="启动可视化主界面并常驻系统托盘")
    mode.add_argument("--start-tray", action="store_true", help="以最小化托盘方式后台启动")
    mode.add_argument("--stop", action="store_true", help="安全退出正在运行的后台托盘/界面程序")
    parser.add_argument("--no-console", action="store_true", help="不向控制台输出日志")

    args = parser.parse_args(argv)

    if args.install_startup:
        ok, msg = install_startup()
        print(msg)
        return 0 if ok else 1

    if args.uninstall_startup:
        ok, msg = uninstall_startup()
        print(msg)
        return 0 if ok else 1

    if args.start_gui:
        ok, msg = start_tray_background(args.config, minimized=False)
        print(msg)
        return 0 if ok else 1

    if args.start_tray:
        ok, msg = start_tray_background(args.config, minimized=True)
        print(msg)
        return 0 if ok else 1

    if args.stop:
        ok, msg = stop_tray_background()
        print(msg)
        return 0 if ok else 1

    if args.status:
        return print_status(args.config)

    logger = setup_logging(console=not args.no_console)

    if args.once:
        daemon = AutoLoginDaemon(config_path=args.config, logger=logger)
        ok = daemon.check_and_ensure_online(force_login_check=True)
        return 0 if ok else 1

    if args.login:
        cfg = AuthConfig.from_file(args.config)
        client = TsinghuaAuthClient(cfg, logger=logger)
        res = client.login()
        logger.info("登录结果: success=%s code=%s msg=%s ip=%s ac_id=%s", res.success, res.error_code, res.message, res.ip, res.ac_id)
        return 0 if res.success else 1

    if args.logout:
        cfg = AuthConfig.from_file(args.config)
        client = TsinghuaAuthClient(cfg, logger=logger)
        ok, msg = client.logout()
        logger.info("%s", msg)
        return 0 if ok else 1

    # 默认进入持续守护模式
    instance_lock = SingleInstanceLock()
    if not instance_lock.acquire():
        logger.warning("检测到已有另一个自动登录实例正在运行，本次启动已自动退出。")
        return 0

    daemon = AutoLoginDaemon(config_path=args.config, logger=logger)

    def _handle_signal(signum, _frame):
        logger.info("收到退出信号 (%s)，正在安全退出...", signum)
        daemon.stop()

    signal.signal(signal.SIGINT, _handle_signal)
    if hasattr(signal, "SIGTERM"):
        signal.signal(signal.SIGTERM, _handle_signal)

    try:
        daemon.run_forever()
    finally:
        instance_lock.release()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
