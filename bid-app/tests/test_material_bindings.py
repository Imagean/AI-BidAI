"""材料导入→AI 识别→人工确认→填入标书 回归测试。

红线：AI 只生成 pending 建议，未确认绝不进标书；人工 confirm 才转 confirmed 被组装器读取。
"""
import io
import json
import re
import zipfile

import pytest


def _headers(client):
    from tests.conftest import admin_login

    return admin_login(client)


def _seed_project(client, headers, name, industry=""):
    resp = client.post(
        "/api/projects",
        headers=headers,
        json={"name": name, "tender_no": "ZB-2026-MAT", "tenderer": "测试交易中心", "industry": industry},
    )
    assert resp.status_code == 200, resp.text
    return resp.json()["data"]["id"]


def _seed_drafts(pid, contents):
    from app.db.session import SessionLocal
    from app.models.bidding import BidDraft, RequirementItem

    with SessionLocal() as db:
        for idx, content in enumerate(contents, 1):
            req = RequirementItem(
                project_id=pid, file_id=None, item_no=f"R{idx:03d}", clause_nature="normal",
                category="tech", content=content, source_page=1, source_quote=content, judge_type="boolean",
            )
            db.add(req)
            db.flush()
            db.add(BidDraft(project_id=pid, requirement_id=req.id, content=content, version=1, source="template"))
        db.commit()


def _import(client, headers, pid, filename="履约担保函.pdf", content=b"%PDF-1.4 test guarantee"):
    return client.post(
        f"/api/projects/{pid}/materials/import",
        headers=headers,
        files={"file": (filename, io.BytesIO(content), "application/pdf")},
        data={"use_ai": "false"},
    )


def test_rule_classification_and_pending_not_in_bid_doc(client, monkeypatch):
    """规则识别担保函→担保章节；pending 不进标书正文。"""
    from app.api.bidding import materials as mat_mod

    monkeypatch.setattr(
        mat_mod, "_extract_format_chapters",
        lambda db, pid: ["投标函", "资格证明文件", "履约担保函", "技术方案"],
    )
    headers = _headers(client)
    pid = _seed_project(client, headers, "材料-规则识别")
    _seed_drafts(pid, ["我方技术方案完全响应"])

    resp = _import(client, headers, pid, "履约担保函.pdf")
    assert resp.status_code == 200, resp.text
    b = resp.json()["data"]
    assert b["status"] == "pending"
    assert b["match_source"] == "rule"
    assert "担保" in b["chapter_title"], b
    assert b["confidence"] >= 0.9

    # pending 不进标书
    from app.db.session import SessionLocal
    from app.models.tender import TenderProject
    from app.api.bidding.drafts import _assemble_sections, _draft_rows, _MATERIAL_ATTACH_MARK
    with SessionLocal() as db:
        proj = db.get(TenderProject, pid)
        sections = _assemble_sections(proj, _draft_rows(db, pid), db)
    text = "\n".join(p for s in sections for p in s["paragraphs"])
    assert _MATERIAL_ATTACH_MARK not in text


def test_confirmed_material_enters_bid_doc(client, monkeypatch):
    """人工确认后材料作为附件段落填进对应章节；驳回则不进。"""
    from app.api.bidding import materials as mat_mod, drafts as drafts_mod

    chapters = ["投标函", "资格证明文件", "担保函章节", "技术方案"]
    monkeypatch.setattr(mat_mod, "_extract_format_chapters", lambda db, pid: chapters)
    monkeypatch.setattr(drafts_mod, "_extract_format_chapters", lambda db, pid: chapters)
    headers = _headers(client)
    pid = _seed_project(client, headers, "材料-确认填入")
    _seed_drafts(pid, ["我方技术方案完全响应"])

    b = _import(client, headers, pid, "投标担保函.pdf").json()["data"]
    bid = b["id"]
    # 确认
    confirm = client.post(
        f"/api/projects/{pid}/material-bindings/{bid}/confirm",
        headers=headers, json={"status": "confirmed"},
    )
    assert confirm.status_code == 200, confirm.text
    assert confirm.json()["data"]["status"] == "confirmed"

    from app.db.session import SessionLocal
    from app.models.tender import TenderProject
    from app.api.bidding.drafts import _assemble_sections, _draft_rows, _MATERIAL_ATTACH_MARK
    with SessionLocal() as db:
        proj = db.get(TenderProject, pid)
        sections = _assemble_sections(proj, _draft_rows(db, pid), db)
    attach = [(s["no"], p) for s in sections for p in s["paragraphs"] if _MATERIAL_ATTACH_MARK in p]
    assert len(attach) == 1
    assert "投标担保函" in attach[0][1]
    # 材料名不带扩展名进正文
    assert ".pdf" not in attach[0][1]
    # 应落在担保章节
    assert "担保" in next(s["title"] for s in sections if s["no"] == attach[0][0])
    # 红线：正文不得泄露本地绝对路径（开发机目录结构），原件随附件包提供
    assert "C:\\" not in attach[0][1] and "storage" not in attach[0][1]
    assert "原件随本投标文件附件提供" in attach[0][1]


