"""Shared machine-readable output and errors for headless commands."""

from datetime import datetime, timezone
from functools import wraps
import json
import sqlite3
import tomllib
from collections.abc import Callable
from typing import Any

from keyring.errors import KeyringError
from pydantic import ValidationError
from pydantic_settings import SettingsError

import typer

from jiracli.jira_client import JiraError


def metadata(source: str, fetched_at: str | None = None) -> dict:
    return {
        "schema_version": 1, "ok": True, "source": source,
        "fetched_at": fetched_at,
    }


def now() -> str:
    return datetime.now(timezone.utc).isoformat()


def emit(result: dict) -> None:
    typer.echo(json.dumps(result, ensure_ascii=False, indent=2))


def query_errors(function: Callable[..., Any]) -> Callable[..., Any]:
    """Emit predictable runtime errors, leaving CLI syntax errors to Typer."""
    @wraps(function)
    def wrapped(*args: Any, **kwargs: Any) -> Any:
        try:
            return function(*args, **kwargs)
        except (JiraError, sqlite3.Error, OSError, tomllib.TOMLDecodeError,
                ValidationError, SettingsError, KeyringError) as exc:
            if isinstance(exc, JiraError):
                code, message = exc.code, str(exc)
            else:
                code, message = "local_error", "Unable to access local configuration or cache."
            if kwargs.get("as_json", False):
                emit({"schema_version": 1, "ok": False,
                      "error": {"code": code, "message": message}})
            else:
                typer.echo(message, err=True)
            raise typer.Exit(1) from exc
    return wrapped
