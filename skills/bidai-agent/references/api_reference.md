# BidAI REST API Reference

Base URL: `BIDAI_BASE_URL` (default `http://127.0.0.1:8001`). Interactive docs: `/docs`.

## Response Envelope

All JSON business endpoints return:

```json
{"code": 0, "message": "ok", "data": ...}
```

Errors return HTTP 4xx/5xx with `{"detail": "..."}` or `{"detail": {"message": "...", "blocking": [...]}}`. Binary export endpoints return raw `application/vnd.openxmlformats-officedocument.wordprocessingml.document` or `application/zip` streams instead of the envelope.

## Authentication

| Method | Path | Request | Response `data` |
|---|---|---|---|
| POST | `/api/auth/login` | `{"username": "...", "password": "..."}` | `{"access_token": "<JWT>"}` |
| GET | `/api/auth/me` | Bearer token | current user info |

Send `Authorization: Bearer <access_token>` on every subsequent request. `owner_id` is derived server-side from the token.

## Core Pipeline Endpoint Contract

| # | Method | Path | Request | Response `data` |
|---|---|---|---|---|
| 1 | POST | `/api/projects` | `ProjectCreate`: `name` (required), `tender_no`, `tenderer`, `region`, `industry`, `budget`, `submit_deadline`, `remark` | `{"id": <pid>}` |
| 2 | POST | `/api/projects/{pid}/files` | multipart `file` (`.pdf`/`.docx`), `file_type=tender_doc\|attachment\|clarification` | `{"id": <file_id>, "version": N, "file_type": "..."}` |
| 3a | POST | `/api/files/{fid}/parse` | empty | parse result summary |
| 3b | POST | `/api/files/{fid}/parse-async` | empty | job dict with `id` |
| 4a | POST | `/api/files/{fid}/extract` | empty | extraction summary |
| 4b | POST | `/api/files/{fid}/extract-async` | empty | job dict with `id` |
| 5 | GET | `/api/projects/{pid}/requirements` | optional `?category=` | `{"total": N, "items": [...]}` |
| 6 | POST | `/api/projects/{pid}/requirements/confirm` | `{"ids": [...]}` or `{"all": true, "category": ""}` | `{"updated": N}` |
| 7 | PUT | `/api/company/profile` | company profile fields | updated profile |
| 8 | POST | `/api/projects/{pid}/materials/import` | multipart `file`, `use_ai=true` | binding dict (`status="pending"`) |
| 9 | GET | `/api/projects/{pid}/material-bindings` | optional `?status=` | list of binding dicts |
| 10 | POST | `/api/projects/{pid}/material-bindings/{bid}/confirm` | `{"status": "confirmed\|pending\|rejected", "chapter_no": int\|null, "chapter_title": str\|null, "note": str\|null}` | updated binding dict |
| 11a | POST | `/api/projects/{pid}/check/run` | `{"require_confirmation": false, "require_signoff": false}` (optional) | summary dict, or `{"interrupted": true, "stage": "confirm\|signoff", ...}` |
| 11b | POST | `/api/projects/{pid}/check/run-async` | empty | job dict with `id` |
| 12 | GET | `/api/projects/{pid}/check/report` | empty | structured check report |
| 13 | GET | `/api/projects/{pid}/check/progress` | empty | live pipeline progress snapshot |
| 14a | POST | `/api/projects/{pid}/drafts/generate` | `{"new_version": false, "model": "auto\|api\|finetune\|template"}` | generation summary |
| 14b | POST | `/api/projects/{pid}/drafts/generate-async` | same as above | job dict with `id` |
| 15 | GET | `/api/projects/{pid}/bid-doc/readiness` | optional `?draft_version=&signed_version=` | readiness dict |
| 16 | POST | `/api/projects/{pid}/bid-doc/sign` | `{"draft_version": int\|null, "note": ""}` (optional) | `{"id", "version", "draft_version", "section_count", "readiness", "disclaimer"}` |
| 17 | GET | `/api/projects/{pid}/bid-doc/export` | **`signed_version` required** | `.docx` binary |
| 18 | GET | `/api/projects/{pid}/bid-doc/export-bundle` | **`signed_version` required** | `.zip` binary (DOCX + `附件/<章节>/<原件>` + `附件清单.md`) |

## Async Job Semantics

`GET /api/jobs/{job_id}` returns:

```json
{
  "id": 123,
  "task_type": "requirement_extract",
  "status": "pending|running|success|failed|cancelled",
  "attempts": 1,
  "max_attempts": 3,
  "error": null,
  "result": {...},
  "created_at": "...", "started_at": "...", "finished_at": "..."
}
```

- Poll every 0.5–1.0s until `status in {success, failed, cancelled}`.
- Worker runs as a separate process (`bid-app/app/worker.py`, default concurrency 3, poll 0.3s). If jobs stay `pending`, check worker process and `logs/worker.err.log`.
- `GET /api/jobs` and `POST /api/jobs` require admin; `GET /api/jobs/{id}` is owner-scoped.

## Readiness Gate

`GET /api/projects/{pid}/bid-doc/readiness` returns:

```json
{
  "ready": true,
  "blocking": [],
  "manual_todo": [
    {"code": "TODO", "section": "第1章 投标函", "field": "投标报价大写", "message": "..."}
  ],
  "blocking_count": 0,
  "manual_todo_count": 19
}
```

- `blocking` (hard stop, `ready=false`, sign/export return **422**): `EMPTY_SECTION`, `DUPLICATE`, `VAGUE_PLACEHOLDER`, `AI_DISCLOSURE`, `CROSS_PROJECT`, `SELF_DISCLOSURE`, `ORPHAN_REFERENCE`.
- `manual_todo` (soft reminder, does NOT block signing): `TODO` structured placeholders (`【待填:xxx】` for quotation, validity, signatory, seal, date) and `DEMO_IDENTITY` warning that the bidder identity is demo data.
- Agents must always report `manual_todo` to the human user for completion before actual submission.

## Self-Check Interrupt & Resume

- Unattended mode: `POST /check/run` with `require_confirmation=false, require_signoff=false` (defaults) returns a final summary immediately.
- Interactive mode: enabling either flag returns `{"interrupted": true, "stage": "confirm|signoff", "pending_items": [...]}` via LangGraph `interrupt`.
- To resume: `GET /check/pending` then `POST /check/resume` with `{"decisions": {"<requirement_id>": "<verdict>"}}`, or `PATCH /check/results/{result_id}` with `{"verdict": "pass|partial|fail|insufficient"}`, then `POST /check/sign` with `{"note": "..."}`.

## Material Pipeline States

- `POST /materials/import` always creates a `pending` binding with rule/AI-based chapter suggestion (`match_source`, `confidence`, `summary`).
- Only `status="confirmed"` bindings are read by the bid document assembler and included in `export-bundle`.
- `confirm` accepts `confirmed`, `pending` (undo), and `rejected`; undoing clears `confirmed_at`.

## Limits & Constraints

| Resource | Constraint |
|---|---|
| Tender file | `.pdf`, `.docx` only |
| Material file | `.pdf`, `.docx`, `.doc`, `.txt`, `.png`, `.jpg`, `.jpeg`, max 20MB |
| Draft model | `auto`, `api`, `finetune`, `template` |
| Export | Requires `signed_version` from `/bid-doc/sign`; re-runs readiness gate |
| Ownership | All queries are `owner_id`-scoped; RAG hits are re-checked against asset ownership |
| Local dev seed | `admin` / `admin123` (override via `BIDAI_USER` / `BIDAI_PASSWORD`; production rejects weak passwords) |
