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


def test_format_chapter_titles_cleaned(client):
    """格式章节标题：剔除序号/页码噪声、补全未闭合括号，不进目录。"""
    from app.api.bidding.drafts import _clean_format_title

    assert _clean_format_title("序号") == ""
    assert _clean_format_title("-第76页-") == ""
    assert _clean_format_title("第76页") == ""
    assert _clean_format_title("中小企业声明函（货物") == "中小企业声明函（货物）"
    assert _clean_format_title("关于符合本国产品标准的声明函（如适用") == "关于符合本国产品标准的声明函"


def test_cross_project_evidence_stripped(client):
    """正文净化：饭堂项目里串入的银行数据中心/一卡通/建筑装修业绩被剥离。"""
    headers = _headers(client)
    pid = _seed_project(client, headers, "可交付-跨项目串料", industry="餐饮服务")
    _seed_drafts(pid, [
        "R001 我方在银行数据中心类项目中具备成熟实施经验，曾提供机房扩容与容灾方案，满足金融行业等保四级要求。"
        "我方在智慧校园一卡通项目中提供涵盖教务、图书馆系统对接的完整方案。"
        "我方完全响应本项要求，按招标文件规定执行。",
    ])

    preview = client.get(
        f"/api/projects/{pid}/bid-doc/preview", headers=headers, params={"draft_version": 1}
    ).json()["data"]
    text = _all_paragraphs(preview)
    for signal in ("银行数据中心", "机房扩容", "容灾", "等保四级", "智慧校园", "一卡通", "教务", "图书馆"):
        assert signal not in text, f"跨项目串料未剥离：{signal}"
    assert "我方完全响应本项要求" in text
    # 净化后不该再触发内容类阻断
    assert not any(b["code"] == "CROSS_PROJECT" for b in preview["readiness"]["blocking"])


def test_self_disclosure_rewritten_to_todo(client):
    """自曝口吻：内部核查状态改写为人工核实待填框，不出现"未定位到/部分符合/尚未达到"。"""
    headers = _headers(client)
    pid = _seed_project(client, headers, "可交付-自曝口吻")
    _seed_drafts(pid, [
        "R001 经核查，我方目前尚未提供对应的证明材料，现有证据中亦未定位到相关文件，故暂无法直接引用具体材料进行佐证。"
        "本项判定为部分符合，企业业绩库24条尚未达到要求的30个业绩数量，存在缺口。"
        "我方承诺：将严格按招标文件要求提供真实有效的证明材料，完全响应本项要求。",
    ])

    preview = client.get(
        f"/api/projects/{pid}/bid-doc/preview", headers=headers, params={"draft_version": 1}
    ).json()["data"]
    text = _all_paragraphs(preview)
    for signal in ("尚未提供", "未定位到", "暂无法", "部分符合", "尚未达到", "存在缺口"):
        assert signal not in text, f"自曝口吻未净化：{signal}"
    assert "本项证明材料请人工核实后补充真实情况" in text
    assert "我方承诺" in text
    assert not any(b["code"] == "SELF_DISCLOSURE" for b in preview["readiness"]["blocking"])


def test_readiness_blocks_residual_content_pollution(client):
    """兜底闸门：历史签发版本 sections_json 里残留的串料/自曝，readiness 应阻断。"""
    from app.api.bidding.drafts import _readiness
    from app.db.session import SessionLocal
    from app.models.tender import TenderProject

    headers = _headers(client)
    pid = _seed_project(client, headers, "可交付-内容兜底", industry="餐饮服务")
    with SessionLocal() as db:
        project = db.get(TenderProject, pid)
        sections = [{
            "no": 1, "title": "技术应答",
            "paragraphs": [
                "R001 我方在银行数据中心项目中提供机房扩容与容灾方案。",
                "R002 经核查，我方尚未提供证明材料，本项判定为部分符合。",
            ],
        }]
        result = _readiness(project, sections)
    assert not result["ready"]
    codes = {b["code"] for b in result["blocking"]}
    assert "CROSS_PROJECT" in codes and "SELF_DISCLOSURE" in codes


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