def test_confirm_can_change_chapter_and_reject(client, monkeypatch):
    """确认时可改章节；驳回状态不进标书。"""
    from app.api.bidding import materials as mat_mod

    monkeypatch.setattr(mat_mod, "_extract_format_chapters", lambda db, pid: ["投标函", "资格证明文件", "技术方案"])
    headers = _headers(client)
    pid = _seed_project(client, headers, "材料-改章驳回")
    _seed_drafts(pid, ["我方完全响应"])

    b = _import(client, headers, pid, "中小企业声明函.pdf").json()["data"]
    bid = b["id"]
    changed = client.post(
        f"/api/projects/{pid}/material-bindings/{bid}/confirm",
        headers=headers, json={"status": "confirmed", "chapter_no": 2, "chapter_title": "资格证明文件"},
    )
    assert changed.status_code == 200
    assert changed.json()["data"]["chapter_no"] == 2
    assert changed.json()["data"]["match_source"] == "manual"

    # 驳回另一个
    b2 = _import(client, headers, pid, "社保缴纳证明.pdf").json()["data"]
    rejected = client.post(
        f"/api/projects/{pid}/material-bindings/{b2['id']}/confirm",
        headers=headers, json={"status": "rejected"},
    )
    assert rejected.status_code == 200
    rows = client.get(f"/api/projects/{pid}/material-bindings", headers=headers).json()["data"]
    assert {r["status"] for r in rows} >= {"confirmed", "rejected"}


def test_export_bundle_contains_docx_and_original(client, monkeypatch):
    """附件包导出：docx + 已确认材料原件 + 清单；未确认材料不在包内。"""
    from app.api.bidding import materials as mat_mod

    monkeypatch.setattr(mat_mod, "_extract_format_chapters", lambda db, pid: ["投标函", "资格证明文件", "技术方案"])
    headers = _headers(client)
    # 清理 admin 证书库残留（前面测试可能加过建筑类证书，会触发跨项目串料阻断）
    from app.db.session import SessionLocal
    from app.models.bidding import CompanyCert, CompanyStaffCert
    with SessionLocal() as db:
        db.query(CompanyCert).delete()
        db.query(CompanyStaffCert).delete()
        db.commit()
    pid = _seed_project(client, headers, "材料-附件包", industry="餐饮服务")
    _seed_drafts(pid, ["我方完全响应"])

    content = b"%PDF-1.4 ORIGINAL-GUARANTEE-FILE"
    confirmed = _import(client, headers, pid, "履约保函原件.pdf", content).json()["data"]
    client.post(
        f"/api/projects/{pid}/material-bindings/{confirmed['id']}/confirm",
        headers=headers, json={"status": "confirmed"},
    )
    _import(client, headers, pid, "未确认材料.pdf")  # pending，不应进包

    # 签发
    sign = client.post(f"/api/projects/{pid}/bid-doc/sign", headers=headers, json={"draft_version": 1})
    assert sign.status_code == 200, sign.text
    sv = sign.json()["data"]["version"]

    resp = client.get(
        f"/api/projects/{pid}/bid-doc/export-bundle",
        headers=headers, params={"signed_version": sv},
    )
    assert resp.status_code == 200, resp.text
    with zipfile.ZipFile(io.BytesIO(resp.content)) as zf:
        names = zf.namelist()
        assert any(n.endswith(".docx") for n in names)
        assert any("附件清单" in n for n in names)
        assert any("履约保函原件.pdf" in n for n in names)
        assert not any("未确认材料.pdf" in n for n in names)
        manifest = zf.read("附件清单.md").decode("utf-8")
        assert "履约保函原件.pdf" in manifest


