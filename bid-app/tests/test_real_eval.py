"""真实评测标注入口测试（导入/标注/校验/导出）。"""


def _headers(client):
    from tests.conftest import admin_login

    return admin_login(client)


def _add_item(item_id: str, category: str = "qualification", expected: str = "", materials: str = ""):
    from app.db.session import SessionLocal
    from app.models.bidding import RealEvalItem

    db = SessionLocal()
    try:
        db.add(
            RealEvalItem(
                item_id=item_id,
                category=category,
                content=f"测试要求 {item_id}：投标人须具备有效资质证书",
                source_title=f"测试项目 {item_id}",
                source_url="http://example.gov.cn/a.htm",
                tender_file="tender.pdf",
                page_start=1,
                page_end=2,
                expected=expected,
                materials=materials,
                label_status="human" if expected else "pending",
            )
        )
        db.commit()
    finally:
        db.close()


def test_annotation_flow(client):
    headers = _headers(client)
    _add_item("t-real-001")

    resp = client.get("/api/real-eval/items", headers=headers, params={"keyword": "t-real-001"})
    assert resp.status_code == 200
    data = resp.json()["data"]
    assert data["total"] == 1
    assert data["items"][0]["expected"] == ""

    # 非法 verdict
    resp = client.patch("/api/real-eval/items/t-real-001", headers=headers, json={"expected": "maybe"})
    assert resp.status_code == 400

    # pass 必须填 materials
    resp = client.patch("/api/real-eval/items/t-real-001", headers=headers, json={"expected": "pass"})
    assert resp.status_code == 400

    # 正常标注
    resp = client.patch(
        "/api/real-eval/items/t-real-001",
        headers=headers,
        json={"expected": "pass", "materials": "已提供有效资质证书，有效期至 2027-12-31"},
    )
    assert resp.status_code == 200
    item = resp.json()["data"]
    assert item["expected"] == "pass"
    assert item["label_status"] == "human"
    assert item["annotator"] == "admin"

    # insufficient 允许空资料面（表示未提供材料）
    _add_item("t-real-002")
    resp = client.patch("/api/real-eval/items/t-real-002", headers=headers, json={"expected": "insufficient"})
    assert resp.status_code == 200

    resp = client.get("/api/real-eval/progress", headers=headers)
    assert resp.status_code == 200
    progress = resp.json()["data"]
    assert progress["labeled"] >= 2
    assert progress["total"] >= 2


def test_export_readiness(client):
    headers = _headers(client)
    # 6 类 × 17 条 = 102 条，满足 ≥100 与每类 ≥10
    for cat in ("qualification", "performance", "finance", "tech", "score", "formal"):
        for i in range(17):
            _add_item(
                f"t-ready-{cat}-{i:02d}",
                category=cat,
                expected="pass",
                materials="已提供完整证明材料",
            )

    resp = client.get("/api/real-eval/export", headers=headers)
    assert resp.status_code == 200
    data = resp.json()["data"]
    assert data["ready"] is True, data["missing"]
    assert data["labeled"] >= 102
    for cat in ("qualification", "performance", "finance", "tech", "score", "formal"):
        assert data["by_category"][cat] >= 10
    assert data["items"][0]["key"]
