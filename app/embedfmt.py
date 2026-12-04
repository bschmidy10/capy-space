"""Text prefixes for the local search (embedding) model.

The app writes nomic-style prefixes everywhere ("search_query: …" / "search_document: …"); this turns them into what
the configured model was trained with. EmbeddingGemma (1 and 2): "task: search result | query: …" and
"title: none | text: …". Changing the model means re-embedding everything (see myrecall.reembed_if_model_changed).
"""
from __future__ import annotations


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
