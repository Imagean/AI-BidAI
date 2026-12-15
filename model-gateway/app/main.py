"""model-gateway 模型服务网关。

W2 核心：LLM 对话路由（API 未配置时回退确定性 stub）/ Embedding 统一接入 / 调用日志与统计。
统一响应格式：{"code": 0, "message": "ok", "data": ...}
"""
import hmac
import logging
import math
import threading
import time

import httpx
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field
from sqlalchemy import case, func

from app.core.config import get_settings
from app.db import SessionLocal, init_db
from app.models import ModelCallLog, ModelRoute

settings = get_settings()
init_db()
logger = logging.getLogger(__name__)

app = FastAPI(title="智标 BidAI - 模型网关", version="0.3.0")

_embed_model = None
_embed_failed = False
_embed_lock = threading.Lock()


def _get_local_embedder():
    """懒加载本地 Embedding 模型（统一由网关提供向量化，禁止业务服务各自加载）。"""
    global _embed_model, _embed_failed
    if not settings.LOCAL_EMBEDDING_MODEL or settings.APP_ENV == "test" or _embed_failed:
        return None
    if _embed_model is not None:
        return _embed_model
    with _embed_lock:
        if _embed_model is not None or _embed_failed:
            return _embed_model
        try:
            from sentence_transformers import SentenceTransformer

            # Embedding 模型固定 CPU 推理，避免与 8GB 显存上的本地 4bit LLM 争抢 GPU
            _embed_model = SentenceTransformer(settings.LOCAL_EMBEDDING_MODEL, device="cpu")
        except Exception as exc:  # noqa: BLE001 模型不可用时降级
            logger.warning(f"本地 Embedding 模型加载失败，回退 API/stub: {exc}")
            _embed_failed = True
    return _embed_model


@app.middleware("http")
async def api_key_guard(request: Request, call_next):
    """服务级鉴权：配置 GATEWAY_API_KEY 后，除健康检查外均需 X-API-Key。"""
    if settings.GATEWAY_API_KEY and request.url.path not in ("/health", "/docs", "/openapi.json", "/redoc"):
        provided = request.headers.get("X-API-Key") or ""
        if not hmac.compare_digest(provided, settings.GATEWAY_API_KEY):
            return JSONResponse({"code": 401, "message": "unauthorized", "data": None}, status_code=401)
    return await call_next(request)

EMBED_DIM = 16
TRUNCATE_MARK_LEN = 255  # 日志 error 字段上限

# F19 场景级路由：未配置时全部走 API（未配置密钥则走 stub）
DEFAULT_SCENES = [
    {"scene": "default", "label": "通用对话", "description": "未指定场景时的兜底路由"},
    {"scene": "extract", "label": "要求抽取", "description": "招标要求结构化抽取"},
    {"scene": "judge", "label": "符合性判定", "description": "逐条符合性自查判定"},
    {"scene": "score", "label": "评分测算", "description": "评分办法抽取与主观分预估"},
    {"scene": "draft", "label": "应答草稿", "description": "标书应答段落生成（微调文风模型）"},
    {"scene": "agent", "label": "Agent 助手", "description": "对话式投标助手"},
    {"scene": "qa", "label": "法规问答", "description": "法规知识库问答"},
    {"scene": "clarify", "label": "澄清函", "description": "澄清问题函生成"},
    {"scene": "conflict", "label": "冲突检测", "description": "要求冲突识别"},
    {"scene": "opportunity", "label": "商机匹配", "description": "公告商机匹配归因"},
    {"scene": "embedding", "label": "向量化", "description": "Embedding 统一接入"},
]
SCENE_INDEX = {item["scene"]: item for item in DEFAULT_SCENES}


@app.get("/health")
def health():
    return {"status": "ok", "service": "model-gateway", "modules": ["LLM路由", "Embedding", "调用日志", "成本统计"]}


# ---------- Schemas ----------
class ChatMessage(BaseModel):
    role: str = "user"
    content: str


class ChatRequest(BaseModel):
    messages: list[ChatMessage]
    temperature: float = Field(default=0.0, ge=0.0, le=2.0)
    scene: str = Field(default="default", max_length=64)
    # 可选：单次请求覆盖路由 provider（api/local），用于草稿模型对比
    provider: str = Field(default="", pattern="^(api|local)?$")


class EmbedRequest(BaseModel):
    texts: list[str]
    scene: str = Field(default="embedding", max_length=64)


class RouteIn(BaseModel):
    provider: str = Field(default="api", pattern="^(api|local)$")
    model: str = Field(default="", max_length=128)
    remark: str = Field(default="", max_length=255)


