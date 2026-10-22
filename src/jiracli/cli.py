"""Command-line entry point for jiracli."""

from __future__ import annotations

import asyncio
import json
import re
from dataclasses import asdict
from typing import Annotated

import typer

from jiracli import app as tui
from jiracli.config import (
    DEFAULT_URL,
    get_token,
    load_settings,
    save_settings,
    save_token,
)
from jiracli.db import Database
from jiracli.jira_client import JiraClient, JiraError
from jiracli.models import IssueDetail
from jiracli.paths import config_file, db_file
from jiracli.sync import sync_watched

cli = typer.Typer(
    help="Terminal dashboard for your watched CERN Jira issues.",
    no_args_is_help=False,
    add_completion=False,
)


@cli.command()
def configure(
    url: Annotated[
        str,
        typer.Option(help="Base URL of the Jira instance."),
    ] = DEFAULT_URL,
    poll_seconds: Annotated[
        int,
        typer.Option(help="Background poll interval (seconds)."),
    ] = 60,
    notifications: Annotated[
        bool,
        typer.Option(help="Desktop notifications on new activity."),
    ] = True,
) -> None:
    """Store the Jira URL/interval and a Personal Access Token, then verify."""
    url = typer.prompt("Jira URL", default=url)
    token = typer.prompt("Personal Access Token", hide_input=True)
    poll_seconds = typer.prompt("Poll interval (seconds)", default=poll_seconds, type=int)
    notifications = typer.confirm("Desktop notifications on new activity?", default=notifications)

    save_settings(url, poll_seconds, notifications)
    save_token(token)
    typer.echo(f"Saved config to {config_file()}")

    async def _verify() -> dict:
        async with JiraClient(url, token) as client:
            return await client.myself()

    try:
        me = asyncio.run(_verify())
    except JiraError as e:
        typer.secho(f"Verification failed: {e}", fg=typer.colors.RED, err=True)
        raise typer.Exit(1)
    name = me.get("displayName") or me.get("name") or "unknown"
    typer.secho(f"Authenticated as {name}.", fg=typer.colors.GREEN)


@cli.command()
def sync() -> None:
    """Run a one-off headless sync of watched issues into the local DB."""
    settings = load_settings()
    token = get_token()
    if not token:
        typer.secho(
            "No token. Run `jiracli configure` or set JIRA_PAT.",
            fg=typer.colors.RED,
            err=True,
        )
        raise typer.Exit(1)

    async def _run() -> None:
        db = await Database.connect(db_file())
        try:
            async with JiraClient(settings.url, token) as client:
                result = await sync_watched(client, db)
        finally:
            await db.close()
        typer.echo(
            f"Synced {result.total} watched issues ({result.unread} unread)."
        )

    try:
        asyncio.run(_run())
    except JiraError as e:
        typer.secho(str(e), fg=typer.colors.RED, err=True)
        raise typer.Exit(1)


@cli.command("list")
def list_cached(
    unread: Annotated[bool, typer.Option(help="Only unread tickets.")] = False,
    open_only: Annotated[bool, typer.Option("--open", help="Exclude done tickets.")] = False,
    project: Annotated[str | None, typer.Option(help="Filter by project key.")] = None,
    search: Annotated[str | None, typer.Option(help="Search key and summary.")] = None,
    as_json: Annotated[bool, typer.Option("--json", help="Emit JSON.")] = False,
) -> None:
    """List cached watched tickets offline, newest activity first."""
    async def _run() -> dict:
        db = await Database.connect(db_file())
        try:
            rows = await db.list_issues(hide_read=unread, hide_closed=open_only)
            issues = [asdict(row) for row in rows
                      if (not project or row.project.casefold() == project.casefold())
                      and (not search or search.casefold() in
                           f"{row.key} {row.summary}".casefold())]
            return {"last_sync": await db.get_meta("last_full_sync"), "issues": issues}
        finally:
            await db.close()

    result = asyncio.run(_run())
    if as_json:
        typer.echo(json.dumps(result, ensure_ascii=False, indent=2))
    else:
        typer.echo(f"Last sync: {result['last_sync'] or 'never'}")
        for issue in result["issues"]:
            marker = "*" if issue["unread"] else " "
            typer.echo(f"{marker} {issue['key']}  [{issue['status']}]  {issue['summary']}")
        if not result["issues"]:
            typer.echo("No matching cached tickets. Run `jiracli sync` to populate the cache.")


@cli.command("show")
def show_cached(
    key: Annotated[str, typer.Argument(help="Ticket key, e.g. ATLAS-123.")],
    refresh: Annotated[bool, typer.Option(help="Fetch from Jira and update the cache.")] = False,
    as_json: Annotated[bool, typer.Option("--json", help="Emit JSON including cached detail.")] = False,
) -> None:
    """Show a cached ticket offline; use --refresh to fetch its description/comments."""
    key = key.upper()
    if not re.fullmatch(r"[A-Z][A-Z0-9_]*-[0-9]+", key):
        raise typer.BadParameter("Expected a ticket key such as ATLAS-123.")

    async def _run() -> dict:
        db = await Database.connect(db_file())
        try:
            if refresh:
                token = get_token()
                if not token:
                    raise JiraError("No token. Run `jiracli configure` or set JIRA_PAT.")
                async with JiraClient(load_settings().url, token) as client:
                    detail, raw = await client.get_issue(key)
                    await db.upsert_issue(detail.summary, client.browse_url(key), watching=False)
                    await db.save_raw(detail.summary.key, raw)
            result = await db.cached_issue(key)
            if result is None:
                raise JiraError(f"{key} is not cached. Run `jiracli show {key} --refresh`.")
            return result
        finally:
            await db.close()

    try:
        result = asyncio.run(_run())
    except JiraError as exc:
        typer.echo(str(exc), err=True)
        raise typer.Exit(1)
    if as_json:
        typer.echo(json.dumps(result, ensure_ascii=False, indent=2))
        return
    typer.echo(f"{result['key']}  [{result['status']}]  {result['summary']}")
    typer.echo(f"{result['url']}\nUpdated: {result['updated']}\nCached: {result['last_synced_at']}")
    if result["detail"] is None:
        typer.echo("Description/comments not cached. Use --refresh to fetch them.")
        return
    if result["detail_stale"]:
        typer.echo("Cached detail predates the summary; use --refresh to update it.")
    detail = IssueDetail.from_api(result["detail"])
    typer.echo(f"\n{detail.description}")
    for comment in detail.comments:
        typer.echo(f"\n{comment.author} ({comment.created})\n{comment.body}")


@cli.command()
def run() -> None:
    """Launch the TUI (default command)."""
    settings = load_settings()
    tui.run(settings)


@cli.callback(invoke_without_command=True)
def _default(ctx: typer.Context) -> None:
    """Launch the TUI when no subcommand is given."""
    if ctx.invoked_subcommand is None:
        run()


def main() -> None:
    cli()


if __name__ == "__main__":
    main()
