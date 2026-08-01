"""Workspace and network configuration.

The crawler writes everything it produces into one *workspace* directory, so a
project's corpus never leaks into the installed package. Resolution order:

1. an explicit path passed on the command line (``--workspace``)
2. ``$BFS_RELATED_WORK_WORKSPACE``
3. ``./bfs_workspace`` under the current working directory

Nothing here depends on where the package itself is installed, which is what
lets the same checkout serve several unrelated literature reviews.
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Optional

#: Sent on every outbound request. arXiv asks that automated clients identify
#: themselves; if you fork this for a lab tool, put a contact URL here.
USER_AGENT = os.environ.get(
    "BFS_RELATED_WORK_USER_AGENT",
    "bfs-related-work-skill/1.0 (+https://github.com/dieKarotte/bfs-related-work-skill)",
)

#: Optional external fetcher used only when the built-in arXiv source download
#: fails. Left unset by default; point it at a script that takes
#: ``--arxiv-id`` and ``--output-dir`` if you have one.
EXTERNAL_FETCH_SCRIPT: Optional[Path] = (
    Path(os.environ["BFS_RELATED_WORK_FETCH_SCRIPT"])
    if os.environ.get("BFS_RELATED_WORK_FETCH_SCRIPT")
    else None
)

ENV_WORKSPACE = "BFS_RELATED_WORK_WORKSPACE"
DEFAULT_WORKSPACE_NAME = "bfs_workspace"

# Subdirectories created inside the workspace.
DATA_DIRNAME = "data"
PAPERS_DIRNAME = "papers"
CONFIG_DIRNAME = "configs"


def package_root() -> Path:
    """Directory containing this package (read-only at runtime)."""
    return Path(__file__).resolve().parent


def bundled_configs() -> Path:
    """Example configs shipped with the project, used to seed a new workspace."""
    return package_root().parent / CONFIG_DIRNAME


def resolve_workspace(explicit: Optional[str] = None) -> Path:
    """Return the workspace directory, without creating it."""
    if explicit:
        return Path(explicit).expanduser().resolve()
    from_env = os.environ.get(ENV_WORKSPACE)
    if from_env:
        return Path(from_env).expanduser().resolve()
    return (Path.cwd() / DEFAULT_WORKSPACE_NAME).resolve()


def ensure_workspace(explicit: Optional[str] = None) -> Path:
    """Return the workspace, creating its standard subdirectories."""
    workspace = resolve_workspace(explicit)
    for name in (DATA_DIRNAME, PAPERS_DIRNAME, CONFIG_DIRNAME):
        (workspace / name).mkdir(parents=True, exist_ok=True)
    return workspace


def data_dir(workspace: Path) -> Path:
    return workspace / DATA_DIRNAME


def papers_dir(workspace: Path) -> Path:
    return workspace / PAPERS_DIRNAME


def config_path(workspace: Path, filename: str) -> Path:
    """Prefer a workspace-local config, falling back to the bundled example.

    This lets a user start with the shipped defaults and override only the
    files they actually care about.
    """
    local = workspace / CONFIG_DIRNAME / filename
    if local.exists():
        return local
    bundled = bundled_configs() / filename
    example = bundled.with_name(bundled.stem + ".example" + bundled.suffix)
    if bundled.exists():
        return bundled
    return example
