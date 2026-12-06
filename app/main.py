"""FastAPI 主程序：网页、登录、打印机控制 API。"""

from __future__ import annotations

import asyncio
import hmac
import logging
import os
import re
import secrets
import time
import uuid
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

from fastapi import FastAPI, File, HTTPException, Request, UploadFile
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel
from starlette.middleware.sessions import SessionMiddleware

from .bambu.camera import CameraManager
from .bambu.mqtt_client import BambuMqtt, PrinterOfflineError
from .bambu.state import PrinterState
from .bambu.threemf import ThreeMFError, extract_thumbnail, inspect_3mf
from .config import ConfigError, ConfigManager, DATA_DIR, BASE_DIR
from .logging_setup import ActionLog, setup_logging, tail_app_log
from .print_manager import BED_TYPES, PrintManager, UserFacingError
from .storage import HistoryStore, JsonListStore, now_iso

APP_VERSION = "1.0.0"
MAX_GCODE_CHARS = 8192

# ---------- 初始化目录和配置 ----------
DATA_DIR.mkdir(parents=True, exist_ok=True)
UPLOADS_DIR = DATA_DIR / "uploads"
THUMBS_DIR = DATA_DIR / "thumbnails"
LOGS_DIR = DATA_DIR / "logs"
for folder in (UPLOADS_DIR, THUMBS_DIR, LOGS_DIR):
    folder.mkdir(parents=True, exist_ok=True)

LOGGER = setup_logging(DATA_DIR)
ACTION_LOG = ActionLog(DATA_DIR)

CONFIG = ConfigManager()
STARTUP_CONFIG_ERROR = CONFIG.error_message

STATE = PrinterState(CONFIG, DATA_DIR)
MQTT = BambuMqtt(CONFIG, STATE, ACTION_LOG)
CAMERA = CameraManager(CONFIG, STATE)
QUEUE = JsonListStore(DATA_DIR / "queue.json")
HISTORY = HistoryStore(DATA_DIR / "history.json")
PRINTS = PrintManager(
    CONFIG,
    STATE,
    MQTT,
    QUEUE,
    HISTORY,
    UPLOADS_DIR,
    THUMBS_DIR,
)


def _session_secret() -> str:
    path = DATA_DIR / ".session_secret"
    try:
        if path.exists():
            value = path.read_text(encoding="utf-8").strip()
            if len(value) >= 32:
                return value
        value = secrets.token_urlsafe(48)
        path.write_text(value, encoding="utf-8")
        try:
            os.chmod(path, 0o600)
        except Exception:
            pass
        return value
    except Exception:
        LOGGER.exception("无法保存登录密钥，重启后需要重新登录")
        return secrets.token_urlsafe(48)


@asynccontextmanager
async def lifespan(app: FastAPI):
    LOGGER.info("拓竹局域网控制面板 v%s 启动", APP_VERSION)
    if STARTUP_CONFIG_ERROR:
        LOGGER.warning(STARTUP_CONFIG_ERROR)
    MQTT.start()
    CAMERA.start()
    yield
    LOGGER.info("面板关闭，正在断开连接…")
    CAMERA.stop()
    MQTT.stop()


app = FastAPI(
    title="拓竹局域网控制面板",
    version=APP_VERSION,
    docs_url=None,
    redoc_url=None,
    openapi_url=None,
    lifespan=lifespan,
)

app.add_middleware(
    SessionMiddleware,
    secret_key=_session_secret(),
    session_cookie="bambu_panel_session",
    max_age=7 * 24 * 3600,
    same_site="lax",
    https_only=False,
)

STATIC_DIR = BASE_DIR / "static"
app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")


# ---------- 安全中间件 ----------
@app.middleware("http")
async def security_and_csrf(request: Request, call_next):
    if (
        request.method in {"POST", "PUT", "PATCH", "DELETE"}
        and request.url.path.startswith("/api/")
        and request.headers.get("x-requested-with") != "BambuPanel"
    ):
        return JSONResponse(
            status_code=403,
            content={"ok": False, "message": "请求来源校验失败，请刷新网页后重试"},
        )
    response = await call_next(request)
    response.headers.setdefault("X-Content-Type-Options", "nosniff")
    response.headers.setdefault("Referrer-Policy", "same-origin")
    response.headers.setdefault("X-Frame-Options", "DENY")
    response.headers.setdefault(
        "Content-Security-Policy",
        "default-src 'self'; img-src 'self' data: blob:; media-src 'self' blob:; "
        "style-src 'self' 'unsafe-inline'; script-src 'self'; connect-src 'self'; "
        "frame-ancestors 'none'; base-uri 'none'; form-action 'self'",
    )
    if request.url.path.startswith("/api/"):
        response.headers.setdefault("Cache-Control", "no-store")
    return response


