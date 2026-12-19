"""可交付标书生成回归：投标函真实信息、报价章结构化、占位符清理、去重、交付闸门。

覆盖用户诉求："让生成的标书达到正式可交付标书文档"——
- AI 只填真实字段（企业档案/项目元信息），商业决策要素（报价/工期/签章）留结构化待填框；
- 空章/含糊占位符（见证书/详见附件）/AI 声明/重复段落属 AI 污染，硬拦截签发与导出；
- 待填框属人工待办，不拦截但列入清单。
"""
from datetime import date

import pytest


def _headers(client):
    from tests.conftest import admin_login

    return admin_login(client)


def _seed_project(client, headers, name: str, industry: str = "") -> int:
    """建一个带招标编号/招标人/行业的项目。"""
    resp = client.post(
        "/api/projects",
        headers=headers,
        json={"name": name, "tender_no": "ZB-2026-001", "tenderer": "某某交易中心", "industry": industry},
    )
    assert resp.status_code == 200, resp.text
    return resp.json()["data"]["id"]


def _seed_drafts(pid: int, contents: list[str]) -> None:
    from app.db.session import SessionLocal
    from app.models.bidding import BidDraft, RequirementItem

    with SessionLocal() as db:
        for idx, content in enumerate(contents, 1):
            req = RequirementItem(
                project_id=pid,
                file_id=None,
                item_no=f"R{idx:03d}",
                clause_nature="normal",
                category="tech",
                content=content,
                source_page=1,
                source_quote=content,
                judge_type="boolean",
            )
            db.add(req)
            db.flush()
            db.add(BidDraft(project_id=pid, requirement_id=req.id, content=content, version=1, source="template"))
        db.commit()


def _all_paragraphs(preview_data: dict) -> str:
    return "\n".join(p for page in preview_data["page_list"] for p in page["paragraphs"])


def test_bid_letter_uses_real_profile_and_todo_fields(client):
    """投标函自动填入真实企业/项目信息，报价等留结构化待填框，不编造。"""
    headers = _headers(client)
    client.put(
        "/api/company/profile",
        headers=headers,
        json={
            "company_name": "云帆科技有限公司",
            "credit_code": "91440100YF20260001",
            "legal_person": "李云帆",
            "address": "广州市天河区 88 号",
        },
    )
    pid = _seed_project(client, headers, "可交付-投标函真实信息")
    _seed_drafts(pid, ["我方技术方案完全响应招标文件要求"])

    preview = client.get(
        f"/api/projects/{pid}/bid-doc/preview", headers=headers, params={"draft_version": 1}
    ).json()["data"]
    text = _all_paragraphs(preview)
    # 真实字段自动填入
    assert "云帆科技有限公司" in text
    assert "91440100YF20260001" in text
    assert "李云帆" in text
    assert "ZB-2026-001" in text and "某某交易中心" in text
    # 商业要素留结构化待填框，AI 不编造
    assert "【待填:投标报价大写】" in text
    assert "【待填:投标报价小写】" in text
    assert "【待填:工期或服务期】" in text
    assert "【待填:投标人公章】" in text
    # 无含糊占位符、无 AI 声明
    assert "见证书" not in text and "详见报价文件" not in text
    assert "免责声明" not in text and "AI 辅助生成" not in text


def test_quote_section_structured_and_no_vague_placeholder(client):
    """报价章用开标一览表结构化待填框，不写"详见报价文件"空话。"""
    headers = _headers(client)
    pid = _seed_project(client, headers, "可交付-报价章")
    _seed_drafts(pid, ["我方完全响应商务条款"])

    preview = client.get(
        f"/api/projects/{pid}/bid-doc/preview", headers=headers, params={"draft_version": 1}
    ).json()["data"]
    quote_sec = next(s for s in preview["sections"] if s["title"] == "报价文件")
    quote_text = "\n".join(quote_sec["paragraphs"])
    assert "【待填:投标报价大写】" in quote_text
    assert "【待填:投标报价小写】" in quote_text
    assert "大小写须一致" in quote_text
    assert "详见报价文件" not in quote_text