def test_softened_self_disclosure_variants_stripped(client):
    """软化自曝变体：需说明的是/未附/拟补充/予以补足 等换皮口吻也须净化。"""
    headers = _headers(client)
    pid = _seed_project(client, headers, "可交付-软化自曝", industry="餐饮服务")
    _seed_drafts(pid, [
        "R014 我方已充分理解服务期限要求。需说明的是，当前应答材料中未附具体履约保障及考核支撑文件，"
        "我方将在投标文件正式提交时补充相关证明材料。我方承诺严格按招标文件要求执行。",
        "R121 我方理解招标要求为以保函形式交纳履约保证金。拟通过补充近三年同类项目业绩材料、"
        "完善业绩清单及证明文件等方式予以补足，确保满足招标要求。我方承诺按招标文件要求执行。",
    ])
    preview = client.get(
        f"/api/projects/{pid}/bid-doc/preview", headers=headers, params={"draft_version": 1}
    ).json()["data"]
    text = _all_paragraphs(preview)
    for signal in ("需说明的是", "未附", "予以补足", "拟通过补充", "正式提交时补充"):
        assert signal not in text, f"软化自曝变体未净化：{signal}"
    assert "我方承诺" in text
    assert not any(b["code"] == "SELF_DISCLOSURE" for b in preview["readiness"]["blocking"])


def test_orphan_reference_sentence_stripped(client):
    """指代孤儿：串料证据被删后遗留的"上述项目/同类工程"无根句须剥离，不误伤工程类项目。"""
    headers = _headers(client)
    # 饭堂项目（非工程）：指代孤儿应剥离
    pid = _seed_project(client, headers, "可交付-指代孤儿", industry="餐饮服务")
    _seed_drafts(pid, [
        "R111 我方已充分理解实施方建议要求。上述项目均已完成并取得良好效果，"
        "证明我方在同类工程实施方面具有成熟的管理体系与执行能力。我方承诺完全响应招标文件要求。",
    ])
    preview = client.get(
        f"/api/projects/{pid}/bid-doc/preview", headers=headers, params={"draft_version": 1}
    ).json()["data"]
    text = _all_paragraphs(preview)
    for signal in ("上述项目", "同类工程", "上述项目均已完成"):
        assert signal not in text, f"指代孤儿未剥离：{signal}"
    assert "我方承诺完全响应" in text
    assert not any(b["code"] == "ORPHAN_REFERENCE" for b in preview["readiness"]["blocking"])


def test_demo_identity_warns_but_allows_signing(client):
    """演示企业身份：投标人身份段含"演示/DEMO"时软提示（人工待办），不拦截签发。"""
    headers = _headers(client)
    client.put(
        "/api/company/profile",
        headers=headers,
        json={
            "company_name": "智标科技（演示）有限公司",
            "credit_code": "91440101MA5DEMO001",
            "legal_person": "陈立",
        },
    )
    pid = _seed_project(client, headers, "可交付-演示身份")
    _seed_drafts(pid, ["我方完全响应"])
    ready = client.get(
        f"/api/projects/{pid}/bid-doc/readiness", headers=headers, params={"draft_version": 1}
    ).json()["data"]
    # 软提示：ready=True，演示标记进 manual_todo 而非 blocking
    assert ready["ready"]
    assert not any(b["code"] == "DEMO_IDENTITY" for b in ready["blocking"])
    assert any(m["code"] == "DEMO_IDENTITY" for m in ready["manual_todo"])
    demo_todo = next(m for m in ready["manual_todo"] if m["code"] == "DEMO_IDENTITY")
    assert "替换" in demo_todo["message"] and "演示" in demo_todo["message"]
    # 签发放行
    sign = client.post(
        f"/api/projects/{pid}/bid-doc/sign", headers=headers, json={"draft_version": 1}
    )
    assert sign.status_code == 200, sign.text
    # 恢复真实档案，避免污染后续共享用例
    client.put(
        "/api/company/profile",
        headers=headers,
        json={"company_name": "云帆科技有限公司", "credit_code": "91440100YF20260001", "legal_person": "李云帆"},
    )


def test_section_label_no_duplicate_zhang(client):
    """章节标签：用 no+title 生成"第1章 投标函"，不出现"第投标函章"。"""
    from app.api.bidding.drafts import _sec_label

    assert _sec_label({"no": 1, "title": "投标函"}) == "第1章 投标函"
    assert _sec_label({"no": 2, "title": "技术应答"}) == "第2章 技术应答"
    assert _sec_label({"no": 1, "title": "投标函章"}) == "第1章 投标函章"
    assert _sec_label({"title": "无序号章"}) == "无序号章"
    assert _sec_label({}) == "本章"


