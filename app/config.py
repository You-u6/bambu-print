"""
配置读写模块。

配置只使用一个 config.json，方便小白直接打开修改。
Docker 部署时，这个文件由宿主机目录挂载进来，升级容器不会丢。
"""

from __future__ import annotations

import copy
import ipaddress
import json
import logging
import os
import threading
from datetime import datetime
from pathlib import Path
from typing import Any

# 项目根目录：/app（容器里）或当前项目文件夹（Windows 本地）
BASE_DIR = Path(__file__).resolve().parent.parent
CONFIG_PATH = Path(os.getenv("CONFIG_PATH", str(BASE_DIR / "config" / "config.json")))
DATA_DIR = Path(os.getenv("DATA_DIR", str(BASE_DIR / "data")))

DEFAULT_CONFIG: dict[str, Any] = {
    "printer_ip": "在这里填打印机IP",
    "access_code": "在这里填8位访问码",
    "serial": "在这里填设备序列号",
    "web_password": "123456",
    "printer_name": "",
    "model": "",
    "camera_enabled": True,
    "video_flip": "none",
    "auto_reconnect": True,
    "gcode_enabled": False,
    "preheat_nozzle": 220,
    "preheat_bed": 60,
    "ftp_upload_dir": "",
    "max_upload_mb": 1024,
}

# 这些值出现在配置里时，表示用户还没有填写。
PLACEHOLDERS = {
    "在这里填打印机IP",
    "在这里填8位访问码",
    "在这里填设备序列号",
    "请填写打印机IP",
    "请填写访问码",
    "请填写序列号",
}

VIDEO_FLIP_VALUES = {"none", "mirror", "flip_v", "rotate180"}
MODEL_KEYS = {
    "X1C": "X1 Carbon",
    "X1": "X1",
    "X1E": "X1E",
    "P1S": "P1S",
    "P1P": "P1P",
    "A1": "A1",
    "A1MINI": "A1 mini",
    "A1 MINI": "A1 mini",
}


class ConfigError(RuntimeError):
    """配置问题。message 会直接展示给用户看。"""


def _as_bool(value: Any, default: bool) -> bool:
    if isinstance(value, bool):
        return value
    if isinstance(value, str):
        text = value.strip().lower()
        if text in {"true", "1", "yes", "on", "是", "开"}:
            return True
        if text in {"false", "0", "no", "off", "否", "关"}:
            return False
    if value is None:
        return default
    return bool(value)


