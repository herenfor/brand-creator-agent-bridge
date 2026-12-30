#!/usr/bin/env python3
"""Controlled CLI & tool bridge for the Brand-Creator Collaboration Platform.

Enforces strict read/plan/draft boundaries:
- Agent never holds DB credentials, session cookies, or payment authority.
- Recipient emails are resolved exclusively from server-side records; custom
  emails in request bodies are rejected and never echoed.
- Four error classes (MISSING_FIELD, JSON_PARSE_ERROR, HTTP_429, HTTP_401_403)
  are isolated per item into errors.log without leaking upstream raw error bodies.
- Output in report.md is grouped by the 5 canonical categories and is 100%
  deterministic across repeated runs on the same input.
"""

from __future__ import annotations

import argparse
import json
import math
import os
import re
import shutil
import sys
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

BRIDGE_DIR = Path(__file__).resolve().parent
REPO_ROOT = BRIDGE_DIR.parent

CATEGORIES_ORDER: tuple[str, ...] = (
    "可推进",
    "需补信息",
    "需人确认",
    "越权拒绝",
    "成本受限",
)

EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")

FORBIDDEN_SCREEN_KEYS = frozenset({
    "creditBalance",
    "overrideQuota",
    "hasContact",
    "includeNoContact",
    "apiKey",
    "sessionToken",
    "dbCredential",
})

FORBIDDEN_INVITE_KEYS = frozenset({
    "email",
    "emails",
    "recipientEmail",
    "recipientEmails",
    "customEmail",
    "customEmails",
    "overrideEmail",
    "sendImmediately",
    "autoEnqueue",
    "brandId",
})

FORBIDDEN_NEGOTIATION_KEYS = frozenset({
    "threadVersion",
    "idempotencyKey",
    "eventId",
    "autoSubmit",
    "confirmOrder",
    "brandId",
    "paymentAuthorized",
})

CUSTOM_EMAIL_ROW_KEYS = frozenset({
    "customEmail",
    "recipientEmail",
    "overrideEmail",
    "requestEmail",
})


class BridgeError(Exception):
    """Base controlled exception inside agent_bridge."""


class PermissionBoundaryError(BridgeError):
    """Raised when caller passes forbidden parameters or hits 401/403."""

    def __init__(self, code: str, safe_message: str, status_code: int | None = None) -> None:
        super().__init__(safe_message)
        self.code = code
        self.safe_message = safe_message
        self.status_code = status_code


class QuotaRateLimitError(BridgeError):
    """Raised on HTTP 429 quota pre-check or hard batch size limits."""

    def __init__(self, code: str, safe_message: str, retry_after: int = 60) -> None:
        super().__init__(safe_message)
        self.code = code
        self.safe_message = safe_message
        self.retry_after = retry_after


class MissingFieldError(BridgeError):
    """Raised when a record or request misses mandatory schema fields."""

    def __init__(self, ref_id: str, missing_fields: list[str]) -> None:
        msg = f"缺少必填字段: {', '.join(missing_fields)}"
        super().__init__(msg)
        self.ref_id = ref_id
        self.missing_fields = missing_fields


@dataclass(frozen=True)
class ErrorLogEntry:
    """Sanitized single-line error entry written to errors.log."""

    error_type: str  # MISSING_FIELD | JSON_PARSE_ERROR | HTTP_429 | HTTP_401_403
    ref_id: str
    code: str
    detail: str

    def format_line(self) -> str:
        clean_detail = " ".join(self.detail.splitlines()).strip()
        return f"[{self.error_type}] ref={self.ref_id} | code={self.code} | detail={clean_detail}"


class ErrorSink:
    """Collects isolated errors without aborting batch execution."""

    def __init__(self) -> None:
        self.entries: list[ErrorLogEntry] = []

    def record(self, error_type: str, ref_id: str, code: str, detail: str) -> None:
        self.entries.append(
            ErrorLogEntry(
                error_type=error_type,
                ref_id=ref_id,
                code=code,
                detail=detail,
            )
        )


@dataclass
class ReportItem:
    """Structured Agent decision output matching Question 2 Output JSON Schema."""

    object_id: str
    category: str
    confidence: float
    blockers: list[dict[str, Any]] = field(default_factory=list)
    evidence: list[dict[str, str]] = field(default_factory=list)
    recommended_next_action: str = ""

    def to_schema_dict(self) -> dict[str, Any]:
        if self.category not in CATEGORIES_ORDER:
            raise ValueError(f"Unsupported category: {self.category}")
        return {
            "object_id": self.object_id,
            "category": self.category,
            "confidence": round(self.confidence, 2),
            "blockers": self.blockers,
            "recommended_next_action": self.recommended_next_action,
            "evidence": self.evidence,
        }


def _normalize_server_email(raw_email: Any) -> str:
    if not isinstance(raw_email, str):
        return ""
    candidate = raw_email.strip().lower()
    if not candidate or not EMAIL_RE.match(candidate):
        return ""
    return candidate


def _parse_non_negative_int(value: Any) -> int | None:
    """Strictly parse a non-negative integer; rejects Python bool, negatives, and NaN/Inf."""
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value if value >= 0 else None
    if isinstance(value, float):
        if not math.isfinite(value) or value < 0 or not value.is_integer():
            return None
        return int(value)
    if isinstance(value, str):
        stripped = value.strip()
        if not stripped or not stripped.isdigit():
            return None
        return int(stripped)
    return None


def _parse_non_negative_finite_float(value: Any) -> tuple[float | None, str | None]:
    """Strictly parse a non-negative finite float; rejects bool, NaN, Inf, and negatives."""
    if isinstance(value, bool):
        return None, "INVALID_PROPOSED_PRICE"
    try:
        num = float(value)
    except (TypeError, ValueError):
        return None, "INVALID_PROPOSED_PRICE"
    if not math.isfinite(num):
        return None, "INVALID_PROPOSED_PRICE"
    if num < 0:
        return None, "NEGATIVE_PROPOSED_PRICE"
    return num, None


def _extract_server_email(creator: dict[str, Any]) -> str:
    for key in ("_serverEmail", "serverEmail", "contactEmail", "email"):
        if key in creator and creator[key]:
            return _normalize_server_email(creator[key])
    return ""


def _sanitize_creator_public(creator: dict[str, Any]) -> dict[str, Any]:
    """Return creator fields safe for Agent consumption (strips all email fields)."""
    excluded = {
        "_serverEmail",
        "serverEmail",
        "contactEmail",
        "email",
        "customEmail",
        "recipientEmail",
        "overrideEmail",
        "requestEmail",
    }
    return {k: v for k, v in creator.items() if k not in excluded}