def test_legal_demo_word_not_blocked(client):
    """合法"演示功能"字样（技术方案）不触发演示身份拦截——只扫身份段。"""
    from app.api.bidding.drafts import _readiness
    from app.db.session import SessionLocal
    from app.models.tender import TenderProject

    headers = _headers(client)
    pid = _seed_project(client, headers, "可交付-合法演示词")
    with SessionLocal() as db:
        project = db.get(TenderProject, pid)
        sections = [{"no": 1, "title": "技术应答", "paragraphs": [
            "R001 我方系统提供可视化演示功能与7×24小时运维服务，完全响应招标文件要求。",
        ]}]
        result = _readiness(project, sections)
    assert result["ready"]
    assert not any(b["code"] == "DEMO_IDENTITY" for b in result["blocking"])


def test_readiness_skips_cross_signal_in_confirmed_material(client):
    """人工确认的附件材料含行业词（如 ISO 认证范围含系统集成）不得当串料误伤，
    但 RAG 应答正文（R 编号）里的同类词仍须硬拦截。"""
    from app.api.bidding.drafts import _readiness, _MATERIAL_ATTACH_MARK
    from app.db.session import SessionLocal
    from app.models.tender import TenderProject

    headers = _headers(client)
    pid = _seed_project(client, headers, "可交付-材料行业词不误伤", industry="餐饮服务")
    with SessionLocal() as db:
        project = db.get(TenderProject, pid)
        material_para = (
            f"{_MATERIAL_ATTACH_MARK}ISO9001证书说明.txt：本公司通过ISO9001:2015质量管理体系认证，"
            "认证范围软件开发、系统集成，有效期至2028年5月。"
        )
        sections = [{"no": 1, "title": "资格证明文件", "paragraphs": [material_para]}]
        result = _readiness(project, sections)
        assert result["ready"], result["blocking"]
        assert not any(b["code"] == "CROSS_PROJECT" for b in result["blocking"])

        # 防线仍在：同样词出现在 RAG 应答正文（R 编号）必须拦截
        sections_bad = [{"no": 1, "title": "技术应答", "paragraphs": [
            "R001 我方在银行数据中心项目中提供系统集成与容灾方案，完全响应。",
        ]}]
        result_bad = _readiness(project, sections_bad)
        assert any(b["code"] == "CROSS_PROJECT" for b in result_bad["blocking"])


def test_docx_heading_styles_unified_cjk_bold():
    """封面标题/目录/章标题字重与中文字体统一——修复 Word 内置标题样式
    只设西文字体、中文回退主题 Light 字体导致的"有的粗有的细"。

    验收：Title / Heading 1 / Normal 三档样式的 eastAsia 均为 SimSun，
    Title 与 Heading 1 显式 bold=True，正文 Normal 非粗体。"""
    import io
    from docx import Document
    from docx.oxml.ns import qn
    from app.api.bidding.drafts import _build_docx_bytes

    class _P:
        name = "饭堂服务项目"
        tender_no = "GPCGD262202FG351F"
        tenderer = "广东省戒毒管理干部学校"

    sections = [{"no": 1, "title": "投标函", "paragraphs": ["我方郑重声明。"]}]
    data = _build_docx_bytes(_P(), sections)
    doc = Document(io.BytesIO(data))

    def ea(style):
        rpr = style.element.rPr
        return rpr.rFonts.get(qn("w:eastAsia")) if rpr is not None and rpr.rFonts is not None else None

    title = doc.styles["Title"]
    h1 = doc.styles["Heading 1"]
    normal = doc.styles["Normal"]
    assert ea(title) == "SimSun" and title.font.bold is True
    assert ea(h1) == "SimSun" and h1.font.bold is True
    assert ea(normal) == "SimSun"
    # 封面标题 / 目录标题 / 正文章标题都用加粗标题样式；目录条目保持 Normal 不加粗
    assert doc.paragraphs[0].style.name == "Title"
    assert doc.paragraphs[2].style.name == "Heading 1"  # "目录"
    body_heads = [p for p in doc.paragraphs if p.text.strip() == "第1章 投标函"]  # 正文单空格
    toc_entries = [p for p in doc.paragraphs if p.text.strip() == "第1章  投标函"]  # 目录双空格
    assert body_heads and all(p.style.name == "Heading 1" for p in body_heads)
    assert toc_entries and all(p.style.name == "Normal" for p in toc_entries)
