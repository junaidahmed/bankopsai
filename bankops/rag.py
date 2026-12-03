"""Runbook retrieval: LangChain splitter + FAISS.

Embeddings are a local TF-IDF-weighted hashing vector, so retrieval is free, offline and
deterministic. It is lexical, not semantic; swap `Embedder` for a model-based one to change that.
"""
import hashlib
import math
import re
from collections import Counter
from pathlib import Path

from langchain_community.vectorstores import FAISS
from langchain_core.embeddings import Embeddings
from langchain_text_splitters import MarkdownHeaderTextSplitter

STOP = set(("the a an and or of to in on for is are was be with at by from this that it as if "
            "not no error warn info after before then when").split())


def tokens(text: str) -> list[str]:
    words = re.findall(r"[a-z]+", re.sub(r"([a-z])([A-Z])", r"\1 \2", text).lower())
    return [w.rstrip("s") if len(w) > 3 else w for w in words if w not in STOP and len(w) > 1]


class Embedder(Embeddings):
    DIM = 2048

    def __init__(self, corpus: list[str]):
        df = Counter(t for doc in corpus for t in set(tokens(doc)))
        self.idf = {t: math.log((1 + len(corpus)) / (1 + n)) + 1 for t, n in df.items()}

    def embed_query(self, text: str) -> list[float]:
        vec = [0.0] * self.DIM
        for token, count in Counter(tokens(text)).items():
            slot = int(hashlib.md5(token.encode()).hexdigest(), 16) % self.DIM
            vec[slot] += (1 + math.log(count)) * self.idf.get(token, 0.5)
        norm = math.sqrt(sum(v * v for v in vec)) or 1.0
        return [v / norm for v in vec]

    def embed_documents(self, texts: list[str]) -> list[list[float]]:
        return [self.embed_query(t) for t in texts]


class KnowledgeBase:
    def __init__(self, folder: str | Path):
        splitter = MarkdownHeaderTextSplitter([("#", "title"), ("##", "section")])
        self.chunks: dict[str, str] = {}
        for path in sorted(Path(folder).glob("*.md")):
            for doc in splitter.split_text(path.read_text(encoding="utf-8")):
                title = doc.metadata.get("title", path.stem)
                section = doc.metadata.get("section", "Overview")
                ref = f"runbook:{path.name}#{section}"
                self.chunks[ref] = f"{title}\n{section}\n{doc.page_content}"
        if not self.chunks:
            raise ValueError(f"No runbooks found in {folder}")
        texts = list(self.chunks.values())
        self.store = FAISS.from_texts(
            texts, Embedder(texts), metadatas=[{"ref": r} for r in self.chunks]
        )

    def search(self, query: str, k: int = 3) -> list[dict]:
        """Return the best section from each of the top-k distinct runbooks."""
        results, seen = [], set()
        for doc in self.store.similarity_search(query, k=len(self.chunks)):
            ref = doc.metadata["ref"]
            name = ref.split("#")[0]
            if name not in seen:
                seen.add(name)
                whole = "\n".join(
                    t for r, t in self.chunks.items() if r.startswith(name + "#"))
                results.append({"ref": ref, "text": whole[:1200]})
            if len(results) == k:
                break
        return results