class ConfigManager:
    def __init__(self, path: Path = CONFIG_PATH):
        self.path = path
        self._lock = threading.RLock()
        self._data: dict[str, Any] = {}
        self.error_message = ""
        self.load()

    # ---------- 读写 ----------
    def load(self) -> None:
        with self._lock:
            if not self.path.exists():
                self._data = copy.deepcopy(DEFAULT_CONFIG)
                try:
                    self._write_locked()
                except Exception:
                    logging.getLogger("bambu").exception("无法创建默认 config.json")
                    self.error_message = (
                        "无法创建 config/config.json。请检查挂载目录是否有写入权限。"
                    )
            else:
                try:
                    raw = self.path.read_text(encoding="utf-8-sig")
                    loaded = json.loads(raw)
                    if not isinstance(loaded, dict):
                        raise ValueError("配置文件最外层必须是花括号 { }")
                    self._data = {**copy.deepcopy(DEFAULT_CONFIG), **loaded}
                except Exception as exc:  # 配置坏了也不能让整个面板打不开
                    logging.getLogger("bambu").exception("读取 config.json 失败")
                    backup = self.path.with_name(
                        f"config.broken-{datetime.now():%Y%m%d-%H%M%S}.json"
                    )
                    try:
                        self.path.replace(backup)
                    except Exception:
                        backup = None
                    self._data = copy.deepcopy(DEFAULT_CONFIG)
                    try:
                        self._write_locked()
                    except Exception:
                        pass
                    self.error_message = (
                        "配置文件格式不正确，面板已经生成了一份新的默认配置。"
                        f"旧文件已备份为 {backup.name if backup else '原文件'}。"
                        "请重新填写打印机信息。"
                    )
            self._normalize_locked()

    def _write_locked(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".json.tmp")
        tmp.write_text(
            json.dumps(self._data, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )
        os.replace(tmp, self.path)

    def _normalize_locked(self) -> None:
        d = self._data
        for key in ("printer_ip", "access_code", "serial", "web_password"):
            d[key] = str(d.get(key) or "").strip()
        d["access_code"] = "".join(str(d["access_code"]).split())
        d["printer_name"] = str(d.get("printer_name") or "").strip()
        d["model"] = str(d.get("model") or "").strip().upper()
        d["camera_enabled"] = _as_bool(d.get("camera_enabled"), True)
        d["auto_reconnect"] = _as_bool(d.get("auto_reconnect"), True)
        d["gcode_enabled"] = _as_bool(d.get("gcode_enabled"), False)
        if d.get("video_flip") not in VIDEO_FLIP_VALUES:
            d["video_flip"] = "none"
        for key, default_value, lo, hi in (
            ("preheat_nozzle", 220, 0, 300),
            ("preheat_bed", 60, 0, 120),
            ("max_upload_mb", 1024, 1, 4096),
        ):
            try:
                value = int(d.get(key, default_value))
            except (TypeError, ValueError):
                value = default_value
            d[key] = max(lo, min(hi, value))
        ftp_dir = str(d.get("ftp_upload_dir") or "").strip().strip("/")
        d["ftp_upload_dir"] = ftp_dir

    def save(self) -> None:
        with self._lock:
            self._normalize_locked()
            self._write_locked()

    def get(self, key: str, default: Any = None) -> Any:
        with self._lock:
            return self._data.get(key, default)

    def public_dict(self) -> dict[str, Any]:
        """给网页看的配置。绝不包含访问码和网页密码。"""
        with self._lock:
            return {
                "printer_ip": self._data.get("printer_ip", ""),
                "serial": self._data.get("serial", ""),
                "printer_name": self._data.get("printer_name", ""),
                "model_override": self._data.get("model", ""),
                "camera_enabled": bool(self._data.get("camera_enabled", True)),
                "video_flip": self._data.get("video_flip", "none"),
                "auto_reconnect": bool(self._data.get("auto_reconnect", True)),
                "gcode_enabled": bool(self._data.get("gcode_enabled", False)),
                "preheat_nozzle": self._data.get("preheat_nozzle", 220),
                "preheat_bed": self._data.get("preheat_bed", 60),
                "max_upload_mb": self._data.get("max_upload_mb", 1024),
            }

    def update(self, patch: dict[str, Any]) -> None:
        with self._lock:
            self._data.update(patch)
            self._normalize_locked()
            self._write_locked()

    # ---------- 认证 ----------
    def web_password(self) -> str:
        return str(self.get("web_password") or "")

    def is_default_password(self) -> bool:
        return self.web_password() in {"", "123456", "请改成你的密码"}

    # ---------- 打印机配置校验 ----------
    def validate_printer(self) -> list[str]:
        issues: list[str] = []
        ip = self.get("printer_ip", "")
        serial = self.get("serial", "")
        code = self.get("access_code", "")

        if not ip or ip in PLACEHOLDERS:
            issues.append("还没有填写打印机 IP 地址")
        else:
            try:
                ipaddress.ip_address(ip)
            except ValueError:
                issues.append("打印机 IP 地址格式不对，例如应该是 192.168.1.50")

        if not serial or serial in PLACEHOLDERS:
            issues.append("还没有填写设备序列号（Serial）")
        elif len(serial) < 8 or any(ch.isspace() for ch in serial):
            issues.append("设备序列号看起来不对，请从打印机设置里完整复制")

        if not code or code in PLACEHOLDERS:
            issues.append("还没有填写局域网访问码")
        elif len(code) != 8:
            issues.append("访问码应该是 8 位，请检查是否复制完整")

        if not self.web_password():
            issues.append("网页登录密码不能为空")
        return issues

    def printer_ready(self) -> bool:
        return not self.validate_printer()

    def require_printer(self) -> None:
        issues = self.validate_printer()
        if issues:
            raise ConfigError("打印机还没配置好：" + "；".join(issues) + "。请修改 config/config.json 后重启面板。")
