"""项目任务自动同步服务：要求确认 / 自查缺项补齐 / 复检自动完成。"""
from sqlalchemy.orm import Session

from app.core.text import unwrap_imported_text
from app.models.bidding import CheckResult, ProjectTask, RequirementItem


def requirement_task_label(content: str) -> str:
    """任务标题用的要求摘要：兼容历史导入的 {'page','text'} 文本，优先取要求句。"""
    _, text = unwrap_imported_text(content or "")
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    for line in lines:
        if len(line) >= 8 and any(
            key in line for key in ("须", "应当", "不得", "不低于", "不少于", "至少", "提供", "要求")
        ):
            return line[:30]
    for line in lines:
        if len(line) >= 4:
            return line[:30]
    return (lines[0] if lines else text)[:30]


def sync_project_tasks(db: Session, project_id: int) -> dict:
    """按项目进度自动生成/更新任务；人工修改过（manual_override=True）的自动任务不再被覆盖。"""
    results = db.query(CheckResult).filter(CheckResult.project_id == project_id).all()
    reqs = {
        r.id: r
        for r in db.query(RequirementItem).filter(RequirementItem.project_id == project_id).all()
    }
    tasks = db.query(ProjectTask).filter(ProjectTask.project_id == project_id).all()
    by_title = {t.title: t for t in tasks}
    created = updated = 0

    # 基线任务：要求抽取完成后提醒人工确认；自查完成后自动完成
    if reqs:
        title = f"确认抽取的要求（{len(reqs)} 条）"
        task = by_title.get(title)
        if task is None:
            task = ProjectTask(
                project_id=project_id,
                title=title,
                status="done" if results else "todo",
                source="auto",
            )
            db.add(task)
            by_title[title] = task
            created += 1
        elif task.source == "auto" and not task.manual_override:
            want = "done" if results else "todo"
            if task.status != want:
                task.status = want
                updated += 1

    # 自查缺项 → 补齐任务；复检通过 → 自动完成（人工改过的不覆盖）
    for result in results:
        req = reqs.get(result.requirement_id)
        if req is None:
            continue
        label = requirement_task_label(req.content)
        if len(label) <= 2:
            continue
        # 标题包含条目编号/ID，避免两条前缀相同的要求生成同名任务互相覆盖
        key_prefix = req.item_no or f"#{req.id}"
        title = f"补齐：{key_prefix} {label[:24]}"
        legacy_title = f"补齐：{label}"
        task = by_title.get(title) or by_title.get(legacy_title)
        if task is not None:
            by_title[title] = task
        need_task = result.verdict in ("fail", "insufficient")
        if task is None:
            if need_task:
                task = ProjectTask(project_id=project_id, title=title, status="todo", source="auto")
                db.add(task)
                by_title[title] = task
                created += 1
            continue
        if task.source != "auto" or task.manual_override:
            continue
        if need_task and task.status == "done":
            task.status = "todo"
            updated += 1
        elif not need_task and task.status != "done":
            task.status = "done"
            updated += 1

    db.commit()
    return {"created": created, "updated": updated}
