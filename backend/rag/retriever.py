from __future__ import annotations

import json
import math
import os
import re
import unicodedata
from collections import Counter
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any


TOKEN = re.compile(r"[a-z0-9_]+", re.IGNORECASE)


def normalize(text: str) -> str:
    text = unicodedata.normalize("NFC", text).lower()
    replacements = {
        "dt": "doanh thu",
        "tn": "tài nguyên",
        "sl": "số lượng",
        "yt": "youtube",
        "roi": "roi tỷ suất lợi nhuận",
        "view": "view lượt xem",
        "revenue": "revenue doanh thu",
        "team": "team nhóm đội",
    }
    padded = f" {text} "
    for source, target in replacements.items():
        padded = re.sub(rf"(?<!\w){re.escape(source)}(?!\w)", target, padded)
    return " ".join(padded.split())


def tokenize(text: str) -> list[str]:
    normalized = normalize(text).replace("_", " ")
    ascii_folded = "".join(
        char for char in unicodedata.normalize("NFD", normalized)
        if unicodedata.category(char) != "Mn"
    )
    return TOKEN.findall(normalized) + TOKEN.findall(ascii_folded)


def cosine(left: list[float], right: list[float]) -> float:
    if len(left) != len(right) or not left:
        return 0.0
    dot = sum(a * b for a, b in zip(left, right, strict=True))
    norm_left = math.sqrt(sum(value * value for value in left))
    norm_right = math.sqrt(sum(value * value for value in right))
    return dot / (norm_left * norm_right) if norm_left and norm_right else 0.0


@dataclass(frozen=True)
class SearchHit:
    id: str
    title: str
    source: str
    kind: str
    content: str
    score: float
    lexical_score: float
    semantic_score: float
    metadata: dict[str, Any]

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


class HybridRetriever:
    def __init__(self, index: dict[str, Any], embedder: Any | None = None) -> None:
        self.index = index
        self.chunks = index.get("chunks", [])
        self.embedder = embedder
        self.documents = [tokenize(f"{item['title']} {item['content']}") for item in self.chunks]
        self.lengths = [len(tokens) for tokens in self.documents]
        self.avg_length = sum(self.lengths) / len(self.lengths) if self.lengths else 1.0
        self.document_frequency: Counter[str] = Counter()
        for tokens in self.documents:
            self.document_frequency.update(set(tokens))

    @classmethod
    def from_file(cls, path: str | Path, enable_gemini: bool | None = None) -> "HybridRetriever":
        payload = json.loads(Path(path).read_text(encoding="utf-8"))
        if enable_gemini is None:
            enable_gemini = os.getenv("RAG_EMBEDDING_PROVIDER", "lexical") == "gemini"
        embedder = None
        if enable_gemini:
            from .gemini_embeddings import GeminiEmbedder

            embedder = GeminiEmbedder(model=payload.get("embedding_model"))
        return cls(payload, embedder)

    def _bm25(self, query_tokens: list[str], index: int, k1: float = 1.5, b: float = 0.75) -> float:
        frequencies = Counter(self.documents[index])
        length = self.lengths[index] or 1
        score = 0.0
        total_documents = max(len(self.documents), 1)
        for token in set(query_tokens):
            frequency = frequencies[token]
            if not frequency:
                continue
            document_frequency = self.document_frequency[token]
            inverse_frequency = math.log(1 + (total_documents - document_frequency + 0.5) / (document_frequency + 0.5))
            denominator = frequency + k1 * (1 - b + b * length / self.avg_length)
            score += inverse_frequency * frequency * (k1 + 1) / denominator
        return score

    def search(self, query: str, top_k: int = 5, min_score: float = 0.05) -> list[SearchHit]:
        query_tokens = tokenize(query)
        raw_lexical = [self._bm25(query_tokens, index) for index in range(len(self.chunks))]
        max_lexical = max(raw_lexical, default=1.0) or 1.0

        query_vector = self.embedder.embed_query(query) if self.embedder else None
        hits: list[SearchHit] = []
        query_token_set = set(query_tokens)
        normalized_query = normalize(query).replace("_", " ")
        for index, chunk in enumerate(self.chunks):
            lexical_score = raw_lexical[index] / max_lexical
            title_tokens = set(tokenize(chunk["title"]))
            title_coverage = (
                len(query_token_set & title_tokens) / len(title_tokens)
                if title_tokens else 0.0
            )
            normalized_title = normalize(chunk["title"]).replace("_", " ")
            exact_title = bool(normalized_title and normalized_title in normalized_query)
            lexical_score = min(1.0, lexical_score + 0.35 * title_coverage + (0.35 if exact_title else 0.0))
            semantic_score = 0.0
            if query_vector is not None and chunk.get("embedding"):
                semantic_score = max(0.0, cosine(query_vector, chunk["embedding"]))
            final_score = 0.45 * lexical_score + 0.55 * semantic_score if query_vector is not None else lexical_score
            if final_score < min_score:
                continue
            hits.append(
                SearchHit(
                    id=chunk["id"],
                    title=chunk["title"],
                    source=chunk["source"],
                    kind=chunk["kind"],
                    content=chunk["content"],
                    score=round(final_score, 6),
                    lexical_score=round(lexical_score, 6),
                    semantic_score=round(semantic_score, 6),
                    metadata=chunk.get("metadata", {}),
                )
            )
        return sorted(hits, key=lambda item: (-item.score, item.title))[: max(1, min(top_k, 20))]

    @staticmethod
    def format_context(hits: list[SearchHit], max_chars: int = 8000) -> str:
        blocks: list[str] = []
        size = 0
        for rank, hit in enumerate(hits, start=1):
            block = f"[SOURCE {rank}] {hit.title}\nPath: {hit.source}\n{hit.content.strip()}"
            if size + len(block) > max_chars:
                break
            blocks.append(block)
            size += len(block)
        return "\n\n".join(blocks)
