from __future__ import annotations

import os
from typing import Iterable


class GeminiEmbedder:
    """Optional Gemini Embedding 2 adapter.

    The import is intentionally lazy so lexical RAG works without installing the
    Google SDK or configuring a paid API key.
    """

    def __init__(self, api_key: str | None = None, model: str | None = None) -> None:
        try:
            from google import genai
        except ImportError as exc:
            raise RuntimeError(
                "Install requirements-vector.txt before using Gemini embeddings"
            ) from exc
        key = api_key or os.getenv("GEMINI_API_KEY")
        if not key:
            raise RuntimeError("GEMINI_API_KEY is required for Gemini embeddings")
        self.client = genai.Client(api_key=key)
        self.model = model or os.getenv("GEMINI_EMBEDDING_MODEL", "gemini-embedding-2")

    @staticmethod
    def _document_text(text: str, title: str | None = None) -> str:
        return f"title: {title or 'none'} | text: {text}"

    @staticmethod
    def _query_text(text: str) -> str:
        return f"task: question answering | query: {text}"

    def _embed_one(self, content: str) -> list[float]:
        result = self.client.models.embed_content(model=self.model, contents=content)
        if not result.embeddings:
            raise RuntimeError("Gemini returned no embedding")
        return [float(value) for value in result.embeddings[0].values]

    def embed_documents(self, documents: Iterable[tuple[str, str]]) -> list[list[float]]:
        return [self._embed_one(self._document_text(text, title)) for title, text in documents]

    def embed_query(self, query: str) -> list[float]:
        return self._embed_one(self._query_text(query))

