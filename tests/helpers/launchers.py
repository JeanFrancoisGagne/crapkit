"""Which `crapkit` launchers a PATH holds, and which installer owns each.

A user who keeps 0.7.6 in one environment and upgrades into another has two
launchers on PATH. The shell, a git hook, the plugin's hooks and an MCP client
each start whichever their own PATH lists first, and doctor named neither. And
`doctor --plugin-root` told every version gap to run `pip install -U crapkit`,
which does not reach a uv tool or pipx install.
"""
from __future__ import annotations

import os
from pathlib import Path

import pytest

from crapkit.launchers import (ephemeral_runner, install_line, path_launchers, reinstall_command,
                                upgrade_command)

WINDOWS = os.name == "nt"
BIN = "Scripts" if WINDOWS else "bin"


def shim(directory: Path, version: str = "0.8.0") -> Path:
    """A `crapkit` launcher that answers `--version`, spelled the way this
    platform's PATH lookup finds one."""
    directory.mkdir(parents=True, exist_ok=True)
    if WINDOWS:
        path = directory / "crapkit.bat"
        path.write_text(f"@echo crapkit {version}\n", encoding="utf-8")
        return path
    path = directory / "crapkit"
    path.write_text(f'#!/bin/sh\necho "crapkit {version}"\n', encoding="utf-8")
    path.chmod(0o755)
    return path


def joined(*dirs) -> str:
    return os.pathsep.join(str(d) for d in dirs)


def uv_cache(root: Path) -> Path:
    """A uv cache directory, tagged the way uv tags its root."""
    root.mkdir(parents=True, exist_ok=True)
    (root / "CACHEDIR.TAG").write_text("Signature: 8a477f597d28d172789f06886806bc55",
                                       encoding="ascii")
    return root


# --- every launcher on PATH, once, in order ---------------------------------------











# --- environments a runner builds for one command ---------------------------------
#
# uv keeps every environment it builds for one command in a bucket of its cache:
# archive-v0 for uvx and `uv tool run`, builds-v0 for the environment `uv run
# --with` runs in. uv tags the cache root with CACHEDIR.TAG wherever UV_CACHE_DIR
# puts it, so the tag, not a bucket's name, marks the environment. pipx 1.17 on
# its uv backend hands `pipx run crapkit ...` to `uv tool run`, so nothing in
# that environment says pipx started it. It is named by the tool that built it.





# --- the installer that owns a launcher --------------------------------------------

def quote(word: str) -> str:
    return f"<{word}>"






















# --- the reinstall that repairs a launcher that cannot answer ----------------------
#
# A launcher whose environment lost its python answers nothing. Each installer's
# upgrade leaves it broken (`pipx upgrade` says to reinstall, `uv tool upgrade`
# and `pip install --upgrade` see crapkit current); these reinstalls brought a
# broken launcher back in the deploy image.








