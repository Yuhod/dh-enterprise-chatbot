from __future__ import annotations

import hashlib
import os
from pathlib import Path
import threading
from typing import Any


BACKEND_ROOT = Path(__file__).resolve().parents[1]
_VERSION_CACHE: dict[str, tuple[tuple[tuple[str, int, int], ...], str]] = {}
_VERSION_CACHE_LOCK = threading.Lock()


def get_metadata_root() -> Path:
    """Return the active AI metadata root.

    In Docker, METADATA_ROOT points at a shared named volume used by both the
    FastAPI backend and MCP container. Local development keeps the historical
    repository layout unchanged by falling back to the backend directory.
    """

    configured = os.getenv("METADATA_ROOT", "").strip()
    return Path(configured).resolve() if configured else BACKEND_ROOT


def metadata_paths(root: Path | None = None) -> dict[str, Path]:
    base = (root or get_metadata_root()).resolve()
    return {
        "root": base,
        "schema_manifest": base / "knowledge" / "schema_manifest.json",
        "relationships": base / "knowledge" / "relationships.md",
        "data_model": base / "knowledge" / "data_model.md",
        "business_rules": base / "knowledge" / "business_rules.md",
        "scope_and_policy": base / "knowledge" / "scope_and_policy.md",
        "semantic_model": base / "semantic" / "semantic_model.json",
        "warehouse_model": base / "semantic" / "warehouse_model.json",
        "rag_index": base / "rag" / "index" / "chunks.json",
    }


def _versioned_paths(paths: dict[str, Any]) -> tuple[Path, ...]:
    return (
        paths["schema_manifest"],
        paths["relationships"],
        paths["semantic_model"],
        paths["warehouse_model"],
        paths["rag_index"],
    )


def metadata_signature(root: Path | None = None) -> tuple[tuple[str, int, int], ...]:
    """Cheap signature used by long-running tool services for hot reload."""

    paths = metadata_paths(root)
    signature: list[tuple[str, int, int]] = []
    for path in _versioned_paths(paths):
        stat = path.stat()
        signature.append((str(path), stat.st_mtime_ns, stat.st_size))
    return tuple(signature)


def metadata_version(root: Path | None = None) -> str:
    """Return a stable content version for schema-dependent conversation state.

    The stat signature keeps the common per-request check cheap, while the
    content digest makes the value safe to persist with conversation messages
    and compare after a process or container restart.
    """

    paths = metadata_paths(root)
    cache_key = str(paths["root"])
    signature = metadata_signature(paths["root"])
    with _VERSION_CACHE_LOCK:
        cached = _VERSION_CACHE.get(cache_key)
        if cached is not None and cached[0] == signature:
            return cached[1]

    digest = hashlib.sha256()
    for path in _versioned_paths(paths):
        digest.update(path.relative_to(paths["root"]).as_posix().encode("utf-8"))
        digest.update(b"\0")
        with path.open("rb") as handle:
            for chunk in iter(lambda: handle.read(1024 * 1024), b""):
                digest.update(chunk)
        digest.update(b"\0")
    version = digest.hexdigest()

    with _VERSION_CACHE_LOCK:
        _VERSION_CACHE[cache_key] = (signature, version)
    return version
