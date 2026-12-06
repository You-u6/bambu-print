"""HMS 故障码翻译。

拓竹的 HMS 码格式示例：0500_0500_0001_0007
第三段大致表示级别：0001 严重、0002 警告、0003 提醒。

说明：
- 这里只收录了常见、能确认含义的故障码，其余会显示“通用排查建议”。
- 不编造具体硬件结论；未收录的代码可以在拓竹官方 HMS 页面继续查。
- TODO: 后续可以按机型补全完整的 HMS 字典。
"""

from __future__ import annotations

import re
from typing import Any

# 键统一使用下划线，展示时统一成横线。
KNOWN_HMS: dict[str, dict[str, Any]] = {
    "0500_0500_0001_0007": {
        "title": "打印机和软件之间的通信校验没有通过",
        "tips": [
            "确认打印机已开启“仅局域网模式”和“开发者模式”。",
            "重启打印机，再重启本控制面板。",
            "把 Bambu Studio / Handy 和打印机固件更新到相互兼容的版本。",
        ],
    },
    "0500_0300_0001_0002": {
        "title": "工具头（打印头）异常",
        "tips": [
            "先停止打印，关闭打印机电源，等待 30 秒再开机。",
            "检查工具头附近有没有卡住的耗材、异物或松动的排线。",
            "重启后仍反复出现，请联系拓竹售后，不要自己拆主板。",
        ],
    },
    "0300_0D00_0002_0001": {
        "title": "热床找平异常，可能是热床上有异物或打印板没放好",
        "tips": [
            "取下打印板，清掉热床上的碎屑、耗材疙瘩。",
            "把打印板重新放平，确保没有翘起。",
            "确认热床下面没有卡东西，再重新点自动调平。",
        ],
    },
    "0300_0D00_0001_0003": {
        "title": "没有正确放置打印板",
        "tips": [
            "把打印板放到定位槽里，前后左右推一推，确认放平。",
            "检查打印板背面有没有异物。",
            "放好后再重新调平。",
        ],
    },
    "0300_0D00_0001_0002": {
        "title": "机器在找平时受到震动或干扰",
        "tips": [
            "把打印机放在稳固的桌面上，打印过程中不要搬动。",
            "关掉旁边会震动的设备，再重新调平。",
        ],
    },
    "0300_0100_0001_0003": {
        "title": "热床温度过高",
        "tips": [
            "立即停止打印，关闭电源，等待热床冷却。",
            "检查热床温度传感器和排线是否异常。",
            "反复出现请勿继续使用，联系售后处理。",
        ],
    },
    "0700_2000_0002_0001": {
        "title": "AMS 里的某卷耗材用完了",
        "tips": [
            "看 AMS 页面，换成同类型、同颜色的新耗材。",
            "装好后重新点进料；如果你正在打印，按打印机屏幕提示继续。",
            "如果设置了自动换料，打印机会尝试换到同类耗材。",
        ],
    },
    "07FF_2000_0002_0001": {
        "title": "外挂料盘的耗材用完了",
        "tips": [
            "换上新的外挂耗材，把料头修剪整齐后重新进料。",
            "正在打印时，屏幕会提示是否继续；确认后继续打印。",
        ],
    },
    "0300_400C_0002_0001": {
        "title": "打印任务被取消",
        "tips": [
            "这通常不是硬件坏了。确认是不是在打印机屏幕、Handy 或本面板点了停止。",
            "重新开始打印前，先清理喷嘴和打印板上的残留。",
        ],
    },
}

SEVERITY_BY_LEVEL = {
    "0001": ("error", "严重", "red"),
    "0002": ("warning", "警告", "orange"),
    "0003": ("notice", "提醒", "blue"),
}


def normalize_code(code: str) -> str:
    return str(code or "").strip().replace("-", "_").upper()


def display_code(code: str) -> str:
    return normalize_code(code).replace("_", "-")


def translate_hms(code: str, attr: Any = None, module: Any = None) -> dict[str, Any]:
    raw = str(code or "")
    key = normalize_code(raw)
    parts = key.split("_")
    level = parts[2] if len(parts) > 2 else ""
    severity, severity_text, tone = SEVERITY_BY_LEVEL.get(
        level, ("warning", "提醒", "blue")
    )
    known = KNOWN_HMS.get(key)
    if known:
        title = known["title"]
        tips = list(known["tips"])
    else:
        title = "打印机发了自检提醒，但没有收录这条故障码的详细翻译"
        tips = [
            "先点“刷新状态”，再重启打印机，很多临时提醒会自己消失。",
            "检查打印板、耗材、工具头附近有没有异物或卡料。",
            "把打印机屏幕上的完整提示拍下来，到拓竹官方 HMS 页面搜索这串代码。",
            "如果打印还能正常继续，不要盲目按校准或乱发 GCode。",
        ]
    return {
        "code": display_code(key),
        "raw": raw,
        "title": title,
        "tips": tips,
        "severity": severity,
        "severity_text": severity_text,
        "tone": tone,
        "known": bool(known),
        "attr": attr,
        "module": module,
    }


def parse_hms_list(items: Any) -> list[dict[str, Any]]:
    if not isinstance(items, list):
        return []
    result: list[dict[str, Any]] = []
    seen: set[str] = set()
    for item in items:
        if isinstance(item, str):
            code = item
            attr = module = None
        elif isinstance(item, dict):
            code = item.get("code") or item.get("hms") or ""
            attr = item.get("attr")
            module = item.get("module")
        else:
            continue
        key = normalize_code(str(code))
        if not re.fullmatch(r"[0-9A-F]{4}_[0-9A-F]{4}_[0-9A-F]{4}_[0-9A-F]{4}", key):
            continue
        if key in seen:
            continue
        seen.add(key)
        result.append(translate_hms(key, attr=attr, module=module))
    return result


def contains_runout_hms(items: list[dict[str, Any]]) -> bool:
    for item in items:
        code = item.get("code", "").replace("-", "_")
        if code.startswith(("0700_2000", "07FF_2000", "1200_2000", "2A00_2000", "2A00_2")):
            return True
        text = (item.get("title") or "") + " " + " ".join(item.get("tips") or [])
        if "耗材用完" in text or "耗材不足" in text or "run out" in text.lower():
            return True
    return False
