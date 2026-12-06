"""检查 Bambu Studio 导出的 .3MF 文件。

不是所有 3MF 都能直接打印：必须是“已切片”的 3MF，里面要包含
Metadata/plate_N.gcode。这里只读取需要的几个成员，不解压整个文件。

TODO: 少数第三方切片器输出的目录结构不同，目前不做强行兼容。
"""

from __future__ import annotations

import hashlib
import json
import re
import xml.etree.ElementTree as ET
import zipfile
from pathlib import Path
from typing import Any

PLATE_GCODE_RE = re.compile(r"^Metadata/plate_(\d+)\.gcode$", re.I)


class ThreeMFError(ValueError):
    pass


def inspect_3mf(path: Path) -> dict[str, Any]:
    try:
        zf = zipfile.ZipFile(path)
    except zipfile.BadZipFile as exc:
        raise ThreeMFError("这不是有效的 3MF 文件，请在 Bambu Studio 里重新导出") from exc

    with zf:
        names = set(zf.namelist())
        plates: list[dict[str, Any]] = []
        for name in sorted(names):
            match = PLATE_GCODE_RE.match(name)
            if match:
                index = int(match.group(1))
                thumb = None
                for candidate in (
                    f"Metadata/plate_{index}.png",
                    f"Metadata/plate_{index}_small.png",
                ):
                    if candidate in names:
                        thumb = candidate
                        break
                plates.append(
                    {
                        "index": index,
                        "gcode": name,
                        "thumbnail_member": thumb,
                        "filaments": [],
                    }
                )

        if not plates:
            raise ThreeMFError(
                "这个 3MF 里没有找到可打印的切片数据。"
                "请在 Bambu Studio 里点“切片”，确认有打印预览后再导出 3MF。"
            )

        by_index = {p["index"]: p for p in plates}
        plate_filaments = _read_slice_info(zf, names)
        if plate_filaments:
            for index, plate in by_index.items():
                if index in plate_filaments:
                    plate["filaments"] = plate_filaments[index]
        else:
            fallback = _read_project_filaments(zf, names)
            if fallback:
                for plate in plates:
                    plate["filaments"] = fallback

        plates.sort(key=lambda item: item["index"])
        return {
            "plates": plates,
            "plate_count": len(plates),
            "sheets": [p["index"] for p in plates],
        }


def _read_slice_info(zf: zipfile.ZipFile, names: set[str]) -> dict[int, list[dict[str, Any]]]:
    member = "Metadata/slice_info.config"
    if member not in names:
        return {}
    try:
        info = zf.getinfo(member)
        if info.file_size > 8 * 1024 * 1024:
            return {}
        raw = zf.read(member)
        root = ET.fromstring(raw)
    except Exception:
        return {}

    result: dict[int, list[dict[str, Any]]] = {}
    for order, plate in enumerate(root.findall(".//plate"), start=1):
        index = order
        for meta in plate.findall("metadata"):
            if str(meta.get("key") or "") == "index":
                try:
                    index = int(str(meta.get("value") or order))
                except ValueError:
                    index = order
        filaments: list[dict[str, Any]] = []
        for fil in plate.findall("filament"):
            fil_type = str(fil.get("type") or "").strip().upper() or "未知"
            color = normalize_color(fil.get("color"))
            filaments.append(
                {
                    "id": int(fil.get("id") or len(filaments) + 1),
                    "type": fil_type,
                    "color": color,
                    "used_g": _float_or_none(fil.get("used_g")),
                }
            )
        if filaments:
            result[index] = filaments
    return result


def _read_project_filaments(zf: zipfile.ZipFile, names: set[str]) -> list[dict[str, Any]]:
    member = "Metadata/project_settings.config"
    if member not in names:
        return []
    try:
        info = zf.getinfo(member)
        if info.file_size > 8 * 1024 * 1024:
            return []
        data = json.loads(zf.read(member).decode("utf-8-sig"))
    except Exception:
        return []
    colors = data.get("filament_colour") or []
    types = data.get("filament_type") or []
    if not isinstance(colors, list):
        colors = []
    if not isinstance(types, list):
        types = []
    count = max(len(colors), len(types))
    result = []
    for idx in range(count):
        result.append(
            {
                "id": idx + 1,
                "type": str(types[idx] if idx < len(types) else "未知").upper(),
                "color": normalize_color(colors[idx] if idx < len(colors) else ""),
                "used_g": None,
            }
        )
    return result


def extract_thumbnail(path: Path, plate: dict[str, Any], dest: Path) -> bool:
    member = plate.get("thumbnail_member")
    if not member:
        return False
    try:
        with zipfile.ZipFile(path) as zf:
            info = zf.getinfo(str(member))
            if info.file_size > 20 * 1024 * 1024:
                return False
            data = zf.read(str(member))
        if len(data) < 100:
            return False
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(data)
        return True
    except Exception:
        return False


def plate_md5(path: Path, gcode_member: str) -> str:
    """计算打印板 G-code 的 MD5，流式计算，避免大文件吃内存。"""
    digest = hashlib.md5()
    try:
        with zipfile.ZipFile(path) as zf, zf.open(gcode_member) as fh:
            while True:
                chunk = fh.read(1024 * 1024)
                if not chunk:
                    break
                digest.update(chunk)
    except Exception as exc:
        raise ThreeMFError("读取打印文件内容失败，文件可能已损坏") from exc
    return digest.hexdigest().upper()


def normalize_color(value: Any) -> str:
    raw = str(value or "").strip().lstrip("#").upper()
    if len(raw) == 8:
        raw = raw[:6]
    if len(raw) == 6 and re.fullmatch(r"[0-9A-F]{6}", raw):
        return "#" + raw
    return "#8A8A8A"


def _float_or_none(value: Any) -> float | None:
    try:
        return float(value)
    except (TypeError, ValueError):
        return None
