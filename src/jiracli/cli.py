"""Command-line entry point for jiracli."""

from __future__ import annotations

import asyncio
import re
from dataclasses import asdict
from typing import Annotated

import typer

from jiracli import app as tui
from jiracli.config import (
    DEFAULT_URL,
    PAT_ENV_VAR,
    TokenFileError,
    get_token,
    load_settings,
    save_settings,
    save_theme,
    save_token,
)
from jiracli.db import Database
from jiracli.jira_client import JiraClient, JiraError
from jiracli.models import IssueDetail
from jiracli.output import emit, metadata, now, query_errors
from jiracli.paths import config_file, db_file
from jiracli.skillinstall import skills_cli
from jiracli.sync import sync_watched
from jiracli.theming import available_themes, resolve_theme, validate_theme

cli = typer.Typer(
    help="Jira queries, cached tickets, and a terminal dashboard.",
    no_args_is_help=False,
    add_completion=False,
)

cli.add_typer(skills_cli, name="skills")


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
    theme: Annotated[
        str | None,
        typer.Option(
            help="Theme: 'auto' (follow the terminal), 'light', 'dark', or a "
            "Textual theme name. Unchanged if omitted."
        ),
    ] = None,
) -> None:
    """Store the Jira URL/interval and a Personal Access Token, then verify."""
    if theme is not None:
        try:
            theme = validate_theme(theme)
        except ValueError as e:
            typer.secho(str(e), fg=typer.colors.RED, err=True)
            raise typer.Exit(1)

    url = typer.prompt("Jira URL", default=url)
    token = typer.prompt("Personal Access Token", hide_input=True)
    poll_seconds = typer.prompt("Poll interval (seconds)", default=poll_seconds, type=int)
    notifications = typer.confirm("Desktop notifications on new activity?", default=notifications)

    save_settings(url, poll_seconds, notifications, theme)
    typer.echo(f"Saved config to {config_file()}")
    try:
        location = save_token(token)
    except OSError as e:
        typer.secho(
            f"Could not store the token ({e}). Set {PAT_ENV_VAR} instead.",
            fg=typer.colors.YELLOW,
            err=True,
        )
    else:
        typer.echo(f"Saved token to the {location}.")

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


def _token() -> str:
    try:
        token = get_token()
    except TokenFileError as e:
        raise JiraError(str(e), "local_error") from e
    if not token:
        raise JiraError("No token. Run `jiracli configure` or set JIRA_PAT.", "missing_credentials")
    return token


@cli.command()
@query_errors
def sync(
    as_json: Annotated[bool, typer.Option("--json", help="Emit JSON.")] = False,
) -> None:
    """Run a one-off headless sync of watched summaries into the local DB."""
    async def _run() -> dict:
        token = _token()
        db = await Database.connect(db_file())
        try:
            async with JiraClient(load_settings().url, token) as client:
                result = await sync_watched(client, db)
            return {**metadata("jira", await db.get_meta("last_full_sync")),
                    "total": result.total, "unread": result.unread}
        finally:
            await db.close()

    result = asyncio.run(_run())
    if as_json:
        emit(result)
    else:
        typer.echo(f"Synced {result['total']} watched issues ({result['unread']} unread).")


@cli.command()
@query_errors
def search(
    jql: Annotated[str, typer.Option("--jql", help="Jira Query Language expression.")],
    limit: Annotated[int, typer.Option(min=1, max=1000, help="Maximum results to return.")] = 50,
    start_at: Annotated[int, typer.Option(min=0, help="Result offset for the next page.")] = 0,
    as_json: Annotated[bool, typer.Option("--json", help="Emit JSON.")] = False,
) -> None:
    """Search live Jira with JQL; does not modify the watched cache."""
    if not jql.strip():
        raise JiraError("JQL must not be empty.", "invalid_query")

    async def _run() -> dict:
        token = _token()
        async with JiraClient(load_settings().url, token) as client:
            result = await client.search(jql, limit=limit, start_at=start_at)
        return {**metadata("jira", now()), "jql": jql, **result}

    result = asyncio.run(_run())
    if as_json:
        emit(result)
    else:
        for issue in result["issues"]:
            typer.echo(f"{issue['key']}  [{issue['status']}]  {issue['summary']}")
        typer.echo(f"Returned {result['returned']} of {result['total']} matching issues.")
        if result["next_start_at"] is not None:
            typer.echo(f"Continue with --start-at {result['next_start_at']}.")