def _provider_config(provider: str) -> dict:
    """返回 provider 对应的 base_url / api_key / 默认模型。"""
    if provider == "local":
        return {
            "base_url": settings.LOCAL_LLM_BASE_URL,
            "api_key": settings.LOCAL_LLM_API_KEY,
            "model": settings.LOCAL_LLM_MODEL,
        }
    return {
        "base_url": settings.LLM_BASE_URL,
        "api_key": settings.LLM_API_KEY,
        "model": settings.LLM_MODEL,
    }


def _resolve_route(db, scene: str, provider_override: str = "") -> dict:
    """解析场景路由：场景未配置时回退 default，再回退 API；provider_override 可临时指定。"""
    row = db.query(ModelRoute).filter(ModelRoute.scene == scene).first()
    if row is None and scene != "default":
        row = db.query(ModelRoute).filter(ModelRoute.scene == "default").first()
    provider = provider_override or (row.provider if row else "api")
    config = _provider_config(provider)
    use_row_model = bool(row and row.model and (not provider_override or row.provider == provider_override))
    return {
        "scene": scene,
        "provider": provider,
        "base_url": config["base_url"],
        "api_key": config["api_key"],
        "model": (row.model if use_row_model else config["model"]),
        "is_custom": row is not None,
    }


def _route_enabled(route: dict) -> bool:
    if route["provider"] == "local":
        return bool(route["base_url"])
    return bool(route["api_key"])


# ---------- 内部工具 ----------
def _last_user_content(messages: list[ChatMessage]) -> str:
    for msg in reversed(messages):
        if msg.role == "user":
            return msg.content
    return ""


def _stub_chat(messages: list[ChatMessage]) -> str:
    """确定性 stub：根据最后一条 user 消息生成固定格式回复。"""
    question = _last_user_content(messages)
    return (
        f"【模型未配置】收到{len(question)}字提问，请配置LLM_API_KEY后接入真实模型。"
        f"要点复述：{question[:50]}"
    )


def _call_llm_api(
    messages: list[ChatMessage],
    temperature: float,
    base_url: str | None = None,
    api_key: str | None = None,
    model: str | None = None,
) -> tuple[str, str, dict]:
    """调用 OpenAI 兼容协议 /chat/completions，返回 (content, model, usage)。"""
    model = model or settings.LLM_MODEL
    base = (base_url or settings.LLM_BASE_URL).rstrip("/")
    key = api_key if api_key is not None else settings.LLM_API_KEY
    payload = {
        "model": model,
        "messages": [m.model_dump() for m in messages],
        "temperature": temperature,
    }
    headers = {"Authorization": f"Bearer {key}"}
    resp = httpx.post(
        f"{base}/chat/completions",
        json=payload,
        headers=headers,
        timeout=settings.LLM_TIMEOUT_SECONDS,
    )
    resp.raise_for_status()
    data = resp.json()
    content = data["choices"][0]["message"]["content"]
    used_model = data.get("model", model)
    usage = data.get("usage") or {}
    return content, used_model, usage


def _stub_vector(text: str) -> list[float]:
    """确定性伪向量：字符频率 16 维归一化向量。"""
    vec = [0.0] * EMBED_DIM
    for ch in text:
        vec[ord(ch) % EMBED_DIM] += 1.0
    norm = math.sqrt(sum(v * v for v in vec)) or 1.0
    return [round(v / norm, 6) for v in vec]


def _call_embeddings_api(
    texts: list[str],
    base_url: str | None = None,
    api_key: str | None = None,
    model: str | None = None,
) -> tuple[list[list[float]], str]:
    """调用 OpenAI 兼容协议 /embeddings，返回 (embeddings, model)。"""
    model = model or settings.LLM_MODEL
    base = (base_url or settings.LLM_BASE_URL).rstrip("/")
    key = api_key if api_key is not None else settings.LLM_API_KEY
    headers = {"Authorization": f"Bearer {key}"}
    resp = httpx.post(
        f"{base}/embeddings",
        json={"model": model, "input": texts},
        headers=headers,
        timeout=settings.LLM_TIMEOUT_SECONDS,
    )
    resp.raise_for_status()
    data = resp.json()
    embeddings = [item["embedding"] for item in sorted(data["data"], key=lambda x: x.get("index", 0))]
    return embeddings, data.get("model", model)


