"""日志和操作记录。

- data/logs/app.log：程序运行日志（出问题时看这里）
- data/logs/actions.jsonl：每一行一条 JSON，记录控制指令和 GCode
这两个文件都放在 Docker 挂载目录里，重建容器不会丢。
"""

from __future__ import annotations

import json
import logging
import os
import threading
from datetime import datetime
from logging.handlers import RotatingFileHandler
from pathlib import Path
from typing import Any


def setup_logging(data_dir: Path) -> logging.Logger:
    log_dir = data_dir / "logs"
    log_dir.mkdir(parents=True, exist_ok=True)
    logger = logging.getLogger("bambu")
    logger.setLevel(logging.INFO)
    logger.propagate = False
    if logger.handlers:
        return logger

    fmt = logging.Formatter(
        "%(asctime)s | %(levelname)s | %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
    )

    console = logging.StreamHandler()
    console.setFormatter(fmt)
    console.setLevel(logging.INFO)
    logger.addHandler(console)

    file_handler = RotatingFileHandler(
        log_dir / "app.log",
        maxBytes=5 * 1024 * 1024,
        backupCount=3,
        encoding="utf-8",
    )
    file_handler.setFormatter(fmt)
    file_handler.setLevel(logging.INFO)
    logger.addHandler(file_handler)

    # paho 的底层网络错误自己会写日志，避免刷屏
    logging.getLogger("paho").setLevel(logging.WARNING)
    return logger


class ActionLog:
    """记录高风险操作和 GCode，JSON Lines 格式，方便追加和查看。"""

    def __init__(self, data_dir: Path):
        self.path = data_dir / "logs" / "actions.jsonl"
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()
        self._max_bytes = 5 * 1024 * 1024

    def write(self, action: str, detail: str, payload: Any = None, result: str = "ok") -> None:
        entry = {
            "time": datetime.now().astimezone().isoformat(timespec="seconds"),
            "action": action,
            "detail": detail,
            "result": result,
        }
        if payload is not None:
            entry["payload"] = payload
        line = json.dumps(entry, ensure_ascii=False) + "\n"
        with self._lock:
            try:
                self._rotate_if_needed()
                with self.path.open("a", encoding="utf-8") as fh:
                    fh.write(line)
            except Exception:
                logging.getLogger("bambu").exception("写操作日志失败")

    def _rotate_if_needed(self) -> None:
        try:
            if self.path.exists() and self.path.stat().st_size > self._max_bytes:
                backup = self.path.with_suffix(".jsonl.1")
                if backup.exists():
                    backup.unlink()
                os.replace(self.path, backup)
        except Exception:
            pass

    def tail(self, lines: int = 200) -> list[dict[str, Any]]:
        lines = max(1, min(int(lines), 2000))
        with self._lock:
            if not self.path.exists():
                return []
            try:
                with self.path.open("r", encoding="utf-8", errors="replace") as fh:
                    raw_lines = fh.readlines()[-lines:]
            except Exception:
                return []
        result: list[dict[str, Any]] = []
        for raw in raw_lines:
            try:
                item = json.loads(raw)
                if isinstance(item, dict):
                    result.append(item)
            except json.JSONDecodeError:
                continue
        result.reverse()
        return result


def tail_app_log(data_dir: Path, lines: int = 300) -> list[str]:
    lines = max(1, min(int(lines), 2000))
    path = data_dir / "logs" / "app.log"
    if not path.exists():
        return []
    try:
        with path.open("r", encoding="utf-8", errors="replace") as fh:
            return [line.rstrip("\n") for line in fh.readlines()[-lines:]]
    except Exception:
        return []
