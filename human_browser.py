# -*- coding: utf-8 -*-
"""真人节奏浏览器抓取层（可选、纯标准库实现）。

当前工程此前全部用 urllib 直接请求数据接口，没有任何"人在浏览网页"的行为，
被服务提供方识别为脚本后直接拒绝（典型：东财 FundMNBasicInformation 返回
`ErrCode=61136403 网络繁忙`）。本模块把网络请求改造成真实浏览器行为：

  * 复用本机**已登录的、可见的** Chrome（CDP 端口 9222），绝不启动 headless；
  * 切换站点时先打开官网落地页，停留、滚动、移动鼠标，模拟真人浏览节奏；
  * 请求之间加入随机间隔与按域名限速，阻断/异常时按人类节奏退避重试；
  * 某些接口（如上交所 commonQuery）必须带真实 referer 且禁止跨域 fetch，
    这里直接让 Chrome 从官方页面**导航**过去，再读取页面正文。

只要 CDP 可用，datasource 的三个 http_* 函数就会优先走这里；失败则自动回退
到原来的 urllib 路径，保证没有 Chrome 的环境也能运行。
"""
from __future__ import annotations

import atexit
import base64
import json
import os
import random
import socket
import ssl
import struct
import subprocess
import threading
import time
import urllib.parse
import urllib.request
from datetime import datetime

from config import (HUMAN_BROWSER_AUTOSTART, HUMAN_BROWSER_CDP,
                    HUMAN_BROWSER_CHROME_EXE, HUMAN_BROWSER_CHROME_JUNCTION,
                    HUMAN_BROWSER_DWELL, HUMAN_BROWSER_FETCH_GAP,
                    HUMAN_BROWSER_LANDING, HUMAN_BROWSER_NAV_HOSTS,
                    HUMAN_BROWSER_RETRIES, TIMEOUT)

# 统计信息（供排查是否被限流）
STATS = {
    "browser_ok": 0,
    "browser_fail": 0,
    "fallback": 0,
    "navigations": 0,
    "sleep_seconds": 0.0,
}

_BLOCK_TEXT = ("61136403", "网络繁忙", "System Error", "Please try again later",
               "访问频繁", "操作过于频繁", "验证码")
_SLEEP_LOCK = threading.Lock()
_REQUEST_LOCK = threading.RLock()  # 真人节奏要求串行：同一 Chrome 连接不可并发


def _sleep(seconds):
    if seconds > 0:
        time.sleep(seconds)
        with _SLEEP_LOCK:
            STATS["sleep_seconds"] += seconds


def _human_gap(low, high):
    return random.uniform(low, high)


def _cdp_get(path, timeout=2.0):
    with urllib.request.urlopen(HUMAN_BROWSER_CDP.rstrip("/") + path, timeout=timeout) as r:
        return r.read()


def cdp_ready():
    try:
        info = json.loads(_cdp_get("/json/version").decode("utf-8", "ignore"))
        return "Browser" in info
    except Exception:  # noqa: BLE001
        return False


def _start_visible_chrome():
    """按需拉起可见 Chrome。固定同一 profile（目录联接），绝不 headless。"""
    user_dir = HUMAN_BROWSER_CHROME_JUNCTION
    if not os.path.isdir(user_dir):
        user_dir = os.path.join(os.environ.get("LOCALAPPDATA", ""), "Google", "Chrome", "User Data")
    if not os.path.isdir(user_dir):
        raise RuntimeError("找不到 Chrome 用户数据目录，无法复用已登录会话")

    exe = HUMAN_BROWSER_CHROME_EXE
    if not exe or not os.path.isfile(exe):
        candidates = [
            os.path.join(os.environ.get("PROGRAMFILES", ""), "Google", "Chrome", "Application", "chrome.exe"),
            os.path.join(os.environ.get("PROGRAMFILES(X86)", ""), "Google", "Chrome", "Application", "chrome.exe"),
            os.path.join(os.environ.get("LOCALAPPDATA", ""), "Google", "Chrome", "Application", "chrome.exe"),
        ]
        exe = next((p for p in candidates if p and os.path.isfile(p)), "")
    if not exe:
        raise RuntimeError("找不到 Chrome 可执行文件（chrome.exe）")

    cmd = [
        exe, "--remote-debugging-port=9222", f"--user-data-dir={user_dir}",
        "--profile-directory=Default", "--no-first-run", "--no-default-browser-check",
        "about:blank",
    ]
    # 不等待进程结束；Chrome 常驻供后续任务复用。全程无 --headless 参数。
    subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    # 最多等 ~10 秒：Chrome 136+ 用默认 profile 会拒绝调试端口，不能无限等
    for _ in range(12):
        if cdp_ready():
            return
        time.sleep(0.5)
    raise RuntimeError("Chrome 已启动但 CDP 端口未就绪（请确认使用的是目录联接 profile）")


