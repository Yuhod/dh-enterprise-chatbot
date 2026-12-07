from __future__ import annotations

import argparse
import hashlib
import json
import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Any


HEADING = re.compile(r"^(#{1,4})\s+(.+?)\s*$")


def _portable_source(path: Path) -> str:
    return "/".join(path.parts[-2:]) if len(path.parts) >= 2 else path.name


def _chunk_markdown(path: Path) -> list[dict[str, Any]]:
    text = path.read_text(encoding="utf-8")
    chunks: list[dict[str, Any]] = []
    title = path.stem
    buffer: list[str] = []

    def flush() -> None:
        content = "\n".join(buffer).strip()
        if not content:
            return
        chunk_id = hashlib.sha256(f"{path}:{title}:{content}".encode()).hexdigest()[:16]
        chunks.append(
            {
                "id": chunk_id,
                "source": _portable_source(path),
                "title": title,
                "content": content,
                "kind": "knowledge",
                "metadata": {"extension": path.suffix.lower()},
            }
        )

    for line in text.splitlines():
        match = HEADING.match(line)
        if match:
            flush()
            buffer = []
            title = match.group(2).strip()
        else:
            buffer.append(line)
    flush()
    return chunks


def _chunk_semantic_json(path: Path) -> list[dict[str, Any]]:
    payload = json.loads(path.read_text(encoding="utf-8"))
    chunks: list[dict[str, Any]] = []

    if "kpis" in payload:
        records = [("kpi", item.get("code", "unknown"), item) for item in payload["kpis"]]
    elif "marts" in payload:
        records = [("mart", item.get("name", "unknown"), item) for item in payload["marts"]]
        records += [
            ("join_path", item.get("name", "unknown"), item)
            for item in payload.get("approved_join_paths", [])
        ]
    elif "datasets" in payload:
        records = [
            ("warehouse_dataset", item.get("name", "unknown"), item)
            for item in payload["datasets"]
        ]
        records += [
            (
                "approved_relationship",
                item.get("id", "unknown"),
                item,
            )
            for item in payload.get("admin_confirmed_relationships", [])
        ]
    else:
        records = [("semantic", path.stem, payload)]

    for kind, title, record in records:
        content = json.dumps(record, ensure_ascii=False, indent=2)
        chunk_id = hashlib.sha256(f"{path}:{kind}:{title}:{content}".encode()).hexdigest()[:16]
        chunks.append(
            {
                "id": chunk_id,
                "source": _portable_source(path),
                "title": title,
                "content": content,
                "kind": kind,
                "metadata": {"status": record.get("status")},
            }
        )
    return chunks


def _chunk_schema_manifest(path: Path) -> list[dict[str, Any]]:
    payload = json.loads(path.read_text(encoding="utf-8"))
    chunks: list[dict[str, Any]] = []
    for table in payload.get("tables", []):
        compact = {
            "business_name": table["business_name"],
            "physical_object": f"{table['schema']}.{table['physical_name']}",
            "table_type": table["table_type"],
            "object_type": table.get("object_type"),
            "description": table.get("description"),
            "database_comment": table.get("database_comment"),
            "columns": [
                {
                    "business_name": column["business_name"],
                    "physical_name": column["physical_name"],
                    "pg_type": column["pg_type"],
                    "nullable": column.get("nullable"),
                    "description": column.get("description"),
                    "database_comment": column.get("database_comment"),
                }
                for column in table["columns"]
            ],
            "primary_key": table.get("primary_key"),
            "foreign_keys": table.get("foreign_keys", []),
            "unique_constraints": table.get("unique_constraints", []),
            "unique_indexes": table.get("unique_indexes", []),
        }
        content = json.dumps(compact, ensure_ascii=False, indent=2)
        chunks.append(
            {
                "id": hashlib.sha256(f"{path}:{table['business_name']}:{content}".encode()).hexdigest()[:16],
                "source": _portable_source(path),
                "title": table["business_name"],
                "content": content,
                "kind": "table",
                "metadata": {"physical_object": compact["physical_object"], "column_count": len(compact["columns"])},
            }
        )
    for item in payload.get("conflicts", []):
        content = json.dumps(item, ensure_ascii=False, indent=2)
        chunks.append(
            {
                "id": hashlib.sha256(f"{path}:conflict:{content}".encode()).hexdigest()[:16],
                "source": _portable_source(path),
                "title": f"Dictionary reconciliation: {item.get('table', 'unknown')}",
                "content": content,
                "kind": "dictionary_conflict",
                "metadata": {"severity": item.get("severity")},
            }
        )
    return chunks


def build_index(
    knowledge_dir: Path,
    semantic_dir: Path,
    output: Path,
    embedding_provider: str = "lexical",
) -> dict[str, Any]:
    chunks: list[dict[str, Any]] = []
    for path in sorted(knowledge_dir.rglob("*.md")):
        chunks.extend(_chunk_markdown(path))
    for path in sorted(knowledge_dir.rglob("*.json")):
        if path.name == "schema_manifest.json":
            chunks.extend(_chunk_schema_manifest(path))
        else:
            chunks.extend(_chunk_semantic_json(path))
    for path in sorted(semantic_dir.rglob("*.json")):
        chunks.extend(_chunk_semantic_json(path))

    embedding_model = None
    if embedding_provider == "gemini":
        from .gemini_embeddings import GeminiEmbedder

        embedder = GeminiEmbedder()
        vectors = embedder.embed_documents((item["title"], item["content"]) for item in chunks)
        for item, vector in zip(chunks, vectors, strict=True):
            item["embedding"] = vector
        embedding_model = embedder.model
    elif embedding_provider != "lexical":
        raise ValueError(f"Unsupported embedding provider: {embedding_provider}")

    result = {
        "version": "1.0.0",
        "created_at": datetime.now(timezone.utc).isoformat(),
        "embedding_provider": embedding_provider,
        "embedding_model": embedding_model,
        "chunk_count": len(chunks),
        "chunks": chunks,
    }
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    return result


def main() -> None:
    parser = argparse.ArgumentParser(description="Build DH Media RAG index")
    parser.add_argument("--knowledge-dir", type=Path, default=Path("knowledge"))
    parser.add_argument("--semantic-dir", type=Path, default=Path("semantic"))
    parser.add_argument("--output", type=Path, default=Path("rag/index/chunks.json"))
    parser.add_argument("--embedding-provider", choices=["lexical", "gemini"], default="lexical")
    parser.add_argument("--rebuild", action="store_true", help="Accepted for deployment script compatibility")
    args = parser.parse_args()
    index = build_index(args.knowledge_dir, args.semantic_dir, args.output, args.embedding_provider)
    print(json.dumps({key: index[key] for key in ("chunk_count", "embedding_provider", "embedding_model")}, ensure_ascii=False))


if __name__ == "__main__":
    main()
