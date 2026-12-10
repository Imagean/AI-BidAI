"""证书 OCR（PRD F5）：EasyOCR 懒加载 + 证书字段抽取。

- 引擎懒加载（首次调用下载中英文模型，CPU 推理）；不可用时抛 OcrUnavailable，
  由接口层转成 503 提示，前端可改手工录入。
- 字段抽取为纯规则（正则/关键词），可单测（不依赖 OCR 引擎）。
"""
import re
from datetime import date

_reader = None


class OcrUnavailable(RuntimeError):
    """OCR 引擎不可用（未安装或模型加载失败）。"""


def _get_reader():
    global _reader
    if _reader is not None:
        return _reader
    try:
        import easyocr

        _reader = easyocr.Reader(["ch_sim", "en"], gpu=False, verbose=False)
        return _reader
    except Exception as exc:  # noqa: BLE001 未安装/模型下载失败
        raise OcrUnavailable(f"OCR 引擎不可用：{exc}") from exc


def ocr_image(image_path: str) -> str:
    """识别图片文本，按行返回。"""
    reader = _get_reader()
    lines = reader.readtext(image_path, detail=0, paragraph=False)
    return "\n".join(str(x) for x in lines)


LEVELS = ("特级", "一级", "二级", "三级", "甲级", "乙级", "丙级")
CERT_KEYWORDS = ("资质证书", "资质", "认证证书", "许可证", "营业执照", "证书")


def parse_cert_fields(text: str) -> dict:
    """从 OCR 文本抽取证书字段：名称/等级/有效期/证书编号。"""
    lines = [ln.strip() for ln in (text or "").splitlines() if ln.strip()]
    joined = "\n".join(lines)

    # 等级
    level = next((lv for lv in LEVELS if lv in joined), "")

    # 有效期：有效期至 2026年12月31日 / 2026-12-31 / 2026/12/31
    valid_until = None
    m = re.search(r"(?:有效期至|有效期|截止(?:日期)?)[：:\s]*(\d{4})[年\-/.](\d{1,2})[月\-/.](\d{1,2})", joined)
    if not m:
        m = re.search(r"(20\d{2})[年\-/.](\d{1,2})[月\-/.](\d{1,2})日?", joined)
    if m:
        try:
            valid_until = date(int(m.group(1)), int(m.group(2)), int(m.group(3))).isoformat()
        except ValueError:
            valid_until = None

    # 证书编号
    serial_no = ""
    sm = re.search(r"(?:证书编号|编号|证号|CERT[A-Z]*)[：:\s.]*([A-Za-z0-9\-]{4,32})", joined, re.IGNORECASE)
    if sm:
        serial_no = sm.group(1)

    # 证书名称：包含关键词的最短行（优先"资质证书/许可证"）
    candidates = [ln for ln in lines if any(k in ln for k in CERT_KEYWORDS)]
    cert_name = ""
    if candidates:
        prioritized = sorted(candidates, key=lambda x: (0 if "资质证书" in x else 1 if "许可证" in x else 2, len(x)))
        cert_name = prioritized[0][:120]
    elif lines:
        cert_name = lines[0][:120]

    return {
        "cert_name": cert_name,
        "cert_level": level,
        "valid_until": valid_until,
        "serial_no": serial_no,
        "raw_text": joined[:2000],
    }
