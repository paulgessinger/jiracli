"""Async Jira Server/Data Center REST client (thin, httpx-based).

Identity checks, paginated JQL searches, issue details, and visible comments. Authenticates with a Personal Access Token via the
``Authorization: Bearer`` header.
"""

from __future__ import annotations

from dataclasses import asdict
from types import TracebackType
from typing import Any

import httpx

from jiracli.models import IssueDetail, IssueSummary

# Light fields fetched for the list view.
LIST_FIELDS = (
    "summary,status,updated,created,assignee,reporter,priority,issuetype,project"
)
# Fields fetched for the detail view.
DETAIL_FIELDS = LIST_FIELDS + ",description,comment"

WATCHED_JQL = "watcher = currentUser() ORDER BY updated DESC"


class JiraError(Exception):
    """Raised for Jira API / network failures with a user-facing message."""

    def __init__(self, message: str, code: str = "jira_error") -> None:
        super().__init__(message)
        self.code = code


class JiraClient:
    def __init__(self, base_url: str, token: str, timeout: float = 30.0) -> None:
        self.base_url = base_url.rstrip("/")
        self._client = httpx.AsyncClient(
            base_url=self.base_url,
            headers={
                "Authorization": f"Bearer {token}",
                "Accept": "application/json",
            },
            timeout=timeout,
        )

    async def __aenter__(self) -> "JiraClient":
        return self

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        await self.aclose()

    async def aclose(self) -> None:
        await self._client.aclose()

    async def _get(self, path: str, **params: Any) -> dict:
        try:
            resp = await self._client.get(path, params=params or None)
        except httpx.HTTPError as e:
            raise JiraError("Network error talking to Jira.", "network_error") from e
        if resp.status_code == 401:
            raise JiraError("Authentication failed (401): token invalid or expired.", "authentication_error")
        if resp.status_code == 403:
            raise JiraError("Access forbidden (403): token lacks permission.", "permission_denied")
        if resp.status_code >= 400:
            raise JiraError(
                f"Jira returned HTTP {resp.status_code} for {path}.",
                "invalid_query" if resp.status_code == 400 else "http_error",
            )
        try:
            data = resp.json()
        except ValueError as exc:
            raise JiraError("Jira returned invalid JSON.", "invalid_response") from exc
        if not isinstance(data, dict):
            raise JiraError("Jira returned a non-object response.", "invalid_response")
        return data

    def browse_url(self, key: str) -> str:
        return f"{self.base_url}/browse/{key}"

    async def myself(self) -> dict:
        """Return the authenticated user (connection/auth check)."""
        return await self._get("/rest/api/2/myself")

    async def _pages(
        self, path: str, item_key: str, *, start_at: int = 0,
        limit: int | None = None, page_size: int = 50, **params: Any,
    ) -> dict:
        """Collect pages, honoring server caps and detecting stalled pagination."""
        if start_at < 0 or page_size < 1 or (limit is not None and limit < 1):
            raise ValueError("Invalid pagination bounds")
        items: list[dict] = []
        offset = start_at
        seen: set[str] = set()
        while True:
            requested = page_size if limit is None else min(page_size, limit - len(items))
            data = await self._get(path, startAt=offset, maxResults=requested, **params)
            batch = data.get(item_key)
            total = data.get("total")
            if (not isinstance(batch, list) or not isinstance(total, int)
                    or total < 0 or data.get("startAt", offset) != offset
                    or any(not isinstance(item, dict) for item in batch)):
                raise JiraError("Invalid pagination response from Jira.", "invalid_response")
            batch = batch[:requested]
            identities = [str(item.get("id") or item.get("key") or "") for item in batch]
            if (any(identity and identity in seen for identity in identities)
                    or len([identity for identity in identities if identity])
                    != len({identity for identity in identities if identity})):
                raise JiraError("Jira repeated a page; retry the query.", "pagination_error")
            seen.update(identity for identity in identities if identity)
            items.extend(batch)
            offset += len(batch)
            if offset >= total:
                break
            if not batch:
                raise JiraError("Jira pagination stopped before its reported total.", "pagination_error")
            if limit is not None and len(items) >= limit:
                break
        return {
            item_key: items, "start_at": start_at, "returned": len(items),
            "total": total, "next_start_at": offset if offset < total else None,
            "complete": start_at == 0 and offset >= total,
        }

    async def search(
        self, jql: str, *, start_at: int = 0, limit: int = 50,
    ) -> dict:
        """Search live Jira without modifying the local watched cache."""
        result = await self._pages(
            "/rest/api/2/search", "issues", start_at=start_at, limit=limit,
            jql=jql, fields=LIST_FIELDS,
        )
        if any(not isinstance(raw.get("key"), str) or not raw["key"] for raw in result["issues"]):
            raise JiraError("Jira returned an issue without a key.", "invalid_response")
        result["issues"] = [
            {**asdict(IssueSummary.from_api(raw)), "url": self.browse_url(raw["key"])}
            for raw in result["issues"]
        ]
        return result

    async def search_watched(self, page_size: int = 50) -> list[IssueSummary]:
        """Return all watched issues using the shared paginated search mechanism."""
        result = await self._pages(
            "/rest/api/2/search", "issues", page_size=page_size,
            jql=WATCHED_JQL, fields=LIST_FIELDS,
        )
        return [IssueSummary.from_api(raw) for raw in result["issues"]]

    async def get_issue(
        self, key: str, *, all_comments: bool = False,
    ) -> tuple[IssueDetail, dict]:
        """Return detail and raw JSON; optionally fetch every visible comment."""
        raw = await self._get(f"/rest/api/2/issue/{key}", fields=DETAIL_FIELDS)
        if all_comments:
            result = await self._pages(
                f"/rest/api/2/issue/{key}/comment", "comments", orderBy="created",
            )
            raw.setdefault("fields", {})["comment"] = {
                "comments": result["comments"], "startAt": 0,
                "total": result["total"], "maxResults": result["returned"],
            }
        return IssueDetail.from_api(raw), raw
