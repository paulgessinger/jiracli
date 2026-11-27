# Repository Guidelines

## Project Structure & Module Organization

`jiracli` is a Python 3.14+ terminal dashboard for watched issues on CERN’s Jira Server/Data Center instance. Source lives in `src/jiracli/`:

- `cli.py` defines Typer commands; `app.py`, `detail_view.py`, and `screens/` implement the Textual interface.
- `jiracli.tcss` contains interface styles; `theming.py` handles theme selection.
- `jira_client.py` handles HTTP requests, `models.py` parses responses, `sync.py` coordinates refreshes, and `db.py` persists SQLite data and read state.
- `config.py`, `paths.py`, and `notify.py` manage settings, platform directories, and terminal notifications.

Package metadata and dependencies are in `pyproject.toml`; `uv.lock` records resolved dependencies. Offline CLI regression tests live in `tests/`.

## Build, Test, and Development Commands

- `uv sync` — install the locked dependencies into the local environment.
- `uv run jiracli --help` — inspect available commands without launching the interface.
- `uv run jiracli configure` — configure Jira access and verify credentials.
- `uv run jiracli` — launch the dashboard.
- `uv run jiracli sync` — fetch watched issues into the local database.
- `uv build` — build distribution artifacts using `uv_build`.

## Coding Style & Naming Conventions

Follow existing Python style: four-space indentation, double-quoted strings, type annotations, and concise module/function docstrings. Use `snake_case` for modules and functions, `PascalCase` for classes, and `UPPER_CASE` for constants. Keep network and database operations asynchronous and separate from UI rendering. No formatter or linter is currently configured.

## Testing Guidelines

Run `uv run python -m unittest discover -s tests` for the standard-library test suite. No coverage threshold is configured. Verify affected commands and manually exercise changed UI behavior, including filters, detail navigation, and read/unread transitions. Sidebar previews must not mark issues read; background notifications should reflect previously read issues gaining activity. When adding automated tests, place them in `tests/test_<module>.py`, mock Jira responses, use temporary databases, and document the runner command.

## Commit & Pull Request Guidelines

Recent commits use short, informal subjects such as `vim bindings` and `fix markup crash, scroll qol`; no enforced prefix convention is evident. Prefer concise, action-oriented subjects and focused changes. PRs should explain the behavior changed, validation performed, and any configuration or database implications. Link relevant issues and include terminal screenshots for visible UI changes.

## Security & Configuration

Store tokens in the OS keyring (falling back to a `0600` `token` file in the config directory) or supply `JIRA_PAT`; never commit credentials or cached Jira data. Settings and SQLite data belong in platform-specific user directories. Use `JIRACLI_URL` and `JIRACLI_POLL_SECONDS` for environment overrides.