def _write_log(scene: str, model: str, prompt_chars: int, completion_chars: int, ok: bool, latency_ms: int, error: str | None) -> None:
    with SessionLocal() as db:
        db.add(
            ModelCallLog(
                scene=scene,
                model=model,
                prompt_chars=prompt_chars,
                completion_chars=completion_chars,
                ok=ok,
                latency_ms=latency_ms,
                error=(error[:TRUNCATE_MARK_LEN] if error else None),
            )
        )
        db.commit()


# ---------- 场景路由配置（F19） ----------
@app.get("/routes")
def list_routes():
    """返回全部场景的生效路由与 provider 默认值（不含密钥）。"""
    with SessionLocal() as db:
        rows = {r.scene: r for r in db.query(ModelRoute).all()}
        data = []
        for spec in DEFAULT_SCENES:
            route = _resolve_route(db, spec["scene"])
            row = rows.get(spec["scene"])
            data.append(
                {
                    **spec,
                    "provider": route["provider"],
                    "model": route["model"],
                    "base_url": route["base_url"],
                    "remark": row.remark if row else "",
                    "is_custom": row is not None,
                    "enabled": _route_enabled(route),
                    "updated_at": row.updated_at.isoformat() if row and row.updated_at else None,
                }
            )
        known = {spec["scene"] for spec in DEFAULT_SCENES}
        for scene, row in rows.items():
            if scene in known:
                continue
            route = _resolve_route(db, scene)
            data.append(
                {
                    "scene": scene,
                    "label": scene,
                    "description": "自定义场景",
                    "provider": route["provider"],
                    "model": route["model"],
                    "base_url": route["base_url"],
                    "remark": row.remark,
                    "is_custom": True,
                    "enabled": _route_enabled(route),
                    "updated_at": row.updated_at.isoformat() if row.updated_at else None,
                }
            )
    api_default = _provider_config("api")
    local_default = _provider_config("local")
    return {
        "code": 0,
        "message": "ok",
        "data": {
            "items": data,
            "providers": {
                "api": {"label": "云端 API", "base_url": api_default["base_url"], "model": api_default["model"], "configured": bool(api_default["api_key"])},
                "local": {"label": "本地微调模型", "base_url": local_default["base_url"], "model": local_default["model"], "configured": bool(local_default["base_url"])},
            },
        },
    }


@app.put("/routes/{scene}")
def put_route(scene: str, body: RouteIn):
    with SessionLocal() as db:
        row = db.query(ModelRoute).filter(ModelRoute.scene == scene).first()
        if row is None:
            row = ModelRoute(scene=scene)
            db.add(row)
        row.provider = body.provider
        row.model = body.model.strip()
        row.remark = body.remark
        db.commit()
        route = _resolve_route(db, scene)
    return {
        "code": 0,
        "message": "ok",
        "data": {
            "scene": scene,
            "provider": route["provider"],
            "model": route["model"],
            "base_url": route["base_url"],
            "is_custom": True,
        },
    }


@app.delete("/routes/{scene}")
def reset_route(scene: str):
    with SessionLocal() as db:
        db.query(ModelRoute).filter(ModelRoute.scene == scene).delete()
        db.commit()
        route = _resolve_route(db, scene)
    return {
        "code": 0,
        "message": "ok",
        "data": {
            "scene": scene,
            "provider": route["provider"],
            "model": route["model"],
            "base_url": route["base_url"],
            "is_custom": route["is_custom"],
        },
    }


# ---------- 路由 ----------
@app.post("/llm/chat")
def llm_chat(body: ChatRequest):
    start = time.perf_counter()
    with SessionLocal() as db:
        route = _resolve_route(db, body.scene, body.provider)
    ok, error = True, None
    content, model, usage = None, route["model"], {}
    fallback = False
    if _route_enabled(route):
        try:
            content, model, usage = _call_llm_api(
                body.messages, body.temperature, route["base_url"], route["api_key"], route["model"]
            )
        except Exception as exc:  # 本地模型失败时可回退云端 API
            ok, error = False, str(exc)
            if route["provider"] == "local" and settings.LLM_API_KEY:
                try:
                    content, model, usage = _call_llm_api(body.messages, body.temperature)
                    ok, error, fallback = True, None, True
                except Exception as exc2:  # noqa: BLE001
                    error = f"{exc}; api fallback: {exc2}"
    stub = content is None
    if stub:
        content = _stub_chat(body.messages)
        usage = {
            "prompt_tokens": sum(len(m.content) for m in body.messages) // 2,
            "completion_tokens": len(content) // 2,
        }
    latency_ms = int((time.perf_counter() - start) * 1000)
    _write_log(
        scene=body.scene,
        model=model,
        prompt_chars=sum(len(m.content) for m in body.messages),
        completion_chars=len(content),
        ok=ok,
        latency_ms=latency_ms,
        error=error,
    )
    return {
        "code": 0,
        "message": "ok",
        "data": {
            "content": content,
            "model": model,
            "usage": usage,
            "stub": stub,
            "route": {"scene": body.scene, "provider": route["provider"], "model": route["model"], "fallback": fallback},
        },
    }


