"""Offline CLI regressions; run with python -m unittest discover -s tests."""

import asyncio
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch

from typer.testing import CliRunner

from jiracli.cli import cli
from jiracli.db import Database
from jiracli.models import IssueDetail, IssueSummary


class CachedCliTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = Path(self.tmp.name) / "cache.db"
        self.raw = {"key": "TEST-1", "id": "1", "fields": {
            "summary": "A cached ticket", "updated": "2026-10-22T12:00:00Z",
            "project": {"key": "TEST"}, "status": {"name": "Open"},
            "description": "Full description", "comment": {"comments": []},
        }}
        self.runner = CliRunner()
        patcher = patch("jiracli.cli.db_file", return_value=self.path)
        patcher.start()
        self.addCleanup(patcher.stop)

    async def seed(self, detail=True):
        db = await Database.connect(self.path)
        try:
            await db.upsert_issue(IssueSummary.from_api(self.raw), "https://jira/browse/TEST-1")
            await db.mark_read("TEST-1")
            if detail:
                await db.save_raw("TEST-1", self.raw)
        finally:
            await db.close()

    def test_offline_show_and_filters_preserve_read_state(self):
        asyncio.run(self.seed())
        with patch("jiracli.cli.get_token", side_effect=AssertionError("offline")), \
                patch("jiracli.cli.JiraClient", side_effect=AssertionError("offline")):
            result = self.runner.invoke(cli, ["show", "test-1", "--json"])
            self.assertEqual(result.exit_code, 0, result.output)
            ticket = json.loads(result.output)
            self.assertFalse(ticket["unread"])
            self.assertFalse(ticket["detail_stale"])
            self.assertEqual(ticket["detail"]["fields"]["description"], "Full description")
            result = self.runner.invoke(cli, ["list", "--project", "test", "--search", "cached", "--json"])
            self.assertEqual(len(json.loads(result.output)["issues"]), 1)
            result = self.runner.invoke(cli, ["list", "--unread", "--json"])
            self.assertEqual(json.loads(result.output)["issues"], [])

    def test_missing_and_summary_only(self):
        result = self.runner.invoke(cli, ["show", "TEST-1", "--json"])
        self.assertEqual(result.exit_code, 1)
        self.assertIn("not cached", result.output)
        asyncio.run(self.seed(detail=False))
        result = self.runner.invoke(cli, ["show", "TEST-1", "--json"])
        self.assertIsNone(json.loads(result.output)["detail"])

    def test_summary_refresh_identifies_stale_detail(self):
        asyncio.run(self.seed())

        async def update():
            db = await Database.connect(self.path)
            try:
                summary = IssueSummary.from_api(self.raw)
                summary.updated = "2026-10-23T12:00:00Z"
                await db.upsert_issue(summary, "https://jira/browse/TEST-1")
                await db.commit()
            finally:
                await db.close()

        asyncio.run(update())
        ticket = json.loads(self.runner.invoke(cli, ["show", "TEST-1", "--json"]).output)
        self.assertTrue(ticket["detail_stale"])
        self.assertTrue(ticket["unread"])

    def test_refresh_preserves_existing_watch_and_read_state(self):
        asyncio.run(self.seed())

        async def refresh():
            db = await Database.connect(self.path)
            try:
                await db.upsert_issue(
                    IssueSummary.from_api(self.raw), "https://jira/browse/TEST-1",
                    watching=False,
                )
                await db.save_raw("TEST-1", self.raw)
                return await db.cached_issue("TEST-1")
            finally:
                await db.close()

        ticket = asyncio.run(refresh())
        self.assertTrue(ticket["watching"])
        self.assertFalse(ticket["unread"])

    def test_refresh_without_credentials_fails_without_losing_cache(self):
        asyncio.run(self.seed())
        with patch("jiracli.cli.get_token", return_value=None):
            result = self.runner.invoke(cli, ["show", "TEST-1", "--refresh", "--json"])
        self.assertEqual(result.exit_code, 1)
        self.assertIn("No token", result.output)
        result = self.runner.invoke(cli, ["show", "TEST-1", "--json"])
        self.assertEqual(result.exit_code, 0)
        self.assertFalse(json.loads(result.output)["unread"])

    def test_explicit_refresh_caches_without_adding_watch(self):
        client = AsyncMock()
        client.get_issue.return_value = (IssueDetail.from_api(self.raw), self.raw)
        client.browse_url = lambda key: f"https://jira/browse/{key}"
        with patch("jiracli.cli.get_token", return_value="test-token"), \
                patch("jiracli.cli.load_settings"), \
                patch("jiracli.cli.JiraClient") as factory:
            factory.return_value.__aenter__.return_value = client
            result = self.runner.invoke(cli, ["show", "TEST-1", "--refresh", "--json"])
        self.assertEqual(result.exit_code, 0, result.output)
        self.assertFalse(json.loads(result.output)["watching"])
        result = self.runner.invoke(cli, ["show", "TEST-1", "--json"])
        self.assertEqual(result.exit_code, 0)
        result = self.runner.invoke(cli, ["list", "--json"])
        self.assertEqual(json.loads(result.output)["issues"], [])

    def test_json_errors_have_stable_codes(self):
        cases = [(["show", "bad key", "--json"], "invalid_key"),
                 (["show", "TEST-1", "--all-comments", "--json"], "invalid_options"),
                 (["show", "TEST-1", "--json"], "not_cached"),
                 (["search", "--jql", " ", "--json"], "invalid_query"),
                 (["search", "--jql", "project = TEST", "--json"], "missing_credentials"),
                 (["sync", "--json"], "missing_credentials")]
        with patch("jiracli.cli.get_token", return_value=None):
            for args, code in cases:
                with self.subTest(args=args):
                    result = self.runner.invoke(cli, args)
                    self.assertEqual(result.exit_code, 1, result.output)
                    payload = json.loads(result.stdout)
                    self.assertFalse(payload["ok"])
                    self.assertEqual(payload["error"]["code"], code)
                    self.assertEqual(result.stderr, "")
        result = self.runner.invoke(cli, ["search", "--jql", "x", "--limit", "0", "--json"])
        self.assertEqual(result.exit_code, 2)
        self.assertEqual(result.stdout, "")

    def test_search_never_opens_database(self):
        client = AsyncMock()
        client.search.return_value = {"issues": [], "total": 0, "returned": 0,
                                      "complete": True, "next_start_at": None}
        with patch("jiracli.cli.get_token", return_value="test-token"), \
                patch("jiracli.cli.JiraClient") as factory, \
                patch("jiracli.cli.Database.connect", side_effect=AssertionError("no cache")):
            factory.return_value.__aenter__.return_value = client
            result = self.runner.invoke(cli, ["search", "--jql", "project = TEST", "--limit", "3", "--json"])
        self.assertEqual(result.exit_code, 0, result.output)
        payload = json.loads(result.stdout)
        self.assertEqual(payload["source"], "jira")
        self.assertIsNotNone(payload["fetched_at"])
        client.search.assert_awaited_once_with("project = TEST", limit=3, start_at=0)

    def test_all_comments_cached_and_failed_fetch_preserves_old_detail(self):
        from jiracli.jira_client import JiraError

        asyncio.run(self.seed())
        client = AsyncMock()
        raw = {**self.raw, "fields": {**self.raw["fields"], "comment": {
            "comments": [{"body": "A"}, {"body": "B"}], "total": 2, "startAt": 0,
        }}}
        client.get_issue.return_value = (IssueDetail.from_api(raw), raw)
        client.browse_url = lambda key: f"https://jira/browse/{key}"
        with patch("jiracli.cli.get_token", return_value="test-token"), \
                patch("jiracli.cli.JiraClient") as factory:
            factory.return_value.__aenter__.return_value = client
            result = self.runner.invoke(cli, ["show", "TEST-1", "--refresh", "--all-comments", "--json"])
            self.assertEqual(result.exit_code, 0, result.output)
            client.get_issue.assert_awaited_once_with("TEST-1", all_comments=True)
            payload = json.loads(result.stdout)
            self.assertTrue(payload["comments_complete"])
            self.assertFalse(payload["unread"])
            self.assertTrue(payload["watching"])
            client.get_issue.side_effect = JiraError("Interrupted pagination", "pagination_error")
            failed = self.runner.invoke(cli, ["show", "TEST-1", "--refresh", "--all-comments", "--json"])
            self.assertEqual(failed.exit_code, 1)
        cached = json.loads(self.runner.invoke(cli, ["show", "TEST-1", "--json"]).stdout)
        self.assertEqual(cached["detail"], raw)
        self.assertEqual(cached["source"], "cache")
        self.assertTrue(cached["comments_complete"])

    def test_unknown_and_partial_comments_are_not_claimed_complete(self):
        asyncio.run(self.seed())
        result = json.loads(self.runner.invoke(cli, ["show", "TEST-1", "--json"]).stdout)
        self.assertIsNone(result["comments_complete"])
        self.raw["fields"]["comment"] = {"comments": [{"body": "Only one"}], "total": 3}
        asyncio.run(self.seed())
        result = json.loads(self.runner.invoke(cli, ["show", "TEST-1", "--json"]).stdout)
        self.assertFalse(result["comments_complete"])
        self.assertEqual(result["comments_returned"], 1)
        self.assertEqual(result["comments_total"], 3)
