"""金额解析与区间分档（统一口径：返回万元）。"""
import re

# （下界, 上界, 区间标签），左闭右开，超界归入最后一档
AMOUNT_BANDS: list[tuple[float, float, str]] = [
    (0, 100, "100万以下"),
    (100, 500, "100-500万"),
    (500, 1000, "500-1000万"),
    (1000, float("inf"), "1000万以上"),
]
AMOUNT_BAND_LABELS: list[str] = [band[2] for band in AMOUNT_BANDS]


def parse_amount_wan(text: str | None) -> float | None:
    """从金额文本解析万元数值："320万元"→320，"1.2亿"→12000，"850,000元"→85。

    无单位时按「元」处理（如 "850000" → 85 万），不可解析返回 None。
    """
    if not text:
        return None
    cleaned = str(text).replace(",", "").replace("，", "").replace(" ", "")
    match = re.search(r"(\d+(?:\.\d+)?)\s*(亿元|亿|万元|万|元)?", cleaned)
    if not match:
        return None
    value = float(match.group(1))
    unit = match.group(2) or "元"
    if "亿" in unit:
        return value * 10000
    if "万" in unit:
        return value
    return value / 10000


def amount_band(amount_wan: float) -> str:
    """按万元金额返回所属区间标签（左闭右开，超界归入最后一档）。"""
    for lo, hi, label in AMOUNT_BANDS:
        if lo <= float(amount_wan or 0) < hi:
            return label
    return AMOUNT_BAND_LABELS[-1]