# ---------- 统一错误提示 ----------
@app.exception_handler(HTTPException)
async def http_exception_handler(request: Request, exc: HTTPException):
    message = exc.detail if isinstance(exc.detail, str) else "操作没有完成，请稍后重试"
    return JSONResponse(
        status_code=exc.status_code,
        content={"ok": False, "message": message},
        headers=getattr(exc, "headers", None),
    )


@app.exception_handler(RequestValidationError)
async def validation_exception_handler(request: Request, exc: RequestValidationError):
    return JSONResponse(
        status_code=422,
        content={"ok": False, "message": "填写的内容格式不正确，请刷新页面后重试"},
    )


@app.exception_handler(PrinterOfflineError)
async def offline_exception_handler(request: Request, exc: PrinterOfflineError):
    return JSONResponse(status_code=409, content={"ok": False, "message": str(exc)})


@app.exception_handler(ConfigError)
async def config_exception_handler(request: Request, exc: ConfigError):
    return JSONResponse(status_code=400, content={"ok": False, "message": str(exc)})


@app.exception_handler(UserFacingError)
async def user_exception_handler(request: Request, exc: UserFacingError):
    return JSONResponse(status_code=400, content={"ok": False, "message": str(exc)})


@app.exception_handler(Exception)
async def unhandled_exception_handler(request: Request, exc: Exception):
    LOGGER.exception("未处理的异常：%s %s", request.method, request.url.path)
    return JSONResponse(
        status_code=500,
        content={
            "ok": False,
            "message": "面板内部出了点问题，操作没有完成。可以到设置页查看日志，或重启容器后再试。",
        },
    )


# ---------- 登录 ----------
_login_guard: dict[str, dict[str, float]] = {}


def _client_key(request: Request) -> str:
    return request.client.host if request.client else "unknown"


def _secure_equals(left: str, right: str) -> bool:
    # hmac.compare_digest 对含中文的 str 会抛类型错误，统一转成 bytes 比较。
    return hmac.compare_digest(str(left).encode("utf-8"), str(right).encode("utf-8"))


def _check_login_rate(key: str) -> None:
    now = time.time()
    item = _login_guard.get(key)
    if item and item.get("blocked_until", 0) > now:
        wait = int(item["blocked_until"] - now) + 1
        raise HTTPException(429, f"密码错误次数太多，请等 {wait} 秒再试")


def _record_login_failure(key: str) -> None:
    now = time.time()
    item = _login_guard.setdefault(key, {"count": 0, "first": now, "blocked_until": 0})
    if now - item.get("first", now) > 600:
        item["count"] = 0
        item["first"] = now
    item["count"] = item.get("count", 0) + 1
    if item["count"] >= 5:
        item["blocked_until"] = now + 30


def _clear_login_failures(key: str) -> None:
    _login_guard.pop(key, None)


class LoginBody(BaseModel):
    password: str = ""


@app.get("/api/session")
async def api_session(request: Request):
    return {
        "ok": True,
        "authenticated": bool(request.session.get("auth")),
        "config_ready": CONFIG.printer_ready(),
        "config_issues": CONFIG.validate_printer(),
        "config_load_error": STARTUP_CONFIG_ERROR,
        "default_password_warning": CONFIG.is_default_password(),
        "version": APP_VERSION,
    }


@app.post("/api/login")
async def api_login(request: Request, body: LoginBody):
    key = _client_key(request)
    _check_login_rate(key)
    expected = CONFIG.web_password()
    supplied = str(body.password or "")
    if not expected or not supplied or not _secure_equals(supplied, expected):
        _record_login_failure(key)
        item = _login_guard.get(key, {})
        left = max(0, 5 - int(item.get("count", 0)))
        if item.get("blocked_until", 0) > time.time():
            raise HTTPException(429, "密码错误次数太多，请等 30 秒再试")
        suffix = f"，还可以试 {left} 次" if left else ""
        raise HTTPException(401, "网页登录密码不正确" + suffix)
    _clear_login_failures(key)
    request.session.clear()
    request.session["auth"] = True
    request.session["login_at"] = int(time.time())
    return {"ok": True, "message": "登录成功"}


