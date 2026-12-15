"""RAG 向量检索层（Chroma 四集合，PRD 5.1）。

集合：tender_chunks（招标侧）/ company_materials（企业侧）/ law_chunks（法规侧）/ bid_assets（标书资产侧）。

- 客户端链：CHROMA_URL（HttpClient，compose 服务）→ CHROMA_PATH（PersistentClient 本地）
  → ":ephemeral:"（EphemeralClient，测试）；全部失败返回 None，业务静默回退。
- Embedding 链：EMBEDDING_MODEL（sentence-transformers，默认本地缓存的 BAAI/bge-small-zh-v1.5）
  → 内置确定性 HashEmbedding 保底（零依赖，测试/离线可用）。
"""
import hashlib
import logging
import math
import re
import threading
import time

import httpx

from app.core.config import get_settings

logger = logging.getLogger(__name__)

COLLECTIONS = {
    "tender": "tender_chunks",
    "company": "company_materials",
    "law": "law_chunks",
    "assets": "bid_assets",
}

_client = None
_client_failed_at = 0.0
_embed_model = None
_local_embed_model = None
_embed_dim: int | None = None
_reranker = None
_rerank_unavailable = False
# 并行判定分支会同时首次触发初始化，加锁避免重复加载模型/客户端（可重入：网关回退本地时嵌套调用）
_INIT_LOCK = threading.RLock()


# ---------- Embedding ----------
class HashEmbeddingFunction:
    """确定性字符 n-gram hash embedding（保底，零依赖零下载）。"""

    def __init__(self, dim: int = 256):
        self.dim = dim

    def __call__(self, input: list[str]) -> list[list[float]]:  # noqa: A002 chroma 约定
        return [self._embed_one(t) for t in input]

    def _embed_one(self, text: str) -> list[float]:
        vec = [0.0] * self.dim
        grams = re.findall(r"[\u4e00-\u9fa5a-z0-9]+", text.lower())
        tokens = set()
        for g in grams:
            tokens.update(g[i : i + 2] for i in range(len(g) - 1))  # bigram
            tokens.add(g[:8])
        for tok in tokens:
            h = int(hashlib.md5(tok.encode("utf-8")).hexdigest(), 16)
            vec[h % self.dim] += 1.0
        norm = math.sqrt(sum(v * v for v in vec)) or 1.0
        return [v / norm for v in vec]


class STEncodeFunction:
    """sentence-transformers 包装（chroma EF 约定：__call__(list[str]) -> list[list[float]]）。"""

    def __init__(self, model):
        self.model = model

    def __call__(self, input: list[str]) -> list[list[float]]:  # noqa: A002
        vecs = self.model.encode(input, normalize_embeddings=True)
        return [[float(x) for x in vec] for vec in vecs]


def _get_local_embed_fn():
    """本地兜底：加锁缓存，避免多线程各自加载几百 MB 模型导致内存翻倍。"""
    global _local_embed_model
    if _local_embed_model is not None:
        return _local_embed_model
    with _INIT_LOCK:
        if _local_embed_model is not None:
            return _local_embed_model
        model_name = get_settings().EMBEDDING_MODEL
        if model_name:
            try:
                from sentence_transformers import SentenceTransformer

                # 本地兜底固定 CPU，避免与本地 LLM 争抢显存
                _local_embed_model = STEncodeFunction(SentenceTransformer(model_name, device="cpu"))
                return _local_embed_model
            except Exception as exc:  # noqa: BLE001 模型缺失/下载失败 → 保底
                logger.warning(f"Embedding 模型 {model_name} 加载失败，回退 HashEmbedding: {exc}")
        _local_embed_model = HashEmbeddingFunction()
        return _local_embed_model


class GatewayEncodeFunction:
    """统一走 model-gateway /embeddings；网关不可用时回退本地 Embedding。"""

    def __init__(self, url: str, fallback_factory, timeout: float = 30.0):
        self.url = url
        self._fallback_factory = fallback_factory
        self._fallback = None
        self.timeout = timeout

    def _fallback_fn(self):
        if self._fallback is None:
            self._fallback = self._fallback_factory()
        return self._fallback

    def __call__(self, input: list[str]) -> list[list[float]]:  # noqa: A002
        try:
            settings = get_settings()
            headers = {"X-API-Key": settings.GATEWAY_API_KEY} if settings.GATEWAY_API_KEY else None
            resp = httpx.post(
                self.url,
                json={"texts": list(input), "scene": "embedding"},
                headers=headers,
                timeout=self.timeout,
            )
            resp.raise_for_status()
            data = (resp.json().get("data") or {})
            if data.get("stub"):
                # 网关降级 stub 是 16 维伪向量，写入 Chroma 会造成向量空间失真，必须回退本地模型
                raise ValueError("embedding 网关返回 stub 降级向量")
            vectors = data.get("embeddings")
            dim = int(data.get("dim") or 0)
            if not vectors or len(vectors) != len(input):
                raise ValueError("embedding 响应长度不匹配")
            vectors = [[float(x) for x in vec] for vec in vectors]
            if dim and any(len(vec) != dim for vec in vectors):
                raise ValueError(f"embedding 维度不一致（声明 {dim}）")
            if len(vectors[0]) <= 16:
                raise ValueError(f"embedding 维度异常（{len(vectors[0])}）")
            return vectors
        except Exception as exc:  # noqa: BLE001 降级到本地
            logger.warning(f"网关 Embedding 调用失败，回退本地 Embedding: {exc}")
            return self._fallback_fn()(input)


