"""把打印机上报的 MQTT 原始状态，整理成网页能直接使用的中文数据。"""

from __future__ import annotations

import copy
import logging
import re
import threading
import time
from datetime import datetime
from pathlib import Path
from typing import Any

from .hms import contains_runout_hms, parse_hms_list

LOGGER = logging.getLogger("bambu")

SUPPORTED_MODELS = {"X1C", "X1", "X1E", "P1S", "P1P", "A1", "A1MINI"}

MODEL_SERIAL_PREFIX = {
    "00M": "X1C",
    "01P": "P1S",
    "01S": "P1P",
    "039": "A1",
    "030": "A1MINI",
    "03W": "X1E",
}

MODEL_DISPLAY = {
    "X1C": "X1 Carbon",
    "X1": "X1",
    "X1E": "X1E",
    "P1S": "P1S",
    "P1P": "P1P",
    "A1": "A1",
    "A1MINI": "A1 mini",
}

# stg_cur 阶段码（社区整理，固件版本不同可能有差异）
STAGE_NAMES = {
    -1: "空闲",
    0: "打印",
    1: "自动调平",
    2: "热床预热",
    3: "机械共振检测",
    4: "换料",
    5: "等待",
    6: "暂停",
    7: "加热喷嘴",
    8: "挤出校准",
    9: "扫描热床",
    10: "检查首层",
    11: "识别打印板",
    12: "激光雷达校准",
    13: "工具头归位",
    14: "清洁喷嘴",
    15: "检查挤出机温度",
    16: "用户暂停",
    17: "前门打开暂停",
    18: "激光雷达校准",
    19: "流量校准",
    20: "喷嘴温度异常",
    21: "热床温度异常",
    22: "退料",
    24: "进料",
    25: "电机噪音校准",
    31: "电机噪音测试",
    47: "调平第一阶段",
    48: "调平第二阶段",
    255: "空闲",
}

CALIBRATION_STAGES = {1, 3, 8, 9, 10, 12, 13, 18, 19, 25, 31, 47, 48}
FILAMENT_STAGES = {4, 22, 24}
HEATING_STAGES = {2, 7, 15}

GCODE_STATE_LABEL = {
    "IDLE": "待机",
    "PREPARE": "准备中",
    "RUNNING": "打印中",
    "PAUSE": "已暂停",
    "FINISH": "已完成",
    "FAILED": "报错",
    "SLICING": "切片中",
    "INIT": "初始化",
}

AMS_TRAY_STATE = {
    0: "空槽",
    1: "进料中",
    2: "已装料",
    3: "就绪",
    11: "就绪",
}

CHAMBER_MODELS = {"X1C", "X1", "X1E"}


def deep_merge(base: dict[str, Any], patch: dict[str, Any]) -> dict[str, Any]:
    """MQTT 常常只发变化的部分，这里递归合并。列表直接替换。"""
    for key, value in patch.items():
        if isinstance(value, dict) and isinstance(base.get(key), dict):
            deep_merge(base[key], value)
        else:
            base[key] = copy.deepcopy(value)
    return base


def safe_int(value: Any, default: int = 0) -> int:
    try:
        if isinstance(value, float):
            return int(value)
        if isinstance(value, str):
            value = value.strip()
            if not value:
                return default
            return int(float(value))
        return int(value)
    except (TypeError, ValueError):
        return default


def safe_float(value: Any, default: float = 0.0) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        return default


def parse_hex_bits(value: Any) -> int:
    if value is None:
        return 0
    if isinstance(value, int):
        return value
    try:
        return int(str(value), 16)
    except (TypeError, ValueError):
        return safe_int(value, 0)


def has_bit(value: Any, bit: int) -> bool:
    return bool((parse_hex_bits(value) >> bit) & 1)


def _normalize_model(value: str) -> str:
    text = str(value or "").strip().upper().replace("-", " ")
    if not text:
        return ""
    compact = re.sub(r"[^A-Z0-9]", "", text)
    if "A1MINI" in compact:
        return "A1MINI"
    if "X1CARBON" in compact or compact.endswith("X1C"):
        return "X1C"
    if "X1E" in compact:
        return "X1E"
    if "P1S" in compact:
        return "P1S"
    if "P1P" in compact:
        return "P1P"
    if compact.endswith("A1") or "BAMBU LABA1" in text:
        return "A1"
    if compact.endswith("X1") or "X1" == compact:
        return "X1"
    return ""