@app.post("/api/logout")
async def api_logout(request: Request):
    request.session.clear()
    return {"ok": True, "message": "已退出登录"}


def require_auth(request: Request) -> None:
    if not request.session.get("auth"):
        raise HTTPException(401, "登录已经过期，请重新输入网页密码")


# ---------- 状态 ----------
def _auth_state(request: Request) -> dict[str, Any]:
    require_auth(request)
    snapshot = STATE.snapshot()
    try:
        HISTORY.tick(snapshot)
    except Exception:
        LOGGER.exception("更新打印历史失败")
    snapshot["camera"] = CAMERA.status()
    snapshot["queue"] = PRINTS.list_queue()
    snapshot["version"] = APP_VERSION
    snapshot["config_load_error"] = STARTUP_CONFIG_ERROR
    snapshot["default_password_warning"] = CONFIG.is_default_password()
    snapshot["server"] = {
        "version": APP_VERSION,
        "data_dir": str(DATA_DIR),
        "timezone": time.tzname[0] if time.tzname else "",
    }
    return {"ok": True, **snapshot}


@app.get("/api/state")
async def api_state(request: Request):
    return _auth_state(request)


@app.post("/api/refresh")
async def api_refresh(request: Request):
    require_auth(request)
    if MQTT.state.connected:
        sent = MQTT.request_pushall()
        if sent:
            return {"ok": True, "message": "已向打印机请求最新状态"}
        return {"ok": True, "message": "刚刚已经请求过状态，请稍等几秒"}
    MQTT.manual_reconnect()
    return {"ok": True, "message": "正在重新连接打印机…"}


@app.post("/api/reconnect")
async def api_reconnect(request: Request):
    require_auth(request)
    MQTT.manual_reconnect()
    return {"ok": True, "message": "正在重新连接打印机…"}


# ---------- 控制 ----------
class LightBody(BaseModel):
    on: bool


class SpeedBody(BaseModel):
    percent: int


class FanBody(BaseModel):
    percent: int


class TempBody(BaseModel):
    nozzle: int | None = None
    bed: int | None = None


class CalibrationBody(BaseModel):
    kind: str


class FilamentBody(BaseModel):
    global_id: int


class GcodeBody(BaseModel):
    script: str


def _ensure_connected() -> None:
    if not MQTT.state.connected:
        raise PrinterOfflineError("打印机当前不在线，请等连接恢复后再操作")


@app.post("/api/control/light")
async def api_light(request: Request, body: LightBody):
    require_auth(request)
    _ensure_connected()
    lights = STATE.snapshot().get("lights") or {}
    MQTT.send_light(str(lights.get("node") or "chamber_light"), bool(body.on))
    return {"ok": True, "message": "灯光指令已发送"}


@app.post("/api/control/pause")
async def api_pause(request: Request):
    require_auth(request)
    _ensure_connected()
    MQTT.send_pause()
    return {"ok": True, "message": "已发送暂停指令"}


@app.post("/api/control/resume")
async def api_resume(request: Request):
    require_auth(request)
    _ensure_connected()
    MQTT.send_resume()
    return {"ok": True, "message": "已发送继续指令"}


@app.post("/api/control/stop")
async def api_stop(request: Request):
    require_auth(request)
    _ensure_connected()
    MQTT.send_stop()
    return {"ok": True, "message": "已发送停止指令"}


@app.post("/api/control/speed")
async def api_speed(request: Request, body: SpeedBody):
    require_auth(request)
    _ensure_connected()
    if body.percent not in {25, 50, 75, 100, 150}:
        raise HTTPException(400, "速度只能选择 25%、50%、75%、100%、150%")
    MQTT.send_speed(int(body.percent))
    return {"ok": True, "message": f"速度倍率已设为 {body.percent}%"}