@cli.command("list")
@query_errors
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
            last_sync = await db.get_meta("last_full_sync")
            return {**metadata("cache", last_sync), "last_sync": last_sync,
                    "issues": issues, "returned": len(issues), "total": len(issues),
                    "complete": True, "next_start_at": None}
        finally:
            await db.close()

    result = asyncio.run(_run())
    if as_json:
        emit(result)
    else:
        typer.echo(f"Last sync: {result['last_sync'] or 'never'}")
        for issue in result["issues"]:
            marker = "*" if issue["unread"] else " "
            typer.echo(f"{marker} {issue['key']}  [{issue['status']}]  {issue['summary']}")
        if not result["issues"]:
            typer.echo("No matching cached tickets. Run `jiracli sync` to populate the cache.")


@cli.command("show")
@query_errors
def show_cached(
    key: Annotated[str, typer.Argument(help="Ticket key, e.g. ATLAS-123.")],
    refresh: Annotated[bool, typer.Option(help="Fetch from Jira and update the cache.")] = False,
    as_json: Annotated[bool, typer.Option("--json", help="Emit JSON including cached detail.")] = False,
    all_comments: Annotated[bool, typer.Option(help="Fetch all visible comments; requires --refresh.")] = False,
) -> None:
    """Show a cached ticket offline; use --refresh to fetch its description/comments."""
    key = key.upper()
    if not re.fullmatch(r"[A-Z][A-Z0-9_]*-[0-9]+", key):
        raise JiraError("Expected a ticket key such as ATLAS-123.", "invalid_key")
    if all_comments and not refresh:
        raise JiraError("--all-comments requires --refresh.", "invalid_options")

    async def _run() -> dict:
        db = await Database.connect(db_file())
        try:
            if refresh:
                token = _token()
                async with JiraClient(load_settings().url, token) as client:
                    if all_comments:
                        detail, raw = await client.get_issue(key, all_comments=True)
                    else:
                        detail, raw = await client.get_issue(key)
                    await db.upsert_issue(detail.summary, client.browse_url(key), watching=False)
                    await db.save_raw(detail.summary.key, raw)
            result = await db.cached_issue(key)
            if result is None:
                raise JiraError(f"{key} is not cached. Run `jiracli show {key} --refresh`.", "not_cached")
            return {**metadata("jira" if refresh else "cache", result["last_synced_at"]), **result}
        finally:
            await db.close()

    result = asyncio.run(_run())
    if as_json:
        emit(result)
        return
    typer.echo(f"{result['key']}  [{result['status']}]  {result['summary']}")
    typer.echo(f"{result['url']}\nUpdated: {result['updated']}\nCached: {result['last_synced_at']}")
    if result["detail"] is None:
        typer.echo("Description/comments not cached. Use --refresh to fetch them.")
        return
    if result["detail_stale"]:
        typer.echo("Cached detail predates the summary; use --refresh to update it.")
    if result["comments_complete"] is not True:
        typer.echo("Comments may be incomplete. Use --refresh --all-comments for all visible comments.")
    detail = IssueDetail.from_api(result["detail"])
    typer.echo(f"\n{detail.description}")
    for comment in detail.comments:
        typer.echo(f"\n{comment.author} ({comment.created})\n{comment.body}")


@cli.command()
def theme(
    name: Annotated[
        str | None,
        typer.Argument(
            help="'auto', 'light', 'dark', or a Textual theme name. "
            "Omit to show the current setting."
        ),
    ] = None,
) -> None:
    """Show or set the TUI theme."""
    if name is None:
        current = load_settings().theme
        typer.echo(f"theme = {current} (resolves to {resolve_theme(current)})")
        typer.echo(f"available: {', '.join(available_themes())}")
        return
    try:
        save_theme(validate_theme(name))
    except ValueError as e:
        typer.secho(str(e), fg=typer.colors.RED, err=True)
        raise typer.Exit(1)
    typer.echo(f"Saved theme to {config_file()}")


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
