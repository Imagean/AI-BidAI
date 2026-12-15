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

_RANGE_RE = re.compile(
    r"(\d+(?:\.\d+)?)\s*[-~～至到]\s*(\d+(?:\.\d+)?)\s*(亿元|亿|万元|万|元)?"
)
_TOKEN_RE = re.compile(r"(\d+(?:\.\d+)?)\s*(亿元|亿|万元|万|元)?")


def parse_amount_wan(text: str | None) -> float | None:
    """从金额文本解析万元数值：支持复合单位与区间。

    - "3亿5000万" → 35000（分段累加，不再丢弃后续单位段）
    - "150-200万元" → 150（区间取下界，按统一单位换算）
    - "320万元" → 320，"1.2亿" → 12000，"850,000元" → 85
    - 无单位按「元」处理（"850000" → 85），不可解析返回 None。
    """
    if not text:
        return None
    cleaned = str(text).replace(",", "").replace("，", "").replace(" ", "")
    # 区间统一取下界：150-200万元 → 150万元
    cleaned = _RANGE_RE.sub(lambda m: f"{m.group(1)}{m.group(3) or ''}", cleaned)
    total = 0.0
    matched_any = False
    for match in _TOKEN_RE.finditer(cleaned):
        value = float(match.group(1))
        unit = match.group(2) or "元"
        matched_any = True
        if "亿" in unit:
            total += value * 10000
        elif "万" in unit:
            total += value
        else:
            total += value / 10000
    return total if matched_any else None


def amount_band(amount_wan: float | None) -> str:
    """按万元金额返回所属区间标签（左闭右开，超界归入最后一档；None 不归档）。"""
    if amount_wan is None:
        return ""
    for lo, hi, label in AMOUNT_BANDS:
        if lo <= float(amount_wan) < hi:
            return label
    return AMOUNT_BAND_LABELS[-1]