@app.post("/api/control/fan")
async def api_fan(request: Request, body: FanBody):
    require_auth(request)
    _ensure_connected()
    if not 0 <= body.percent <= 100:
        raise HTTPException(400, "风扇速度要在 0% 到 100% 之间")
    MQTT.send_fan(int(body.percent))
    return {"ok": True, "message": f"风扇速度已设为 {body.percent}%"}


@app.post("/api/control/temps")
async def api_temps(request: Request, body: TempBody):
    require_auth(request)
    _ensure_connected()
    if body.nozzle is None and body.bed is None:
        raise HTTPException(400, "请填写需要调整的温度")
    if body.nozzle is not None:
        if not 0 <= body.nozzle <= 300:
            raise HTTPException(400, "喷嘴温度要在 0℃ 到 300℃ 之间")
    if body.bed is not None:
        if not 0 <= body.bed <= 120:
            raise HTTPException(400, "热床温度要在 0℃ 到 120℃ 之间")
    if body.nozzle is not None:
        MQTT.send_nozzle_temp(int(body.nozzle))
    if body.bed is not None:
        MQTT.send_bed_temp(int(body.bed))
    parts = []
    if body.nozzle is not None:
        parts.append(f"喷嘴 {body.nozzle}℃")
    if body.bed is not None:
        parts.append(f"热床 {body.bed}℃")
    return {"ok": True, "message": "已发送温度设置：" + "，".join(parts)}


@app.post("/api/control/preheat")
async def api_preheat(request: Request):
    require_auth(request)
    _ensure_connected()
    snapshot = STATE.snapshot()
    if (snapshot.get("status") or {}).get("code") not in {"idle", "finished"}:
        raise HTTPException(400, "一键预热只在打印机待机时使用，打印中请直接微调温度")
    nozzle = int(CONFIG.get("preheat_nozzle", 220))
    bed = int(CONFIG.get("preheat_bed", 60))
    MQTT.send_nozzle_temp(nozzle)
    MQTT.send_bed_temp(bed)
    return {"ok": True, "message": f"已开始预热：喷嘴 {nozzle}℃，热床 {bed}℃"}


@app.post("/api/control/home")
async def api_home(request: Request):
    require_auth(request)
    _ensure_connected()
    snapshot = STATE.snapshot()
    status = snapshot.get("status") or {}
    if status.get("code") not in {"idle", "finished"}:
        raise HTTPException(400, "只有打印机待机或打印完成时才能归位，打印中归位很危险")
    if not (snapshot.get("supports") or {}).get("home"):
        raise HTTPException(400, "当前机型或固件暂不支持这个操作")
    MQTT.send_home()
    return {"ok": True, "message": "已发送归位指令（G28）"}


@app.post("/api/control/calibrate")
async def api_calibrate(request: Request, body: CalibrationBody):
    require_auth(request)
    _ensure_connected()
    snapshot = STATE.snapshot()
    status = snapshot.get("status") or {}
    supports = snapshot.get("supports") or {}
    if status.get("code") not in {"idle", "finished"}:
        raise HTTPException(400, "校准需要打印机处于待机状态，请等打印结束后再试")
    if body.kind == "bed":
        if not supports.get("auto_level"):
            raise HTTPException(400, "当前机型或固件暂不支持自动调平")
        MQTT.send_calibration("bed")
        return {"ok": True, "message": "已开始自动调平，请等打印机自己完成"}
    if body.kind == "vibration":
        if not supports.get("vibration_cali"):
            raise HTTPException(400, "当前机型或固件暂不支持震动补偿校准")
        MQTT.send_calibration("vibration")
        return {"ok": True, "message": "已开始震动补偿校准"}
    if body.kind == "noise":
        raise HTTPException(
            400,
            "电机噪音校准没有可靠的局域网公开指令，为了避免误操作，面板不会强行发送。"
            "请在打印机屏幕上操作。",
        )
    raise HTTPException(400, "未知的校准类型")


