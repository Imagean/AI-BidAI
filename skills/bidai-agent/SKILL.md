---
name: bidai-agent
description: 通过 BidAI REST API 无界面一步到位完成标书编制（不打开网页）。Use this skill when an agent needs to operate the 智标 BidAI platform headlessly: create a bid project from a tender PDF/DOCX, parse and extract requirements, run compliance self-check, generate bid drafts, pass the readiness gate, sign a bid document version, and export the final DOCX plus attachment bundle ZIP. Covers 标书制作、自动生成标书、投标、符合性自查、抽取招标要求、签发标书.
agent_created: true
---

# BidAI Agent

## Overview

Drive the complete 智标 BidAI bidding pipeline over HTTP without opening the web UI. The bundled zero-dependency client (`scripts/bidai_client.py`) handles authentication, multipart upload, synchronous/asynchronous job polling, readiness gating, version signing, and DOCX/ZIP export in one command.

## When to Use

- An agent is asked to "用 BidAI 生成标书 / 做一份投标文件 / 抽取招标要求并自查 / 一步到位出标书".
- A workflow needs programmatic, repeatable bid generation with no browser interaction.
- An agent needs to inspect or extend BidAI data (projects, requirements, check reports, materials, jobs) via API.

## Prerequisites

- BidAI services running: `python scripts/start_all.py` (or double-click `一键启动.bat`). Default API base: `http://127.0.0.1:8001`, override with `BIDAI_BASE_URL`.
- Credentials from `BIDAI_USER` / `BIDAI_PASSWORD` (local dev default `admin` / `admin123`), or pass an existing token via `BIDAI_TOKEN`. Production deployments must override the seed password.
- Python 3.9+ standard library only; no `pip install` required.
- Tender input must be `.pdf` or `.docx`.

## One-Command Full Pipeline (Recommended)

```bash
python scripts/bidai_client.py run \
  --tender "/path/to/招标文件.pdf" \
  --project-name "某某项目投标文件" \
  --deadline "2027-01-15" \
  --model auto \
  --out-dir "./bidai_out"
```

The command executes all steps in order and prints progress:

1. Login -> `access_token`
2. Create project (or reuse `--project-id`)
3. Upload tender file (`file_type=tender_doc`)
4. Parse document -> chunks
5. Extract requirements -> structured items
6. Batch-confirm requirements
7. Optional company profile (`--profile`) and materials (`--materials`)
8. Run compliance self-check (no human interrupt by default)
9. Generate bid drafts
10. Check readiness gate (`blocking` / `manual_todo`)
11. Sign bid document version (blocked if `ready=false`)
12. Export signed DOCX + attachment bundle ZIP + `result.json`

Outputs in `--out-dir`: `<项目>-投标文件-v<N>.docx`, `<项目>-投标文件含附件包-v<N>.zip`, `result.json` (machine-readable full trace).

## Optional Flags

| Flag | Effect |
|---|---|
| `--project-id N` | Reuse an existing project instead of creating one |
| `--model auto\|api\|finetune\|template` | Draft generation model (`template` is fully offline and deterministic) |
| `--use-async` | Use queue-backed async endpoints and poll `/api/jobs/{id}` |
| `--materials a.pdf b.docx` | Import supporting materials; creates `pending` bindings by default |
| `--auto-confirm-materials` | Explicitly confirm imported material bindings (only with human authorization) |
| `--profile company.json` | `PUT /api/company/profile` before drafting |
| `--new-version` | Force a new draft version |
| `--require-confirmation` / `--require-signoff` | Enable LangGraph human interrupt (unattended agents must NOT set these) |
| `--no-confirm-requirements` | Skip batch requirement confirmation |
| `--no-ai` | Disable AI classification on material import |

Use `get` / `post` for ad-hoc API calls:

```bash
python scripts/bidai_client.py get --path "/api/projects/42/check/report"
python scripts/bidai_client.py post --path "/api/projects/42/precheck/auto-run" --body '{}'
```

## Critical Rules (Non-Negotiable)

- **Never fabricate bid content.** Quotation amounts, bid validity, authorized signatory, seals, and company identity are `manual_todo` items, not AI-invented values. Report them to the human user in the final summary.
- **Treat `blocking` as a hard stop.** On readiness failure, the client refuses to sign and exits non-zero. Fix the underlying data (empty chapter, duplicate paragraph, AI disclosure, cross-project contamination) and rerun; never bypass the gate.
- **Do not auto-confirm materials without explicit human authorization.** Imported materials stay `pending` and are excluded from the bid body and bundle until confirmed.
- **Keep self-check unattended.** `/api/projects/{pid}/check/run` defaults to `require_confirmation=false, require_signoff=false`, which avoids LangGraph `interrupt` deadlocks in agent runs.
- **Export requires a signed version.** Always pass `signed_version=<N>` to `/bid-doc/export` and `/bid-doc/export-bundle`.
- **Respect ownership isolation.** Every API call carries the bearer token; BidAI enforces `owner_id` scoping server-side. Never share tokens or write cross-tenant IDs.
- **Tender upload limits:** `.pdf` / `.docx` only; material upload limits: `.pdf/.docx/.doc/.txt/.png/.jpg/.jpeg`, max 20MB each.

## Error Handling

| Symptom | Action |
|---|---|
| `无法连接 BidAI` | Start services via `scripts/start_all.py` and verify `/health` |
| `HTTP 401` | Verify `BIDAI_USER` / `BIDAI_PASSWORD` or refresh `BIDAI_TOKEN` |
| `HTTP 422` with `blocking` | Inspect listed blocking codes; repair source data, then rerun |
| `HTTP 400 该项目尚无抽取的要求` | Run parse and extract before check/drafts |
| `异步任务 ... 失败/超时` | Check `bid-app/app/worker.py` process and `logs/worker.err.log` |
| `interrupted: true` | Human decision required; call `/api/projects/{pid}/check/pending` and `/check/resume` |

## Resources

- `scripts/bidai_client.py` — complete headless CLI client (pure stdlib).
- `references/api_reference.md` — endpoint contract, schemas, response shapes, status codes, and async job semantics.