# ---------------------------------------------------------------- CDP 最小实现（WebSocket 客户端）
class _WebSocket:
    """只实现 CDP 需要的 RFC6455 文本帧收发，避免引入第三方 websocket 包。"""

    def __init__(self, url, timeout=TIMEOUT):
        u = urllib.parse.urlparse(url)
        if u.scheme not in ("ws", "wss"):
            raise ValueError(f"不支持的 WebSocket 地址: {url}")
        host = u.hostname or "127.0.0.1"
        port = u.port or (443 if u.scheme == "wss" else 80)
        self.sock = socket.create_connection((host, port), timeout=timeout)
        self.sock.settimeout(timeout)
        if u.scheme == "wss":
            self.sock = ssl.create_default_context().wrap_socket(self.sock, server_hostname=host)
        key = base64.b64encode(os.urandom(16)).decode("ascii")
        path = u.path or "/"
        if u.query:
            path += "?" + u.query
        req = (
            f"GET {path} HTTP/1.1\r\n"
            f"Host: {host}:{port}\r\n"
            "Upgrade: websocket\r\nConnection: Upgrade\r\n"
            f"Sec-WebSocket-Key: {key}\r\nSec-WebSocket-Version: 13\r\n\r\n"
        )
        self.sock.sendall(req.encode("ascii"))
        header = b""
        while b"\r\n\r\n" not in header:
            chunk = self.sock.recv(4096)
            if not chunk:
                raise RuntimeError("WebSocket 握手被关闭")
            header += chunk
            if len(header) > 65536:
                raise RuntimeError("WebSocket 握手响应过长")
        if b" 101 " not in header.split(b"\r\n", 1)[0]:
            raise RuntimeError("WebSocket 握手失败: " + header[:200].decode("latin1", "ignore"))
        self._buf = header.split(b"\r\n\r\n", 1)[1]
        self._id = 0

    def _read_exact(self, n):
        while len(self._buf) < n:
            chunk = self.sock.recv(max(4096, n - len(self._buf)))
            if not chunk:
                raise RuntimeError("WebSocket 连接已关闭")
            self._buf += chunk
        out, self._buf = self._buf[:n], self._buf[n:]
        return out

    def _send_frame(self, opcode, payload):
        mask = os.urandom(4)
        n = len(payload)
        if n < 126:
            head = bytes((0x80 | opcode, 0x80 | n))
        elif n < 65536:
            head = bytes((0x80 | opcode, 0x80 | 126)) + struct.pack("!H", n)
        else:
            head = bytes((0x80 | opcode, 0x80 | 127)) + struct.pack("!Q", n)
        masked = bytes(b ^ mask[i % 4] for i, b in enumerate(payload))
        self.sock.sendall(head + mask + masked)

    def recv_json(self):
        parts = []
        while True:
            b1, b2 = self._read_exact(2)
            opcode = b1 & 0x0F
            fin = bool(b1 & 0x80)
            masked = bool(b2 & 0x80)
            n = b2 & 0x7F
            if n == 126:
                n = struct.unpack("!H", self._read_exact(2))[0]
            elif n == 127:
                n = struct.unpack("!Q", self._read_exact(8))[0]
            mask = self._read_exact(4) if masked else None
            payload = self._read_exact(n)
            if mask:
                payload = bytes(b ^ mask[i % 4] for i, b in enumerate(payload))
            if opcode == 9:      # ping -> pong
                self._send_frame(10, payload)
                continue
            if opcode == 10:
                continue
            parts.append(payload)
            if fin:
                return json.loads(b"".join(parts).decode("utf-8", "ignore"))

    def call(self, method, params=None, timeout=TIMEOUT):
        self.sock.settimeout(timeout)
        self._id += 1
        msg_id = self._id
        self._send_frame(1, json.dumps({"id": msg_id, "method": method,
                                        "params": params or {}}).encode("utf-8"))
        deadline = time.time() + timeout
        while time.time() < deadline:
            msg = self.recv_json()
            if msg.get("id") == msg_id:
                if "error" in msg:
                    raise RuntimeError(f"CDP {method} 失败: {msg['error']}")
                return msg.get("result") or {}
        raise TimeoutError(f"CDP {method} 超时")

    def close(self):
        try:
            self._send_frame(8, b"")
        except Exception:  # noqa: BLE001
            pass
        try:
            self.sock.close()
        except Exception:  # noqa: BLE001
            pass