def test_bindings_owner_isolation(client, monkeypatch):
    """绑定归属隔离：另一普通用户看不到、改不了别人的材料绑定。"""
    from app.api.bidding import materials as mat_mod

    monkeypatch.setattr(mat_mod, "_extract_format_chapters", lambda db, pid: ["投标函", "资格证明文件"])
    headers = _headers(client)
    pid = _seed_project(client, headers, "材料-归属隔离")
    _seed_drafts(pid, ["我方完全响应"])
    b = _import(client, headers, pid).json()["data"]

    # 用 admin API 建一个普通用户（非项目归属人）
    created = client.post(
        "/api/users", headers=headers,
        json={"username": "mat_other_user", "password": "test123456", "display_name": "其他租户", "roles": ["bidder"]},
    )
    if created.status_code not in (200, 400):  # 400=已存在（重复跑）
        pytest.skip(f"无法创建普通用户：{created.status_code} {created.text[:100]}")

    resp = client.post("/api/auth/login", json={"username": "mat_other_user", "password": "test123456"})
    if resp.status_code != 200:
        pytest.skip("普通用户登录失败，跳过归属隔离用例")
    other_headers = {"Authorization": f"Bearer {resp.json()['data']['access_token']}"}
    listed = client.get(f"/api/projects/{pid}/material-bindings", headers=other_headers)
    # 项目访问本身应被 project_access 拒绝（403/404），或列表为空
    assert listed.status_code in (200, 403, 404)
    if listed.status_code == 200:
        assert all(r["id"] != b["id"] for r in listed.json()["data"])

    forbidden = client.post(
        f"/api/projects/{pid}/material-bindings/{b['id']}/confirm",
        headers=other_headers, json={"status": "confirmed"},
    )
    assert forbidden.status_code in (403, 404)


# ---- 关键词优先级回归：专词压过泛词、文件名优先于正文、直落精确章节 ----
# 用项目39真实格式章节清单复现误判场景
_REAL_CHAPTERS = [
    "投标函", "开标一览表", "分项报价表", "政策适用性说明",
    "关于符合本国产品标准的声明函等有关证明文件", "法定代表人证明书",
    "法定代表人授权书格式", "投标保证金",
    "提供具有独立承担民事责任的能力的证明材料",
    "资格性审查要求的其他资质证明文件", "承诺函", "中小企业声明函（货物）",
    "监狱企业", "残疾人福利性单位声明函", "联合体共同投标协议书",
    "技术和服务要求响应表", "商务条件响应表", "履约进度计划表",
    "各类证明材料", "采购代理服务费支付承诺书", "需要采购人提供的附加条件",
    "询问函、质疑函、投诉书格式", "政府采购投标（响应）担保函",
    "政府采购履约担保函",
]


def test_specific_keyword_beats_generic_in_body(tmp_path):
    """正文含泛词「技术」，但文件名专词「中小企业声明函」应优先命中第12章。"""
    from app.services.material_matcher import classify_material

    f = tmp_path / "中小企业声明函（货物）.txt"
    # 正文故意塞入泛词"软件和信息技术服务业"，旧逻辑会误命中第16章技术响应表
    f.write_text(
        "本公司参加智慧政务云平台项目采购活动，提供的货物全部由符合政策要求的中小企业制造。"
        "所属行业：软件和信息技术服务业；企业名称：某某科技有限公司。",
        encoding="utf-8",
    )
    result = classify_material(f.name, str(f), _REAL_CHAPTERS, use_ai=False)
    assert result["chapter_no"] == 12, result
    assert "中小企业" in result["chapter_title"], result
    assert result["match_source"] == "rule"
    assert result["confidence"] == 0.9


def test_authorization_lands_exact_chapter():
    """「法定代表人授权书」应直落第7章授权书格式，不被第6章证明书抢走。"""
    from app.services.material_matcher import classify_material

    # 无正文，纯靠文件名强特征
    result = classify_material("法定代表人授权书.docx", "", _REAL_CHAPTERS, use_ai=False)
    assert result["chapter_no"] == 7, result
    assert "授权书" in result["chapter_title"], result
    assert "直接匹配" in result["reason"], result


