"""Text prefixes for the local search (embedding) model.

The app writes nomic-style prefixes everywhere ("search_query: …" / "search_document: …"); this turns them into what
the configured model was trained with. EmbeddingGemma (1 and 2): "task: search result | query: …" and
"title: none | text: …". Changing the model means re-embedding everything (see myrecall.reembed_if_model_changed).
"""
from __future__ import annotations

import re

import numpy as np

import shieldlocal

PREFIX = re.compile(r"search_(?:query|document): ")


def family(model: str) -> str:
    return "gemma" if "gemma" in (model or "").lower() else "nomic"


def adapt(texts: list[str], model: str) -> list[str]:
    if family(model) != "gemma":
        return texts
    out = []
    for t in texts:
        if t.startswith("search_query: "):
            t = "task: search result | query: " + t[len("search_query: "):]
        elif t.startswith("search_document: "):
            t = "title: none | text: " + t[len("search_document: "):]
        out.append(t)
    return out


def _halves(text: str) -> tuple[str, str]:
    """Two parts of a text, cut at a space near the middle where there is one. Both keep the search prefix."""
    found = PREFIX.match(text)
    prefix = found[0] if found else ""
    body = text[len(prefix):]
    middle = len(body) // 2
    cut = body.rfind(" ", middle // 2, middle) + 1 or middle
    return prefix + body[:cut], prefix + body[cut:]


def vectors(texts: list[str], post) -> np.ndarray:
    """One unit vector per text. `post` sends a list of texts to the model and returns their vectors.

    The model takes 2,048 tokens per text and refuses the whole request when one text has more. How many characters
    that is depends on the text (prose ~4 a token; code, numbers and some scripts near 1), so only the model can tell:
    on a refusal, find the long text by halving the request, then embed that text in parts and average them.
    """
    try:
        v = np.asarray(post(texts), dtype=np.float32)
    except shieldlocal.TooLong:
        if len(texts) > 1:
            middle = len(texts) // 2
            return np.concatenate([vectors(texts[:middle], post), vectors(texts[middle:], post)])
        if len(texts[0]) < 200:  # can't be the length: don't halve forever
            raise
        parts = _halves(texts[0])
        weights = np.array([[len(p)] for p in parts], dtype=np.float32)
        v = (vectors(list(parts), post) * weights).sum(axis=0, keepdims=True)
    return v / np.maximum(np.linalg.norm(v, axis=1, keepdims=True), 1e-6)
