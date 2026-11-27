"""Offline Jira pagination regressions using mocked HTTP responses."""

import unittest

import httpx

from jiracli.jira_client import JiraClient, JiraError, WATCHED_JQL


def issue(number):
    return {"key": f"TEST-{number}", "id": str(number), "fields": {"summary": "Test"}}


class JiraClientTests(unittest.IsolatedAsyncioTestCase):
    async def client(self, handler):
        client = JiraClient("https://jira.example/jira", "secret")
        await client.aclose()
        client._client = httpx.AsyncClient(
            base_url="https://jira.example/jira", transport=httpx.MockTransport(handler),
        )
        self.addAsyncCleanup(client.aclose)
        return client

    async def test_search_honors_server_caps_and_returns_continuation(self):
        calls = []

        def handler(request):
            calls.append(request)
            start = int(request.url.params["startAt"])
            self.assertEqual(request.url.path, "/jira/rest/api/2/search")
            return httpx.Response(200, json={"startAt": start, "total": 5,
                                           "issues": [issue(start + 1)]})

        client = await self.client(handler)
        result = await client.search("project = TEST", limit=3)
        self.assertEqual([r.url.params["maxResults"] for r in calls], ["3", "2", "1"])
        self.assertEqual(result["next_start_at"], 3)
        self.assertFalse(result["complete"])
        self.assertEqual(result["issues"][0]["url"], "https://jira.example/jira/browse/TEST-1")
        tail = await client.search("project = TEST", start_at=3, limit=3)
        self.assertIsNone(tail["next_start_at"])
        self.assertFalse(tail["complete"])
        self.assertEqual(tail["returned"], 2)

    async def test_empty_and_exhausted_search(self):
        client = await self.client(lambda request: httpx.Response(
            200, json={"total": 0, "issues": []},
        ))
        result = await client.search("project = EMPTY")
        self.assertTrue(result["complete"])
        self.assertEqual(result["returned"], 0)

    async def test_watched_uses_same_pagination(self):
        def handler(request):
            self.assertEqual(request.url.params["jql"], WATCHED_JQL)
            start = int(request.url.params["startAt"])
            return httpx.Response(200, json={"total": 2, "issues": [issue(start + 1)]})
        client = await self.client(handler)
        self.assertEqual(len(await client.search_watched(page_size=1)), 2)

    async def test_stalled_and_repeated_pages_fail(self):
        for batch in ([], [issue(1)]):
            with self.subTest(batch=batch):
                client = await self.client(lambda request: httpx.Response(
                    200, json={"total": 3, "issues": batch},
                ))
                with self.assertRaises(JiraError) as caught:
                    await client.search("project = TEST")
                self.assertEqual(caught.exception.code, "pagination_error")

    async def test_all_comments_fetches_server_capped_pages(self):
        calls = []

        def handler(request):
            calls.append(request.url.path)
            if not request.url.path.endswith("/comment"):
                return httpx.Response(200, json=issue(1))
            start = int(request.url.params["startAt"])
            return httpx.Response(200, json={"startAt": start, "total": 3,
                "comments": [{"id": str(start), "body": f"Comment {start}"}]})
        client = await self.client(handler)
        detail, raw = await client.get_issue("TEST-1", all_comments=True)
        self.assertEqual(len(calls), 4)
        self.assertEqual(len(detail.comments), 3)
        self.assertEqual(raw["fields"]["comment"]["total"], 3)
        self.assertEqual(raw["fields"]["comment"]["startAt"], 0)

    async def test_http_and_invalid_json_errors_do_not_echo_response_secrets(self):
        for status, content, code in (
            (401, b"secret", "authentication_error"),
            (403, b"secret", "permission_denied"),
            (400, b"secret", "invalid_query"),
            (500, b"secret", "http_error"),
            (200, b"secret", "invalid_response"),
        ):
            with self.subTest(status=status):
                client = await self.client(lambda request: httpx.Response(status, content=content))
                with self.assertRaises(JiraError) as caught:
                    await client.search("project = TEST")
                self.assertEqual(caught.exception.code, code)
                self.assertNotIn("secret", str(caught.exception))