@app.post("/api/control/filament/load")
async def api_filament_load(request: Request, body: FilamentBody):
    require_auth(request)
    _ensure_connected()
    snapshot = STATE.snapshot()
    status = snapshot.get("status") or {}
    if status.get("code") in {"printing", "heating", "changing_filament", "calibrating"}:
        raise HTTPException(400, "打印或换料进行中，暂时不能手动进料")
    target = None
    for unit in (snapshot.get("ams") or {}).get("units") or []:
        for tray in unit.get("trays") or []:
            if int(tray.get("global_id", -1)) == int(body.global_id):
                target = tray
                break
    if not target:
        raise HTTPException(400, "找不到这个 AMS 料盘")
    if not target.get("present") or target.get("empty"):
        raise HTTPException(400, "这个料盘是空的，不能进料")
    if target.get("remain_percent") == 0:
        raise HTTPException(400, "这卷耗材已经用完了")
    MQTT.send_ams_change(int(target["ams_id"]), int(target["slot_id"]), int(target["global_id"]))
    return {"ok": True, "message": "已发送进料指令，打印机会开始加热和进料"}


@app.post("/api/control/filament/unload")
async def api_filament_unload(request: Request):
    require_auth(request)
    _ensure_connected()
    snapshot = STATE.snapshot()
    status = snapshot.get("status") or {}
    if status.get("code") in {"printing", "heating", "changing_filament", "calibrating"}:
        raise HTTPException(400, "打印或换料进行中，暂时不能手动退料")
    active = (snapshot.get("ams") or {}).get("active")
    if not active:
        raise HTTPException(400, "现在没有正在使用的 AMS 耗材，不需要退料")
    MQTT.send_ams_change(int(active["ams_id"]), 255, 255)
    return {"ok": True, "message": "已发送退料指令"}


@app.post("/api/control/filament/recover")
async def api_filament_recover(request: Request):
    require_auth(request)
    _ensure_connected()
    snapshot = STATE.snapshot()
    if not (snapshot.get("supports") or {}).get("filament_recovery"):
        raise HTTPException(400, "当前状态不需要或暂不支持断料恢复")
    MQTT.send_resume()
    return {"ok": True, "message": "已发送续打指令，请观察喷嘴和耗材是否正常"}


@app.post("/api/gcode")
async def api_gcode(request: Request, body: GcodeBody):
    require_auth(request)
    _ensure_connected()
    if not CONFIG.get("gcode_enabled", False):
        raise HTTPException(403, "GCode 控制台总开关没有开启")
    script = str(body.script or "")
    if not script.strip():
        raise HTTPException(400, "GCode 不能为空")
    if len(script) > MAX_GCODE_CHARS:
        raise HTTPException(400, "一次发送的 GCode 太长，请分成几次发送")
    MQTT.send_gcode(script)
    return {"ok": True, "message": "GCode 已发送，并已写入操作日志"}


# ---------- 设置 ----------
class PasswordBody(BaseModel):
    current_password: str
    new_password: str


class PreferencesBody(BaseModel):
    video_flip: str | None = None
    auto_reconnect: bool | None = None


class GcodeSwitchBody(BaseModel):
    enabled: bool
    password: str = ""


@app.post("/api/settings/password")
async def api_change_password(request: Request, body: PasswordBody):
    require_auth(request)
    current = str(body.current_password or "")
    new = str(body.new_password or "").strip()
    if not _secure_equals(current, CONFIG.web_password()):
        raise HTTPException(403, "当前网页密码不正确")
    if len(new) < 8:
        raise HTTPException(400, "新密码至少 8 位，建议用字母加数字")
    if len(new) > 128:
        raise HTTPException(400, "新密码太长了")
    CONFIG.update({"web_password": new})
    ACTION_LOG.write("设置", "修改网页登录密码", payload=None)
    return {"ok": True, "message": "网页密码已修改，请记住新密码"}


@app.post("/api/settings/preferences")
async def api_preferences(request: Request, body: PreferencesBody):
    require_auth(request)
    patch: dict[str, Any] = {}
    if body.video_flip is not None:
        if body.video_flip not in {"none", "mirror", "flip_v", "rotate180"}:
            raise HTTPException(400, "画面翻转选项不正确")
        patch["video_flip"] = body.video_flip
    if body.auto_reconnect is not None:
        patch["auto_reconnect"] = bool(body.auto_reconnect)
        if body.auto_reconnect:
            MQTT.wake()
    if patch:
        CONFIG.update(patch)
    return {"ok": True, "message": "设置已保存"}


