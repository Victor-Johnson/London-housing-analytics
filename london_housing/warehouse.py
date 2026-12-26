"""Immutable warehouse snapshots and an atomically replaced publication manifest."""

import json
import os
from contextlib import contextmanager
from contextvars import ContextVar
from pathlib import Path


_pinned = ContextVar("warehouse_snapshot", default=None)


def read_manifest(root: Path) -> dict:
    path = root / "current.json"
    return json.loads(path.read_text()) if path.exists() else {}


def manifest_path(root: Path, manifest: dict) -> Path:
    relative = Path(manifest["snapshot"])
    path = (root / relative).resolve()
    if relative.is_absolute() or not path.is_relative_to((root / "snapshots").resolve()):
        raise ValueError("Invalid warehouse snapshot path")
    if not path.is_file():
        raise FileNotFoundError(f"Published snapshot is missing: {path}")
    return path


def current_db_path(fallback: str) -> str:
    if _pinned.get() is not None:
        return _pinned.get()
    root = os.getenv("WAREHOUSE_DIR")
    if root:
        manifest = read_manifest(Path(root))
        if manifest:
            return str(manifest_path(Path(root), manifest))
    return fallback


@contextmanager
def pin_snapshot(fallback: str):
    """Every query in a page execution sees the same published version."""
    token = _pinned.set(current_db_path(fallback))
    try:
        yield
    finally:
        _pinned.reset(token)


def atomic_json(path: Path, data: dict) -> None:
    temporary = path.with_suffix(".tmp")
    with temporary.open("w") as handle:
        json.dump(data, handle, indent=2, default=str)
        handle.flush()
        os.fsync(handle.fileno())
    os.replace(temporary, path)
    directory = os.open(str(path.parent), os.O_RDONLY)
    try:
        os.fsync(directory)
    finally:
        os.close(directory)
