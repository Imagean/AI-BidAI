"""归属标识解析（无第三方依赖，应用与迁移共用）。"""


def parse_owner_id(value) -> int | None:
    """把归属值安全转成 int；None/bool/畸形值返回 None（不抛异常）。"""
    if value is None or isinstance(value, bool):
        return None
    try:
        return int(str(value).strip())
    except (TypeError, ValueError):
        return None
