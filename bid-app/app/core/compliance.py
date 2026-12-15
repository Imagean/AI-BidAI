"""合规声明常量（PRD §11 合规声明：产品内置固定免责声明）。"""

COMPLIANCE_DISCLAIMER = (
    "免责声明：本报告/标书由 AI 辅助生成，符合性结论与得分预估仅供参考，不构成法律意见，"
    "投标决策由企业自行作出；全部分析基于公开招标/中标公告与用户自有资料；"
    "请结合招标文件原文、企业真实材料及主管部门要求人工复核，并以正式招标文件为准。"
)

DEMO_LABEL = "演示数据"


def is_demo_record(remark: str | None = None, flag: bool = False) -> bool:
    """演示数据判定：显式标记或备注含「演示」。"""
    return bool(flag) or DEMO_LABEL in (remark or "")
