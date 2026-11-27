"""Theme selection, including light/dark auto-detection from the terminal.

The configured ``theme`` may be ``"auto"`` (the default), the aliases ``"light"``
/ ``"dark"``, or the name of any theme Textual knows about. ``"auto"`` asks the
terminal for its background colour (OSC 11) and picks the light or dark variant
of Textual's default theme accordingly.
"""

from __future__ import annotations

import os
import re
import select
import sys
import time

AUTO = "auto"
DARK_THEME = "textual-dark"
LIGHT_THEME = "textual-light"

ALIASES = {"dark": DARK_THEME, "light": LIGHT_THEME}

# OSC 11 query ("what is your background colour?") terminated with ST.
_QUERY = "\x1b]11;?\x1b\\"
_RESPONSE_RE = re.compile(
    r"rgba?:([0-9a-f]{1,4})/([0-9a-f]{1,4})/([0-9a-f]{1,4})", re.IGNORECASE
)


def available_themes() -> list[str]:
    """Names of all themes that can be configured, plus ``auto``."""
    from textual.theme import BUILTIN_THEMES

    return [AUTO, *ALIASES, *sorted(BUILTIN_THEMES)]


def validate_theme(name: str) -> str:
    """Normalise a configured theme name, raising ``ValueError`` if unknown."""
    from textual.theme import BUILTIN_THEMES

    name = name.strip().lower()
    if name == AUTO or name in ALIASES or name in BUILTIN_THEMES:
        return name
    raise ValueError(
        f"unknown theme {name!r}; choose one of: {', '.join(available_themes())}"
    )


def resolve_theme(setting: str) -> str:
    """Turn a configured theme into a concrete Textual theme name."""
    if setting in ALIASES:
        return ALIASES[setting]
    if setting != AUTO:
        return setting
    # `TEXTUAL_THEME` is Textual's own override; respect it before detecting.
    env_theme = os.environ.get("TEXTUAL_THEME")
    if env_theme:
        return env_theme
    dark = detect_dark_terminal()
    if dark is None:
        return DARK_THEME  # terminals that stay quiet are usually dark
    return DARK_THEME if dark else LIGHT_THEME


# --- detection -------------------------------------------------------------


def detect_dark_terminal() -> bool | None:
    """Is the terminal's background dark? ``None`` if it cannot be determined.

    Must be called *before* the Textual driver takes over stdin, since it reads
    the terminal's reply itself.
    """
    background = _query_background()
    if background is not None:
        r, g, b = background
        # Rec. 709 relative luminance, 0-255.
        return (0.2126 * r + 0.7152 * g + 0.0722 * b) < 128
    return _colorfgbg_dark()


def _query_background(timeout: float = 0.15) -> tuple[int, int, int] | None:
    """Ask the terminal for its background colour via OSC 11."""
    try:
        import termios
        import tty
    except ImportError:  # pragma: no cover - non-POSIX
        return None
    if not (sys.__stdin__ and sys.__stdout__):
        return None
    try:
        if not (sys.__stdin__.isatty() and sys.__stdout__.isatty()):
            return None
        fd = sys.__stdin__.fileno()
        saved = termios.tcgetattr(fd)
    except (OSError, ValueError, termios.error):
        return None

    try:
        # Raw mode so the reply is readable immediately and never echoed.
        tty.setraw(fd)
        sys.__stdout__.write(_QUERY)
        sys.__stdout__.flush()
        reply = _read_reply(fd, timeout)
    except (OSError, ValueError, termios.error):
        return None
    finally:
        try:
            termios.tcsetattr(fd, termios.TCSADRAIN, saved)
        except (OSError, ValueError, termios.error):
            pass

    return _parse_osc11(reply)


def _read_reply(fd: int, timeout: float) -> str:
    """Read until the response terminator, or until ``timeout`` elapses."""
    deadline = time.monotonic() + timeout
    chunks: list[str] = []
    while True:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            break
        ready, _, _ = select.select([fd], [], [], remaining)
        if not ready:
            break
        data = os.read(fd, 64)
        if not data:
            break
        chunks.append(data.decode("utf-8", "replace"))
        reply = "".join(chunks)
        if reply.endswith("\x07") or reply.endswith("\x1b\\"):
            break
    return "".join(chunks)


def _parse_osc11(reply: str) -> tuple[int, int, int] | None:
    """Parse ``\\x1b]11;rgb:RRRR/GGGG/BBBB\\x1b\\`` into 8-bit components."""
    match = _RESPONSE_RE.search(reply)
    if match is None:
        return None
    components = []
    for raw in match.groups():
        # Components may be 1-4 hex digits; scale whatever width we get to 0-255.
        value = int(raw, 16)
        components.append(round(value * 255 / (16 ** len(raw) - 1)))
    r, g, b = components
    return r, g, b


def _colorfgbg_dark() -> bool | None:
    """Fall back to the ``COLORFGBG`` convention (urxvt, konsole, iTerm2)."""
    value = os.environ.get("COLORFGBG")
    if not value:
        return None
    background = value.split(";")[-1].strip()
    if not background.isdigit():
        return None
    # Light backgrounds are the bright greys/white of the ANSI palette.
    return int(background) not in (7, 15)
