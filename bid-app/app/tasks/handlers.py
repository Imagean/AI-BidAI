"""异步任务处理器注册表。新增任务类型时在此注册函数即可。"""
from app.db.session import SessionLocal
from app.graph import progress


def _load_user(db, user_id: int):
    from app.models.user import User

    user = db.get(User, int(user_id))
    if user is None:
        raise ValueError(f"用户 {user_id} 不存在")
    return user


def run_check_task(payload: dict) -> dict:
    """后台执行符合性自查（不启用人工裁决中断）。"""
    from app.graph.check_pipeline import build_check_graph, create_check_thread

    project_id = int(payload["project_id"])
    user_id = int(payload["user_id"])
    with SessionLocal() as db:
        graph = build_check_graph(db, user_id)
        result = graph.invoke(
            {"project_id": project_id, "user_id": user_id, "require_confirmation": False},
            config={"configurable": {"thread_id": create_check_thread(project_id)}},
        )
    if result.get("__interrupt__"):
        pending = result["__interrupt__"][0].value.get("pending_items", [])
        progress.set_stage(project_id, "confirm", "waiting_human")
        return {"interrupted": True, "pending_items": pending}
    return result.get("summary", {})


def run_file_parse(payload: dict) -> dict:
    """后台解析招标/答疑文件。"""
    from app.services.documents import parse_tender_file_service

    with SessionLocal() as db:
        return parse_tender_file_service(int(payload["file_id"]), _load_user(db, payload["user_id"]), db)


def run_requirement_extract(payload: dict) -> dict:
    """后台抽取要求项。"""
    from app.services.documents import extract_requirements_service

    with SessionLocal() as db:
        return extract_requirements_service(int(payload["file_id"]), _load_user(db, payload["user_id"]), db)


def run_draft_generate(payload: dict) -> dict:
    """后台生成标书应答草稿。"""
    from app.services.drafts import drafts_generate_service

    with SessionLocal() as db:
        return drafts_generate_service(
            int(payload["project_id"]),
            bool(payload.get("new_version")),
            str(payload.get("model") or "auto"),
            _load_user(db, payload["user_id"]),
            db,
        )


HANDLERS = {
    "check_run": run_check_task,
    "file_parse": run_file_parse,
    "requirement_extract": run_requirement_extract,
    "draft_generate": run_draft_generate,
}