def _bits_set(value: Any) -> list[int]:
    """把 tray_exist_bits 这类十六进制位图展开成编号列表。"""
    number = parse_hex_bits(value)
    return [i for i in range(64) if (number >> i) & 1]


class PrinterState:
    def __init__(self, config, data_dir: Path):
        self.config = config
        self.data_dir = data_dir
        self._lock = threading.RLock()
        self._raw_print: dict[str, Any] = {}
        self._info: dict[str, Any] = {}
        self._device: dict[str, Any] = {}
        self.connected = False
        self.connection_message = "正在连接打印机…"
        self.last_report_at: float | None = None
        self.last_report_wall: str | None = None
        self._model_key = self._normalize_model_guess(config.get("model", ""))
        if not self._model_key:
            serial = str(config.get("serial", "")).upper()
            for prefix, key in MODEL_SERIAL_PREFIX.items():
                if serial.startswith(prefix):
                    self._model_key = key
                    break

    # ---------- 连接状态 ----------
    def set_connection(self, connected: bool, message: str = "") -> None:
        with self._lock:
            self.connected = bool(connected)
            if message:
                self.connection_message = message
            if connected:
                self.connection_message = "打印机已连接"

    def mark_connecting(self, message: str = "正在连接打印机…") -> None:
        with self._lock:
            self.connected = False
            self.connection_message = message

    # ---------- 上报处理 ----------
    def ingest(self, payload: dict[str, Any]) -> None:
        if not isinstance(payload, dict):
            return
        with self._lock:
            print_patch = payload.get("print")
            if isinstance(print_patch, dict):
                deep_merge(self._raw_print, print_patch)
            info_patch = payload.get("info")
            if isinstance(info_patch, dict):
                self._merge_info(info_patch)
            device_patch = payload.get("device")
            if isinstance(device_patch, dict):
                deep_merge(self._device, device_patch)
            # 有的固件把版本信息直接放在顶层
            if any(k in payload for k in ("module", "product_name", "dev_product_name")):
                self._merge_info(payload)
            self.last_report_at = time.time()
            self.last_report_wall = datetime.now().astimezone().isoformat(timespec="seconds")
            self._model_key = self._detect_model_locked()

    def _merge_info(self, patch: dict[str, Any]) -> None:
        modules = patch.get("module")
        if isinstance(modules, list):
            existing = {
                str(m.get("name")): m
                for m in (self._info.get("module") or [])
                if isinstance(m, dict)
            }
            order: list[str] = []
            for item in self._info.get("module") or []:
                if isinstance(item, dict):
                    name = str(item.get("name") or "")
                    if name not in order:
                        order.append(name)
            for item in modules:
                if not isinstance(item, dict):
                    continue
                name = str(item.get("name") or "")
                if not name:
                    continue
                if name in existing:
                    existing[name].update(item)
                else:
                    existing[name] = item
                    order.append(name)
            self._info["module"] = [existing[name] for name in order if name in existing]
        for key, value in patch.items():
            if key == "module":
                continue
            if isinstance(value, dict) and isinstance(self._info.get(key), dict):
                deep_merge(self._info[key], value)
            else:
                self._info[key] = copy.deepcopy(value)

    # ---------- 型号/设备信息 ----------
    def _normalize_model_guess(self, value: str) -> str:
        return _normalize_model(value) or str(value or "").strip().upper()

    def _detect_model_locked(self) -> str:
        configured = _normalize_model(self.config.get("model", ""))
        if configured:
            return configured

        texts: list[str] = []
        for source in (self._info, self._device, self._raw_print):
            for key in (
                "product_name",
                "dev_product_name",
                "dev_model_name",
                "device_name",
                "printer_type",
                "model",
            ):
                if source.get(key):
                    texts.append(str(source[key]))
        for module in self._info.get("module") or []:
            if isinstance(module, dict):
                for key in ("product_name", "dev_product_name", "model", "name"):
                    if module.get(key):
                        texts.append(str(module[key]))

        for text in texts:
            key = _normalize_model(text)
            if key:
                return key
            lower = text.lower()
            if "x1 carbon" in lower or "x1c" in lower:
                return "X1C"
            if "a1 mini" in lower:
                return "A1MINI"
            if "p1s" in lower:
                return "P1S"
            if "p1p" in lower:
                return "P1P"
            if "x1e" in lower:
                return "X1E"
            if "x1" in lower:
                return "X1"
            if re.search(r"\ba1\b", lower):
                return "A1"

        serial = str(self.config.get("serial", "")).upper()
        for prefix, key in MODEL_SERIAL_PREFIX.items():
            if serial.startswith(prefix):
                return key
        return ""

    def model_key(self) -> str:
        with self._lock:
            return self._model_key

    def firmware(self) -> str:
        with self._lock:
            for module in self._info.get("module") or []:
                if isinstance(module, dict) and str(module.get("name", "")).lower() == "ota":
                    value = module.get("sw_ver") or module.get("firmware")
                    if value:
                        return str(value)
            for source in (self._info, self._raw_print):
                for key in ("firmware_version", "sw_ver", "ota_version"):
                    if source.get(key):
                        return str(source[key])
            return "未知"

    def product_name(self) -> str:
        with self._lock:
            for source in (self._info, self._device, self._raw_print):
                for key in ("product_name", "dev_product_name", "dev_model_name", "device_name"):
                    if source.get(key):
                        return str(source[key])
            for module in self._info.get("module") or []:
                if isinstance(module, dict):
                    for key in ("product_name", "dev_product_name"):
                        if module.get(key):
                            return str(module[key])
        model_key = self.model_key()
        return MODEL_DISPLAY.get(model_key, "")

    def printer_name(self) -> str:
        configured = str(self.config.get("printer_name") or "").strip()
        if configured:
            return configured
        with self._lock:
            for source in (self._raw_print, self._info, self._device):
                for key in ("device_name", "dev_name", "name"):
                    value = source.get(key)
                    if value and str(value).strip() and str(value).strip() not in {"0", "1"}:
                        return str(value).strip()
        product = self.product_name()
        serial = str(self.config.get("serial", ""))
        suffix = f"（尾号 {serial[-4:]}）" if len(serial) >= 4 else ""
        return (product or "我的拓竹打印机") + suffix

    # ---------- AMS ----------
    def _parse_ams_locked(self) -> dict[str, Any]:
        ams = self._raw_print.get("ams")
        units_raw = []
        if isinstance(ams, dict):
            units_raw = ams.get("ams") or []
        if not isinstance(units_raw, list):
            units_raw = []

        tray_now = safe_int(ams.get("tray_now"), 255) if isinstance(ams, dict) else 255
        tray_tar = safe_int(ams.get("tray_tar"), 255) if isinstance(ams, dict) else 255
        exist_bits = ams.get("tray_exist_bits") if isinstance(ams, dict) else None
        existing_ids = set(_bits_set(exist_bits)) if exist_bits not in (None, "") else set()

        units: list[dict[str, Any]] = []
        alerts: list[dict[str, str]] = []
        active_tray: dict[str, Any] | None = None
        target_tray: dict[str, Any] | None = None

        for unit_index, unit in enumerate(units_raw):
            if not isinstance(unit, dict):
                continue
            ams_id = safe_int(unit.get("id"), unit_index)
            trays_raw = unit.get("tray") or []
            if not isinstance(trays_raw, list):
                trays_raw = []
            trays: list[dict[str, Any]] = []
            for slot_index, tray in enumerate(trays_raw):
                if not isinstance(tray, dict):
                    continue
                slot_id = safe_int(tray.get("id"), slot_index)
                global_id = ams_id * 4 + slot_id
                tray_type = str(tray.get("tray_type") or "").strip()
                sub_brand = str(tray.get("tray_sub_brands") or "").strip()
                name = sub_brand or tray_type or "未识别耗材"
                color_raw = str(tray.get("tray_color") or "").upper().lstrip("#")
                color = f"#{color_raw[:6]}" if len(color_raw) >= 6 else "#6B7280"
                remain = safe_int(tray.get("remain"), -1)
                if remain >= 0:
                    remain = max(0, min(100, remain))
                weight = safe_float(tray.get("tray_weight"), 1000.0)
                if weight <= 0:
                    weight = 1000.0
                remain_grams = round(weight * remain / 100.0) if remain >= 0 else None
                state_code = safe_int(tray.get("state"), 0)
                present = global_id in existing_ids if existing_ids else bool(tray_type)
                if not trays_raw:
                    present = False
                active = present and tray_now == global_id
                pending = present and tray_tar == global_id and tray_tar != tray_now
                state_text = AMS_TRAY_STATE.get(state_code, "处理中" if state_code else "就绪")
                if not present:
                    state_text = "空槽"
                rfid_missing = bool(present and not str(tray.get("tag_uid") or "").strip())
                low = bool(present and remain >= 0 and remain <= 10)
                # 只有“槽位不存在”或明确剩 0% 才算空。第三方料盘可能按不出来
                # 原厂 RFID 信息，不能直接当成空槽。
                empty = bool(not present or (present and remain == 0))
                if present and empty:
                    state_text = "耗材用尽"
                tray_info = {
                    "ams_id": ams_id,
                    "slot_id": slot_id,
                    "global_id": global_id,
                    "name": name if present else "空槽",
                    "type": tray_type or "未知",
                    "color": color,
                    "remain_percent": remain,
                    "remain_grams": remain_grams,
                    "state_code": state_code,
                    "state": state_text,
                    "present": present,
                    "active": active,
                    "pending": pending,
                    "low": low,
                    "empty": empty,
                    "rfid_missing": rfid_missing,
                    "settings": {
                        "nozzle_min": safe_int(tray.get("nozzle_temp_min"), 0) or None,
                        "nozzle_max": safe_int(tray.get("nozzle_temp_max"), 0) or None,
                    },
                }
                if active:
                    active_tray = dict(tray_info)
                if pending:
                    target_tray = dict(tray_info)
                if present and empty:
                    alerts.append({"level": "error", "text": f"AMS {ams_id + 1}-{slot_id + 1} 的耗材已经用完，请更换"})
                elif present and low:
                    alerts.append(
                        {
                            "level": "error" if remain == 0 else "warning",
                            "text": f"AMS {ams_id + 1}-{slot_id + 1} 耗材只剩 {remain}%，请准备更换",
                        }
                    )
                elif present and rfid_missing:
                    alerts.append(
                        {
                            "level": "warning",
                            "text": f"AMS {ams_id + 1}-{slot_id + 1} 没有识别到原厂 RFID（第三方料盘需要手动确认耗材信息）",
                        }
                    )
                trays.append(tray_info)
            units.append(
                {
                    "id": ams_id,
                    "humidity": unit.get("humidity"),
                    "temp": unit.get("temp"),
                    "trays": trays,
                }
            )

        return {
            "present": bool(units),
            "units": units,
            "tray_now": tray_now,
            "tray_tar": tray_tar,
            "active": active_tray,
            "target": target_tray,
            "alerts": alerts[:12],
        }

    # ---------- 状态主逻辑 ----------
    def _derive_status_locked(self, ams_info: dict[str, Any], hms: list[dict[str, Any]]) -> dict[str, Any]:
        p = self._raw_print
        gcode_state = str(p.get("gcode_state") or "").upper()
        stg_cur = safe_int(p.get("stg_cur"), -255)
        stage_name = STAGE_NAMES.get(stg_cur, "")
        progress = safe_int(p.get("mc_percent"), 0)
        if gcode_state == "FINISH":
            progress = 100
        progress = max(0, min(100, progress))
        remaining = safe_int(p.get("mc_remaining_time"), 0)
        nozzle = safe_float(p.get("nozzle_temper"), 0)
        nozzle_target = safe_float(p.get("nozzle_target_temper"), 0)
        bed = safe_float(p.get("bed_temper"), 0)
        bed_target = safe_float(p.get("bed_target_temper"), 0)
        chamber = safe_float(p.get("chamber_temper"), 0)
        layer = safe_int(p.get("layer_num"), 0)
        total_layers = safe_int(p.get("total_layer_num"), 0)
        raw_error = safe_int(p.get("print_error"), 0)

        label = "未知"
        code = "unknown"
        tone = "neutral"
        sub_text = stage_name

        if not self.connected:
            code, label, tone = "offline", "离线", "neutral"
            sub_text = ""
        elif gcode_state == "FAILED":
            code, label, tone = "error", "报错", "red"
        elif gcode_state == "PAUSE":
            code, label, tone = "paused", "已暂停", "orange"
            if stage_name:
                sub_text = f"{stage_name} · 已暂停"
        elif gcode_state == "FINISH":
            code, label, tone = "finished", "已完成", "green"
            sub_text = "可以取下打印件了"
        elif gcode_state in {"RUNNING", "PREPARE", "SLICING", "INIT"}:
            if stg_cur in FILAMENT_STAGES:
                code, label, tone = "changing_filament", "换料中", "blue"
            elif stg_cur in CALIBRATION_STAGES:
                code, label, tone = "calibrating", "校准中", "blue"
            elif gcode_state == "PREPARE" or stg_cur in HEATING_STAGES:
                heating = (nozzle_target - nozzle > 3) or (bed_target - bed > 3)
                if heating or stg_cur in HEATING_STAGES:
                    code, label, tone = "heating", "预热中", "orange"
                else:
                    code, label, tone = "preparing", "准备中", "blue"
            else:
                code, label, tone = "printing", "打印中", "green"
        elif gcode_state == "IDLE":
            if stg_cur in CALIBRATION_STAGES:
                code, label, tone = "calibrating", "校准中", "blue"
            elif stg_cur in FILAMENT_STAGES:
                code, label, tone = "changing_filament", "换料中", "blue"
            elif (nozzle_target - nozzle > 3) or (bed_target - bed > 3):
                code, label, tone = "heating", "预热中", "orange"
            else:
                code, label, tone = "idle", "待机", "green"
        else:
            code, label, tone = "unknown", "连接中", "neutral"

        if raw_error and gcode_state not in {"RUNNING", "PREPARE"} and code != "offline":
            code, label, tone = "error", "报错", "red"
            sub_text = "打印机报告了错误，请查看机器提醒"

        # 严重 HMS 在空闲时显示为报错；打印中仍然保留打印状态并弹出提醒
        if code in {"idle", "unknown"} and any(h.get("severity") == "error" for h in hms):
            code, label, tone = "error", "报错", "red"

        # 已用时长估算
        elapsed_minutes = self._estimate_elapsed(progress, remaining, gcode_state)
        eta = ""
        if remaining > 0:
            finish_ts = time.time() + remaining * 60
            eta = datetime.fromtimestamp(finish_ts).strftime("%H:%M")

        fan_raw = safe_int(p.get("cooling_fan_speed"), 0)
        fan_percent = round(fan_raw / 255 * 100) if fan_raw > 100 else fan_raw

        return {
            "code": code,
            "label": label,
            "tone": tone,
            "raw_state": gcode_state,
            "stage": stg_cur,
            "stage_name": stage_name,
            "sub_text": sub_text,
            "progress": progress,
            "layer": layer,
            "total_layers": total_layers,
            "remaining_minutes": remaining,
            "elapsed_minutes": elapsed_minutes,
            "eta": eta,
            "nozzle": {"current": round(nozzle, 1), "target": round(nozzle_target, 1)},
            "bed": {"current": round(bed, 1), "target": round(bed_target, 1)},
            "chamber": round(chamber, 1),
            "fan_percent": max(0, min(100, fan_percent)),
            "speed_percent": safe_int(p.get("spd_mag"), 100),
            "print_error": raw_error,
            "job_name": self._job_name_locked(),
            "job_file": str(p.get("gcode_file") or ""),
        }

    def _estimate_elapsed(self, progress: int, remaining: int, gcode_state: str) -> int:
        p = self._raw_print
        start_raw = p.get("gcode_start_time")
        start_ts = safe_int(start_raw, 0)
        now = time.time()
        if 1_577_836_800 < start_ts < now + 86_400 and gcode_state in {"RUNNING", "PAUSE", "PREPARE"}:
            return max(0, int((now - start_ts) / 60))
        if progress > 0 and remaining > 0 and progress < 100:
            total = remaining / (1 - progress / 100)
            return max(0, int(total - remaining))
        return 0

    def _job_name_locked(self) -> str:
        p = self._raw_print
        for key in ("subtask_name", "gcode_file", "print_name"):
            value = str(p.get(key) or "").strip()
            if value:
                if "/" in value:
                    value = value.rsplit("/", 1)[-1]
                value = re.sub(r"\.(gcode|3mf|gcode\.3mf)$", "", value, flags=re.I)
                return value
        return ""

    # ---------- 灯光/能力 ----------
    def _lights_locked(self) -> dict[str, Any]:
        report = self._raw_print.get("lights_report")
        nodes: list[dict[str, Any]] = []
        if isinstance(report, list):
            for item in report:
                if isinstance(item, dict) and item.get("node"):
                    nodes.append(
                        {
                            "node": str(item.get("node")),
                            "mode": str(item.get("mode") or "off").lower(),
                        }
                    )
        node = ""
        for preferred in ("chamber_light", "work_light", "chamber_light2"):
            if any(n["node"] == preferred for n in nodes):
                node = preferred
                break
        if not node and nodes:
            node = nodes[0]["node"]
        is_on = next((n["mode"] == "on" for n in nodes if n["node"] == node), False)
        model = self.model_key()
        supported = bool(nodes) or (self.connected and model in {"X1C", "X1", "X1E", "P1S", "A1", "A1MINI"})
        return {
            "supported": supported,
            "node": node or "chamber_light",
            "on": is_on,
            "nodes": nodes,
        }

    def _capabilities_locked(self, hms: list[dict[str, Any]]) -> dict[str, Any]:
        model = self.model_key()
        known_model = model in SUPPORTED_MODELS
        fun = self._raw_print.get("fun")
        home_flag = self._raw_print.get("home_flag", 0)
        # 社区资料：fun 的 bit 10、home_flag 的 bit 21 表示支持电机噪音校准
        noise_supported = has_bit(fun, 10) or has_bit(home_flag, 21)
        paused = str(self._raw_print.get("gcode_state") or "").upper() == "PAUSE"
        return {
            "ams": bool(self._raw_print.get("ams")),
            "chamber_temp": model in CHAMBER_MODELS,
            "light": self._lights_locked()["supported"],
            "camera": bool(self.config.get("camera_enabled", True))
            and model not in {"P1P"},
            "auto_level": bool(self.connected and known_model),
            "vibration_cali": bool(self.connected and known_model),
            "motor_noise_cali": bool(self.connected and known_model and noise_supported),
            "home": bool(self.connected and known_model),
            "preheat": bool(self.connected),
            "filament_recovery": bool(self.connected and paused and contains_runout_hms(hms)),
            "start_print": bool(self.connected),
            "gcode": bool(self.config.get("gcode_enabled", False)),
            "speed_control": bool(self.connected),
            "fan_control": bool(self.connected),
            "temp_control": bool(self.connected),
        }

    # ---------- 对外快照 ----------
    def snapshot(self) -> dict[str, Any]:
        with self._lock:
            hms = parse_hms_list(self._raw_print.get("hms"))
            ams = self._parse_ams_locked()
            hms_runout = contains_runout_hms(hms)
            status = self._derive_status_locked(ams, hms)
            lights = self._lights_locked()
            caps = self._capabilities_locked(hms)
            if hms_runout and status["code"] == "paused":
                caps["filament_recovery"] = True

            issues = self.config.validate_printer()
            model_key = self._model_key
            chamber_value = safe_float(self._raw_print.get("chamber_temper"), 0)
            # P1S 偶尔会上报一个很小的 chamber_temper（例如 5），并不是真实腔温；
            # 只在数值合理时显示，X1 系列则按机型直接支持。
            chamber_reported = (
                "chamber_temper" in self._raw_print
                and 10.0 < chamber_value < 80.0
            )
            return {
                "connected": self.connected,
                "connection_message": self.connection_message,
                "config_ready": not issues,
                "config_issues": issues,
                "last_report_at": self.last_report_wall,
                "server_time": datetime.now().astimezone().isoformat(timespec="seconds"),
                "device": {
                    "name": self.printer_name(),
                    "model": MODEL_DISPLAY.get(model_key, self.product_name() or "型号未识别"),
                    "model_key": model_key,
                    "serial": str(self.config.get("serial") or ""),
                    "firmware": self.firmware(),
                    "ip": str(self.config.get("printer_ip") or ""),
                },
                "status": status,
                "temps": {
                    "nozzle": status["nozzle"],
                    "bed": status["bed"],
                    "chamber": status["chamber"],
                    "chamber_supported": (model_key in CHAMBER_MODELS or chamber_reported),
                },
                "job": {
                    "name": status["job_name"],
                    "file": status["job_file"],
                    "progress": status["progress"],
                },
                "lights": lights,
                "ams": ams,
                "hms": hms,
                "supports": caps,
                "settings": self.config.public_dict(),
                "raw_hints": {
                    "gcode_state": str(self._raw_print.get("gcode_state") or ""),
                    "wifi_signal": self._raw_print.get("wifi_signal"),
                    "sdcard": self._raw_print.get("sdcard"),
                },
            }
