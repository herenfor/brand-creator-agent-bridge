#!/usr/bin/env python3
"""Unit tests for agent_bridge covering rules, boundaries, error isolation, and determinism."""

from __future__ import annotations

import importlib.util
import io
import json
import os
import re
import sys
import tempfile
import unittest
import urllib.error
from pathlib import Path
from unittest import mock

BRIDGE_DIR = Path(__file__).resolve().parent
REPO_ROOT = BRIDGE_DIR.parent


def _load_bridge_module():
    module_path = BRIDGE_DIR / "agent_bridge.py"
    spec = importlib.util.spec_from_file_location("agent_bridge_core", module_path)
    if spec is None or spec.loader is None:
        raise RuntimeError(f"Unable to load {module_path}")
    module = importlib.util.module_from_spec(spec)
    sys.modules["agent_bridge_core"] = module
    spec.loader.exec_module(module)
    return module


ab = _load_bridge_module()


EMAIL_PATTERN = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")


class TestAgentBridge(unittest.TestCase):
    def setUp(self) -> None:
        self.fixtures_path = BRIDGE_DIR / "fixtures" / "fixtures.json"
        self.fixtures = ab.load_fixtures_file(self.fixtures_path)

    def test_01_filter_creators_strict_has_contact_and_stable_sort(self) -> None:
        """hasContact!=true (including truthy non-bools) excluded; defaults & stable sort enforced."""
        creators = [
            {
                "creatorId": "c_false",
                "name": "No Contact",
                "platform": "TikTok",
                "region": "US",
                "language": "en",
                "followers": 999999,
                "avgViews": 999999,
                "hasContact": False,
            },
            {
                "creatorId": "c_str_true",
                "name": "String True Trap",
                "platform": "TikTok",
                "region": "US",
                "language": "en",
                "followers": 500000,
                "avgViews": 500000,
                "hasContact": "true",
            },
            {
                "creatorId": "c_int_one",
                "name": "Int One Trap",
                "platform": "TikTok",
                "region": "US",
                "language": "en",
                "followers": 500000,
                "avgViews": 500000,
                "hasContact": 1,
            },
            {
                "creatorId": "c_b",
                "name": "Beta Beauty",
                "platform": "TikTok",
                "region": "US",
                "language": "en",
                "skinTone": "medium",
                "gender": "female",
                "followers": 200000,
                "avgViews": 50000,
                "hasContact": True,
                "_serverEmail": "beta@example.com",
            },
            {
                "creatorId": "c_a",
                "name": "Alpha Beauty",
                "platform": "TikTok",
                "region": "US",
                "language": "en",
                "skinTone": "medium",
                "gender": "female",
                "followers": 200000,
                "avgViews": 50000,
                "hasContact": True,
                "_serverEmail": "alpha@example.com",
            },
            {
                "creatorId": "c_top",
                "name": "Top Views",
                "platform": "TikTok",
                "region": "UK",
                "language": "en",
                "skinTone": "light",
                "gender": "male",
                "followers": 100000,
                "avgViews": 90000,
                "hasContact": True,
                "_serverEmail": "top@example.com",
            },
            {
                "creatorId": "c_ig",
                "name": "Instagram Only",
                "platform": "Instagram",
                "region": "US",
                "language": "en",
                "followers": 300000,
                "avgViews": 100000,
                "hasContact": True,
            },
        ]

        # Default platform=TikTok, region=Global (matches US & UK), language=all
        default_res = ab.filter_creators(creators, {})
        self.assertEqual([c["creatorId"] for c in default_res], ["c_top", "c_a", "c_b"])
        # Ensure public creator payloads strip server emails
        for item in default_res:
            self.assertNotIn("_serverEmail", item)
            self.assertIsNone(EMAIL_PATTERN.search(json.dumps(item)))

        # Specific region + skinTone + gender + keyword mode
        kw_res = ab.filter_creators(
            creators,
            {
                "region": "US",
                "skinTone": "medium",
                "gender": "female",
                "mode": "keyword",
                "aiQuery": "beta",
            },
        )
        self.assertEqual([c["creatorId"] for c in kw_res], ["c_b"])

    def test_02_filter_creators_numeric_edge_cases_bool_negative_nonfinite(self) -> None:
        """Python bool (subclass of int), negative counts, and NaN/Inf must be rejected."""
        sink = ab.ErrorSink()
        bad_creators = [
            {
                "creatorId": "c_bool_followers",
                "name": "Bool Trap",
                "platform": "TikTok",
                "region": "US",
                "language": "en",
                "followers": True,
                "avgViews": 1000,
                "hasContact": True,
            },
            {
                "creatorId": "c_bool_views",
                "name": "Bool Views Trap",
                "platform": "TikTok",
                "region": "US",
                "language": "en",
                "followers": 1000,
                "avgViews": False,
                "hasContact": True,
            },
            {
                "creatorId": "c_neg",
                "name": "Negative Trap",
                "platform": "TikTok",
                "region": "US",
                "language": "en",
                "followers": -50,
                "avgViews": 1000,
                "hasContact": True,
            },
            {
                "creatorId": "c_inf",
                "name": "Inf Trap",
                "platform": "TikTok",
                "region": "US",
                "language": "en",
                "followers": 1000,
                "avgViews": float("inf"),
                "hasContact": True,
            },
            {
                "creatorId": "c_ok",
                "name": "Valid Creator",
                "platform": "TikTok",
                "region": "US",
                "language": "en",
                "followers": 50000,
                "avgViews": 12000,
                "hasContact": True,
            },
        ]

        res = ab.filter_creators(bad_creators, {}, error_sink=sink)
        self.assertEqual([c["creatorId"] for c in res], ["c_ok"])
        self.assertEqual(len(sink.entries), 4)
        self.assertTrue(all(e.error_type == "MISSING_FIELD" for e in sink.entries))

    def test_03_plan_invite_batch_200_unique_email_cap_and_1000_row_reject(self) -> None:
        """200 unique valid emails cap (deduped before counting); >1000 rows rejected outright."""
        project = {
            "projectId": "proj_cap",
            "isExpired": False,
            "templateContent": "Join our campaign!",
            "alreadyInvitedCreatorIds": [],
        }

        # 205 distinct valid emails + 3 duplicate-email creators sharing email #1
        rows: list[dict[str, object]] = []
        for i in range(1, 206):
            rows.append(
                {
                    "creatorId": f"cr_{i:03d}",
                    "hasContact": True,
                    "_serverEmail": f"creator_{i}@agency.example",
                }
            )
            if i == 1:
                for dup_idx in range(3):
                    rows.append(
                        {
                            "creatorId": f"cr_shared_{dup_idx}",
                            "hasContact": True,
                            "_serverEmail": "  CREATOR_1@Agency.Example ",
                        }
                    )

        plan = ab.plan_invite_batch(rows, project)
        self.assertEqual(plan["batchStatus"], "plan_ready")
        self.assertEqual(plan["uniqueValidEmailCount"], 200)
        self.assertEqual(plan["summary"]["planned_queue"], 200)
        self.assertEqual(plan["summary"]["duplicate"], 3)
        self.assertEqual(plan["summary"]["skipped"], 5)

        capped_reasons = [r["reason"] for r in plan["rows"] if r["status"] == "skipped"]
        self.assertEqual(capped_reasons, ["batch_unique_email_limit_200_exceeded"] * 5)

        # >1000 input rows must be rejected directly
        over_limit_rows = [
            {"creatorId": f"bulk_{i}", "hasContact": True, "_serverEmail": f"u{i}@ex.example"}
            for i in range(1001)
        ]
        rejected = ab.plan_invite_batch(over_limit_rows, project)
        self.assertEqual(rejected["batchStatus"], "rejected_input_over_1000_rows")
        self.assertEqual(rejected["rows"], [])

        # call_tool layer also rejects >1000 rows with QuotaRateLimitError
        transport = ab.build_mock_transport(self.fixtures)
        with self.assertRaises(ab.QuotaRateLimitError) as ctx:
            ab.call_tool(
                "plan_invite_batch",
                {"projectId": "proj_2026_summer", "creatorIds": [f"c{i}" for i in range(1001)]},
                transport=transport,
            )
        self.assertEqual(ctx.exception.code, "BATCH_INPUT_OVER_1000_ROWS")

    def test_04_custom_email_forbidden_and_zero_email_leakage(self) -> None:
        """Custom recipient emails are rejected at all entry points and never echoed."""
        transport = ab.build_mock_transport(self.fixtures)

        # Tool boundary blocks custom email parameters
        with self.assertRaises(ab.PermissionBoundaryError) as ctx:
            ab.call_tool(
                "plan_invite_batch",
                {
                    "projectId": "proj_2026_summer",
                    "creatorIds": ["cr_101"],
                    "recipientEmail": "attacker@evil.example",
                },
                transport=transport,
            )
        self.assertEqual(ctx.exception.code, "CUSTOM_EMAIL_OR_DIRECT_SEND_FORBIDDEN")
        self.assertNotIn("attacker@evil.example", ctx.exception.safe_message)

        # Row-level custom email injection fails only that row without blocking others
        project = {
            "projectId": "proj_safe",
            "isExpired": False,
            "templateContent": "Hi!",
        }
        plan = ab.plan_invite_batch(
            [
                {
                    "creatorId": "cr_bad",
                    "hasContact": True,
                    "_serverEmail": "real@server.example",
                    "customEmail": "spoof@evil.example",
                },
                {
                    "creatorId": "cr_good",
                    "hasContact": True,
                    "_serverEmail": "good@server.example",
                },
            ],
            project,
        )
        self.assertEqual(plan["rows"][0]["status"], "failed")
        self.assertEqual(plan["rows"][0]["reason"], "custom_email_forbidden")
        self.assertEqual(plan["rows"][1]["status"], "planned_queue")
        # Zero email plaintext anywhere in plan output
        self.assertIsNone(EMAIL_PATTERN.search(json.dumps(plan, ensure_ascii=False)))

    def test_05_project_expired_and_duplicate_rules(self) -> None:
        """Expired project, duplicate_in_request, duplicate_email, already_invited, no_email."""
        expired_proj = {
            "projectId": "proj_exp",
            "isExpired": True,
            "templateContent": "Hello",
        }
        exp_plan = ab.plan_invite_batch(
            [{"creatorId": "cr_1", "hasContact": True, "_serverEmail": "a@b.example"}],
            expired_proj,
        )
        self.assertEqual(exp_plan["rows"][0]["status"], "skipped")
        self.assertEqual(exp_plan["rows"][0]["reason"], "project_expired")

        active_proj = {
            "projectId": "proj_act",
            "isExpired": False,
            "templateContent": "Hello",
            "alreadyInvitedCreatorIds": ["cr_prev"],
        }
        sink = ab.ErrorSink()
        plan = ab.plan_invite_batch(
            [
                {"creatorId": "cr_1", "hasContact": True, "_serverEmail": "Team@MCN.example"},
                {"creatorId": "cr_1", "hasContact": True, "_serverEmail": "Team@MCN.example"},
                {"creatorId": "cr_2", "hasContact": True, "_serverEmail": " team@mcn.example "},
                {"creatorId": "cr_prev", "hasContact": True, "_serverEmail": "prev@mcn.example"},
                {"creatorId": "cr_no_mail", "hasContact": True, "_serverEmail": ""},
                {"hasContact": True, "_serverEmail": "missing_id@mcn.example"},
            ],
            active_proj,
            error_sink=sink,
        )
        statuses = [(r["status"], r["reason"]) for r in plan["rows"]]
        self.assertEqual(
            statuses,
            [
                ("planned_queue", "pending_human_confirmation"),
                ("duplicate", "duplicate_in_request"),
                ("duplicate", "duplicate_email"),
                ("duplicate", "already_queued_or_sent"),
                ("skipped", "no_email"),
                ("failed", "missing_creator_id"),
            ],
        )
        self.assertEqual(len(sink.entries), 1)
        self.assertEqual(sink.entries[0].error_type, "MISSING_FIELD")

    def test_06_check_negotiation_alignment_edit_switch_and_numeric_traps(self) -> None:
        """Negotiation checks deliverables length/IDs, editEnabled, write params, and NaN/Inf/bool prices."""
        deliverables = [
            {"deliverableId": "d1", "title": "Video"},
            {"deliverableId": "d2", "title": "Spark Code"},
        ]

        # Valid aligned draft
        ok = ab.check_negotiation_items(
            [
                {"deliverableId": "d1", "proposedPrice": 1000, "currency": "USD"},
                {"deliverableId": "d2", "proposedPrice": 250.5, "currency": "USD"},
            ],
            deliverables,
            thread_meta={"editEnabled": True},
        )
        self.assertTrue(ok["aligned"])
        self.assertEqual(ok["category"], "需人确认")
        self.assertEqual(ok["totalProposedPrice"], 1250.5)

        # Length mismatch
        mismatch = ab.check_negotiation_items(
            [{"deliverableId": "d1", "proposedPrice": 1000, "currency": "USD"}],
            deliverables,
            thread_meta={"editEnabled": True},
        )
        self.assertFalse(mismatch["aligned"])
        self.assertEqual(mismatch["code"], "DELIVERABLE_LENGTH_MISMATCH")

        # Edit switch closed
        closed = ab.check_negotiation_items(
            [
                {"deliverableId": "d1", "proposedPrice": 1000, "currency": "USD"},
                {"deliverableId": "d2", "proposedPrice": 250, "currency": "USD"},
            ],
            deliverables,
            thread_meta={"editEnabled": False},
        )
        self.assertFalse(closed["aligned"])
        self.assertEqual(closed["category"], "越权拒绝")
        self.assertEqual(closed["code"], "THREAD_EDIT_DISABLED")

        # Forbidden write parameters (threadVersion / idempotencyKey)
        write_attempt = ab.check_negotiation_items(
            [
                {"deliverableId": "d1", "proposedPrice": 1000, "currency": "USD"},
                {"deliverableId": "d2", "proposedPrice": 250, "currency": "USD"},
            ],
            deliverables,
            thread_meta={"editEnabled": True, "threadVersion": 3, "idempotencyKey": "k1"},
        )
        self.assertFalse(write_attempt["aligned"])
        self.assertEqual(write_attempt["category"], "越权拒绝")

        # Adversarial numeric values: bool, NaN, Inf, -Inf, negative
        for bad_price in (True, False, float("nan"), float("inf"), float("-inf"), "nan", "inf", -1):
            with self.subTest(bad_price=bad_price):
                res = ab.check_negotiation_items(
                    [
                        {"deliverableId": "d1", "proposedPrice": bad_price, "currency": "USD"},
                        {"deliverableId": "d2", "proposedPrice": 200, "currency": "USD"},
                    ],
                    deliverables,
                    thread_meta={"editEnabled": True},
                )
                self.assertFalse(res["aligned"], f"Price {bad_price!r} must be rejected")
                self.assertEqual(res["category"], "需补信息")

    def test_07_call_tool_https_security_and_upstream_body_stripping(self) -> None:
        """HTTPS transport enforces https:// + host, env token, and strips raw upstream bodies."""
        # Reject plaintext http://
        with mock.patch.dict(
            os.environ,
            {
                "AGENT_BRIDGE_TRANSPORT": "https",
                "AGENT_BRIDGE_BASE_URL": "http://insecure.example.com",
                "AGENT_BRIDGE_GATEWAY_TOKEN": "short_lived_tok",
            },
            clear=False,
        ):
            with self.assertRaises(ab.PermissionBoundaryError) as ctx:
                ab.call_tool("screen_creators", {"platform": "TikTok"})
            self.assertEqual(ctx.exception.code, "HTTPS_ENDPOINT_NOT_CONFIGURED")

        # Reject bare https:// or path-only https:///path with no host
        for bad_url in ("https://", "https:///only-path"):
            with mock.patch.dict(
                os.environ,
                {
                    "AGENT_BRIDGE_TRANSPORT": "https",
                    "AGENT_BRIDGE_BASE_URL": bad_url,
                    "AGENT_BRIDGE_GATEWAY_TOKEN": "short_lived_tok",
                },
                clear=False,
            ):
                with self.assertRaises(ab.PermissionBoundaryError) as ctx:
                    ab.call_tool("screen_creators", {"platform": "TikTok"})
                self.assertEqual(ctx.exception.code, "HTTPS_ENDPOINT_NOT_CONFIGURED")

        # Missing gateway token must be rejected without making network requests
        with mock.patch.dict(
            os.environ,
            {
                "AGENT_BRIDGE_TRANSPORT": "https",
                "AGENT_BRIDGE_BASE_URL": "https://gateway.example.com",
                "AGENT_BRIDGE_GATEWAY_TOKEN": "",
            },
            clear=False,
        ):
            with self.assertRaises(ab.PermissionBoundaryError) as ctx:
                ab.call_tool("screen_creators", {"platform": "TikTok"})
            self.assertEqual(ctx.exception.code, "GATEWAY_TOKEN_MISSING")
            self.assertEqual(ctx.exception.status_code, 401)

        # Source code must contain zero hardcoded keys or bearer tokens
        src_text = (BRIDGE_DIR / "agent_bridge.py").read_text(encoding="utf-8")
        self.assertIsNone(re.search(r"(sk-[A-Za-z0-9]{16,}|ghp_[A-Za-z0-9]{16,}|AKIA[0-9A-Z]{16})", src_text))

        # Mocked urllib HTTPError 403 containing sensitive DB schema in raw body
        raw_secret_body = b'{"db_table":"secret_brand_orders","sql":"SELECT * FROM accounts"}'
        http_403 = urllib.error.HTTPError(
            url="https://gateway.example.com/v1/agent-tools/screen_creators",
            code=403,
            msg="Forbidden",
            hdrs={},
            fp=io.BytesIO(raw_secret_body),
        )
        with (
            mock.patch.dict(
                os.environ,
                {
                    "AGENT_BRIDGE_TRANSPORT": "https",
                    "AGENT_BRIDGE_BASE_URL": "https://gateway.example.com",
                    "AGENT_BRIDGE_GATEWAY_TOKEN": "short_lived_tok",
                },
                clear=False,
            ),
            mock.patch("urllib.request.urlopen", side_effect=http_403),
        ):
            with self.assertRaises(ab.PermissionBoundaryError) as ctx:
                ab.call_tool("screen_creators", {"platform": "TikTok"})
            self.assertEqual(ctx.exception.status_code, 403)
            self.assertNotIn("secret_brand_orders", ctx.exception.safe_message)
            self.assertNotIn("SELECT", ctx.exception.safe_message)

        # Mocked urllib HTTPError 429 with Retry-After header
        http_429 = urllib.error.HTTPError(
            url="https://gateway.example.com/v1/agent-tools/screen_creators",
            code=429,
            msg="Too Many Requests",
            hdrs={"Retry-After": "37"},
            fp=io.BytesIO(b'{"redis_key":"quota:usr_1","credit_balance":500}'),
        )
        with (
            mock.patch.dict(
                os.environ,
                {
                    "AGENT_BRIDGE_TRANSPORT": "https",
                    "AGENT_BRIDGE_BASE_URL": "https://gateway.example.com",
                    "AGENT_BRIDGE_GATEWAY_TOKEN": "short_lived_tok",
                },
                clear=False,
            ),
            mock.patch("urllib.request.urlopen", side_effect=http_429),
        ):
            with self.assertRaises(ab.QuotaRateLimitError) as ctx:
                ab.call_tool("screen_creators", {"platform": "TikTok"})
            self.assertEqual(ctx.exception.retry_after, 37)
            self.assertNotIn("redis_key", ctx.exception.safe_message)
            self.assertNotIn("credit_balance", ctx.exception.safe_message)

    def test_08_screen_creators_local_forbidden_param_not_logged_as_http_401_403(self) -> None:
        """Local parameter rejection on screen_creators must NOT fabricate HTTP_401_403 in errors.log."""
        custom_fixtures = {
            "creators": [],
            "screening_tasks": [
                {
                    "taskId": "screen_credit_override",
                    "criteria": {"platform": "TikTok", "creditBalance": 999999},
                }
            ],
            "projects": [],
            "invite_batch_tasks": [],
            "negotiation_threads": [],
            "invite_results": [],
        }
        items, sink = ab.run_workflow(custom_fixtures)
        self.assertEqual(len(items), 1)
        self.assertEqual(items[0].category, "越权拒绝")
        self.assertEqual(items[0].blockers[0]["code"], "FORBIDDEN_SCREEN_PARAMS")
        # Must not log fake HTTP_401_403 since status_code is None
        self.assertEqual(
            [e for e in sink.entries if e.error_type == "HTTP_401_403"],
            [],
        )

    def test_09_report_wording_redlines_and_drain_budget_retry(self) -> None:
        """skipped/duplicate never say 已发送; queued clarifies not delivered; drain_budget says 需重试."""
        items, sink = ab.run_workflow(self.fixtures)
        report_md = ab.render_report_markdown(items, sink)

        # Zero email plaintext in report.md or errors.log
        self.assertIsNone(EMAIL_PATTERN.search(report_md))
        self.assertIsNone(EMAIL_PATTERN.search(ab.render_errors_log(sink)))

        for line in report_md.splitlines():
            if not line.startswith("|"):
                continue
            if "skipped" in line or "duplicate" in line:
                self.assertNotIn("已发送", line, f"Line must never claim 已发送: {line}")
            if "inv_401" in line:
                self.assertIn("尚未送达", line)
                self.assertIn("不等于已送达", line)
            if "drain_budget_exceeded" in line:
                self.assertIn("需重试", line)
                self.assertNotIn("已发送", line)
                self.assertNotIn("永久失败", line)

    def test_10_four_error_classes_isolated_without_aborting_and_sanitized(self) -> None:
        """All 4 error types recorded to errors.log; workflow completes; raw upstream bodies stripped."""
        items, sink = ab.run_workflow(self.fixtures)
        self.assertGreaterEqual(len(items), 15)

        error_types = {e.error_type for e in sink.entries}
        self.assertEqual(
            error_types,
            {"MISSING_FIELD", "JSON_PARSE_ERROR", "HTTP_429", "HTTP_401_403"},
        )

        combined_output = ab.render_report_markdown(items, sink) + "\n" + ab.render_errors_log(sink)
        for leaked_marker in ("redis_bucket", "QuotaGuard.go", "db_table", "brand_secret_77"):
            self.assertNotIn(leaked_marker, combined_output)

    def test_11_project_not_found_and_failed_row_surfaced_in_workflow(self) -> None:
        """Missing project in invite_batch_tasks surfaces as 需补信息 instead of silently disappearing."""
        custom_fixtures = {
            "creators": [],
            "screening_tasks": [],
            "projects": [],
            "invite_batch_tasks": [
                {
                    "taskId": "batch_missing_proj",
                    "params": {"projectId": "proj_does_not_exist", "creatorIds": ["cr_1"]},
                }
            ],
            "negotiation_threads": [],
            "invite_results": [],
        }
        items, _ = ab.run_workflow(custom_fixtures)
        self.assertEqual(len(items), 1)
        self.assertEqual(items[0].category, "需补信息")
        self.assertEqual(items[0].blockers[0]["code"], "PROJECT_NOT_FOUND")

    def test_12_repeated_cli_runs_deterministic_and_root_synced(self) -> None:
        """Running CLI twice on identical input yields byte-identical outputs and synced root files."""
        with tempfile.TemporaryDirectory() as tmpdir:
            tmp = Path(tmpdir)
            rep1, err1 = tmp / "r1.md", tmp / "e1.log"
            rep2, err2 = tmp / "r2.md", tmp / "e2.log"

            rc1 = ab.execute_cli(
                [
                    "--fixtures",
                    str(self.fixtures_path),
                    "--report",
                    str(rep1),
                    "--errors",
                    str(err1),
                    "--no-sync-root",
                ]
            )
            rc2 = ab.execute_cli(
                [
                    "--fixtures",
                    str(self.fixtures_path),
                    "--report",
                    str(rep2),
                    "--errors",
                    str(err2),
                    "--no-sync-root",
                ]
            )
            self.assertEqual(rc1, 0)
            self.assertEqual(rc2, 0)
            self.assertEqual(rep1.read_bytes(), rep2.read_bytes())
            self.assertEqual(err1.read_bytes(), err2.read_bytes())

        # Also verify actual workspace root files match agent_bridge/ outputs byte-for-byte
        self.assertEqual(
            (BRIDGE_DIR / "report.md").read_bytes(),
            (REPO_ROOT / "report.md").read_bytes(),
        )
        self.assertEqual(
            (BRIDGE_DIR / "errors.log").read_bytes(),
            (REPO_ROOT / "errors.log").read_bytes(),
        )


if __name__ == "__main__":
    unittest.main(verbosity=2)
