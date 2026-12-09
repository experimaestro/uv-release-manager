"""Terminal colors (ANSI), for a terminal only

Follows https://no-color.org (``NO_COLOR``) and ``FORCE_COLOR``; the
``--color`` option takes precedence over both.
"""

import os
import sys

CODES = {
    "bold": "1",
    "dim": "2",
    "red": "31",
    "green": "32",
    "yellow": "33",
    "blue": "34",
    "magenta": "35",
    "cyan": "36",
}

#: "auto", "always" or "never"
mode = "auto"


def enabled() -> bool:
    if mode != "auto":
        return mode == "always"
    if os.environ.get("NO_COLOR"):
        return False
    if os.environ.get("FORCE_COLOR"):
        return True
    return sys.stdout.isatty() and os.environ.get("TERM") != "dumb"


def style(text: str, *styles: str) -> str:
    """``text`` with the given styles (e.g. ``style(x, "bold", "red")``)"""
    if not styles or not enabled():
        return text
    codes = ";".join(CODES[s] for s in styles)
    return f"\033[{codes}m{text}\033[0m"


#: Status symbols of the output
SYMBOLS = {
    "✓": ("green",),
    "✗": ("bold", "red"),
    "!": ("bold", "yellow"),
    "?": ("bold", "cyan"),
    "↑": ("bold", "blue"),
    "→": ("bold", "blue"),
}


def symbol(text: str) -> str:
    """A status symbol, in its color (other text unchanged)"""
    return style(text, *SYMBOLS.get(text, ()))