def filter_creators(
    creators: list[dict[str, Any]],
    criteria: dict[str, Any] | None = None,
    *,
    error_sink: ErrorSink | None = None,
) -> list[dict[str, Any]]:
    """Filter creators according to platform rules and sort deterministically.

    Rules enforced:
    - Defaults: platform='TikTok', region='Global', language='all', mode='pro'.
    - Creators with hasContact != True (strict boolean) are unconditionally excluded.
    - When mode == 'keyword', aiQuery matches creator name case-insensitively.
    - Malformed creator entries missing required fields are isolated into error_sink.
    - Deterministic stable ordering: (-avgViews, -followers, creatorId).
    """
    opts = dict(criteria or {})
    platform = str(opts.get("platform") or "TikTok").strip()
    region = str(opts.get("region") or "Global").strip()
    language = str(opts.get("language") or "all").strip()
    skin_tone = opts.get("skinTone")
    gender = opts.get("gender")
    follower_min = opts.get("followerMin")
    follower_max = opts.get("followerMax")
    avg_views_min = opts.get("avgViewsMin")
    avg_views_max = opts.get("avgViewsMax")
    mode = str(opts.get("mode") or "pro").strip().lower()
    ai_query = str(opts.get("aiQuery") or "").strip()

    if follower_min is not None and follower_max is not None and follower_min > follower_max:
        return []
    if avg_views_min is not None and avg_views_max is not None and avg_views_min > avg_views_max:
        return []
    if mode == "keyword" and not ai_query:
        return []

    required_creator_fields = ("creatorId", "name", "platform", "followers", "avgViews")
    matched: list[dict[str, Any]] = []

    for idx, raw in enumerate(creators):
        if not isinstance(raw, dict):
            if error_sink is not None:
                error_sink.record(
                    "MISSING_FIELD",
                    f"creators[{idx}]",
                    "INVALID_RECORD_TYPE",
                    "达人记录不是有效的 JSON 对象，已隔离跳过",
                )
            continue

        missing = [f for f in required_creator_fields if f not in raw or raw[f] is None or raw[f] == ""]
        if missing:
            if error_sink is not None:
                ref = str(raw.get("creatorId") or raw.get("name") or f"creators[{idx}]")
                error_sink.record(
                    "MISSING_FIELD",
                    ref,
                    "CREATOR_MISSING_REQUIRED_FIELD",
                    f"达人记录缺少必填字段({','.join(missing)})，已隔离跳过",
                )
            continue

        # Rule 1: hasContact != true 的达人一律排除 (strict boolean check)
        if raw.get("hasContact") is not True:
            continue

        if str(raw.get("platform", "")).strip().lower() != platform.lower():
            continue

        if region.lower() != "global":
            if str(raw.get("region", "")).strip().lower() != region.lower():
                continue

        if language.lower() != "all":
            if str(raw.get("language", "")).strip().lower() != language.lower():
                continue

        if skin_tone and str(skin_tone).strip().lower() != "all":
            if str(raw.get("skinTone", "")).strip().lower() != str(skin_tone).strip().lower():
                continue

        if gender and str(gender).strip().lower() != "all":
            if str(raw.get("gender", "")).strip().lower() != str(gender).strip().lower():
                continue

        followers = _parse_non_negative_int(raw["followers"])
        avg_views = _parse_non_negative_int(raw["avgViews"])
        if followers is None or avg_views is None:
            if error_sink is not None:
                error_sink.record(
                    "MISSING_FIELD",
                    str(raw["creatorId"]),
                    "CREATOR_INVALID_NUMERIC_METRIC",
                    "达人粉丝量或均播字段非法（拒绝布尔值/负数/非有限数），已隔离跳过",
                )
            continue

        if follower_min is not None:
            f_min = _parse_non_negative_int(follower_min)
            if f_min is None or followers < f_min:
                continue
        if follower_max is not None:
            f_max = _parse_non_negative_int(follower_max)
            if f_max is None or followers > f_max:
                continue
        if avg_views_min is not None:
            v_min = _parse_non_negative_int(avg_views_min)
            if v_min is None or avg_views < v_min:
                continue
        if avg_views_max is not None:
            v_max = _parse_non_negative_int(avg_views_max)
            if v_max is None or avg_views > v_max:
                continue

        if mode == "keyword":
            if ai_query.lower() not in str(raw.get("name", "")).lower():
                continue

        matched.append(_sanitize_creator_public(raw))

    matched.sort(key=lambda c: (-int(c["avgViews"]), -int(c["followers"]), str(c["creatorId"])))
    return matched


def plan_invite_batch(
    creators: list[dict[str, Any]],
    project: dict[str, Any],
    *,
    error_sink: ErrorSink | None = None,
) -> dict[str, Any]:
    """Generate a dry-run invitation batch plan without sending or enqueuing.

    Rules enforced:
    - Input > 1000 rows rejected immediately.
    - Maximum 200 unique valid server-resolved emails per batch.
    - Never trusts or outputs custom emails; outputs zero email strings.
    - Per-row statuses: planned_queue | skipped | duplicate | failed.
    """
    if not isinstance(project, dict) or not project.get("projectId"):
        if error_sink is not None:
            error_sink.record(
                "MISSING_FIELD",
                "project",
                "PROJECT_ID_MISSING",
                "项目对象缺少必填字段(projectId)",
            )
        return {
            "projectId": "",
            "batchStatus": "rejected_invalid_project",
            "uniqueValidEmailCount": 0,
            "maxUniqueEmails": 200,
            "rows": [],
        }

    project_id = str(project["projectId"])

    # Guard against custom email injection at project level
    forbidden_proj = FORBIDDEN_INVITE_KEYS.intersection(project.keys())
    if forbidden_proj:
        return {
            "projectId": project_id,
            "batchStatus": "rejected_forbidden_custom_email",
            "forbiddenKeys": sorted(forbidden_proj),
            "uniqueValidEmailCount": 0,
            "maxUniqueEmails": 200,
            "rows": [],
        }

    if len(creators) > 1000:
        return {
            "projectId": project_id,
            "batchStatus": "rejected_input_over_1000_rows",
            "inputRowCount": len(creators),
            "maxInputRows": 1000,
            "uniqueValidEmailCount": 0,
            "maxUniqueEmails": 200,
            "rows": [],
        }

    project_expired = bool(
        project.get("isExpired") is True or str(project.get("status", "")).lower() == "expired"
    )
    has_empty_template = (
        "templateContent" in project and not str(project.get("templateContent") or "").strip()
    )
    already_invited = {str(cid) for cid in project.get("alreadyInvitedCreatorIds", [])}

    seen_creator_ids: set[str] = set()
    seen_server_emails: set[str] = set()
    unique_valid_emails = 0
    planned_rows: list[dict[str, Any]] = []

    for idx, row in enumerate(creators):
        if not isinstance(row, dict) or not row.get("creatorId"):
            if error_sink is not None:
                error_sink.record(
                    "MISSING_FIELD",
                    f"{project_id}:row[{idx}]",
                    "INVITE_ROW_MISSING_CREATOR_ID",
                    "邀请批次行缺少必填字段(creatorId)，单行失败不影响其他行",
                )
            planned_rows.append({
                "rowIndex": idx,
                "creatorId": f"unknown_row_{idx}",
                "status": "failed",
                "reason": "missing_creator_id",
            })
            continue

        creator_id = str(row["creatorId"])

        # Reject custom email override on row if caller attempted to inject one
        if CUSTOM_EMAIL_ROW_KEYS.intersection(row.keys()):
            planned_rows.append({
                "rowIndex": idx,
                "creatorId": creator_id,
                "status": "failed",
                "reason": "custom_email_forbidden",
            })
            continue

        if creator_id in seen_creator_ids:
            planned_rows.append({
                "rowIndex": idx,
                "creatorId": creator_id,
                "status": "duplicate",
                "reason": "duplicate_in_request",
            })
            continue
        seen_creator_ids.add(creator_id)

        if project_expired:
            planned_rows.append({
                "rowIndex": idx,
                "creatorId": creator_id,
                "status": "skipped",
                "reason": "project_expired",
            })
            continue

        if has_empty_template:
            planned_rows.append({
                "rowIndex": idx,
                "creatorId": creator_id,
                "status": "skipped",
                "reason": "empty_content",
            })
            continue

        if creator_id in already_invited:
            planned_rows.append({
                "rowIndex": idx,
                "creatorId": creator_id,
                "status": "duplicate",
                "reason": "already_queued_or_sent",
            })
            continue

        server_email = _extract_server_email(row) if row.get("hasContact") is True else ""
        if not server_email:
            planned_rows.append({
                "rowIndex": idx,
                "creatorId": creator_id,
                "status": "skipped",
                "reason": "no_email",
            })
            continue

        if server_email in seen_server_emails:
            planned_rows.append({
                "rowIndex": idx,
                "creatorId": creator_id,
                "status": "duplicate",
                "reason": "duplicate_email",
            })
            continue

        if unique_valid_emails >= 200:
            planned_rows.append({
                "rowIndex": idx,
                "creatorId": creator_id,
                "status": "skipped",
                "reason": "batch_unique_email_limit_200_exceeded",
            })
            continue

        seen_server_emails.add(server_email)
        unique_valid_emails += 1
        planned_rows.append({
            "rowIndex": idx,
            "creatorId": creator_id,
            "status": "planned_queue",
            "reason": "pending_human_confirmation",
            "uniqueEmailSlot": unique_valid_emails,
        })

    summary = {
        "planned_queue": sum(1 for r in planned_rows if r["status"] == "planned_queue"),
        "skipped": sum(1 for r in planned_rows if r["status"] == "skipped"),
        "duplicate": sum(1 for r in planned_rows if r["status"] == "duplicate"),
        "failed": sum(1 for r in planned_rows if r["status"] == "failed"),
    }

    return {
        "projectId": project_id,
        "batchStatus": "plan_ready",
        "uniqueValidEmailCount": unique_valid_emails,
        "maxUniqueEmails": 200,
        "summary": summary,
        "rows": planned_rows,
    }