@app.post("/api/settings/gcode")
async def api_set_gcode(request: Request, body: GcodeSwitchBody):
    require_auth(request)
    enabling = bool(body.enabled)
    if enabling:
        if not _secure_equals(str(body.password or ""), CONFIG.web_password()):
            raise HTTPException(403, "开启 GCode 控制台需要输入网页登录密码")
    CONFIG.update({"gcode_enabled": enabling})
    ACTION_LOG.write(
        "设置",
        "开启 GCode 控制台" if enabling else "关闭 GCode 控制台",
    )
    return {
        "ok": True,
        "message": "GCode 控制台已开启，请务必确认每条指令" if enabling else "GCode 控制台已关闭",
    }


# ---------- 文件上传 ----------
def _display_name(filename: str) -> str:
    name = Path(filename or "未命名.3mf").name
    stem = Path(name).stem
    if stem.lower().endswith(".gcode"):
        stem = stem[:-6]
    return stem.strip() or "未命名"


@app.post("/api/upload")
async def api_upload(request: Request, file: UploadFile = File(...)):
    require_auth(request)
    raw_name = Path(file.filename or "").name
    if not raw_name.lower().endswith((".3mf", ".gcode.3mf")):
        await file.close()
        raise HTTPException(400, "只能上传 .3MF 文件，请先在 Bambu Studio 里切片并导出")
    max_bytes = int(CONFIG.get("max_upload_mb", 1024)) * 1024 * 1024
    item_id = uuid.uuid4().hex
    target = UPLOADS_DIR / f"{item_id}.3mf"
    part = UPLOADS_DIR / f"{item_id}.part"
    thumb_path = THUMBS_DIR / f"{item_id}.png"
    keep_files = False
    size = 0
    try:
        with part.open("wb") as fh:
            while True:
                chunk = await file.read(1024 * 1024)
                if not chunk:
                    break
                size += len(chunk)
                if size > max_bytes:
                    raise HTTPException(
                        413,
                        f"文件太大。当前上限是 {CONFIG.get('max_upload_mb', 1024)} MB，"
                        "可以在 config.json 里修改 max_upload_mb",
                    )
                fh.write(chunk)
        if size == 0:
            raise HTTPException(400, "这个文件是空的，请重新选择")
        os.replace(part, target)
        try:
            info = await asyncio.to_thread(inspect_3mf, target)
        except ThreeMFError as exc:
            raise HTTPException(400, str(exc))

        plates = info["plates"]
        first_plate = plates[0]
        thumb_name = None
        if first_plate.get("thumbnail_member"):
            ok = await asyncio.to_thread(extract_thumbnail, target, first_plate, thumb_path)
            if ok:
                thumb_name = f"{item_id}.png"

        snapshot = STATE.snapshot()
        ams_present = bool((snapshot.get("ams") or {}).get("present"))
        has_filaments = bool(first_plate.get("filaments"))
        item = {
            "id": item_id,
            "name": _display_name(raw_name),
            "original_name": raw_name,
            "stored_name": target.name,
            "stored_path": str(target),
            "size": size,
            "uploaded_at": now_iso(),
            "plates": plates,
            "plate_count": len(plates),
            "selected_plate": int(first_plate["index"]),
            "bed_type": "auto",
            "use_ams": bool(ams_present and has_filaments),
            "thumbnail": thumb_name,
        }
        QUEUE.add(item)
        keep_files = True
        ACTION_LOG.write("文件", f"上传 3MF：{raw_name}（{size} 字节）")
        return {"ok": True, "message": "文件上传完成", "item": PRINTS.public_queue_item(item)}
    except HTTPException:
        raise
    except Exception as exc:
        LOGGER.exception("处理上传文件失败")
        raise HTTPException(400, "这个 3MF 文件无法读取，请确认是 Bambu Studio 导出的已切片文件") from exc
    finally:
        try:
            await file.close()
        except Exception:
            pass
        if not keep_files:
            for path in (part, target, thumb_path):
                try:
                    path.unlink(missing_ok=True)
                except Exception:
                    pass


@app.get("/api/thumbnails/{filename}")
async def api_thumbnail(request: Request, filename: str):
    require_auth(request)
    if not re.fullmatch(r"[a-f0-9]{32}\.png", filename):
        raise HTTPException(404, "小图不存在")
    path = (THUMBS_DIR / filename).resolve()
    if THUMBS_DIR.resolve() not in path.parents or not path.is_file():
        raise HTTPException(404, "小图不存在")
    return FileResponse(path, media_type="image/png", headers={"Cache-Control": "private, max-age=3600"})