class BrowserSession:
    """一个专用的 Chrome 标签页，进程内复用，避免频繁新开窗口。"""

    def __init__(self):
        self.ws = None
        self.target_id = None
        self.landing = {}   # host -> 当前落地页 url
        self.last_request = {}  # host -> 上次请求时间
        self.lock = threading.RLock()   # CDP 单连接必须串行，F10 抓取是多线程的

    def _call(self, method, params=None, timeout=TIMEOUT):
        with self.lock:
            return self.ws.call(method, params, timeout=timeout)

    def ensure(self):
        if self.ws is not None:
            return
        if not cdp_ready():
            if not HUMAN_BROWSER_AUTOSTART:
                raise RuntimeError("CDP 未就绪，且未开启自动启动 Chrome")
            _start_visible_chrome()
        req = urllib.request.Request(HUMAN_BROWSER_CDP.rstrip("/") + "/json/new?about:blank",
                                     method="PUT")
        with urllib.request.urlopen(req, timeout=5) as r:
            target = json.loads(r.read().decode("utf-8", "ignore"))
        self.target_id = target.get("id")
        self.ws = _WebSocket(target["webSocketDebuggerUrl"], timeout=TIMEOUT)
        self._call("Page.enable")
        self._call("Runtime.enable")
        self._call("Page.bringToFront")   # 后台标签页会被 Chrome 节流，保持前台

    def close(self):
        if self.ws is not None:
            self.ws.close()
            self.ws = None
        if self.target_id:
            try:
                with urllib.request.urlopen(
                        HUMAN_BROWSER_CDP.rstrip("/") + "/json/close/" + self.target_id,
                        timeout=3):
                    pass
            except Exception:  # noqa: BLE001
                pass
            self.target_id = None

    def _evaluate(self, expression, timeout=TIMEOUT):
        r = self._call("Runtime.evaluate", {
            "expression": expression,
            "awaitPromise": True,
            "returnByValue": True,
        }, timeout=timeout)
        if r.get("exceptionDetails"):
            exc = r["exceptionDetails"]
            raise RuntimeError("页面脚本异常: " + str(exc.get("text") or exc.get("exception", {}))[:200])
        return (r.get("result") or {}).get("value")

    def human_actions(self, light=False):
        """停留 + 鼠标移动 + 滚动，模仿真人在页面上浏览。

        light=True 用于数据接口导航：保留人类节奏但缩短停留，避免 18 次接口
        导航累计十几分钟；官网落地页仍走完整动作。
        """
        _sleep(_human_gap(0.15, 0.45) if light else _human_gap(*HUMAN_BROWSER_DWELL))
        steps = 1 if light else random.randint(2, 4)
        for _ in range(steps):
            try:
                self._call("Input.dispatchMouseEvent", {
                    "type": "mouseMoved",
                    "x": random.randint(150, 1100),
                    "y": random.randint(120, 700),
                    "button": "none", "buttons": 0,
                })
            except Exception:  # noqa: BLE001
                break
            _sleep(_human_gap(0.12, 0.35))
        if not light:
            try:
                self._call("Input.dispatchMouseEvent", {
                    "type": "mouseWheel",
                    "x": random.randint(300, 900), "y": random.randint(200, 600),
                    "deltaX": 0, "deltaY": random.randint(120, 480),
                })
            except Exception:  # noqa: BLE001
                pass

    def navigate(self, url, referrer=None, timeout=TIMEOUT, light=False):
        params = {"url": url}
        if referrer:
            params["referrer"] = referrer
        result = self._call("Page.navigate", params, timeout=timeout)
        deadline = time.time() + timeout
        while time.time() < deadline:
            state = self._evaluate("document.readyState", timeout=5)
            if state == "complete":
                break
            _sleep(0.2)
        STATS["navigations"] += 1
        self.human_actions(light=light)
        return result

    def body_text(self, timeout=TIMEOUT):
        return self._evaluate(
            "(document.body?document.body.innerText:document.documentElement.innerText)||''",
            timeout=timeout) or ""

    def ensure_landing(self, host):
        """初次访问某站点时，先像真人一样打开官网首页/栏目页。"""
        with self.lock:
            url = HUMAN_BROWSER_LANDING.get(host) or f"https://{host}/"
            if self.landing.get(host) == url:
                return
            self.navigate(url)
            self.landing[host] = url

    def pace(self, host):
        """按域名限速 + 随机人工间隔，避免连发请求被识别为机器人。"""
        with self.lock:
            now = time.time()
            last = self.last_request.get(host, 0.0)
            gap = _human_gap(*HUMAN_BROWSER_FETCH_GAP)
            if last and now - last < gap:
                _sleep(gap - (now - last))
            self.last_request[host] = time.time()