def test_certificate_no_placeholder_and_industry_filter(client):
    """证书清单：无等级/有效期留待填框（不再"见证书"）；跨行业证书被过滤。"""
    headers = _headers(client)
    from app.db.session import SessionLocal
    from app.models.bidding import CompanyCert, CompanyStaffCert
    from app.models.user import User

    pid = _seed_project(client, headers, "可交付-证书过滤", industry="软件 信息技术")
    _seed_drafts(pid, ["我方完全响应"])

    with SessionLocal() as db:
        admin = db.query(User).filter(User.username == "admin").first()
        owner = admin.id
        # 同行业证书：保留，缺等级/有效期留待填框
        db.add(CompanyCert(cert_name="软件企业证书", cert_level="", valid_until=None, owner_id=owner))
        # 跨行业证书：建筑资质进 IT 项目，应被过滤
        db.add(CompanyCert(cert_name="建筑工程施工总承包一级", cert_level="一级", valid_until=date(2030, 1, 1), owner_id=owner))
        # 人员证书：IT 类保留，建筑类过滤
        db.add(CompanyStaffCert(staff_name="张三", cert_name="软件设计师", valid_until=None, owner_id=owner))
        db.add(CompanyStaffCert(staff_name="李四", cert_name="一级建造师", valid_until=date(2030, 1, 1), owner_id=owner))
        db.commit()

    preview = client.get(
        f"/api/projects/{pid}/bid-doc/preview", headers=headers, params={"draft_version": 1}
    ).json()["data"]
    cert_sec = next(s for s in preview["sections"] if s["title"] == "资格证明文件")
    text = "\n".join(cert_sec["paragraphs"])
    assert "软件企业证书" in text
    assert "【待填:证书等级】" in text and "【待填:有效期】" in text
    assert "见证书" not in text
    assert "建筑工程施工总承包一级" not in text  # 跨行业被过滤
    assert "一级建造师" not in text
    assert "软件设计师" in text


def test_duplicate_paragraphs_deduped(client):
    """R002-R122 式重复段落：同一内容多条草稿只保留一条。"""
    headers = _headers(client)
    pid = _seed_project(client, headers, "可交付-段落去重")
    _seed_drafts(pid, ["我方完全响应技术标准", "我方完全响应技术标准", "我方完全响应技术标准"])

    preview = client.get(
        f"/api/projects/{pid}/bid-doc/preview", headers=headers, params={"draft_version": 1}
    ).json()["data"]
    readiness = preview["readiness"]
    assert not any(b["code"] == "DUPLICATE" for b in readiness["blocking"])
    tech_sec = next(s for s in preview["sections"] if s["title"] == "技术应答")
    assert tech_sec["paragraphs"].count("R001 我方完全响应技术标准") == 1


def test_export_excludes_ai_disclosure_but_api_keeps_it(client):
    """导出 docx 不含 AI 声明；签发/preview 响应仍保留 disclaimer 供合规追溯。"""
    from docx import Document
    import io

    headers = _headers(client)
    pid = _seed_project(client, headers, "可交付-AI声明隔离")
    _seed_drafts(pid, ["我方完全响应"])

    preview = client.get(
        f"/api/projects/{pid}/bid-doc/preview", headers=headers, params={"draft_version": 1}
    ).json()["data"]
    assert "免责声明" in preview["disclaimer"]

    sign = client.post(
        f"/api/projects/{pid}/bid-doc/sign", headers=headers, json={"draft_version": 1, "note": "签发"}
    )
    assert sign.status_code == 200, sign.text
    assert "免责声明" in sign.json()["data"]["disclaimer"]

    export = client.get(
        f"/api/projects/{pid}/bid-doc/export", headers=headers, params={"signed_version": sign.json()["data"]["version"]}
    )
    assert export.status_code == 200
    doc = Document(io.BytesIO(export.content))
    body = "\n".join(p.text for p in doc.paragraphs)
    assert "免责声明" not in body and "AI 辅助生成" not in body


def test_readiness_blocks_vague_placeholder_and_allows_todo(client):
    """交付闸门：含糊占位符硬拦截（422）；待填框放行签发但列入人工待办。"""
    headers = _headers(client)

    # 项目 A：草稿含"见证书"污染 → 签发被拦截
    pid_bad = _seed_project(client, headers, "可交付-污染拦截")
    _seed_drafts(pid_bad, ["资质详见见证书，其余完全响应"])
    ready_bad = client.get(
        f"/api/projects/{pid_bad}/bid-doc/readiness", headers=headers, params={"draft_version": 1}
    ).json()["data"]
    assert not ready_bad["ready"]
    assert any(b["code"] == "VAGUE_PLACEHOLDER" for b in ready_bad["blocking"])
    sign_bad = client.post(
        f"/api/projects/{pid_bad}/bid-doc/sign", headers=headers, json={"draft_version": 1}
    )
    assert sign_bad.status_code == 422
    assert "blocking" in sign_bad.json()["detail"]

    # 项目 B：只有待填框 → 放行签发，待办清单非空
    pid_ok = _seed_project(client, headers, "可交付-待填框放行")
    _seed_drafts(pid_ok, ["我方完全响应"])
    ready_ok = client.get(
        f"/api/projects/{pid_ok}/bid-doc/readiness", headers=headers, params={"draft_version": 1}
    ).json()["data"]
    assert ready_ok["ready"]
    assert ready_ok["manual_todo_count"] > 0
    sign_ok = client.post(
        f"/api/projects/{pid_ok}/bid-doc/sign", headers=headers, json={"draft_version": 1}
    )
    assert sign_ok.status_code == 200, sign_ok.text
    assert sign_ok.json()["data"]["readiness"]["ready"] is True