class QueueOptionsBody(BaseModel):
    plate: int
    bed_type: str = "auto"
    use_ams: bool = True


@app.get("/api/queue")
async def api_queue(request: Request):
    require_auth(request)
    return {"ok": True, "items": PRINTS.list_queue()}


@app.patch("/api/queue/{item_id}")
async def api_queue_update(request: Request, item_id: str, body: QueueOptionsBody):
    require_auth(request)
    item = PRINTS.update_options(item_id, body.plate, body.bed_type, body.use_ams)
    return {"ok": True, "message": "任务设置已保存", "item": item}


@app.delete("/api/queue/{item_id}")
async def api_queue_delete(request: Request, item_id: str):
    require_auth(request)
    result = PRINTS.cancel(item_id)
    ACTION_LOG.write("队列", f"取消排队任务 {item_id}")
    return result


class StartPrintBody(BaseModel):
    plate: int
    bed_type: str = "auto"
    use_ams: bool = True
    bed_leveling: bool = True
    flow_cali: bool = False


@app.post("/api/print/start/{item_id}")
async def api_start_print(request: Request, item_id: str, body: StartPrintBody):
    require_auth(request)
    if body.bed_type not in BED_TYPES:
        raise HTTPException(400, "打印板类型不正确")
    job = await asyncio.to_thread(
        PRINTS.start,
        item_id,
        plate=int(body.plate),
        bed_type=body.bed_type,
        use_ams=bool(body.use_ams),
        bed_leveling=bool(body.bed_leveling),
        flow_cali=bool(body.flow_cali),
    )
    return {"ok": True, "job": job, "message": "开始上传并启动打印"}


@app.get("/api/print/status/{job_id}")
async def api_print_status(request: Request, job_id: str):
    require_auth(request)
    try:
        job = PRINTS.get_job(job_id)
    except UserFacingError as exc:
        raise HTTPException(404, str(exc))
    return {"ok": True, "job": job}


@app.get("/api/history")
async def api_history(request: Request, limit: int = 30):
    require_auth(request)
    limit = max(1, min(int(limit), 100))
    items = HISTORY.recent(limit)
    for item in items:
        thumb = item.get("thumbnail")
        item["thumbnail_url"] = f"/api/thumbnails/{thumb}" if thumb else None
    return {"ok": True, "items": items}


# ---------- 摄像头 ----------
@app.get("/api/camera/snapshot")
async def api_camera_snapshot(request: Request):
    require_auth(request)
    frame = CAMERA.latest_frame()
    if not frame:
        status = CAMERA.status()
        message = status.get("message") if status.get("state") != "live" else "摄像头画面更新超时，正在重试"
        raise HTTPException(503, message or "摄像头暂时没有画面，正在重试")
    return Response(
        content=frame,
        media_type="image/jpeg",
        headers={"Cache-Control": "no-store, max-age=0"},
    )


@app.post("/api/camera/refresh")
async def api_camera_refresh(request: Request):
    require_auth(request)
    await asyncio.to_thread(CAMERA.restart)
    return {"ok": True, "message": "正在重新连接摄像头…"}


# ---------- 日志 ----------
@app.get("/api/logs")
async def api_logs(request: Request, kind: str = "app", lines: int = 200):
    require_auth(request)
    lines = max(1, min(int(lines), 1000))
    if kind == "actions":
        return {"ok": True, "kind": "actions", "items": ACTION_LOG.tail(lines)}
    return {"ok": True, "kind": "app", "lines": tail_app_log(DATA_DIR, lines)}


# ---------- 页面 ----------
@app.get("/")
async def index():
    return FileResponse(STATIC_DIR / "index.html", headers={"Cache-Control": "no-cache"})


@app.get("/favicon.ico")
async def favicon():
    return FileResponse(STATIC_DIR / "favicon.svg", media_type="image/svg+xml")


@app.get("/health")
async def health():
    return {
        "ok": True,
        "version": APP_VERSION,
        "printer_connected": STATE.connected,
    }
