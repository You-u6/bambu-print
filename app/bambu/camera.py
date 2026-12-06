"""局域网摄像头代理。

不同机型的局域网摄像头协议不一样：
- P1S / P1P / A1 / A1 mini：6000 端口，TLS + 80 字节认证 + JPEG 帧
- X1C / X1 / X1E：322 端口 RTSPS，需要容器里的 ffmpeg 转成 JPEG

浏览器不能直接播放这两种流，所以由后端取帧，网页只拿 JPEG 图片。
摄像头画面只在家里内网传输。

TODO: 固件升级后如果摄像头协议变化，需要在 _capture_port6000 中适配。
"""

from __future__ import annotations

import logging
import shutil
import socket
import ssl
import struct
import subprocess
import threading
import time
from datetime import datetime
from typing import Any
from urllib.parse import quote

LOGGER = logging.getLogger("bambu")

SOI = b"\xff\xd8"
EOI = b"\xff\xd9"


class CameraManager:
    def __init__(self, config, printer_state):
        self.config = config
        self.printer_state = printer_state
        self._lock = threading.RLock()
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._frame: bytes | None = None
        self._frame_at: float | None = None
        self._state = "starting"
        self._message = "正在准备摄像头…"
        self._mode = "none"
        self._sock: socket.socket | None = None
        self._proc: subprocess.Popen | None = None
        self._last_attempt = 0.0

    # ---------- 生命周期 ----------
    def start(self) -> None:
        if self._thread and self._thread.is_alive():
            return
        self._stop.clear()
        self._thread = threading.Thread(target=self._run, name="bambu-camera", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        self._close_connections()
        if self._thread:
            self._thread.join(timeout=3)

    def _close_connections(self) -> None:
        try:
            if self._sock:
                self._sock.close()
        except Exception:
            pass
        self._sock = None
        try:
            if self._proc and self._proc.poll() is None:
                self._proc.terminate()
        except Exception:
            pass
        self._proc = None

    # ---------- 状态 ----------
    def _set_state(self, state: str, message: str, mode: str | None = None) -> None:
        with self._lock:
            changed = state != self._state or message != self._message
            self._state = state
            self._message = message
            if mode is not None:
                self._mode = mode
        if changed:
            LOGGER.info("摄像头：%s - %s", state, message)

    def status(self) -> dict[str, Any]:
        with self._lock:
            frame_at = None
            if self._frame_at:
                frame_at = datetime.fromtimestamp(self._frame_at).astimezone().isoformat(
                    timespec="seconds"
                )
            return {
                "enabled": bool(self.config.get("camera_enabled", True)),
                "state": self._state,
                "message": self._message,
                "mode": self._mode,
                "frame_at": frame_at,
                "live": self._state == "live" and self._frame is not None,
                "flip": self.config.get("video_flip", "none"),
            }

    def latest_frame(self, max_age: float = 15.0) -> bytes | None:
        with self._lock:
            if not self._frame or not self._frame_at:
                return None
            if time.time() - self._frame_at > max_age:
                return None
            return self._frame

    def _set_frame(self, data: bytes) -> None:
        if len(data) < 100 or not data.startswith(SOI):
            return
        with self._lock:
            self._frame = data
            self._frame_at = time.time()
        self._set_state("live", "摄像头画面正常", self._mode)

    # ---------- 主循环 ----------
    def _run(self) -> None:
        failures = 0
        while not self._stop.is_set():
            if not self.config.get("camera_enabled", True):
                self._set_state("disabled", "摄像头已在配置中关闭", "none")
                self._stop.wait(5)
                continue

            if not self.config.printer_ready():
                self._set_state("unavailable", "打印机信息还没填完整，暂时无法连接摄像头", "none")
                self._stop.wait(5)
                continue

            model = self.printer_state.model_key()
            if model == "P1P":
                # P1P 出厂不带内置摄像头
                self._set_state("unavailable", "P1P 通常没有内置摄像头，这个功能不需要使用", "none")
                self._stop.wait(30)
                continue

            prefer_rtsp = model in {"X1C", "X1", "X1E"}
            if not prefer_rtsp and failures >= 3 and not model:
                prefer_rtsp = True

            self._set_state("connecting", "正在连接摄像头…", "rtsp322" if prefer_rtsp else "mjpeg6000")
            try:
                if prefer_rtsp:
                    if not shutil.which("ffmpeg"):
                        raise RuntimeError("ffmpeg_missing")
                    self._capture_rtsp()
                else:
                    self._capture_port6000()
                failures = 0
                if not self._stop.is_set():
                    self._set_state("connecting", "摄像头画面中断，正在重新连接…", self._mode)
                    self._stop.wait(1)
            except Exception as exc:
                failures += 1
                LOGGER.warning("摄像头连接失败（第 %s 次）：%s", failures, exc)
                if str(exc) == "ffmpeg_missing":
                    message = "X1 系列摄像头需要 ffmpeg。Docker 镜像已经内置；Windows 本地测试请先安装 ffmpeg"
                elif isinstance(exc, ssl.SSLError):
                    message = "摄像头加密连接失败，请确认访问码正确、打印机已开启局域网实况"
                elif isinstance(exc, (socket.timeout, TimeoutError)):
                    message = "摄像头连接超时，请检查打印机局域网实况是否打开"
                elif isinstance(exc, ConnectionRefusedError):
                    message = "摄像头端口没有开放，请检查打印机局域网实况和防火墙"
                else:
                    message = "暂时看不到摄像头画面，面板会自动重试"
                self._set_state("unavailable", message, "rtsp322" if prefer_rtsp else "mjpeg6000")
                self._close_connections()
                self._stop.wait(5 if failures < 3 else 12)

    # ---------- P1/A1：6000 端口 JPEG ----------
    def _capture_port6000(self) -> None:
        ip = str(self.config.get("printer_ip") or "")
        code = str(self.config.get("access_code") or "")
        ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
        ctx.check_hostname = False
        ctx.verify_mode = ssl.CERT_NONE
        raw = socket.create_connection((ip, 6000), timeout=8)
        self._sock = raw
        raw.settimeout(20)
        tls = ctx.wrap_socket(raw, server_hostname=ip)
        self._sock = tls

        # 80 字节认证包：
        # size=0x40, type=0x3000, flags=0, reserved=0
        # 用户名 bblp（32 字节，补 0），密码为 8 位访问码（32 字节，补 0）
        auth = (
            struct.pack("<IIII", 0x40, 0x3000, 0, 0)
            + b"bblp".ljust(32, b"\x00")
            + code.encode("utf-8")[:32].ljust(32, b"\x00")
        )
        tls.sendall(auth)
        self._set_state("connecting", "摄像头已连接，正在等待画面…", "mjpeg6000")

        got_frame = False
        started = time.time()
        while not self._stop.is_set():
            header = self._recv_exact(tls, 16)
            if not header:
                break
            size, itrack, flags, reserved = struct.unpack("<IIII", header)
            if size == 0:
                # 有的固件会先发一个空心跳头，跳过继续读下一帧
                if time.time() - started > 30 and not got_frame:
                    raise TimeoutError("no jpeg frame within 30s")
                continue
            if size > 8 * 1024 * 1024:
                raise ValueError(f"invalid camera frame size: {size}")
            payload = self._recv_exact(tls, size)
            if not payload:
                break
            jpeg = self._extract_jpeg(payload)
            if jpeg:
                self._set_frame(jpeg)
                got_frame = True
            if time.time() - started > 30 and not got_frame:
                raise TimeoutError("no jpeg frame within 30s")
        if not got_frame:
            raise ConnectionError("camera stream closed before first frame")

    @staticmethod
    def _recv_exact(sock: socket.socket, size: int) -> bytes:
        chunks = bytearray()
        while len(chunks) < size:
            try:
                part = sock.recv(size - len(chunks))
            except ssl.SSLZeroReturnError:
                return b""
            if not part:
                return b""
            chunks.extend(part)
        return bytes(chunks)

    def _read_until_jpeg(self, sock: socket.socket, timeout: float) -> bytes | None:
        old_timeout = sock.gettimeout()
        sock.settimeout(timeout)
        try:
            buf = b""
            while not self._stop.is_set() and len(buf) < 8 * 1024 * 1024:
                part = sock.recv(8192)
                if not part:
                    return None
                buf += part
                jpeg = self._extract_jpeg(buf)
                if jpeg:
                    return jpeg
            return None
        finally:
            try:
                sock.settimeout(old_timeout)
            except Exception:
                pass

    @staticmethod
    def _extract_jpeg(payload: bytes) -> bytes | None:
        start = payload.find(SOI)
        if start < 0:
            return None
        end = payload.find(EOI, start + 2)
        if end < 0:
            return None
        return payload[start : end + 2]

    # ---------- X1：322 端口 RTSPS -> ffmpeg -> JPEG ----------
    def _capture_rtsp(self) -> None:
        ip = str(self.config.get("printer_ip") or "")
        code = str(self.config.get("access_code") or "")
        url = f"rtsps://bblp:{quote(code, safe='')}@{ip}:322/streaming/live/1"
        cmd = [
            "ffmpeg",
            "-nostdin",
            "-hide_banner",
            "-loglevel",
            "error",
            "-rtsp_transport",
            "tcp",
            "-tls_verify",
            "0",
            "-timeout",
            "10000000",
            "-i",
            url,
            "-an",
            "-vf",
            "scale=1280:-2,fps=4",
            "-f",
            "mjpeg",
            "-q:v",
            "6",
            "pipe:1",
        ]
        self._set_state("connecting", "正在通过 RTSP 连接 X1 摄像头…", "rtsp322")
        proc = subprocess.Popen(
            cmd,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            bufsize=0,
        )
        self._proc = proc
        assert proc.stdout is not None
        buf = b""
        got_frame = False
        while not self._stop.is_set():
            if proc.poll() is not None:
                break
            chunk = proc.stdout.read(8192)
            if not chunk:
                break
            buf += chunk
            while True:
                start = buf.find(SOI)
                if start < 0:
                    buf = buf[-2:]
                    break
                end = buf.find(EOI, start + 2)
                if end < 0:
                    buf = buf[start:]
                    if len(buf) > 12 * 1024 * 1024:
                        buf = buf[-2:]
                    break
                frame = buf[start : end + 2]
                buf = buf[end + 2 :]
                self._set_frame(frame)
                got_frame = True
            if len(buf) > 16 * 1024 * 1024:
                buf = buf[-2:]
        if not got_frame:
            raise ConnectionError("ffmpeg produced no frame")

    def restart(self) -> None:
        """用户点“刷新画面”时，主动断开旧连接，让主循环马上重连。

        不销毁线程，避免旧线程卡在 socket 读取时和新线程同时访问。
        """
        self._close_connections()
        with self._lock:
            self._state = "connecting"
            self._message = "正在重新连接摄像头…"
        # 关闭 socket / ffmpeg 后，主循环会捕获到异常并在几秒内自动重试。

    def poke(self) -> None:
        """保留给以后的快速重试使用。"""
        self._last_attempt = 0.0
