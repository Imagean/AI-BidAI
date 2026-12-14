"""本地微调模型 OpenAI 兼容服务（供 model-gateway local provider 调用）。

默认加载合并后的 v6 模型（4bit，约 5GB 显存），监听 127.0.0.1:8005。

用法：
    python scripts/local_llm_server.py
    python scripts/local_llm_server.py --model training/output/qwen25-7b-bidstyle-v6-merged --port 8005
"""
import argparse
import os
import threading
import time
import uuid
from pathlib import Path

os.environ.setdefault("PYTORCH_CUDA_ALLOC_CONF", "max_split_size_mb:64")

import torch  # noqa: E402
from fastapi import FastAPI  # noqa: E402
from pydantic import BaseModel, Field  # noqa: E402
from transformers import (  # noqa: E402
    AutoModelForCausalLM,
    AutoTokenizer,
    BitsAndBytesConfig,
)
import uvicorn  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]
STATE: dict = {}
# 串行化推理：并发请求排队，避免显存/内存叠加
_INFER_LOCK = threading.Lock()

app = FastAPI(title="智标 BidAI - 本地微调模型", version="1.0.0")


class Message(BaseModel):
    role: str = "user"
    content: str = ""


class ChatRequest(BaseModel):
    model: str = ""
    messages: list[Message]
    temperature: float = Field(default=0.0, ge=0.0, le=2.0)
    max_tokens: int = Field(default=64, ge=1, le=512)
    stream: bool = False


@app.on_event("startup")
def load_model() -> None:
    model_path = os.environ["LOCAL_LLM_MODEL_PATH"]
    name = os.environ.get("LOCAL_LLM_NAME", "bidstyle-v6")
    start = time.time()
    tokenizer = AutoTokenizer.from_pretrained(model_path, trust_remote_code=True)
    tokenizer.pad_token = tokenizer.pad_token or tokenizer.eos_token
    bnb = BitsAndBytesConfig(
        load_in_4bit=True,
        bnb_4bit_quant_type="nf4",
        bnb_4bit_compute_dtype=torch.bfloat16,
        bnb_4bit_use_double_quant=True,
    )
    model = AutoModelForCausalLM.from_pretrained(
        model_path,
        quantization_config=bnb,
        device_map="auto",
        torch_dtype=torch.bfloat16,
        trust_remote_code=True,
    )
    model.eval()
    torch.cuda.empty_cache()
    STATE.update(tokenizer=tokenizer, model=model, name=name, load_seconds=round(time.time() - start, 1))
    print(f"模型已加载：{name}（{STATE['load_seconds']}s）", flush=True)


@app.get("/health")
def health():
    return {"status": "ok", "model": STATE.get("name"), "loaded": "model" in STATE}


@app.get("/v1/models")
def list_models():
    return {
        "object": "list",
        "data": [{"id": STATE.get("name", "bidstyle-v6"), "object": "model", "owned_by": "local"}],
    }


@app.post("/v1/chat/completions")
def chat(body: ChatRequest):
    tokenizer = STATE["tokenizer"]
    model = STATE["model"]
    messages = [m.model_dump() for m in body.messages]
    prompt = tokenizer.apply_chat_template(messages, tokenize=False, add_generation_prompt=True)
    prompt = prompt[:6000]  # 限制输入长度，避免超长上下文拖垮 CPU/显存
    ids = tokenizer(prompt, return_tensors="pt").to(model.device)
    temperature = body.temperature or 0.0
    gen_kwargs = {
        "max_new_tokens": body.max_tokens,
        "do_sample": temperature > 0,
        "pad_token_id": tokenizer.eos_token_id,
    }
    if temperature > 0:
        gen_kwargs.update(temperature=temperature, top_p=1.0)
    try:
        with _INFER_LOCK, torch.no_grad():
            out = model.generate(**ids, **gen_kwargs)
        prompt_tokens = int(ids["input_ids"].shape[1])
        completion_tokens = int(out.shape[1] - prompt_tokens)
        text = tokenizer.decode(out[0][prompt_tokens:], skip_special_tokens=True)
    finally:
        del ids
        if torch.cuda.is_available():
            torch.cuda.empty_cache()
    return {
        "id": f"chatcmpl-{uuid.uuid4().hex[:12]}",
        "object": "chat.completion",
        "created": int(time.time()),
        "model": body.model or STATE.get("name", "bidstyle-v6"),
        "choices": [
            {"index": 0, "message": {"role": "assistant", "content": text}, "finish_reason": "stop"}
        ],
        "usage": {
            "prompt_tokens": prompt_tokens,
            "completion_tokens": completion_tokens,
            "total_tokens": prompt_tokens + completion_tokens,
        },
    }


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument(
        "--model", default=str(ROOT / "training" / "output" / "qwen25-7b-bidstyle-v6-merged")
    )
    ap.add_argument("--name", default="bidstyle-v6")
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=8005)
    args = ap.parse_args()

    os.environ["LOCAL_LLM_MODEL_PATH"] = str(args.model)
    os.environ["LOCAL_LLM_NAME"] = args.name
    uvicorn.run(app, host=args.host, port=args.port, log_level="info")


if __name__ == "__main__":
    main()