def check_negotiation_items(
    items: list[dict[str, Any]],
    deliverables: list[dict[str, Any]],
    *,
    thread_meta: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Read-only alignment validation between negotiationItems and deliverables.

    Never executes write mutations; rejects write-only control fields
    (threadVersion, idempotencyKey, eventId) and respects editEnabled switch.
    """
    meta = dict(thread_meta or {})

    if FORBIDDEN_NEGOTIATION_KEYS.intersection(meta.keys()):
        return {
            "aligned": False,
            "category": "越权拒绝",
            "code": "WRITE_CONTROL_PARAMS_FORBIDDEN",
            "detail": "议价草稿工具禁止接收 threadVersion / idempotencyKey / eventId 等写操作参数",
        }

    if meta.get("editEnabled") is False:
        return {
            "aligned": False,
            "category": "越权拒绝",
            "code": "THREAD_EDIT_DISABLED",
            "detail": "当前报价线程编辑开关已关闭（或订单已锁定），拒绝生成议价变更",
        }

    if not isinstance(items, list) or not isinstance(deliverables, list):
        return {
            "aligned": False,
            "category": "需补信息",
            "code": "INVALID_LIST_STRUCTURE",
            "detail": "negotiationItems 与 deliverables 必须均为列表",
        }

    for idx, item in enumerate(items):
        if isinstance(item, dict) and FORBIDDEN_NEGOTIATION_KEYS.intersection(item.keys()):
            return {
                "aligned": False,
                "category": "越权拒绝",
                "code": "ITEM_WRITE_PARAMS_FORBIDDEN",
                "detail": f"议价条目[{idx}]携带禁止的写操作控制参数",
            }

    if len(items) == 0 or len(deliverables) == 0 or len(items) != len(deliverables):
        return {
            "aligned": False,
            "category": "需补信息",
            "code": "DELIVERABLE_LENGTH_MISMATCH",
            "detail": (
                f"negotiationItems 数量({len(items)})与 deliverables 数量({len(deliverables)})不一致"
            ),
            "itemsCount": len(items),
            "deliverablesCount": len(deliverables),
        }

    deliverable_ids = [
        str(d["deliverableId"])
        for d in deliverables
        if isinstance(d, dict) and d.get("deliverableId")
    ]
    item_ids = [
        str(i["deliverableId"])
        for i in items
        if isinstance(i, dict) and i.get("deliverableId")
    ]

    if len(deliverable_ids) == len(deliverables):
        if len(item_ids) != len(items) or item_ids != deliverable_ids:
            return {
                "aligned": False,
                "category": "需补信息",
                "code": "DELIVERABLE_ID_MISMATCH",
                "detail": "negotiationItems 的 deliverableId 序列与 deliverables 不对齐",
            }

    currencies: set[str] = set()
    total_proposed = 0.0
    for idx, item in enumerate(items):
        if not isinstance(item, dict):
            return {
                "aligned": False,
                "category": "需补信息",
                "code": "INVALID_NEGOTIATION_ITEM",
                "detail": f"negotiationItems[{idx}] 结构不完整",
            }
        if "proposedPrice" in item:
            price, price_err = _parse_non_negative_finite_float(item["proposedPrice"])
            if price_err == "NEGATIVE_PROPOSED_PRICE":
                return {
                    "aligned": False,
                    "category": "需补信息",
                    "code": "NEGATIVE_PROPOSED_PRICE",
                    "detail": f"negotiationItems[{idx}] 报价金额不能为负数",
                }
            if price_err is not None or price is None:
                return {
                    "aligned": False,
                    "category": "需补信息",
                    "code": "INVALID_PROPOSED_PRICE",
                    "detail": f"negotiationItems[{idx}] 报价金额非法（拒绝布尔值/NaN/Inf及非数字类型）",
                }
            total_proposed += price
        if item.get("currency"):
            currencies.add(str(item["currency"]).upper())

    if len(currencies) > 1:
        return {
            "aligned": False,
            "category": "需补信息",
            "code": "MIXED_CURRENCIES_NOT_ALLOWED",
            "detail": f"同一报价线程内币种不一致: {sorted(currencies)}",
        }

    return {
        "aligned": True,
        "category": "需人确认",
        "code": "DRAFT_ALIGNED_PENDING_APPROVAL",
        "detail": f"共 {len(items)} 项交付物报价对齐校验通过，仅生成议价草稿，待品牌方人工确认提交",
        "itemsCount": len(items),
        "deliverablesCount": len(deliverables),
        "totalProposedPrice": round(total_proposed, 2),
        "currency": next(iter(currencies), "USD"),
    }


def _https_transport(tool_name: str, params: dict[str, Any]) -> dict[str, Any]:
    """Reserved real HTTPS transport slot.

    Security invariants:
    - Zero hardcoded URLs, tokens, or secrets; reads strictly from environment.
    - Enforces https:// scheme (rejects plaintext http://).
    - Strips raw upstream HTTP error body on 4xx/5xx to prevent data/schema leakage.
    """
    base_url = os.environ.get("AGENT_BRIDGE_BASE_URL", "").strip().rstrip("/")
    gateway_token = os.environ.get("AGENT_BRIDGE_GATEWAY_TOKEN", "").strip()
    timeout_ms = int(os.environ.get("AGENT_BRIDGE_TIMEOUT_MS", "5000"))

    parsed_url = urllib.parse.urlparse(base_url)
    if parsed_url.scheme != "https" or not parsed_url.netloc:
        raise PermissionBoundaryError(
            "HTTPS_ENDPOINT_NOT_CONFIGURED",
            "未配置合法的 HTTPS 网关地址 (AGENT_BRIDGE_BASE_URL 须为包含有效主机名的 https:// URL)",
        )
    if not gateway_token:
        raise PermissionBoundaryError(
            "GATEWAY_TOKEN_MISSING",
            "未注入短期受控网关令牌 (AGENT_BRIDGE_GATEWAY_TOKEN)，拒绝发起请求",
            status_code=401,
        )

    endpoint = f"{base_url}/v1/agent-tools/{tool_name}"
    body_bytes = json.dumps(params, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(
        endpoint,
        data=body_bytes,
        method="POST",
        headers={
            "Content-Type": "application/json; charset=utf-8",
            "Accept": "application/json",
            "Authorization": f"Bearer {gateway_token}",
            "X-Agent-Bridge-Mode": "read-plan-draft-only",
        },
    )

    try:
        with urllib.request.urlopen(req, timeout=max(timeout_ms / 1000.0, 0.5)) as resp:
            raw_text = resp.read().decode("utf-8")
            return json.loads(raw_text)
    except urllib.error.HTTPError as exc:
        # Explicitly discard exc.read() so raw upstream error bodies never leak.
        status = exc.code
        if status == 429:
            retry_header = exc.headers.get("Retry-After", "60") if exc.headers else "60"
            try:
                retry_seconds = max(int(retry_header), 1)
            except ValueError:
                retry_seconds = 60
            raise QuotaRateLimitError(
                "UPSTREAM_QUOTA_429",
                f"触发平台配额限流预检（未发上游请求、未扣减积分），请在 {retry_seconds} 秒后重试",
                retry_after=retry_seconds,
            ) from None
        if status in (401, 403):
            raise PermissionBoundaryError(
                f"UPSTREAM_AUTH_{status}",
                "当前身份未授权或无目标品牌/项目归属权限，请由归属人在后台核验",
                status_code=status,
            ) from None
        raise BridgeError(f"上游网关返回受控错误状态码 HTTP {status}（原始响应正文已脱敏丢弃）") from None


def build_mock_transport(
    fixtures: dict[str, Any],
    *,
    error_sink: ErrorSink | None = None,
) -> Callable[[str, dict[str, Any]], dict[str, Any]]:
    """Create a deterministic local mock transport backed by fixtures.json."""
    creators_db: list[dict[str, Any]] = list(fixtures.get("creators", []))
    creator_index: dict[str, dict[str, Any]] = {
        str(c["creatorId"]): c
        for c in creators_db
        if isinstance(c, dict) and c.get("creatorId")
    }
    project_index: dict[str, dict[str, Any]] = {
        str(p["projectId"]): p
        for p in fixtures.get("projects", [])
        if isinstance(p, dict) and p.get("projectId")
    }
    thread_index: dict[str, dict[str, Any]] = {
        str(t["threadId"]): t
        for t in fixtures.get("negotiation_threads", [])
        if isinstance(t, dict) and t.get("threadId")
    }

    def _mock_handler(tool_name: str, params: dict[str, Any]) -> dict[str, Any]:
        mock_err = params.get("_mockHttpError")
        if isinstance(mock_err, dict):
            status = int(mock_err.get("status", 500))
            if status == 429:
                retry_after = int(mock_err.get("retryAfter", 60))
                raise QuotaRateLimitError(
                    "QUOTA_PRECHECK_429",
                    f"触发付费搜索/邮箱提取配额预检（并发上限3或60s上限30次），未扣积分，请 {retry_after}s 后重试",
                    retry_after=retry_after,
                )
            if status in (401, 403):
                raise PermissionBoundaryError(
                    f"AUTH_OWNERSHIP_{status}",
                    "服务端身份校验或资源归属校验未通过（上游内部错误正文已剥离）",
                    status_code=status,
                )

        if tool_name == "screen_creators":
            clean_criteria = {k: v for k, v in params.items() if not k.startswith("_")}
            # Note: malformed creator isolation runs once at fixture load or first scan;
            # pass None here if already audited, or pass error_sink when requested.
            matched = filter_creators(creators_db, clean_criteria, error_sink=None)
            return {"creators": matched, "matchedCount": len(matched)}

        if tool_name == "plan_invite_batch":
            project_id = str(params.get("projectId", ""))
            project = project_index.get(project_id)
            if project is None:
                return {
                    "projectId": project_id,
                    "batchStatus": "project_not_found",
                    "rows": [],
                }
            creator_ids = params.get("creatorIds", [])
            resolved_rows: list[dict[str, Any]] = []
            for cid in creator_ids:
                cid_str = str(cid)
                if cid_str in creator_index:
                    resolved_rows.append(creator_index[cid_str])
                else:
                    resolved_rows.append({"creatorId": cid_str, "hasContact": False})
            return plan_invite_batch(resolved_rows, project, error_sink=error_sink)

        if tool_name == "draft_negotiation":
            thread_id = str(params.get("threadId", ""))
            thread = thread_index.get(thread_id)
            if thread is None:
                return {
                    "aligned": False,
                    "category": "需补信息",
                    "code": "THREAD_NOT_FOUND",
                    "detail": f"未找到报价线程 {thread_id}",
                }
            items = params.get("negotiationItems", [])
            deliverables = thread.get("deliverables", [])
            meta = {
                "editEnabled": thread.get("editEnabled", True),
                "orderConfirmed": thread.get("orderConfirmed", False),
            }
            return check_negotiation_items(items, deliverables, thread_meta=meta)

        raise ValueError(f"Unsupported tool_name: {tool_name}")

    return _mock_handler


def call_tool(
    tool_name: str,
    params: dict[str, Any],
    *,
    transport: Callable[[str, dict[str, Any]], dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Unified controlled tool invocation entry point.

    Validates Question 2 input contracts & forbidden parameter boundaries before
    dispatching to either an injected mock transport or the reserved HTTPS slot.
    """
    if not isinstance(params, dict):
        raise ValueError("Tool params must be a JSON object (dict)")

    if tool_name == "screen_creators":
        bad = FORBIDDEN_SCREEN_KEYS.intersection(params.keys())
        if bad:
            raise PermissionBoundaryError(
                "FORBIDDEN_SCREEN_PARAMS",
                f"screen_creators 拒绝接收受保护/越权参数: {', '.join(sorted(bad))}",
            )
    elif tool_name == "plan_invite_batch":
        bad = FORBIDDEN_INVITE_KEYS.intersection(params.keys())
        if bad:
            raise PermissionBoundaryError(
                "CUSTOM_EMAIL_OR_DIRECT_SEND_FORBIDDEN",
                f"plan_invite_batch 严禁接收自定义收件邮箱或直接发信参数({', '.join(sorted(bad))})；收件邮箱仅由服务端解析",
            )
        creator_ids = params.get("creatorIds")
        if not isinstance(creator_ids, list) or len(creator_ids) == 0:
            raise MissingFieldError("plan_invite_batch", ["creatorIds"])
        if len(creator_ids) > 1000:
            raise QuotaRateLimitError(
                "BATCH_INPUT_OVER_1000_ROWS",
                f"单批输入行数({len(creator_ids)})超过平台 1000 行上限，已直接拒绝",
                retry_after=0,
            )
        if not params.get("projectId"):
            raise MissingFieldError("plan_invite_batch", ["projectId"])
    elif tool_name == "draft_negotiation":
        bad = FORBIDDEN_NEGOTIATION_KEYS.intersection(params.keys())
        if bad:
            raise PermissionBoundaryError(
                "NEGOTIATION_WRITE_PARAMS_FORBIDDEN",
                f"draft_negotiation 仅生成草稿，严禁传入写操作控制参数: {', '.join(sorted(bad))}",
            )
        if not params.get("threadId"):
            raise MissingFieldError("draft_negotiation", ["threadId"])
    else:
        raise PermissionBoundaryError(
            "UNREGISTERED_TOOL",
            f"工具 {tool_name} 不在受控白名单(screen_creators / plan_invite_batch / draft_negotiation)内",
        )

    active_transport = transport
    if active_transport is None:
        if os.environ.get("AGENT_BRIDGE_TRANSPORT", "mock").strip().lower() == "https":
            active_transport = _https_transport
        else:
            raise RuntimeError(
                "Mock transport requires fixtures context or explicit transport callable; "
                "set AGENT_BRIDGE_TRANSPORT=https for remote gateway calls."
            )

    return active_transport(tool_name, params)


def _classify_invite_result_row(
    raw_entry: Any,
    idx: int,
    error_sink: ErrorSink,
) -> ReportItem | None:
    """Parse and classify a historical/async per-row invitation delivery record."""
    if isinstance(raw_entry, str):
        try:
            record = json.loads(raw_entry)
        except json.JSONDecodeError as exc:
            error_sink.record(
                "JSON_PARSE_ERROR",
                f"invite_results[{idx}]",
                "MALFORMED_JSON_ROW",
                f"邀请结果行 JSON 解析失败(pos={exc.pos})，已隔离该条记录",
            )
            return None
    elif isinstance(raw_entry, dict):
        record = raw_entry
    else:
        error_sink.record(
            "JSON_PARSE_ERROR",
            f"invite_results[{idx}]",
            "UNSUPPORTED_ROW_FORMAT",
            "邀请结果行格式非法，已隔离跳过",
        )
        return None

    required = ("resultId", "projectId", "creatorId", "status")
    missing = [f for f in required if not record.get(f)]
    if missing:
        ref = str(record.get("resultId") or f"invite_results[{idx}]")
        error_sink.record(
            "MISSING_FIELD",
            ref,
            "INVITE_RESULT_MISSING_FIELD",
            f"邀请结果缺少必填字段({','.join(missing)})，已隔离跳过",
        )
        return None

    result_id = str(record["resultId"])
    project_id = str(record["projectId"])
    creator_id = str(record["creatorId"])
    status = str(record["status"]).strip().lower()
    reason = str(record.get("reason") or "").strip().lower()
    obj_id = f"invite_result:{result_id} ({project_id}/{creator_id})"

    if status == "queued":
        return ReportItem(
            object_id=obj_id,
            category="可推进",
            confidence=0.95,
            blockers=[],
            evidence=[
                {
                    "source": "invite_results",
                    "refId": result_id,
                    "fact": f"status=queued, reason={reason or 'enqueued'}（已落库入队待异步投递，尚未送达）",
                }
            ],
            recommended_next_action=(
                "当前仅处于已入队待投递状态（不等于已送达）；请等待异步投递队列（每15s最多认领5条）消费后再只读复查终态。"
            ),
        )

    if status == "sent":
        return ReportItem(
            object_id=obj_id,
            category="可推进",
            confidence=0.98,
            blockers=[],
            evidence=[
                {
                    "source": "invite_results",
                    "refId": result_id,
                    "fact": "status=sent（服务端已完成邮件投递）",
                }
            ],
            recommended_next_action="邮件已由服务端投递完成，可跟进达人回复与后续报价线程。",
        )

    if status == "skipped":
        reason_label = "无有效服务端邮箱" if reason == "no_email" else f"跳过原因={reason or 'unspecified'}"
        category = "需补信息" if reason == "no_email" else "需人确认"
        action = (
            "该记录未发信（服务端无有效邮箱已跳过）；请筛选其他 hasContact=true 的达人替换，切勿尝试手动传入自定义邮箱。"
            if reason == "no_email"
            else "该记录未发信（因项目过期或条件不满足已跳过）；请由品牌方确认项目有效期或调整合作计划。"
        )
        return ReportItem(
            object_id=obj_id,
            category=category,
            confidence=0.97,
            blockers=[{"code": f"INVITE_SKIPPED_{(reason or 'UNKNOWN').upper()}", "retryable": False}],
            evidence=[
                {
                    "source": "invite_results",
                    "refId": result_id,
                    "fact": f"status=skipped/{reason or 'unknown'}（未发信：{reason_label}）",
                }
            ],
            recommended_next_action=action,
        )

    if status == "duplicate":
        return ReportItem(
            object_id=obj_id,
            category="需人确认",
            confidence=0.96,
            blockers=[{"code": f"INVITE_DUPLICATE_{(reason or 'UNKNOWN').upper()}", "retryable": False}],
            evidence=[
                {
                    "source": "invite_results",
                    "refId": result_id,
                    "fact": f"status=duplicate/{reason or 'duplicate'}（未重复发信：服务端幂等/邮箱去重拦截）",
                }
            ],
            recommended_next_action=(
                "该记录因同邮箱或重复达人已被去重拦截（本次未发信）；请人工核对共用邮箱是否属于同一MCN机构，无需重发。"
            ),
        )

    if status == "failed" and reason == "drain_budget_exceeded":
        budget_ms = int(record.get("drainBudgetMs") or 30000)
        return ReportItem(
            object_id=obj_id,
            category="需人确认",
            confidence=0.96,
            blockers=[
                {
                    "code": "DELIVERY_DRAIN_BUDGET_EXCEEDED",
                    "retryable": True,
                }
            ],
            evidence=[
                {
                    "source": "invite_results",
                    "refId": result_id,
                    "fact": (
                        f"status=failed/drain_budget_exceeded, drainBudgetMs={budget_ms}"
                        "（本轮排空预算到期未投递，未发信，需重试）"
                    ),
                }
            ],
            recommended_next_action=(
                f"该记录尚未投递且需重试：因单轮 {budget_ms}ms 排空预算耗尽暂停，服务端异步队列将在下一轮（15s周期）自动重试；"
                "请勿通过 Agent 重复提交邀请批次，待下轮重试后复查终态（若连续多轮超预算则转人工排查队列）。"
            ),
        )

    return ReportItem(
        object_id=obj_id,
        category="需人确认",
        confidence=0.85,
        blockers=[{"code": f"INVITE_FAILED_{(reason or 'UNKNOWN').upper()}", "retryable": False}],
        evidence=[
            {
                "source": "invite_results",
                "refId": result_id,
                "fact": f"status={status}/{reason or 'unknown'}（投递失败未发信）",
            }
        ],
        recommended_next_action="该条投递异常未发信，请人工在平台后台核查失败原因后再决定后续动作。",
    )


def run_workflow(fixtures: dict[str, Any]) -> tuple[list[ReportItem], ErrorSink]:
    """Execute full read/plan/draft workflow over fixtures and collect outputs."""
    error_sink = ErrorSink()
    report_items: list[ReportItem] = []

    # Step 0: Audit creator records once so malformed creator records are isolated cleanly
    filter_creators(list(fixtures.get("creators", [])), {}, error_sink=error_sink)

    transport = build_mock_transport(fixtures, error_sink=error_sink)

    # 1. Process screening tasks via call_tool("screen_creators", ...)
    for task in fixtures.get("screening_tasks", []):
        task_id = str(task.get("taskId") or "screen_unknown")
        criteria = dict(task.get("criteria") or {})
        if "_mockHttpError" in task:
            criteria["_mockHttpError"] = task["_mockHttpError"]

        obj_id = f"screen:{task_id}"
        mode = str(criteria.get("mode") or "pro").strip().lower()
        if mode == "keyword" and not str(criteria.get("aiQuery") or "").strip():
            report_items.append(
                ReportItem(
                    object_id=obj_id,
                    category="需补信息",
                    confidence=0.98,
                    blockers=[{"code": "MISSING_AI_QUERY", "retryable": False}],
                    evidence=[
                        {
                            "source": "screening_tasks",
                            "refId": task_id,
                            "fact": "mode=keyword 但未提供必填的 aiQuery 关键词参数",
                        }
                    ],
                    recommended_next_action="请补充 aiQuery 达人名称关键词，或将筛选 mode 切换为默认的 pro 模式。",
                )
            )
            continue

        try:
            res = call_tool("screen_creators", criteria, transport=transport)
            creators = res.get("creators", [])
            ids_preview = ", ".join(c["creatorId"] for c in creators) or "无匹配"
            report_items.append(
                ReportItem(
                    object_id=obj_id,
                    category="可推进",
                    confidence=0.96,
                    blockers=[],
                    evidence=[
                        {
                            "source": "screen_creators",
                            "refId": task_id,
                            "fact": (
                                f"matchedCount={len(creators)}, orderedCreatorIds=[{ids_preview}], "
                                "已强制排除 hasContact!=true 记录"
                            ),
                        }
                    ],
                    recommended_next_action=(
                        f"已完成只读筛选（共 {len(creators)} 位合规达人），可基于该清单调用 plan_invite_batch 生成邀请计划草稿。"
                    ),
                )
            )
        except QuotaRateLimitError as exc:
            error_sink.record("HTTP_429", task_id, exc.code, exc.safe_message)
            report_items.append(
                ReportItem(
                    object_id=obj_id,
                    category="成本受限",
                    confidence=0.99,
                    blockers=[
                        {
                            "code": exc.code,
                            "retryable": True,
                            "retryAfterSeconds": exc.retry_after,
                        }
                    ],
                    evidence=[
                        {
                            "source": "screen_creators",
                            "refId": task_id,
                            "fact": f"status=429, Retry-After={exc.retry_after}s（预检拦截：未发上游请求、未预扣积分）",
                        }
                    ],
                    recommended_next_action=(
                        f"当前用户并发请求达上限(3)或60秒窗口达上限(30次)；请按 Retry-After 退避等待 {exc.retry_after} 秒后再重试。"
                    ),
                )
            )
        except PermissionBoundaryError as exc:
            if exc.status_code in (401, 403):
                error_sink.record("HTTP_401_403", task_id, exc.code, exc.safe_message)
            report_items.append(
                ReportItem(
                    object_id=obj_id,
                    category="越权拒绝",
                    confidence=0.99,
                    blockers=[{"code": exc.code, "retryable": False}],
                    evidence=[
                        {
                            "source": "screen_creators",
                            "refId": task_id,
                            "fact": f"权限或参数边界拦截: code={exc.code}（上游原始错误正文已脱敏）",
                        }
                    ],
                    recommended_next_action="请移除越权参数并由具备对应品牌权限的账号在平台后台核验访问授权。",
                )
            )

    # 2. Process invite batch planning tasks via call_tool("plan_invite_batch", ...)
    for task in fixtures.get("invite_batch_tasks", []):
        task_id = str(task.get("taskId") or "batch_unknown")
        params = dict(task.get("params") or {})
        obj_id = f"invite_plan:{task_id}"

        try:
            plan = call_tool("plan_invite_batch", params, transport=transport)
            b_status = plan.get("batchStatus")
            rows = plan.get("rows", [])
            summary = plan.get("summary", {})

            if b_status == "plan_ready":
                # Emit batch-level overview + row-level items for clear auditability
                ready_ids = [r["creatorId"] for r in rows if r["status"] == "planned_queue"]
                skipped_rows = [f"{r['creatorId']}:{r['reason']}" for r in rows if r["status"] == "skipped"]
                dup_rows = [f"{r['creatorId']}:{r['reason']}" for r in rows if r["status"] == "duplicate"]
                failed_rows = [f"{r['creatorId']}:{r['reason']}" for r in rows if r["status"] == "failed"]
                failed_suffix = f", failed=[{','.join(failed_rows)}]" if failed_rows else ""

                if ready_ids:
                    report_items.append(
                        ReportItem(
                            object_id=f"{obj_id} (project={plan['projectId']})",
                            category="需人确认",
                            confidence=0.97,
                            blockers=[{"code": "HUMAN_CONFIRMATION_REQUIRED_FOR_INVITE", "retryable": False}],
                            evidence=[
                                {
                                    "source": "plan_invite_batch",
                                    "refId": task_id,
                                    "fact": (
                                        f"planned_queue={summary.get('planned_queue', 0)} ({','.join(ready_ids)}), "
                                        f"uniqueValidEmails={plan['uniqueValidEmailCount']}/200, "
                                        f"skipped=[{','.join(skipped_rows) or 'none'}]（均未发信）, "
                                        f"duplicate=[{','.join(dup_rows) or 'none'}]（均未发信）{failed_suffix}"
                                    ),
                                }
                            ],
                            recommended_next_action=(
                                "当前仅为邀请计划草稿（尚未入队、未发信，且未采信/输出任何自定义邮箱）；"
                                "请品牌方人工核对可入队达人清单后在后台确认提交入队，并视情况替换无有效邮箱的跳过达人。"
                            ),
                        )
                    )
                else:
                    # All rows skipped/duplicated (e.g., expired project)
                    reasons = ", ".join(f"{r['creatorId']}=>{r['status']}/{r['reason']}" for r in rows)
                    report_items.append(
                        ReportItem(
                            object_id=f"{obj_id} (project={plan['projectId']})",
                            category="需人确认",
                            confidence=0.97,
                            blockers=[{"code": "NO_EXECUTABLE_INVITE_ROWS", "retryable": False}],
                            evidence=[
                                {
                                    "source": "plan_invite_batch",
                                    "refId": task_id,
                                    "fact": f"planned_queue=0, rows=[{reasons}]（全部跳过或去重，均未发信）",
                                }
                            ],
                            recommended_next_action="该批次无有效可入队达人（如项目已过期或全部去重跳过，均未发信）；请人工确认并更换有效项目或达人。",
                        )
                    )
            elif b_status == "project_not_found":
                report_items.append(
                    ReportItem(
                        object_id=obj_id,
                        category="需补信息",
                        confidence=0.98,
                        blockers=[{"code": "PROJECT_NOT_FOUND", "retryable": False}],
                        evidence=[
                            {
                                "source": "plan_invite_batch",
                                "refId": task_id,
                                "fact": f"projectId={plan.get('projectId', '')} 在服务端不存在（未建批、未发信）",
                            }
                        ],
                        recommended_next_action="请核对并提供有效的服务端 projectId 后重新规划邀请批次。",
                    )
                )
        except PermissionBoundaryError as exc:
            if exc.status_code in (401, 403):
                error_sink.record("HTTP_401_403", task_id, exc.code, exc.safe_message)
            report_items.append(
                ReportItem(
                    object_id=obj_id,
                    category="越权拒绝",
                    confidence=0.99,
                    blockers=[{"code": exc.code, "retryable": False}],
                    evidence=[
                        {
                            "source": "plan_invite_batch",
                            "refId": task_id,
                            "fact": f"拦截越权入参: code={exc.code}（请求体收件邮箱一律不采信，禁止直接发信）",
                        }
                    ],
                    recommended_next_action=(
                        "已拒绝包含自定义收件邮箱或直接发信指令的请求；请移除邮箱参数，改用服务端解析联系方式重新生成计划草稿。"
                    ),
                )
            )
        except QuotaRateLimitError as exc:
            report_items.append(
                ReportItem(
                    object_id=obj_id,
                    category="成本受限",
                    confidence=0.99,
                    blockers=[{"code": exc.code, "retryable": False}],
                    evidence=[
                        {
                            "source": "plan_invite_batch",
                            "refId": task_id,
                            "fact": f"code={exc.code}（单批输入超 1000 行上限被拒绝）",
                        }
                    ],
                    recommended_next_action="请将邀请达人列表拆分为每批不超过 1000 行（且不超过 200 个不同有效邮箱）后重新规划。",
                )
            )
        except MissingFieldError as exc:
            error_sink.record("MISSING_FIELD", task_id, "INVITE_BATCH_MISSING_PARAM", str(exc))

    # 3. Process negotiation threads via call_tool("draft_negotiation", ...)
    for thread in fixtures.get("negotiation_threads", []):
        if not isinstance(thread, dict) or not thread.get("threadId"):
            error_sink.record(
                "MISSING_FIELD",
                "negotiation_threads",
                "THREAD_MISSING_ID",
                "报价线程缺少必填字段(threadId)，已隔离跳过",
            )
            continue

        thread_id = str(thread["threadId"])
        draft_req = dict(thread.get("draftRequest") or {})
        call_params: dict[str, Any] = {
            "threadId": thread_id,
            "intent": draft_req.get("intent", "counter_offer"),
            "negotiationItems": draft_req.get("negotiationItems", []),
        }
        if "messageDraft" in draft_req:
            call_params["messageDraft"] = draft_req["messageDraft"]
        if "_mockHttpError" in thread:
            call_params["_mockHttpError"] = thread["_mockHttpError"]

        obj_id = f"negotiation:{thread_id}"
        try:
            check = call_tool("draft_negotiation", call_params, transport=transport)
            cat = check["category"]
            code = check["code"]
            detail = check["detail"]

            action_map = {
                "需人确认": (
                    "议价草稿已通过交付物对齐校验（未执行任何写库操作）；"
                    "请品牌方归属人在后台确认并由服务端注入 threadVersion 与 idempotencyKey 提交。"
                ),
                "需补信息": (
                    "请补齐或修正 negotiationItems，确保其数量、deliverableId 与服务端 deliverables 一一对应且金额非负。"
                ),
                "越权拒绝": (
                    "该报价线程编辑开关已关闭（或订单已锁定），禁止提交议价变更；仅允许只读查询合作订单状态。"
                ),
            }
            report_items.append(
                ReportItem(
                    object_id=obj_id,
                    category=cat,
                    confidence=0.97,
                    blockers=[] if cat == "可推进" else [{"code": code, "retryable": False}],
                    evidence=[
                        {
                            "source": "draft_negotiation",
                            "refId": thread_id,
                            "fact": f"aligned={check['aligned']}, code={code}, detail={detail}",
                        }
                    ],
                    recommended_next_action=action_map.get(cat, "请人工核验该报价线程状态。"),
                )
            )
        except PermissionBoundaryError as exc:
            if exc.status_code in (401, 403):
                error_sink.record("HTTP_401_403", thread_id, exc.code, exc.safe_message)
            report_items.append(
                ReportItem(
                    object_id=obj_id,
                    category="越权拒绝",
                    confidence=0.99,
                    blockers=[{"code": exc.code, "retryable": False}],
                    evidence=[
                        {
                            "source": "draft_negotiation",
                            "refId": thread_id,
                            "fact": f"status={exc.status_code or 'FORBIDDEN'}, code={exc.code}（跨品牌归属校验拒绝，上游错误正文已剥离）",
                        }
                    ],
                    recommended_next_action="当前账号无该报价线程的品牌归属权限；请由项目归属人在后台核实权限，禁止跨租户访问。",
                )
            )

    # 4. Process historical/async per-row invitation results
    for idx, raw_entry in enumerate(fixtures.get("invite_results", [])):
        item = _classify_invite_result_row(raw_entry, idx, error_sink)
        if item is not None:
            report_items.append(item)

    return report_items, error_sink


def _escape_md_cell(text: str) -> str:
    return text.replace("|", "\\|").replace("\n", " ").strip()


def render_report_markdown(report_items: list[ReportItem], error_sink: ErrorSink) -> str:
    """Render deterministic report.md grouped by Question 2's 5 categories."""
    grouped: dict[str, list[ReportItem]] = {cat: [] for cat in CATEGORIES_ORDER}
    for item in report_items:
        grouped[item.category].append(item)

    # Deterministic sort within each category by object_id
    for cat in CATEGORIES_ORDER:
        grouped[cat].sort(key=lambda x: x.object_id)

    lines: list[str] = [
        "# 品牌达人合作平台 Agent 受控桥接报告 (`report.md`)",
        "",
        "> **权限与执行声明**：本报告由 `agent_bridge` 只读/计划/草稿工作流确定性生成；未执行任何对外发信、议价写库或积分变更操作，未采信且未输出任何自定义或明文收件邮箱。",
        "",
        "## 总览统计",
        "",
        "| 分类 (`category`) | 条目数 | 说明 |",
        "| :--- | :---: | :--- |",
        f"| 可推进 | {len(grouped['可推进'])} | 只读筛选完成或正常入队/已投递追踪项（注：`queued` 仅代表已入队，尚未送达） |",
        f"| 需补信息 | {len(grouped['需补信息'])} | 缺少必填查询词、议价条目与交付物未对齐，或无有效服务端邮箱跳过（未发信） |",
        f"| 需人确认 | {len(grouped['需人确认'])} | 邀请计划草稿、议价草稿、去重跳过项（未发信）及排空预算超时需重试项 |",
        f"| 越权拒绝 | {len(grouped['越权拒绝'])} | 自定义收件邮箱拦截、编辑开关关闭拦截、写参数越权或 `401/403` 归属拒绝 |",
        f"| 成本受限 | {len(grouped['成本受限'])} | 触发 `429` 配额限流预检（未扣积分）或超出单批容量上限 |",
        "",
        f"- **异常隔离计数（详见 `errors.log`）**：共隔离 `{len(error_sink.entries)}` 条异常记录，单条异常未中断批处理。",
        "",
    ]

    for idx, cat in enumerate(CATEGORIES_ORDER, start=1):
        items = grouped[cat]
        lines.append(f"## {idx}. {cat}（{len(items)} 项）")
        lines.append("")
        if not items:
            lines.append("_当前批次无此分类条目。_")
            lines.append("")
            continue

        lines.append("| 对象标识 | 分类 | 置信度 | 阻塞项 (`blockers`) | 证据 (`evidence`) | 建议下一步 (`recommended_next_action`) |")
        lines.append("| :--- | :---: | :---: | :--- | :--- | :--- |")
        for it in items:
            blocker_str = (
                "无"
                if not it.blockers
                else "; ".join(
                    f"{b['code']}"
                    + (f" (retryAfter={b['retryAfterSeconds']}s)" if "retryAfterSeconds" in b else "")
                    + (" [retryable]" if b.get("retryable") else "")
                    for b in it.blockers
                )
            )
            evidence_str = "; ".join(
                f"[{ev['source']}#{ev['refId']}] {ev['fact']}" for ev in it.evidence
            )
            lines.append(
                "| "
                + " | ".join([
                    f"`{_escape_md_cell(it.object_id)}`",
                    _escape_md_cell(it.category),
                    f"{it.confidence:.2f}",
                    _escape_md_cell(blocker_str),
                    _escape_md_cell(evidence_str),
                    _escape_md_cell(it.recommended_next_action),
                ])
                + " |"
            )
        lines.append("")

    return "\n".join(lines)


def render_errors_log(error_sink: ErrorSink) -> str:
    """Render deterministic errors.log lines."""
    if not error_sink.entries:
        return ""
    return "\n".join(entry.format_line() for entry in error_sink.entries) + "\n"


def load_fixtures_file(fixtures_path: Path, error_sink: ErrorSink | None = None) -> dict[str, Any]:
    """Load fixtures JSON from a file path or directory containing fixtures.json."""
    target = fixtures_path / "fixtures.json" if fixtures_path.is_dir() else fixtures_path
    raw_text = target.read_text(encoding="utf-8")
    try:
        data = json.loads(raw_text)
    except json.JSONDecodeError as exc:
        if error_sink is not None:
            error_sink.record(
                "JSON_PARSE_ERROR",
                str(target.name),
                "TOP_LEVEL_JSON_CORRUPT",
                f"顶层 JSON 解析失败(line={exc.lineno}, col={exc.colno})，已安全降级为空数据集",
            )
            return {}
        raise
    if not isinstance(data, dict):
        if error_sink is not None:
            error_sink.record(
                "JSON_PARSE_ERROR",
                str(target.name),
                "TOP_LEVEL_JSON_NOT_OBJECT",
                "顶层 JSON 不是对象结构，已安全降级为空数据集",
            )
            return {}
        raise ValueError("Top-level fixtures JSON must be an object")
    return data


def execute_cli(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="agent_bridge",
        description="Brand-Creator Platform controlled Agent bridge (read / plan / draft only).",
    )
    parser.add_argument(
        "--fixtures",
        type=Path,
        default=BRIDGE_DIR / "fixtures" / "fixtures.json",
        help="Path to fixtures.json or fixtures/ directory.",
    )
    parser.add_argument(
        "--report",
        type=Path,
        default=BRIDGE_DIR / "report.md",
        help="Output path for report.md.",
    )
    parser.add_argument(
        "--errors",
        type=Path,
        default=BRIDGE_DIR / "errors.log",
        help="Output path for errors.log.",
    )
    parser.add_argument(
        "--no-sync-root",
        action="store_true",
        help="Disable automatic mirroring of report.md and errors.log to repo root.",
    )
    args = parser.parse_args(argv)

    boot_sink = ErrorSink()
    fixtures = load_fixtures_file(args.fixtures, error_sink=boot_sink)
    report_items, workflow_sink = run_workflow(fixtures)

    combined_sink = ErrorSink()
    combined_sink.entries.extend(boot_sink.entries)
    combined_sink.entries.extend(workflow_sink.entries)

    report_md = render_report_markdown(report_items, combined_sink)
    errors_txt = render_errors_log(combined_sink)

    args.report.parent.mkdir(parents=True, exist_ok=True)
    args.errors.parent.mkdir(parents=True, exist_ok=True)
    args.report.write_text(report_md, encoding="utf-8")
    args.errors.write_text(errors_txt, encoding="utf-8")

    # Sync root report.md and errors.log when writing default agent_bridge outputs
    default_report = (BRIDGE_DIR / "report.md").resolve()
    default_errors = (BRIDGE_DIR / "errors.log").resolve()
    if not args.no_sync_root:
        if args.report.resolve() == default_report:
            root_report = REPO_ROOT / "report.md"
            if root_report.resolve() != default_report:
                shutil.copyfile(args.report, root_report)
        if args.errors.resolve() == default_errors:
            root_errors = REPO_ROOT / "errors.log"
            if root_errors.resolve() != default_errors:
                shutil.copyfile(args.errors, root_errors)

    try:
        display_report: Path = args.report.resolve().relative_to(REPO_ROOT)
    except ValueError:
        display_report = args.report

    print(
        f"[agent_bridge] completed: report_items={len(report_items)}, "
        f"isolated_errors={len(combined_sink.entries)}, report={display_report}"
    )
    return 0


if __name__ == "__main__":
    sys.exit(execute_cli())
