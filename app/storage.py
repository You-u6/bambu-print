"""本地 JSON 存储：打印队列、打印历史。

只用普通 JSON 文件，不用数据库。文件都在 /app/data 挂载卷里。
"""

from __future__ import annotations

import json
import logging
import os
import threading
import time
from datetime import datetime
from pathlib import Path
from typing import Any


def now_iso() -> str:
    return datetime.now().astimezone().isoformat(timespec="seconds")


def _atomic_write(path: Path, data: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    os.replace(tmp, path)


def _load_json(path: Path, default: Any) -> Any:
    if not path.exists():
        return default
    try:
        with path.open("r", encoding="utf-8") as fh:
            value = json.load(fh)
        return value
    except Exception:
        logging.getLogger("bambu").exception("读取 %s 失败", path)
        try:
            broken = path.with_name(f"{path.stem}.broken-{int(time.time())}{path.suffix}")
            path.replace(broken)
        except Exception:
            pass
        return default


class JsonListStore:
    def __init__(self, path: Path):
        self.path = path
        self._lock = threading.RLock()
        data = _load_json(path, [])
        self._items: list[dict[str, Any]] = data if isinstance(data, list) else []

    def _save_locked(self) -> None:
        _atomic_write(self.path, self._items)

    def all(self) -> list[dict[str, Any]]:
        with self._lock:
            return [dict(item) for item in self._items]

    def get(self, item_id: str) -> dict[str, Any] | None:
        with self._lock:
            for item in self._items:
                if item.get("id") == item_id:
                    return dict(item)
        return None

    def add(self, item: dict[str, Any]) -> dict[str, Any]:
        with self._lock:
            self._items.append(item)
            self._save_locked()
            return dict(item)

    def update(self, item_id: str, patch: dict[str, Any]) -> dict[str, Any] | None:
        with self._lock:
            for item in self._items:
                if item.get("id") == item_id:
                    item.update(patch)
                    self._save_locked()
                    return dict(item)
        return None

    def remove(self, item_id: str) -> dict[str, Any] | None:
        with self._lock:
            for idx, item in enumerate(self._items):
                if item.get("id") == item_id:
                    removed = self._items.pop(idx)
                    self._save_locked()
                    return dict(removed)
        return None


class HistoryStore(JsonListStore):
    """打印历史，同时负责把打印机的状态写回最近一条记录。"""

    FINAL_STATUSES = {"已完成", "失败", "已停止", "未启动"}

    def add_started(
        self,
        *,
        task_id: str,
        name: str,
        original_name: str,
        bed_type: str,
        plate: int,
        thumbnail: str | None,
        printer_name: str = "",
    ) -> dict[str, Any]:
        item = {
            "id": task_id,
            "name": name,
            "original_name": original_name,
            "started_at": now_iso(),
            "finished_at": None,
            "status": "启动中",
            "progress": 0,
            "bed_type": bed_type,
            "plate": plate,
            "thumbnail": thumbnail,
            "message": "已发送启动指令，等待打印机响应",
            "printer_name": printer_name,
        }
        return self.add(item)

    def recent(self, limit: int = 30) -> list[dict[str, Any]]:
        items = self.all()
        items.sort(key=lambda x: str(x.get("started_at") or ""), reverse=True)
        return items[: max(1, min(limit, 100))]

    def tick(self, snapshot: dict[str, Any]) -> None:
        """根据打印机实时状态更新最近一条未结束的记录。"""
        status = snapshot.get("status") or {}
        code = status.get("code") or "offline"
        progress = int(status.get("progress") or 0)
        with self._lock:
            candidate = None
            for item in reversed(self._items):
                if item.get("status") not in self.FINAL_STATUSES:
                    candidate = item
                    break
            if candidate is None:
                return

            changed = False
            new_status = candidate.get("status")
            message = candidate.get("message", "")

            if code in {"printing", "paused", "heating", "changing_filament", "calibrating"}:
                new_status = "打印中"
                message = "打印中"
            elif code == "finished":
                new_status = "已完成"
                message = "打印完成"
                candidate["finished_at"] = now_iso()
                progress = 100
            elif code == "error":
                new_status = "失败"
                message = status.get("label") or "打印机报错"
                candidate["finished_at"] = now_iso()
            elif code == "idle" and candidate.get("status") == "启动中":
                # 启动指令发出后两分钟仍待机，基本可以判断没有启动成功
                try:
                    started = datetime.fromisoformat(str(candidate.get("started_at"))).timestamp()
                except Exception:
                    started = time.time()
                if time.time() - started > 120:
                    new_status = "未启动"
                    message = "打印机没有开始打印，请检查文件、AMS 和打印机屏幕提示"
                    candidate["finished_at"] = now_iso()
            elif code == "idle" and candidate.get("status") == "打印中":
                if progress >= 100:
                    new_status = "已完成"
                    message = "打印完成"
                else:
                    new_status = "已停止"
                    message = "打印已结束或中途停止"
                candidate["finished_at"] = now_iso()

            if new_status != candidate.get("status"):
                candidate["status"] = new_status
                changed = True
            if progress != candidate.get("progress"):
                candidate["progress"] = progress
                changed = True
            if message != candidate.get("message"):
                candidate["message"] = message
                changed = True
            if changed:
                self._save_locked()
