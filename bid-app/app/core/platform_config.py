"""F16 判定口径与模板配置：内置默认值、读取与深度合并。

配置以 system_config 表 KV 存储（value_json），未配置时回退内置默认值，
保证星标识别、风险分级、商机画像、应答模板等能力开箱即用且可管理端调整。
"""
import json
from typing import Any

from sqlalchemy.orm import Session

from app.models.bidding import SystemConfig

DEFAULT_CONFIGS: dict[str, dict[str, Any]] = {
    "star_rules": {
        "title": "★条款识别规则",
        "description": "直接命中关键词即标为实质性条款；推断关键词命中则标为疑似实质性，需人工复核。",
        "value": {
            "direct_keywords": ["★", "▲"],
            "inferred_keywords": ["实质性", "否决", "无效标", "拒绝", "废标"],
        },
    },
    "judge_dict": {
        "title": "判定口径字典",
        "description": "符合性自查四类结论的统一口径，供人工复核与评测标注对齐。",
        "value": {
            "pass": {
                "label": "符合",
                "definition": "企业资料可完整覆盖该要求，且证据在有效期内。",
                "require_evidence": True,
            },
            "partial": {
                "label": "部分符合",
                "definition": "企业具备部分条件，存在可补充或需澄清的缺口。",
                "require_evidence": True,
            },
            "fail": {
                "label": "不符合",
                "definition": "企业明确不满足该要求，或关键证据缺失且无法补齐。",
                "require_evidence": True,
            },
            "insufficient": {
                "label": "证据不足",
                "definition": "现有资料不足以判断，需人工裁决或补充材料。",
                "require_evidence": False,
            },
        },
    },
    "risk_rules": {
        "title": "风险等级规则",
        "description": "按实质性条款数量与命中条件划分高/中/低风险，用于项目快评与递交前预警。",
        "value": {
            "high": {
                "label": "高风险",
                "min_star_count": 3,
                "note": "实质性（★）条款较多，任何一条不满足即废标",
                "conditions": ["★条款缺少证明材料", "报价超出预算", "资质已过期"],
            },
            "medium": {
                "label": "中风险",
                "min_star_count": 1,
                "note": "存在实质性条款，须逐条核对",
                "conditions": ["存在未匹配的资质要求", "业绩数量处于临界值"],
            },
            "low": {
                "label": "低风险",
                "min_star_count": 0,
                "note": "未发现★条款，按普通要求逐项响应即可",
                "conditions": ["无实质性条款", "资质与业绩均已覆盖"],
            },
        },
    },
    "score_templates": {
        "title": "评分项模板库",
        "description": "评标办法抽取失败或手工建模型时可一键套用的评分项模板。",
        "value": [
            {
                "item_name": "类似业绩数量",
                "score_type": "objective",
                "max_score": 10,
                "rule": {"metric": "performance_count", "threshold": 3},
                "criteria": "每提供 1 个类似业绩得 3 分，最高 10 分",
            },
            {
                "item_name": "项目实施方案",
                "score_type": "subjective",
                "max_score": 20,
                "rule": {},
                "criteria": "方案完整性、针对性与可落地性综合评分",
            },
            {
                "item_name": "售后服务承诺",
                "score_type": "subjective",
                "max_score": 10,
                "rule": {},
                "criteria": "响应时效、服务网点与保障措施",
            },
            {
                "item_name": "投标报价",
                "score_type": "objective",
                "max_score": 30,
                "rule": {"metric": "price_score"},
                "criteria": "以满足招标文件要求且报价最低者为基准价计算",
            },
        ],
    },
    "answer_templates": {
        "title": "应答模板库",
        "description": "按要求类别定义应答框架，草稿生成在无 LLM/无历史资产时使用。",
        "value": [
            {
                "category": "qualification",
                "label": "资质要求",
                "template": "我方已具备{requirement}所需的资质证书，证书在有效期内，详见随附证明材料，并承诺按要求执行。",
            },
            {
                "category": "performance",
                "label": "业绩要求",
                "template": "我方提供满足{requirement}的类似项目业绩，合同及验收材料齐全，详见业绩证明附件，并承诺按要求执行。",
            },
            {
                "category": "finance",
                "label": "财务要求",
                "template": "我方财务状况良好，满足{requirement}的财务指标要求，相关审计报告已随附，并承诺按要求执行。",
            },
            {
                "category": "tech",
                "label": "技术参数",
                "template": "我方响应{requirement}的全部技术参数，无负偏离，具体指标见技术偏离表，并承诺按要求执行。",
            },
            {
                "category": "formal",
                "label": "形式要求",
                "template": "我方已按{requirement}完成签字盖章、份数与密封等格式要求，并承诺按要求执行。",
            },
        ],
    },
    "opportunity_profile": {
        "title": "商机匹配画像",
        "description": "商机规则打分权重、推荐阈值与企业重点行业/区域/资质偏好。",
        "value": {
            "weights": {"cert": 40, "performance": 30, "industry": 10, "region": 10, "budget": 5, "deadline": 5},
            "threshold": 60,
            "industries": ["政务", "医疗", "教育", "金融"],
            "regions": ["广东", "广州", "深圳"],
            "qualifications": ["信息系统集成", "CMMI", "ISO27001"],
        },
    },
}


def _deep_merge(base: Any, override: Any) -> Any:
    """字典递归合并，其余类型直接覆盖（列表整体替换）。"""
    if isinstance(base, dict) and isinstance(override, dict):
        merged = dict(base)
        for key, value in override.items():
            merged[key] = _deep_merge(base.get(key), value)
        return merged
    return override


def get_config_value(db: Session, key: str) -> Any:
    """读取配置，未落库或解析失败时回退默认值；字典型配置与默认值深度合并。"""
    spec = DEFAULT_CONFIGS.get(key)
    default = spec["value"] if spec else None
    row = db.query(SystemConfig).filter(SystemConfig.key == key).first()
    if row is None:
        return default
    try:
        value = json.loads(row.value_json)
    except (TypeError, ValueError):
        return default
    if value is None:
        return default
    return _deep_merge(default, value) if spec else value


def list_configs(db: Session) -> list[dict[str, Any]]:
    """返回全部 F16 配置项：默认值、生效值与是否自定义。"""
    custom_keys = {row.key for row in db.query(SystemConfig.key).all()}
    return [
        {
            "key": key,
            "title": spec["title"],
            "description": spec["description"],
            "value": get_config_value(db, key),
            "default_value": spec["value"],
            "is_custom": key in custom_keys,
        }
        for key, spec in DEFAULT_CONFIGS.items()
    ]
