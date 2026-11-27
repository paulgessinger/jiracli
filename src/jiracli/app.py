"""Textual TUI: watched-issue list with background activity polling."""

from __future__ import annotations

import webbrowser

from rich.text import Text
from textual import work
from textual.app import App, ComposeResult, SystemCommand
from textual.binding import Binding
from textual.containers import Horizontal, VerticalScroll
from textual.screen import Screen
from textual.theme import Theme
from textual.widgets import DataTable, Footer, Header, LoadingIndicator, Static

from jiracli.config import Settings, require_token, save_theme
from jiracli.db import Database, IssueRow
from jiracli.detail_view import build_detail_widgets
from jiracli.jira_client import JiraClient, JiraError
from jiracli.notify import emit_to_tty, osc9_sequence, osc_supported
from jiracli.paths import db_file
from jiracli.sync import SyncResult, sync_watched
from jiracli.theming import resolve_theme
from jiracli.timeutil import relative

UNREAD_DOT = "●"


class JiraTUI(App[None]):
    CSS_PATH = "jiracli.tcss"
    TITLE = "jiracli"

    BINDINGS = [
        Binding("enter,l", "open_detail", "Open"),
        Binding("o", "open_browser", "Browser"),
        Binding("space", "toggle_select", "Select"),
        Binding("r", "mark_read", "Mark read"),
        Binding("u", "mark_unread", "Mark unread"),
        Binding("m", "mark_older_read", "Read ≤ here"),
        Binding("f", "toggle_hide_read", "Hide read"),
        Binding("c", "toggle_hide_closed", "Hide closed"),
        Binding("s", "toggle_sidebar", "Sidebar"),
        Binding("R", "refresh_now", "Refresh"),
        Binding("q", "quit", "Quit"),
        # vim-style navigation (hidden from the footer to keep it tidy)
        Binding("j", "cursor_down", "Down", show=False),
        Binding("k", "cursor_up", "Up", show=False),
        Binding("g", "cursor_top", "Top", show=False),
        Binding("G", "cursor_bottom", "Bottom", show=False),
        Binding("ctrl+d", "page_down", "Page down", show=False),
        Binding("ctrl+u", "page_up", "Page up", show=False),
    ]

    def __init__(self, settings: Settings, theme: str | None = None) -> None:
        super().__init__()
        self._settings = settings
        # Resolved at construction so the terminal can be queried before the
        # Textual driver takes over stdin.
        self._initial_theme = theme if theme is not None else resolve_theme(settings.theme)
        self._applied_theme: str = ""
        self._db: Database | None = None
        self._client: JiraClient | None = None
        self._row_keys: list[str] = []
        self._rows: dict[str, IssueRow] = {}
        self._selected: set[str] = set()
        self._hide_read: bool = False
        self._hide_closed: bool = False
        self._sidebar_visible: bool = False
        self._preview_key: str | None = None
        self._last_sync: str | None = None
        self._did_initial_sync: bool = False

    def compose(self) -> ComposeResult:
        yield Header(show_clock=True)
        with Horizontal(id="main"):
            yield DataTable(id="issues", cursor_type="row", zebra_stripes=True)
            yield VerticalScroll(id="sidebar")
        yield Footer()

    async def on_mount(self) -> None:
        self._apply_theme()

        table = self.query_one("#issues", DataTable)
        table.add_column("", key="unread", width=2)
        table.add_column("Key", key="key", width=14)
        table.add_column("Type", key="type", width=10)
        table.add_column("Status", key="status", width=14)
        table.add_column("Updated", key="updated", width=10)
        table.add_column("Summary", key="summary")

        self._db = await Database.connect(db_file())
        self._hide_read = await self._db.get_meta("hide_read") == "1"
        self._hide_closed = await self._db.get_meta("hide_closed") == "1"
        self._sidebar_visible = await self._db.get_meta("sidebar") == "1"
        self.query_one("#sidebar").set_class(self._sidebar_visible, "visible")

        try:
            token = require_token()
        except RuntimeError as e:
            self.sub_title = "no token — run `jiracli configure`"
            self.notify(str(e), severity="error", timeout=10, markup=False)
            await self.refresh_table()
            return

        self._client = JiraClient(self._settings.url, token)
        await self.refresh_table()
        self._update_preview()
        self.run_sync()
        self.set_interval(self._settings.poll_seconds, self.run_sync)
        # Keep the "synced Xs ago" label live between syncs.
        self.set_interval(1.0, self._update_subtitle)

    async def on_unmount(self) -> None:
        if self._client is not None:
            await self._client.aclose()
        if self._db is not None:
            await self._db.close()

    # --- theme ------------------------------------------------------------

    def _apply_theme(self) -> None:
        """Apply the resolved theme and persist any later change by the user."""
        if self.get_theme(self._initial_theme) is None:
            self.notify(
                f"Unknown theme {self._initial_theme!r}; using {self.theme}.",
                severity="warning",
                timeout=6,
                markup=False,
            )
        else:
            self.theme = self._initial_theme
        self._applied_theme = self.theme
        self.theme_changed_signal.subscribe(self, self._on_theme_changed)

    def _on_theme_changed(self, theme: Theme) -> None:
        # Fires for our own initial assignment too; only save real changes.
        if theme.name == self._applied_theme:
            return
        self._applied_theme = theme.name
        try:
            save_theme(theme.name)
        except Exception as e:  # config may be unwritable or invalid
            self.notify(
                f"Could not save theme: {e}", severity="warning", timeout=6, markup=False
            )

    # --- data -------------------------------------------------------------

    async def refresh_table(self) -> None:
        assert self._db is not None
        rows = await self._db.list_issues(
            hide_read=self._hide_read, hide_closed=self._hide_closed
        )
        table = self.query_one("#issues", DataTable)
        cursor = table.cursor_row
        scroll_y = table.scroll_offset.y
        table.clear()
        self._row_keys = []
        self._rows = {}
        for row in rows:
            table.add_row(*self._render_row(row), key=row.key)
            self._row_keys.append(row.key)
            self._rows[row.key] = row
        # Drop selections for issues that are no longer present.
        self._selected &= set(self._rows)
        if rows:
            table.move_cursor(row=min(cursor, len(rows) - 1), scroll=False)
            table.scroll_to(y=scroll_y, animate=False)
        self._update_subtitle()

    def _update_subtitle(self) -> None:
        total = len(self._rows)
        unread = sum(1 for r in self._rows.values() if r.unread)
        parts = [f"{total} shown", f"{unread} unread"]
        if self._selected:
            parts.append(f"{len(self._selected)} selected")
        filters = []
        if self._hide_read:
            filters.append("read")
        if self._hide_closed:
            filters.append("closed")
        if filters:
            parts.append("hiding " + "+".join(filters))
        if self._last_sync is not None:
            parts.append(f"synced {relative(self._last_sync)}")
        self.sub_title = " · ".join(parts)

    def _render_row(self, row: IssueRow) -> tuple[Text, ...]:
        style = "bold" if row.unread else "dim"
        if row.key in self._selected:
            style += " reverse"
        dot = Text(UNREAD_DOT if row.unread else "", style="yellow")
        return (
            dot,
            Text(row.key, style=style),
            Text(row.issuetype, style=style),
            Text(row.status, style=style),
            Text(relative(row.updated), style=style),
            Text(row.summary, style=style),
        )

    _COLUMN_KEYS = ("unread", "key", "type", "status", "updated", "summary")

    def _update_row(self, key: str) -> None:
        """Re-render a single row in place (no clear/rebuild, no scroll jump)."""
        row = self._rows.get(key)
        if row is None:
            return
        table = self.query_one("#issues", DataTable)
        for column_key, value in zip(self._COLUMN_KEYS, self._render_row(row)):
            table.update_cell(key, column_key, value, update_width=False)

    @work(exclusive=True, group="sync")
    async def run_sync(self) -> None:
        if self._client is None or self._db is None:
            return
        try:
            result = await sync_watched(self._client, self._db)
        except JiraError as e:
            self.notify(f"Sync failed: {e}", severity="error", timeout=8, markup=False)
            return
        self._last_sync = result.synced_at
        await self.refresh_table()
        if self._sidebar_visible:
            self._preview_key = None  # reflect any new activity in the preview
            self._update_preview()
        # Notify about new activity, but not on the very first (startup) sync,
        # which would otherwise replay anything that changed while closed.
        if not self._did_initial_sync:
            self._did_initial_sync = True
        elif self._settings.notifications:
            self._notify_new_activity(result)

    def _notify_new_activity(self, result: SyncResult) -> None:
        issues = result.newly_unread
        if not issues:
            return
        self.bell()
        if len(issues) == 1:
            i = issues[0]
            message = f"{i.key}: {i.summary}"
        else:
            message = f"{len(issues)} watched issues have new activity"
        self.notify(message, title="New activity", timeout=8, markup=False)
        self._emit_notification(message, "jiracli — new activity")

    def _emit_notification(self, message: str, title: str) -> None:
        """Emit an OSC 9 desktop notification through the Textual driver.

        Writing via the driver (rather than a separate /dev/tty handle) keeps the
        sequence correctly ordered within Textual's output stream, so it isn't
        swallowed or corrupted by a concurrently-rendered frame.
        """
        seq = osc9_sequence(message, title)
        driver = getattr(self, "_driver", None)
        if driver is not None:
            driver.write(seq)
            driver.flush()
        else:
            emit_to_tty(seq)

    # --- helpers ----------------------------------------------------------

    def _current_key(self) -> str | None:
        table = self.query_one("#issues", DataTable)
        if not self._row_keys:
            return None
        idx = table.cursor_row
        if 0 <= idx < len(self._row_keys):
            return self._row_keys[idx]
        return None

    def _current_url(self) -> str | None:
        key = self._current_key()
        if key is None or self._client is None:
            return None
        return self._client.browse_url(key)

    # --- events -----------------------------------------------------------

    def on_data_table_row_selected(self, event: DataTable.RowSelected) -> None:
        # Enter on a row is consumed by DataTable as a selection event.
        self.action_open_detail()

    def on_data_table_row_highlighted(self, event: DataTable.RowHighlighted) -> None:
        # Update the preview sidebar as the cursor moves between rows.
        if self._sidebar_visible:
            self._update_preview()

    # --- preview sidebar --------------------------------------------------

    def _update_preview(self) -> None:
        """Load the highlighted issue into the sidebar (if visible)."""
        if not self._sidebar_visible or self._client is None:
            return
        key = self._current_key()
        if key is None or key == self._preview_key:
            return
        self._preview_key = key
        self._load_preview(key)

    @work(exclusive=True, group="preview")
    async def _load_preview(self, key: str) -> None:
        if self._client is None or self._db is None:
            return
        sidebar = self.query_one("#sidebar", VerticalScroll)
        await sidebar.remove_children()
        await sidebar.mount(LoadingIndicator())
        try:
            detail, raw = await self._client.get_issue(key)
        except JiraError as e:
            await sidebar.remove_children()
            await sidebar.mount(
                Static(Text.assemble(("Failed to load issue: ", "red"), str(e)))
            )
            return
        # The selection may have moved on while we were fetching.
        if key != self._preview_key:
            return
        await self._db.save_raw(key, raw)
        await sidebar.remove_children()
        await sidebar.mount_all(build_detail_widgets(detail, self._client.browse_url(key)))

    # --- actions ----------------------------------------------------------

    def action_open_detail(self) -> None:
        key = self._current_key()
        if key is None or self._client is None or self._db is None:
            return
        from jiracli.screens.detail_screen import DetailScreen

        def _on_closed(_result: None) -> None:
            self.run_worker(self.refresh_table())

        self.push_screen(
            DetailScreen(key, self._client.browse_url(key), self._client, self._db),
            _on_closed,
        )

    async def action_open_browser(self) -> None:
        key = self._current_key()
        url = self._current_url()
        if key is None or url is None or self._db is None:
            return
        webbrowser.open(url)
        await self._db.mark_read(key)
        await self._apply_read_change([key], unread=False)

    def _target_keys(self) -> list[str]:
        """Selected issues if any, otherwise the issue under the cursor."""
        if self._selected:
            return [k for k in self._row_keys if k in self._selected]
        key = self._current_key()
        return [key] if key is not None else []

    async def _apply_read_change(self, keys: list[str], unread: bool) -> None:
        """Reflect a read/unread change: update rows in place, or refresh if a
        filter means their membership in the list may have changed."""
        for key in keys:
            row = self._rows.get(key)
            if row is not None:
                row.unread = unread
        if self._hide_read:
            await self.refresh_table()
        else:
            for key in keys:
                self._update_row(key)
            self._update_subtitle()

    async def action_mark_read(self) -> None:
        if self._db is None:
            return
        keys = self._target_keys()
        if not keys:
            return
        await self._db.mark_read_many(keys)
        self._selected.clear()
        await self._apply_read_change(keys, unread=False)

    async def action_mark_unread(self) -> None:
        if self._db is None:
            return
        keys = self._target_keys()
        if not keys:
            return
        for key in keys:
            await self._db.mark_unread(key)
        self._selected.clear()
        await self._apply_read_change(keys, unread=True)

    async def action_mark_older_read(self) -> None:
        """Mark the selected issue and everything older (below it) as read."""
        if self._db is None:
            return
        table = self.query_one("#issues", DataTable)
        idx = table.cursor_row
        if not (0 <= idx < len(self._row_keys)):
            return
        keys = self._row_keys[idx:]
        await self._db.mark_read_many(keys)
        await self._apply_read_change(keys, unread=False)

    async def action_toggle_hide_read(self) -> None:
        self._hide_read = not self._hide_read
        if self._db is not None:
            await self._db.set_meta("hide_read", "1" if self._hide_read else "0")
        await self.refresh_table()

    async def action_toggle_hide_closed(self) -> None:
        self._hide_closed = not self._hide_closed
        if self._db is not None:
            await self._db.set_meta("hide_closed", "1" if self._hide_closed else "0")
        await self.refresh_table()

    async def action_toggle_sidebar(self) -> None:
        self._sidebar_visible = not self._sidebar_visible
        if self._db is not None:
            await self._db.set_meta("sidebar", "1" if self._sidebar_visible else "0")
        sidebar = self.query_one("#sidebar", VerticalScroll)
        sidebar.set_class(self._sidebar_visible, "visible")
        if self._sidebar_visible:
            self._preview_key = None  # force reload of the current row
            self._update_preview()
        else:
            await sidebar.remove_children()
            self._preview_key = None

    def action_toggle_select(self) -> None:
        key = self._current_key()
        if key is None:
            return
        if key in self._selected:
            self._selected.discard(key)
        else:
            self._selected.add(key)
        self._update_row(key)
        self._update_subtitle()
        # Advance the cursor for quick consecutive selection.
        self.query_one("#issues", DataTable).action_cursor_down()

    async def action_refresh_now(self) -> None:
        self.run_sync()

    def get_system_commands(self, screen: Screen):
        yield from super().get_system_commands(screen)
        yield SystemCommand(
            "Send test notification",
            "Send a test desktop notification to verify they work",
            self.action_test_notification,
        )

    def action_test_notification(self) -> None:
        message = "Test notification from jiracli"
        self.bell()
        self.notify(message, title="jiracli", timeout=5, markup=False)

        if not osc_supported():
            self.notify(
                "This terminal may not support OSC 9 notifications.",
                severity="warning",
                timeout=6,
                markup=False,
            )
        self._emit_notification(message, "jiracli — test")

    def action_cursor_down(self) -> None:
        self.query_one("#issues", DataTable).action_cursor_down()

    def action_cursor_up(self) -> None:
        self.query_one("#issues", DataTable).action_cursor_up()

    def action_cursor_top(self) -> None:
        self.query_one("#issues", DataTable).move_cursor(row=0)

    def action_cursor_bottom(self) -> None:
        table = self.query_one("#issues", DataTable)
        if table.row_count:
            table.move_cursor(row=table.row_count - 1)

    def _half_page(self) -> int:
        table = self.query_one("#issues", DataTable)
        return max(1, table.size.height // 2)

    def action_page_down(self) -> None:
        table = self.query_one("#issues", DataTable)
        if table.row_count:
            target = min(table.cursor_row + self._half_page(), table.row_count - 1)
            table.move_cursor(row=target)

    def action_page_up(self) -> None:
        table = self.query_one("#issues", DataTable)
        if table.row_count:
            target = max(table.cursor_row - self._half_page(), 0)
            table.move_cursor(row=target)


def run(settings: Settings) -> None:
    # Detect the terminal background before Textual claims stdin.
    JiraTUI(settings, theme=resolve_theme(settings.theme)).run()