def _get_embed_fn():
    """Embedding 入口：优先 model-gateway 统一网关，失败自动回退本地模型/Hash。"""
    global _embed_model
    if _embed_model is not None:
        return _embed_model
    with _INIT_LOCK:
        if _embed_model is not None:
            return _embed_model
        settings = get_settings()
        if settings.EMBEDDING_GATEWAY_URL and settings.APP_ENV != "test":
            _embed_model = GatewayEncodeFunction(
                settings.EMBEDDING_GATEWAY_URL, _get_local_embed_fn, settings.EMBEDDING_GATEWAY_TIMEOUT
            )
        else:
            _embed_model = _get_local_embed_fn()
        return _embed_model


# ---------- Client / Collection ----------
def get_client():
    """按配置链获取 Chroma client；不可用返回 None（调用方静默回退）。"""
    global _client, _client_failed_at
    if _client is not None:
        return _client
    with _INIT_LOCK:
        if _client is not None:
            return _client
        if time.time() - _client_failed_at < 60:
            return None
        settings = get_settings()
        try:
            import chromadb

            if settings.CHROMA_URL:
                _client = chromadb.HttpClient(host=settings.CHROMA_URL.split("//")[-1].split(":")[0],
                                              port=int(settings.CHROMA_URL.rsplit(":", 1)[-1]))
            elif settings.CHROMA_PATH == ":ephemeral:":
                _client = chromadb.EphemeralClient()
            else:
                _client = chromadb.PersistentClient(path=settings.CHROMA_PATH)
            _client.heartbeat()
            return _client
        except Exception as exc:  # noqa: BLE001
            logger.warning(f"Chroma 不可用，RAG 静默降级: {exc}")
            _client = None
            _client_failed_at = time.time()
            return None


def _get_reranker():
    """RERANK_MODEL 非空时懒加载 CrossEncoder；失败时关闭重排并降级为向量相似度。"""
    global _reranker, _rerank_unavailable
    model_name = get_settings().RERANK_MODEL
    if not model_name or _rerank_unavailable:
        return None
    if _reranker is not None:
        return _reranker
    try:
        from sentence_transformers import CrossEncoder

        _reranker = CrossEncoder(model_name, max_length=512)
        logger.info(f"RAG 重排模型已加载：{model_name}")
    except Exception as exc:  # noqa: BLE001 模型缺失/下载失败 → 关闭重排
        logger.warning(f"重排模型 {model_name} 加载失败，回退向量相似度: {exc}")
        _rerank_unavailable = True
        _reranker = None
    return _reranker


def _sigmoid(value: float) -> float:
    return 1.0 / (1.0 + math.exp(-float(value)))


def reset_client():
    """测试/重连用：清空缓存的 client、Embedding 与重排模型。"""
    global _client, _client_failed_at, _embed_model, _local_embed_model, _embed_dim, _reranker, _rerank_unavailable
    _client = None
    _client_failed_at = 0.0
    _embed_model = None
    _local_embed_model = None
    _embed_dim = None
    _reranker = None
    _rerank_unavailable = False


def get_collection(name: str, client=None):
    client = client or get_client()
    if client is None:
        return None
    try:
        return client.get_or_create_collection(name, metadata={"hnsw:space": "cosine"})
    except Exception as exc:  # noqa: BLE001
        logger.warning(f"获取集合 {name} 失败: {exc}")
        return None


# ---------- 读写 ----------
def upsert(collection_key: str, ids: list[str], documents: list[str], metadatas: list[dict] | None = None) -> bool:
    """写入/更新向量；失败返回 False（静默降级，不阻断业务）。"""
    if not ids:
        return True
    col = get_collection(COLLECTIONS[collection_key])
    if col is None:
        return False
    try:
        embeddings = _get_embed_fn()(documents)
        col.upsert(ids=ids, documents=documents, metadatas=metadatas, embeddings=embeddings)
        return True
    except Exception as exc:  # noqa: BLE001
        logger.warning(f"upsert {collection_key} 失败: {exc}")
        return False


def delete_ids(collection_key: str, ids: list[str]) -> bool:
    col = get_collection(COLLECTIONS[collection_key])
    if col is None:
        return False
    try:
        col.delete(ids=ids)
        return True
    except Exception as exc:  # noqa: BLE001
        logger.warning(f"delete {collection_key} 失败: {exc}")
        return False


def query(collection_key: str, text: str, n: int = 5, min_similarity: float = 0.0, where: dict | None = None) -> list[dict]:
    """语义检索，返回 [{id, document, metadata, similarity}]（按相似度降序，过滤 min_similarity）。

    配置 RERANK_MODEL 时先多召回候选，再用 CrossEncoder 重排后取前 n 条。
    """
    col = get_collection(COLLECTIONS[collection_key])
    if col is None or not text.strip():
        return []
    try:
        emb = _get_embed_fn()([text])
        candidate_n = max(n * 3, n) if get_settings().RERANK_MODEL else n
        res = col.query(query_embeddings=emb, n_results=candidate_n, where=where)
        out = []
        for i, doc_id in enumerate(res.get("ids", [[]])[0]):
            dist = (res.get("distances") or [[1.0]])[0][i]
            similarity = round(1.0 - dist, 4)
            if similarity < min_similarity:
                continue
            out.append(
                {
                    "id": doc_id,
                    "document": (res.get("documents") or [[""]])[0][i],
                    "metadata": (res.get("metadatas") or [[{}]])[0][i],
                    "similarity": similarity,
                }
            )
        reranker = _get_reranker()
        if reranker is not None and len(out) > 1:
            scores = reranker.predict(
                [[text, item["document"]] for item in out],
                batch_size=8,
                show_progress_bar=False,
            )
            for item, score in zip(out, scores):
                item["rerank_score"] = round(_sigmoid(score), 4)
            out.sort(key=lambda item: -item["rerank_score"])
        return out[:n]
    except Exception as exc:  # noqa: BLE001
        logger.warning(f"query {collection_key} 失败: {exc}")
        return []
