"""打印任务：本地面板上传 → FTPS 传到打印机 → MQTT 启动打印。"""

from __future__ import annotations

import logging
import threading
import time
import uuid
from pathlib import Path
from typing import Any

from .bambu.ftp import UploadError, remote_url, upload_file
from .bambu.threemf import ThreeMFError, plate_md5
from .storage import now_iso

LOGGER = logging.getLogger("bambu")

BED_TYPES = {
    "auto",
    "textured_plate",
    "cool_plate",
    "engineering_plate",
    "hot_plate",
    "supertack_plate",
}


class UserFacingError(RuntimeError):
    pass


def _color_distance(a: str, b: str) -> int:
    try:
        ar, ag, ab = int(a[1:3], 16), int(a[3:5], 16), int(a[5:7], 16)
        br, bg, bb = int(b[1:3], 16), int(b[3:5], 16), int(b[5:7], 16)
        return (ar - br) ** 2 + (ag - bg) ** 2 + (ab - bb) ** 2
    except Exception:
        return 10**9


class PrintManager:
    def __init__(self, config, printer_state, mqtt, queue, history, uploads_dir: Path, thumbs_dir: Path):
        self.config = config
        self.state = printer_state
        self.mqtt = mqtt
        self.queue = queue
        self.history = history
        self.uploads_dir = uploads_dir
        self.thumbs_dir = thumbs_dir
        self._lock = threading.RLock()
        self._jobs: dict[str, dict[str, Any]] = {}
        self._active_queue_ids: set[str] = set()
        self._last_accepted_at = 0.0
        self.uploads_dir.mkdir(parents=True, exist_ok=True)
        self.thumbs_dir.mkdir(parents=True, exist_ok=True)

    # ---------- 队列展示 ----------
    @staticmethod
    def public_queue_item(item: dict[str, Any]) -> dict[str, Any]:
        thumb = item.get("thumbnail")
        return {
            "id": item.get("id"),
            "name": item.get("name"),
            "original_name": item.get("original_name"),
            "size": item.get("size"),
            "size_text": _size_text(int(item.get("size") or 0)),
            "uploaded_at": item.get("uploaded_at"),
            "plate_count": item.get("plate_count", 1),
            "plates": [
                {
                    "index": p.get("index"),
                    "filaments": p.get("filaments") or [],
                }
                for p in item.get("plates") or []
            ],
            "thumbnail_url": f"/api/thumbnails/{thumb}" if thumb else None,
            "selected_plate": item.get("selected_plate", 1),
            "bed_type": item.get("bed_type", "auto"),
            "use_ams": bool(item.get("use_ams", True)),
        }

    def list_queue(self) -> list[dict[str, Any]]:
        items = self.queue.all()
        items.sort(key=lambda x: str(x.get("uploaded_at") or ""))
        return [self.public_queue_item(item) for item in items]

    def cancel(self, queue_id: str) -> dict[str, Any]:
        with self._lock:
            if queue_id in self._active_queue_ids:
                raise UserFacingError("这个任务正在上传或启动中，现在不能取消")
        item = self.queue.get(queue_id)
        if not item:
            raise UserFacingError("这条排队任务已经不存在了")
        removed = self.queue.remove(queue_id)
        if removed:
            thumb = removed.get("thumbnail")
            if thumb:
                try:
                    (self.thumbs_dir / thumb).unlink(missing_ok=True)
                except Exception:
                    pass
            try:
                stored = removed.get("stored_name") or Path(str(removed.get("stored_path") or "")).name
                if stored:
                    (self.uploads_dir / str(stored)).unlink(missing_ok=True)
            except Exception:
                pass
        return {"ok": True, "message": "已取消这条排队任务"}

    def update_options(self, queue_id: str, plate: int, bed_type: str, use_ams: bool) -> dict[str, Any]:
        with self._lock:
            if queue_id in self._active_queue_ids:
                raise UserFacingError("这个任务正在上传或启动中，不能再改设置")
        item = self.queue.get(queue_id)
        if not item:
            raise UserFacingError("这条排队任务已经不存在了")
        valid_plates = {int(p["index"]) for p in item.get("plates") or []}
        if plate not in valid_plates:
            raise UserFacingError("选择的打印板编号不存在，请重新上传文件")
        if bed_type not in BED_TYPES:
            raise UserFacingError("打印板类型不正确")
        updated = self.queue.update(
            queue_id,
            {"selected_plate": plate, "bed_type": bed_type, "use_ams": bool(use_ams)},
        )
        return self.public_queue_item(updated or item)

    # ---------- 启动 ----------
    def start(
        self,
        queue_id: str,
        *,
        plate: int,
        bed_type: str,
        use_ams: bool,
        bed_leveling: bool = True,
        flow_cali: bool = False,
    ) -> dict[str, Any]:
        self.config.require_printer()
        item = self.queue.get(queue_id)
        if not item:
            raise UserFacingError("这条排队任务已经不存在了，请重新上传")
        if not self.state.connected:
            raise UserFacingError("打印机当前不在线，请先确认打印机开机并连上局域网")
        snapshot = self.state.snapshot()
        code = str((snapshot.get("status") or {}).get("code") or "")
        if code not in {"idle", "finished"}:
            raise UserFacingError(
                f"打印机现在是“{snapshot.get('status', {}).get('label', '忙碌状态')}”，"
                "等它回到待机后再开始打印"
            )
        if time.time() - self._last_accepted_at < 15:
            raise UserFacingError("上一个任务刚刚启动，请等打印机状态变化后再开始下一个")

        plate_data = next(
            (p for p in item.get("plates") or [] if int(p.get("index", 0)) == int(plate)),
            None,
        )
        if not plate_data:
            raise UserFacingError("选择的打印板不存在，请重新上传文件")
        if bed_type not in BED_TYPES:
            raise UserFacingError("打印板类型不正确")

        filaments = plate_data.get("filaments") or []
        ams_info = snapshot.get("ams") or {}
        ams_mapping: list[int] = []
        if use_ams:
            if not ams_info.get("present"):
                raise UserFacingError("打印机没有检测到 AMS，请改用外挂料盘")
            if not filaments:
                raise UserFacingError("无法从文件里读取耗材信息，请关闭“使用 AMS”，改用外挂料盘")
            if len(filaments) > 5:
                raise UserFacingError("这个模型使用超过 5 种耗材，当前面板暂不支持，请先在 Bambu Studio 里调整")
            try:
                ams_mapping = self._build_ams_mapping(filaments, ams_info)
            except UserFacingError:
                raise
            except Exception:
                LOGGER.exception("AMS 自动匹配失败")
                raise UserFacingError("AMS 耗材自动匹配失败，请检查 AMS 页面里的耗材信息")

        job_id = uuid.uuid4().hex
        job = {
            "id": job_id,
            "queue_id": queue_id,
            "status": "queued",
            "stage": "准备中",
            "progress": 0,
            "message": "正在准备上传…",
            "done": False,
            "created_at": now_iso(),
        }
        with self._lock:
            if self._active_queue_ids:
                raise UserFacingError("已经有一个任务在上传或启动中，请等它结束再试")
            self._active_queue_ids.add(queue_id)
            self._cleanup_jobs_locked()
            self._jobs[job_id] = job

        thread = threading.Thread(
            target=self._run_start,
            kwargs={
                "job_id": job_id,
                "queue_item": item,
                "plate_data": plate_data,
                "bed_type": bed_type,
                "use_ams": use_ams,
                "ams_mapping": ams_mapping,
                "bed_leveling": bool(bed_leveling),
                "flow_cali": bool(flow_cali),
            },
            name=f"print-start-{job_id[:6]}",
            daemon=True,
        )
        try:
            thread.start()
        except Exception:
            with self._lock:
                self._active_queue_ids.discard(queue_id)
                self._jobs.pop(job_id, None)
            raise
        return dict(job)

    def get_job(self, job_id: str) -> dict[str, Any]:
        with self._lock:
            job = self._jobs.get(job_id)
            if not job:
                raise UserFacingError("找不到这个上传任务，可能面板重启过，请回到打印页重试")
            return dict(job)

    def _set_job(self, job_id: str, **patch: Any) -> None:
        with self._lock:
            if job_id in self._jobs:
                self._jobs[job_id].update(patch)

    def _cleanup_jobs_locked(self) -> None:
        if len(self._jobs) < 30:
            return
        ordered = sorted(self._jobs.items(), key=lambda kv: kv[1].get("created_at", ""))
        for key, _ in ordered[: len(self._jobs) - 20]:
            self._jobs.pop(key, None)

    # ---------- 后台线程 ----------
    def _run_start(
        self,
        *,
        job_id: str,
        queue_item: dict[str, Any],
        plate_data: dict[str, Any],
        bed_type: str,
        use_ams: bool,
        ams_mapping: list[int],
        bed_leveling: bool,
        flow_cali: bool,
    ) -> None:
        stored_name = queue_item.get("stored_name")
        local_path = (
            self.uploads_dir / str(stored_name)
            if stored_name
            else Path(str(queue_item.get("stored_path") or ""))
        )
        remote_name = f"panel_{int(time.time())}_{job_id[:6]}.3mf"
        try:
            self._set_job(
                job_id,
                status="uploading",
                stage="上传到打印机",
                progress=3,
                message="正在把 3MF 上传到打印机，请不要关闭页面…",
            )

            def progress(sent: int, total: int) -> None:
                pct = 3 + int(72 * sent / max(1, total))
                self._set_job(job_id, progress=min(75, pct), message=f"正在上传到打印机… {pct}%")

            remote_path = upload_file(
                ip=str(self.config.get("printer_ip")),
                access_code=str(self.config.get("access_code")),
                local_path=local_path,
                remote_name=remote_name,
                remote_dir=str(self.config.get("ftp_upload_dir") or ""),
                progress=progress,
            )
            self._set_job(
                job_id,
                status="starting",
                stage="发送启动指令",
                progress=82,
                message="文件已上传，正在计算校验值…",
            )
            md5 = plate_md5(local_path, str(plate_data["gcode"]))
            latest = self.state.snapshot()
            if (latest.get("status") or {}).get("code") not in {"idle", "finished"}:
                raise UserFacingError(
                    "上传期间打印机开始了其他任务，请等打印机空闲后再试"
                )
            self._set_job(job_id, progress=90, message="正在通知打印机开始打印…")

            payload = {
                "param": plate_data["gcode"],
                "project_id": "0",
                "profile_id": "0",
                "task_id": "0",
                "subtask_id": "0",
                "subtask_name": str(queue_item.get("name") or "Bambu Print")[:80],
                "url": remote_url(remote_path),
                "md5": md5,
                "timelapse": False,
                "bed_type": bed_type,
                # 不同固件拼写不同，同时带上两种，避免因为一个字母失败
                "bed_levelling": bool(bed_leveling),
                "bed_leveling": bool(bed_leveling),
                "flow_cali": bool(flow_cali),
                "vibration_cali": False,
                "layer_inspect": False,
                "use_ams": bool(use_ams),
                "ams_mapping": ams_mapping if use_ams else "",
            }
            self.mqtt.send_project_file(payload)

            # 指令已经发出去之后，本地记录失败不能再把任务当成“没启动”，
            # 否则用户重试会重复启动打印。这里尽量写记录，但以指令结果为准。
            try:
                self.history.add_started(
                    task_id=str(queue_item["id"]),
                    name=str(queue_item.get("name") or "未命名"),
                    original_name=str(queue_item.get("original_name") or ""),
                    bed_type=bed_type,
                    plate=int(plate_data["index"]),
                    thumbnail=queue_item.get("thumbnail"),
                    printer_name=self.state.printer_name(),
                )
            except Exception:
                LOGGER.exception("写入打印历史失败，但启动指令已经发送")
            try:
                self.queue.remove(str(queue_item["id"]))
            except Exception:
                LOGGER.exception("移除排队任务失败，请在打印页手动处理")
            with self._lock:
                self._last_accepted_at = time.time()
            self._set_job(
                job_id,
                status="accepted",
                stage="已发送",
                progress=100,
                message="启动指令已发送，请观察打印机是否开始预热",
                done=True,
            )
            LOGGER.info("打印任务已启动：%s", queue_item.get("name"))
        except (UploadError, ThreeMFError, UserFacingError) as exc:
            self._fail_job(job_id, str(exc))
        except Exception as exc:
            LOGGER.exception("启动打印失败")
            text = str(exc)
            if "不在线" in text or "连接" in text:
                message = "指令发送时打印机掉线了，文件可能已上传，请重新连接后重试"
            else:
                message = "启动打印失败，请确认打印机空闲、文件完整后重试"
            self._fail_job(job_id, message)
        finally:
            with self._lock:
                self._active_queue_ids.discard(str(queue_item.get("id") or ""))

    def _fail_job(self, job_id: str, message: str) -> None:
        self._set_job(
            job_id,
            status="failed",
            stage="失败",
            done=True,
            message=message,
        )
        LOGGER.warning("打印启动失败：%s", message)

    @staticmethod
    def _build_ams_mapping(filaments: list[dict[str, Any]], ams_info: dict[str, Any]) -> list[int]:
        trays: list[dict[str, Any]] = []
        for unit in ams_info.get("units") or []:
            for tray in unit.get("trays") or []:
                if tray.get("present") and not tray.get("empty") and tray.get("remain_percent") != 0:
                    trays.append(tray)
        if not trays:
            raise UserFacingError("AMS 里没有可用耗材，请先装料")

        used: set[int] = set()
        mapping: list[int] = []
        for fil in filaments:
            want_type = str(fil.get("type") or "").upper()
            want_color = str(fil.get("color") or "#8A8A8A")
            candidates = [
                tray
                for tray in trays
                if int(tray.get("global_id")) not in used
                and (
                    want_type in {"", "未知"}
                    or str(tray.get("type") or "").upper() == want_type
                )
            ]
            if not candidates:
                raise UserFacingError(
                    f"AMS 里没有与模型匹配的 {want_type or '同类型'} 耗材，请先在 AMS 里装好"
                )
            candidates.sort(key=lambda t: _color_distance(str(t.get("color") or ""), want_color))
            chosen = candidates[0]
            used.add(int(chosen["global_id"]))
            mapping.append(int(chosen["global_id"]))
        # 经典机型（X1/P1/A1）的 ams_mapping 使用 5 个位置
        while len(mapping) < 5:
            mapping.append(-1)
        return mapping[:5]


def _size_text(size: int) -> str:
    if size >= 1024**3:
        return f"{size / 1024**3:.2f} GB"
    if size >= 1024**2:
        return f"{size / 1024**2:.1f} MB"
    if size >= 1024:
        return f"{size / 1024:.0f} KB"
    return f"{size} B"