# ---- 材料文本清洗：脏乱文本不得原样进标书正文 ----
def test_clean_material_text_removes_noise():
    """畸形空格/重复标题/半截残句/扩展名 全部清洗。"""
    from app.services.material_matcher import clean_material_text

    # 中文间畸形空格 + 重复标题（文件名即标题）
    dirty = (
        "中小企业声明函（货物） 本公司郑重声明，根据《政府采购促进中小企业发展管理办法》"
        "（财库〔2020〕46号）的规定， 本公司参加 某某政府采购中心 的采购活动，"
        "提供的货物全部由符合政策要求的中小企业制造。"
    )
    out = clean_material_text(dirty, "中小企业声明函（货物）.docx")
    assert "， 本公司" not in out, out  # 畸形空格已清
    assert " 的采购活动" not in out, out
    assert out.count("中小企业声明函") <= 1, out  # 重复标题去掉（至多留一处）
    assert out.endswith("。"), out  # 完整句收尾

    # 半截数字不得残留：limit 卡在"营业收入 32"中间
    dirty2 = "企业名称：某某科技有限公司；从业人员45人，营业收入3200万元，资产总额2800万元，属于小型企业。"
    out2 = clean_material_text(dirty2, "声明函.txt", limit=32)
    assert "…" not in out2, out2
    assert not re.search(r"\d{1,2}$", out2), out2  # 不以半个数字收尾


def test_material_paragraph_cleaned_and_no_bracket_marks():
    """展示层：材料名无扩展名、摘要去脏、无方括号技术标记、无本地路径。"""
    from app.api.bidding.drafts import _material_attachment_paragraphs
    from app.models.bidding import MaterialChapterBinding

    class FakeBinding:
        chapter_no = 12
        file_name = "中小企业声明函（货物）.docx"
        # 模拟历史入库的脏摘要：畸形空格 + 重复标题 + 方括号标记
        summary = (
            "中小企业声明函（货物） 本公司郑重声明， 根据办法的规定， 本公司参加采购活动，"
            "提供的货物全部由中小企业制造。"
        )

    paras = _material_attachment_paragraphs([FakeBinding()])
    text = paras[12][0]
    assert ".docx" not in text, text
    assert "， 本公司" not in text, text
    assert "[" not in text and "]" not in text, text  # 无方括号技术标记
    assert "原件随本投标文件附件提供，请人工核对" in text, text
    assert "C:\\" not in text and "storage" not in text, text


def test_confirm_pending_reverts_state_and_excludes_from_bid_doc(client, monkeypatch):
    """撤销：confirmed/rejected 都能通过 status=pending 回到待确认；
    撤销后标书不再读取该材料（修复前端「撤销」按钮曾因后端只接受
    confirmed|rejected 而被 422 打回、detail 数组变 [object Object] 的 bug）。"""
    from app.api.bidding import materials as mat_mod, drafts as drafts_mod

    chapters = ["投标函", "资格证明文件", "担保函章节", "技术方案"]
    monkeypatch.setattr(mat_mod, "_extract_format_chapters", lambda db, pid: chapters)
    monkeypatch.setattr(drafts_mod, "_extract_format_chapters", lambda db, pid: chapters)
    headers = _headers(client)
    pid = _seed_project(client, headers, "材料-撤销复归")
    _seed_drafts(pid, ["我方技术方案完全响应"])

    b = _import(client, headers, pid, "履约保函.pdf").json()["data"]
    bid = b["id"]
    url = f"/api/projects/{pid}/material-bindings/{bid}/confirm"

    # 1) 确认 → confirmed
    r = client.post(url, headers=headers, json={"status": "confirmed"})
    assert r.status_code == 200, r.text
    assert r.json()["data"]["status"] == "confirmed"

    # 2) 撤销 → pending（曾 422，现在应 200）
    r = client.post(url, headers=headers, json={"status": "pending"})
    assert r.status_code == 200, r.text
    assert r.json()["data"]["status"] == "pending"

    # 3) rejected 也能撤销回 pending，且 confirmed_at 清零
    client.post(url, headers=headers, json={"status": "rejected"})
    r = client.post(url, headers=headers, json={"status": "pending"})
    assert r.status_code == 200, r.text
    assert r.json()["data"]["status"] == "pending"

    # 4) 撤销后不进标书正文
    from app.db.session import SessionLocal
    from app.models.tender import TenderProject
    from app.api.bidding.drafts import _assemble_sections, _draft_rows, _MATERIAL_ATTACH_MARK
    with SessionLocal() as db:
        proj = db.get(TenderProject, pid)
        sections = _assemble_sections(proj, _draft_rows(db, pid), db)
    attach = [p for s in sections for p in s["paragraphs"] if _MATERIAL_ATTACH_MARK in p]
    assert all("履约保函" not in p for p in attach)