@app.post("/embeddings")
def embeddings(body: EmbedRequest):
    start = time.perf_counter()
    with SessionLocal() as db:
        route = _resolve_route(db, body.scene)
    ok, error = True, None
    vectors, model = None, route["model"]
    # 优先本地 Embedding 模型（与历史 Chroma 向量维度/口径一致），失败再走云端 API/stub
    local_model = _get_local_embedder()
    if local_model is not None:
        try:
            encoded = local_model.encode(body.texts, normalize_embeddings=True)
            vectors = [[float(x) for x in vec] for vec in encoded]
            model = f"local:{settings.LOCAL_EMBEDDING_MODEL}"
        except Exception as exc:  # noqa: BLE001
            ok, error = False, str(exc)
    if vectors is None and _route_enabled(route):
        try:
            vectors, model = _call_embeddings_api(body.texts, route["base_url"], route["api_key"], route["model"])
        except Exception as exc:
            ok, error = False, str(exc)
    stub = vectors is None
    if stub:
        vectors = [_stub_vector(t) for t in body.texts]
    latency_ms = int((time.perf_counter() - start) * 1000)
    _write_log(
        scene=body.scene,
        model=model,
        prompt_chars=sum(len(t) for t in body.texts),
        completion_chars=0,
        ok=ok,
        latency_ms=latency_ms,
        error=error,
    )
    return {
        "code": 0,
        "message": "ok",
        "data": {
            "embeddings": vectors,
            "model": model,
            "dim": len(vectors[0]) if vectors else EMBED_DIM,
            "stub": stub,
            "route": {"scene": body.scene, "provider": route["provider"], "model": route["model"]},
        },
    }


def _estimate_cost(prompt_chars: int, completion_chars: int) -> dict:
    """按字符数估算 token（2 字符≈1 token）与成本（元）。纯函数，便于单测。"""
    prompt_tokens = int((prompt_chars or 0) // 2)
    completion_tokens = int((completion_chars or 0) // 2)
    cost = (
        prompt_tokens / 1000 * settings.LLM_PRICE_INPUT_PER_1K
        + completion_tokens / 1000 * settings.LLM_PRICE_OUTPUT_PER_1K
    )
    return {
        "prompt_tokens": prompt_tokens,
        "completion_tokens": completion_tokens,
        "total_tokens": prompt_tokens + completion_tokens,
        "estimated_cost": round(cost, 4),
    }


@app.get("/calls/stats")
def calls_stats():
    with SessionLocal() as db:
        rows = (
            db.query(
                ModelCallLog.scene,
                ModelCallLog.model,
                func.count(ModelCallLog.id).label("calls"),
                func.sum(case((ModelCallLog.ok == True, 1), else_=0)).label("ok_calls"),  # noqa: E712
                func.avg(ModelCallLog.latency_ms).label("avg_latency"),
                func.sum(ModelCallLog.prompt_chars).label("prompt_chars"),
                func.sum(ModelCallLog.completion_chars).label("completion_chars"),
            )
            .group_by(ModelCallLog.scene, ModelCallLog.model)
            .all()
        )
    groups = []
    for r in rows:
        usage = _estimate_cost(int(r.prompt_chars or 0), int(r.completion_chars or 0))
        groups.append(
            {
                "scene": r.scene,
                "model": r.model,
                "calls": int(r.calls),
                "ok_calls": int(r.ok_calls or 0),
                "success_rate": round(float(r.ok_calls or 0) / int(r.calls), 4),
                "avg_latency_ms": round(float(r.avg_latency or 0), 1),
                **usage,
            }
        )
    return {
        "code": 0,
        "message": "ok",
        "data": {
            "total": sum(g["calls"] for g in groups),
            "total_tokens": sum(g["total_tokens"] for g in groups),
            "total_cost": round(sum(g["estimated_cost"] for g in groups), 4),
            "price": {
                "input_per_1k": settings.LLM_PRICE_INPUT_PER_1K,
                "output_per_1k": settings.LLM_PRICE_OUTPUT_PER_1K,
            },
            "groups": groups,
        },
    }
