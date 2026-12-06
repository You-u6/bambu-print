"""拓竹局域网 MQTT 客户端。

通信参数（拓竹局域网协议）：
- 地址：打印机 IP
- 端口：8883（MQTT over TLS）
- 用户名：bblp
- 密码：打印机屏幕上显示的 8 位局域网访问码
- TLS 证书：打印机自签名，因此不校验证书
- 上报主题（订阅）：device/{序列号}/report
- 控制主题（发布）：device/{序列号}/request
- 请求全量状态：{"pushing": {"command": "pushall", "version": 1, "push_target": 1}}
  注意：pushall 属于 pushing 命名空间，不是 print。P1 系列只回增量状态，
  客户端必须把每条 print.push_status 合并到本地状态。

注意：这里只连本地打印机，不会连接拓竹云。新版固件要求打印机开启
“仅局域网模式 + 开发者模式”，否则指令可能被拒绝。
"""

from __future__ import annotations

import json
import logging
import socket
import ssl
import threading
import time
import uuid
from typing import Any

import paho.mqtt.client as mqtt

LOGGER = logging.getLogger("bambu")


class PrinterOfflineError(RuntimeError):
    pass


class BambuMqtt:
    def __init__(self, config, printer_state, action_log):
        self.config = config
        self.state = printer_state
        self.action_log = action_log
        self._lock = threading.RLock()
        self._stop = threading.Event()
        self._wake = threading.Event()
        self._thread: threading.Thread | None = None
        self._client: mqtt.Client | None = None
        self._seq = 0
        self._attempted = False
        self._ever_connected = False
        self._last_pushall = 0.0
        self._last_connect_error = ""

    # ---------- 生命周期 ----------
    def start(self) -> None:
        if self._thread and self._thread.is_alive():
            return
        self._stop.clear()
        self._thread = threading.Thread(target=self._run, name="bambu-mqtt", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        self._wake.set()
        with self._lock:
            client = self._client
        if client:
            try:
                client.disconnect()
            except Exception:
                pass
        if self._thread:
            self._thread.join(timeout=3)

    def wake(self) -> None:
        self._wake.set()

    def manual_reconnect(self) -> None:
        self._attempted = False
        self.wake()

    @property
    def topics(self) -> tuple[str, str]:
        serial = str(self.config.get("serial") or "")
        return (f"device/{serial}/report", f"device/{serial}/request")

    # ---------- 主循环 ----------
    def _run(self) -> None:
        while not self._stop.is_set():
            if not self.config.printer_ready():
                self.state.set_connection(
                    False,
                    "打印机信息还没填完整，请先修改 config/config.json",
                )
                self._wait(3)
                continue

            if not self.config.get("auto_reconnect", True) and self._attempted:
                self.state.set_connection(False, "自动重连已关闭。你可以在设置里重新连接。")
                self._wait(2)
                continue

            self._attempted = True
            self.state.mark_connecting("正在连接打印机…（8883 / TLS）")
            try:
                self._connect_and_loop()
            except Exception as exc:
                self._last_connect_error = self._friendly_error(exc)
                LOGGER.warning("MQTT 连接中断：%s", exc)
                self.state.set_connection(False, self._last_connect_error)
            finally:
                if not self._stop.is_set() and self.state.connected:
                    self.state.set_connection(False, "和打印机的连接断开了，正在尝试恢复…")
                self._close_client()
            if not self._stop.is_set():
                delay = 2 if self._ever_connected else 5
                self._wait(delay)

    def _wait(self, seconds: float) -> None:
        self._wake.wait(seconds)
        self._wake.clear()

    def _friendly_error(self, exc: Exception) -> str:
        text = str(exc)
        if isinstance(exc, ssl.SSLError):
            return "加密连接失败，请检查访问码和打印机局域网模式"
        if isinstance(exc, socket.timeout):
            return "连接打印机超时，请检查 IP、Wi-Fi 和防火墙"
        if isinstance(exc, ConnectionRefusedError):
            return "打印机拒绝连接，请确认打印机已开机并开启仅局域网模式"
        if isinstance(exc, socket.gaierror):
            return "找不到这个打印机 IP，请检查地址是否填写正确"
        if "not authorised" in text.lower() or "not authorized" in text.lower():
            return "访问码可能不正确，请重新核对 8 位访问码"
        return "暂时连不上打印机，面板会自动重试"

    def _build_client(self) -> mqtt.Client:
        client_id = f"bambu-panel-{uuid.uuid4().hex[:8]}"
        client = mqtt.Client(
            callback_api_version=mqtt.CallbackAPIVersion.VERSION2,
            client_id=client_id,
            protocol=mqtt.MQTTv311,
        )
        client.username_pw_set("bblp", str(self.config.get("access_code") or ""))
        client.tls_set(cert_reqs=ssl.CERT_NONE)
        client.tls_insecure_set(True)
        client.on_connect = self._on_connect
        client.on_disconnect = self._on_disconnect
        client.on_message = self._on_message
        return client

    def _connect_and_loop(self) -> None:
        client = self._build_client()
        with self._lock:
            self._client = client
        host = str(self.config.get("printer_ip") or "")
        client.connect(host, 8883, keepalive=60)
        # 不使用 loop_start，由本线程独占 loop()，这样“自动重连开关”才可控
        while not self._stop.is_set():
            rc = client.loop(timeout=1.0)
            if rc != mqtt.MQTT_ERR_SUCCESS:
                break
            if not client.is_connected():
                break
            now = time.time()
            # P1P/P1S 对 pushall 有频率限制（社区建议不要少于约 5 分钟一次）。
            # 平时靠打印机的增量 push_status 更新，这里只做低频兜底。
            if now - self._last_pushall > 300:
                self._last_pushall = now
                self._publish_pushall()

    def _close_client(self) -> None:
        with self._lock:
            client = self._client
            self._client = None
        if client:
            try:
                client.disconnect()
            except Exception:
                pass
            try:
                client.loop_stop()
            except Exception:
                pass

    # ---------- 回调 ----------
    def _on_connect(self, client, userdata, flags, reason_code, properties) -> None:
        rc = getattr(reason_code, "value", reason_code)
        if rc != 0:
            message = "访问码可能不正确，请核对 8 位访问码" if rc in (4, 5) else "打印机拒绝了连接"
            self.state.set_connection(False, message)
            LOGGER.warning("MQTT CONNACK 失败：%s", reason_code)
            try:
                client.disconnect()
            except Exception:
                pass
            return
        report_topic, _ = self.topics
        client.subscribe(report_topic, qos=0)
        self._ever_connected = True
        self.state.set_connection(True, "打印机已连接")
        self._last_pushall = time.time()
        LOGGER.info("MQTT 已连接，订阅 %s", report_topic)
        try:
            # 连上后主动要一次完整状态（必须用 pushing 命名空间）
            self._publish_pushall()
            # 顺便获取固件版本/型号（部分固件通过 info 上报）
            self._publish_ns("info", {"command": "get_version"}, log=False)
        except Exception:
            LOGGER.exception("连接后请求初始状态失败，稍后会自动重试")

    def _on_disconnect(self, client, userdata, disconnect_flags, reason_code, properties) -> None:
        if not self._stop.is_set():
            self.state.set_connection(False, "和打印机的连接断开了，正在尝试恢复…")

    def _on_message(self, client, userdata, msg) -> None:
        try:
            payload = json.loads(msg.payload.decode("utf-8", errors="replace"))
        except json.JSONDecodeError:
            LOGGER.warning("收到无法解析的 MQTT 消息，已忽略")
            return
        if isinstance(payload, dict):
            self.state.ingest(payload)

    # ---------- 发布 ----------
    def _next_seq(self) -> str:
        with self._lock:
            self._seq = (self._seq + 1) % 100000
            return str(self._seq)

    def _publish_ns(
        self,
        namespace: str,
        data: dict[str, Any],
        *,
        log: bool = True,
        detail: str = "",
    ) -> bool:
        _, request_topic = self.topics
        with self._lock:
            client = self._client
            if not client or not client.is_connected():
                raise PrinterOfflineError("打印机当前不在线，指令没有发送")
            body = {namespace: {**data, "sequence_id": data.get("sequence_id") or self._next_seq()}}
            raw = json.dumps(body, ensure_ascii=False, separators=(",", ":"))
            info = client.publish(request_topic, raw, qos=0, retain=False)
            if info.rc != mqtt.MQTT_ERR_SUCCESS:
                raise PrinterOfflineError("指令发送失败，打印机连接可能刚刚断开")
        if log:
            self.action_log.write(
                action=namespace,
                detail=detail or str(data.get("command") or namespace),
                payload=body,
            )
        LOGGER.info("发送 MQTT 指令：%s", detail or data.get("command") or namespace)
        return True

    def _publish_print(
        self,
        data: dict[str, Any],
        *,
        log: bool = True,
        detail: str = "",
    ) -> bool:
        return self._publish_ns("print", data, log=log, detail=detail)

    def _publish_pushall(self) -> None:
        # 注意命名空间是 pushing，不是 print。
        self._publish_ns(
            "pushing",
            {"command": "pushall", "version": 1, "push_target": 1},
            log=False,
        )

    # ---------- 指令 ----------
    def request_pushall(self, force: bool = False) -> bool:
        now = time.time()
        # 防止用户连续点“刷新”把 P1 的状态请求打进限流。
        if not force and now - self._last_pushall < 60:
            return False
        self._last_pushall = now
        self._publish_pushall()
        return True

    def send_pause(self) -> None:
        self._publish_print({"command": "pause"}, detail="暂停打印")

    def send_resume(self) -> None:
        self._publish_print({"command": "resume"}, detail="继续打印")

    def send_stop(self) -> None:
        self._publish_print({"command": "stop"}, detail="停止打印")

    def send_light(self, node: str, on: bool) -> None:
        self._publish_ns(
            "system",
            {
                "command": "ledctrl",
                "led_node": node or "chamber_light",
                "led_mode": "on" if on else "off",
                "led_on_time": 500,
                "led_off_time": 500,
                "loop_times": 0,
                "interval_time": 0,
            },
            detail="打开箱体灯" if on else "关闭箱体灯",
        )

    def send_nozzle_temp(self, temperature: int) -> None:
        # 不同固件的字段名可能不同，这里使用 Bambu Studio 局域网使用的结构。
        # TODO: 个别老固件可能只接受 gcode_line 的 M104/M109，需按真机日志确认。
        self._publish_print(
            {
                "command": "set_nozzle_temp",
                "extruder_index": 0,
                "target_temp": int(temperature),
            },
            detail=f"设置喷嘴温度 {temperature}℃",
        )

    def send_bed_temp(self, temperature: int) -> None:
        # TODO: 个别老固件可能需要 M140/M190 GCode，当前使用局域网原生字段。
        self._publish_print(
            {"command": "set_bed_temp", "temp": int(temperature)},
            detail=f"设置热床温度 {temperature}℃",
        )

    def send_fan(self, percent: int) -> None:
        # fan_index 0 对应模型散热风扇（社区资料）。不同机型/固件的编号可能不同，
        # TODO: 真机验证其他风扇编号后再扩展“辅助风扇/腔体风扇”。
        speed = max(0, min(255, round(percent * 255 / 100)))
        self._publish_print(
            {"command": "set_fan", "fan_index": 0, "speed": speed},
            detail=f"设置风扇速度 {percent}%",
        )

    def send_speed(self, percent: int) -> None:
        # 原生 print_speed 只有 1-4 档；要精确到 25/50/75/100/150 只能用 M220。
        # 固件是否支持 M220 由机型/版本决定，不支持时打印机不会执行。
        self._publish_print(
            {"command": "gcode_line", "param": f"M220 S{int(percent)}\n"},
            detail=f"设置速度倍率 {percent}%",
        )

    def send_ams_change(self, ams_id: int, slot_id: int, target: int) -> None:
        if target == 255:
            detail = "AMS 退料"
        else:
            detail = f"AMS 进料：第 {ams_id + 1} 个 AMS，{slot_id + 1} 号槽"
        self._publish_print(
            {
                "command": "ams_change_filament",
                "ams_id": int(ams_id),
                "slot_id": int(slot_id),
                "target": int(target),
                "curr_temp": -1,
                "tar_temp": -1,
            },
            detail=detail,
        )

    def send_calibration(self, kind: str) -> None:
        option = {"vibration": 1, "bed": 2}.get(kind)
        if not option:
            raise ValueError("未知的校准类型")
        # option 位掩码：1=震动补偿，2=热床调平，4=首层检查
        self._publish_print(
            {"command": "calibration", "option": option},
            detail={"bed": "自动调平", "vibration": "震动补偿校准"}[kind],
        )

    # TODO: “电机噪音校准”目前没有可靠的局域网公开指令。
    # 面板不会伪造指令；只在能力位显示硬件支持提示，并引导到打印机屏幕操作。

    def send_home(self) -> None:
        self._publish_print(
            {"command": "gcode_line", "param": "G28\n"},
            detail="一键归位（G28）",
        )

    def send_gcode(self, script: str) -> None:
        if not script.strip():
            raise ValueError("GCode 不能为空")
        self._publish_print(
            {"command": "gcode_line", "param": script.rstrip("\n") + "\n"},
            detail="手动发送 GCode",
        )

    def send_project_file(self, payload: dict[str, Any]) -> None:
        self._publish_print({**payload, "command": "project_file"}, detail="启动 3MF 打印任务")