_FETCH_JS = r"""
async ({url, method, headers, body}) => {
  const opt = {method: method || 'GET', headers: headers || {}, credentials: 'include'};
  if (body) opt.body = body;
  const resp = await fetch(url, opt);
  const bytes = new Uint8Array(await resp.arrayBuffer());
  let s = '';
  const CH = 0x8000;
  for (let i = 0; i < bytes.length; i += CH) {
    s += String.fromCharCode.apply(null, bytes.subarray(i, i + CH));
  }
  const out = {status: resp.status, base64: btoa(s)};
  return out;
}
"""


def _is_blocked(status, text):
    if status in (403, 412, 429, 503):
        return True
    return any(token in text for token in _BLOCK_TEXT)


def request(url, method="GET", headers=None, body=None, timeout=TIMEOUT, referer=None):
    """用可见 Chrome 发起一次请求，返回 {"status": int, "body": bytes, "url": str}。"""
    with _REQUEST_LOCK:
        host = urllib.parse.urlparse(url).netloc
        session = _get_session()
        session.ensure()

        last_error = None
        for attempt in range(HUMAN_BROWSER_RETRIES + 1):
            session.pace(host)
            if attempt:
                _sleep(_human_gap(2.0 + attempt, 3.5 + attempt))  # 被拒后按真人节奏退避
            try:
                if host in HUMAN_BROWSER_NAV_HOSTS:
                    # 必须携带真实 referer 的接口：从官网页面导航过去再读正文
                    session.ensure_landing(host)
                    nav = session.navigate(url, referrer=session.landing.get(host) or referer,
                                           timeout=timeout, light=True)
                    status = int(nav.get("navigationId", 0)) if nav.get("errorText") else 200
                    raw = session.body_text(timeout=timeout).encode("utf-8", "ignore")
                    final_url = url
                else:
                    session.ensure_landing(host)
                    args = {"url": url, "method": method, "headers": headers or {}, "body": body}
                    value = session._evaluate("(" + _FETCH_JS + ")(" + json.dumps(args) + ")",
                                              timeout=max(timeout, 60))
                    status = int(value.get("status") or 0)
                    raw = base64.b64decode(value.get("base64") or "")
                    final_url = url
                text = raw.decode("utf-8", "ignore")
                if _is_blocked(status, text):
                    last_error = RuntimeError(f"服务提供方阻断响应 status={status} {text[:120]}")
                    continue
                STATS["browser_ok"] += 1
                return {"status": status, "body": raw, "url": final_url}
            except Exception as e:  # noqa: BLE001
                last_error = e
                STATS["browser_fail"] += 1
                # 页面状态可能已损坏，下次换一个全新标签页
                _reset_session()
                session = _get_session()
                session.ensure()
        raise last_error if last_error else RuntimeError("浏览器抓取失败")


_SESSION = None
_SESSION_LOCK = threading.Lock()


def _get_session():
    global _SESSION
    with _SESSION_LOCK:
        if _SESSION is None:
            _SESSION = BrowserSession()
        return _SESSION


def _reset_session():
    global _SESSION
    with _SESSION_LOCK:
        old, _SESSION = _SESSION, None
    if old:
        try:
            old.close()
        except Exception:  # noqa: BLE001
            pass


def close():
    _reset_session()


def summary():
    with _SLEEP_LOCK:
        return dict(STATS)


atexit.register(close)   # 退出时关掉专用标签页，不关闭用户自己的 Chrome
