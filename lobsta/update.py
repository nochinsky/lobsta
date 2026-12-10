"""Is there a newer lobsta? Asks PyPI at most once a day and remembers the answer in
<home>/update-check. Only tells; upgrading stays your choice (uv tool upgrade lobsta)."""
from __future__ import annotations

import json
import re
import sys
import time
import urllib.request
from pathlib import Path

from lobsta import __version__
from lobsta.store import write_atomic

URL = "https://pypi.org/pypi/lobsta/json"
DAY = 24 * 3600


def command(prefix: str = sys.prefix) -> str:
    """How to upgrade this install: uv, or pipx for older installs."""
    return "pipx upgrade lobsta" if "/pipx/venvs/" in prefix else "uv tool upgrade lobsta"


COMMAND = command()


def _version(text: str) -> tuple[int, ...]:
    """'0.4.0' → (0, 4, 0); pre-releases and odd strings sort as nothing newer."""
    return tuple(int(n) for n in text.split(".")) if re.fullmatch(r"\d+(\.\d+)*", text) else ()


def latest(home: Path, timeout: float = 3, cached: bool = False) -> str:
    """The newest released version ('' if unknown): from the cache when it's under a day old
    (or always, with cached)."""
    cache = home / "update-check"
    try:
        checked, version = cache.read_text(encoding="utf-8").split()
        if cached or time.time() - float(checked) < DAY:
            return version
    except (OSError, ValueError):
        version = ""
        if cached:
            return ""
    try:
        req = urllib.request.Request(URL, headers={"User-Agent": f"lobsta/{__version__}"})
        with urllib.request.urlopen(req, timeout=timeout) as r:
            version = str(json.load(r)["info"]["version"])
    except (OSError, ValueError, KeyError, TypeError):
        return version   # offline: the last answer, if any; asked again next time
    try:
        write_atomic(cache, f"{time.time():.0f} {version}\n")
    except OSError:
        pass
    return version


def available(home: Path, timeout: float = 3, cached: bool = False) -> str:
    """The newer version if there is one, else ''."""
    version = latest(home, timeout, cached)
    return version if _version(version) > _version(__version__) else ""
