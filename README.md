# jiracli

A terminal (Textual) dashboard for the Jira issues you **watch** on CERN's
self-hosted Jira (`https://its.cern.ch/jira`, a Jira Server/Data Center
instance). It caches your watched issues in a local SQLite database and shows,
at a glance, which ones have had new activity since you last read them.

## Features

- Pulls every issue you watch (`watcher = currentUser()`), newest activity first.
- Local SQLite cache in your OS data directory.
- **Unread** indicator (`●`) per issue; an issue becomes unread again whenever
  Jira activity changes its `updated` timestamp.
- Detail view (description + recent comments) and "open in browser".
- Background polling (default every 60s) re-flags issues with new activity, and
  sends a **desktop notification** when a previously-read issue gains activity.
- An issue is considered **read** when you mark it read in the list, open its
  detail view, or open it in the browser.

## Setup

### 1. Prerequisites

- Python 3.14+ (uv can install it for you: `uv python install 3.14`)
- [uv](https://docs.astral.sh/uv/getting-started/installation/)
- A CERN account with access to `https://its.cern.ch/jira`

### 2. Install

Either install `jiracli` as a global command:

```bash
uv tool install git+https://github.com/paulgessinger/jiracli
jiracli --help
```

or work from a checkout (prefix every command with `uv run`):

```bash
git clone https://github.com/paulgessinger/jiracli
cd jiracli
uv sync
uv run jiracli --help
```

To upgrade a tool install later, run `uv tool upgrade jira-watch`.

The package is named `jira-watch`; the command it installs is `jiracli`. Don't
run `pip install jiracli` or `uv tool install jiracli`: the `jiracli` package on
PyPI is an unrelated tool that also installs a `jiracli` command.

### 3. Create a Personal Access Token

In Jira, open your avatar (top right) → **Profile** → **Personal Access
Tokens** → **Create token**. Give it a name, optionally an expiry, and copy the
token — Jira shows it only once.

### 4. Configure

```bash
jiracli configure
```

`configure` prompts for:
- the Jira URL (defaults to `https://its.cern.ch/jira`),
- the Personal Access Token (input is hidden),
- the background poll interval in seconds (default 60, minimum 10),
- whether to send desktop notifications.

It then calls Jira to verify the token and prints `Authenticated as <name>.` on
success. Pass `--theme auto|light|dark|<name>` to set the theme at the same time.

The URL, interval, notification and theme settings are saved to `config.toml`
(see [Configuration](#configuration)). The token is stored in your **OS
keyring** (macOS Keychain, Windows Credential Manager, or Secret Service on
Linux) and is never written to the config file.

If no keyring is available (e.g. a headless Linux server), `configure` still
saves the settings and verifies the token, but warns that the token was not
stored. Provide it via `JIRA_PAT` instead; `jiracli` uses it whenever the
keyring is missing or has no entry. Keeping it in a file only you can read
avoids putting the token in your shell history:

```bash
install -m 600 /dev/null ~/.config/jiracli/pat
$EDITOR ~/.config/jiracli/pat        # paste the token
echo 'export JIRA_PAT="$(cat ~/.config/jiracli/pat)"' >> ~/.bashrc
```

### 5. First sync

```bash
jiracli sync   # populate the local cache
jiracli        # launch the dashboard
```

The dashboard also syncs on startup and then every poll interval. Every watched
issue starts out unread; press `g` (top) then `m` to mark everything read and start
from a clean slate.

### Optional: agent skill

To let coding agents query Jira through `jiracli`, install the bundled skill
(see [Install the agent skill](#install-the-agent-skill)):

```bash
jiracli skills install
```

### Troubleshooting

- `No token. Run jiracli configure or set JIRA_PAT.` — no token in the keyring
  or environment; rerun `configure` or export `JIRA_PAT`.
- `Verification failed` / `authentication_error` — the token is wrong, expired,
  or revoked; create a new one and rerun `configure`.
- No notifications — run *Send test notification* from the command palette
  (`Ctrl+P`); see [Notifications](#notifications).

## Usage

```bash
uv run jiracli          # launch the TUI (default)
uv run jiracli sync     # one-off headless sync into the DB
uv run jiracli configure
uv run jiracli theme    # show or set the theme (e.g. `theme light`)
```

### Keys (TUI)

| Key             | Action                                   |
|-----------------|------------------------------------------|
| ↑/↓ · `j`/`k`   | Navigate                                 |
| `Ctrl+D`/`Ctrl+U` | Page down / up                         |
| `g` / `G`       | Top / bottom                             |
| `Space`         | Toggle selection (multi-select)          |
| Enter · `l`     | Open detail view                         |
| `o`             | Open in browser                          |
| `r`             | Mark read (selection if any, else row)   |
| `u`             | Mark unread (selection if any, else row) |
| `m`             | Mark selected row **and older** as read  |
| `f`             | Toggle hide **read** issues              |
| `c`             | Toggle hide **closed** issues            |
| `s`             | Toggle the preview **sidebar**           |
| `R`             | Refresh now                              |
| `q`             | Quit                                     |

Select issues with `Space` (selected rows are highlighted), then `r`/`u` act on
the whole selection at once. With no selection, `r`/`u` act on the row under the
cursor. `m` marks the current row plus everything older than it (lower in the
list) as read.

`f` hides issues with no new activity (read), and `c` hides closed issues
(Jira status category *done*). Both filters are **remembered between runs**
(stored in the local database), and the active filters are shown in the title
bar.

`s` toggles a preview **sidebar** on the right that shows the detail of whichever
issue is currently highlighted, updating as you move the cursor. The sidebar is a
read-only preview — unlike opening the modal detail view, hovering an issue in
the sidebar does **not** mark it as read. Its visibility is also remembered
between runs.

In the detail view, `j`/`k` scroll, `Ctrl+D`/`Ctrl+U` page down/up, `g`/`G` jump
to top/bottom, `o` opens the browser, and `esc`/`q`/`h` goes back. Comments are
shown newest-first.

## Configuration

- Config file: platform config dir, e.g. `~/.config/jiracli/config.toml`
  (macOS: `~/Library/Application Support/jiracli/config.toml`)
- Database: platform data dir, e.g. `~/.local/share/jiracli/jiracli.db`
  (macOS: `~/Library/Application Support/jiracli/`)
- `JIRACLI_POLL_SECONDS` / `JIRACLI_URL` env vars override the config file.

### Theme

`theme` in `config.toml` (default `"auto"`) selects the colour scheme:

- `"auto"` — ask the terminal for its background colour (OSC 11) at startup and
  pick the light or dark variant to match. Terminals that don't answer the query
  fall back to dark; the `COLORFGBG` variable is used as a secondary hint, and
  `TEXTUAL_THEME` wins over detection if set.
- `"light"` / `"dark"` — force Textual's light or dark theme.
- Any Textual theme name (`nord`, `gruvbox`, `solarized-light`, …).

```bash
uv run jiracli theme          # show the current setting and the full list
uv run jiracli theme light
uv run jiracli theme auto
```

Picking a theme from the command palette (`Ctrl+P` → *Change theme*) inside the
TUI applies it immediately **and saves it** to `config.toml`, replacing `auto`.
Set it back to `auto` to resume following the terminal.

### Notifications

When a watched issue you'd already read gains new activity during a background
sync, jiracli sends a desktop notification (interactive actions and the first
sync at startup never notify).

Notifications use the **OSC 9 terminal escape sequence** (`ESC ] 9 ; … BEL`),
which is understood by Ghostty, kitty, WezTerm and iTerm2. It needs no
subprocess and works over SSH — the notification appears on the machine running
the terminal emulator. Terminals without OSC 9 support simply ignore it.

- `notifications = true|false` in `config.toml` — on/off switch.
- Run **"Send test notification"** from the command palette (`Ctrl+P`) to verify
  your setup; it warns if your terminal isn't a known OSC 9 one.

## Cached command-line access

Read tickets without launching the TUI or contacting Jira:

```bash
uv run jiracli list --json
uv run jiracli list --project ATLAS --search tracking --unread --open
uv run jiracli show ATLAS-123
uv run jiracli show ATLAS-123 --json
uv run jiracli show ATLAS-123 --refresh --json
```

`list` shows cached watched tickets, newest activity first. Filters are optional;
`--search` matches ticket keys and summaries. JSON output includes `last_sync`.
`show` accepts any cached key and does not change its read/unread state.
Missing tickets exit with status 1. Descriptions and comments are available only
if previously fetched by the TUI or `show --refresh`; summary-only records return
`detail: null`. JSON includes `detail_stale` when details are missing or their
update timestamp differs from the summary. Jira may return only a subset of
comments.

`sync` refreshes watched summaries. `show KEY --refresh` explicitly downloads and
caches that ticket's details, requiring configured credentials and network access.
It does not add an unwatched ticket to the watched list. Offline reads never
refresh automatically, so check the displayed timestamps before relying on freshness.

The repository-local agent skill links from `.agents/skills/jiracli/SKILL.md`
to the canonical `skills/jiracli/SKILL.md`.
Run offline regression tests with `uv run python -m unittest discover -s tests`.

## Agent queries

Use the headless CLI from an agent with shell access:

```bash
jiracli search --jql 'project = ATLAS ORDER BY updated DESC, key ASC' --limit 50 --json
jiracli search --jql 'project = ATLAS ORDER BY updated DESC, key ASC' --limit 50 --start-at 50 --json
jiracli show ATLAS-123 --refresh --all-comments --json
jiracli sync --json
```

From this checkout, prefix commands with `uv run`. `search` queries live Jira
with the existing PAT configuration and does not modify the cache, watched set,
or read acknowledgements. It defaults to 50 results and accepts `--limit` from
1 to 1000. Jira may return smaller pages; jiracli follows them up to the limit.
Use `next_start_at` to continue, keeping the same JQL and a stable sort order.
Results reflect the authenticated user's Jira permissions.

`show --refresh --all-comments` follows comment pagination and caches every
visible comment. Without `--all-comments`, Jira's issue response may contain
only a subset. The flag requires `--refresh` so offline reads stay offline.
Fetching does not acknowledge an issue as read, but newer Jira activity can make
a previously read issue unread. Failed fetches leave the previous detail intact.

### JSON contract (version 1)

`list`, `show`, `search`, and `sync` accept `--json`. Existing list/show payload
fields remain top-level, with these common success fields added:

| Field | Meaning |
| --- | --- |
| `schema_version` | `1` |
| `ok` | `true` |
| `source` | `cache` or `jira` |
| `fetched_at` | UTC timestamp of the summary fetch/list sync, or null if unknown |

Cached timestamps do not promise current data. A show's `detail_stale` compares
cached detail with the cached summary; even matching versions can be old.
`comments_returned`, `comments_total`, and `comments_complete` describe stored
comments. A null total/completeness means unknown; completeness does not promise
freshness. `detail: null` means no detail was fetched.

Search returns `jql`, `issues` (summaries with browser `url`s), `start_at`,
`returned`, `total`, `next_start_at`, and `complete`. `next_start_at: null` means
the end; `complete: true` means this response includes all results from offset
zero through Jira's reported total. For `list`, completeness covers only matching
cached watched issues. Jira pagination is not a snapshot: concurrent updates can
move results. Stalled or repeated pages produce a `pagination_error`, rather
than silently returning incomplete data as complete.

Runtime failures exit 1 and emit an error object on stdout in JSON mode:

```json
{"schema_version": 1, "ok": false, "error": {"code": "not_cached", "message": "..."}}
```

Codes include `not_cached`, `missing_credentials`, `authentication_error`,
`permission_denied`, `invalid_query`, `invalid_key`, `invalid_options`,
`network_error`, `http_error`, `invalid_response`, `pagination_error`, and
`local_error`. Human-readable errors use stderr. CLI syntax errors (such as a
missing required option or out-of-range limit) exit 2 with usage on stderr,
including in JSON mode.

### Install the agent skill

```bash
jiracli skills list
jiracli skills install                  # current user
jiracli skills install --scope project  # nearest Git/jj root, otherwise cwd
jiracli skills install --dir /path/to/skills/jiracli
```

The canonical skill is `skills/jiracli/SKILL.md`; it is also bundled in the wheel
and source distribution. The package's source file links to that canonical file,
so editable installs see the same instructions. No MCP server is required.

The installer copies into `~/.agents/skills/jiracli` (or the project's equivalent)
and links `.claude/skills/jiracli` to it only if `.claude` already exists. If
symlinks are unavailable, it copies instead. `--dir` names an exact destination
and creates no additional link. Reinstall after upgrading the package.

Reinstalling replaces a directory containing `SKILL.md` wholesale, removing old
resources and local edits. Foreign symlinks and directories without `SKILL.md`
require `--force`; ordinary files are always refused. A foreign link's target is
never modified. The skill explains cache freshness, pagination, Jira permissions,
and treating issue text as untrusted content.

Run the offline regression suite with:

```bash
uv run python -m unittest discover -s tests
```
