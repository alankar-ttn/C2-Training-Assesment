"""Dense retrieval (bge-small) + cross-encoder rerank, with team filtering applied before scoring."""
import os

import numpy as np
from fastembed import TextEmbedding
from fastembed.rerank.cross_encoder import TextCrossEncoder

EMBED_MODEL = os.getenv("EMBED_MODEL", "BAAI/bge-small-en-v1.5")
RERANK_MODEL = os.getenv("RERANK_MODEL", "Xenova/ms-marco-MiniLM-L-6-v2")
# Cross-encoder logit below which a chunk is treated as "not relevant" (tuned on eval/questions.json).
MIN_SCORE = float(os.getenv("MIN_RERANK_SCORE", "0"))
# Few threads + small batches keep ONNX memory low enough for a small Docker VM.
THREADS = int(os.getenv("ONNX_THREADS", "2"))

_embedder = None
_reranker = None


def models():
    global _embedder, _reranker
    if _embedder is None:
        _embedder = TextEmbedding(EMBED_MODEL, threads=THREADS)
        _reranker = TextCrossEncoder(RERANK_MODEL, threads=THREADS)
    return _embedder, _reranker


def allowed_teams(team: str) -> set[str]:
    return {"all", team}


def chunk_text(c: dict) -> str:
    return f"{c['title']} > {c['section']}\n{c['text']}"


class Index:
    def __init__(self, chunks: list[dict]):
        self.chunks = chunks
        emb, _ = models()
        self.vectors = np.array(list(emb.passage_embed([chunk_text(c) for c in chunks], batch_size=16)))

    def search(self, query: str, team: str, k: int = 5, candidates: int = 20, min_score: float = MIN_SCORE):
        emb, rr = models()
        teams = allowed_teams(team)
        # Access control: restricted chunks are removed before any scoring happens.
        idx = [i for i, c in enumerate(self.chunks) if c["team"] in teams]
        if not idx or not query.strip():
            return []
        q = np.array(list(emb.query_embed([query]))[0])
        dense = self.vectors[idx] @ q
        top = [idx[i] for i in np.argsort(-dense)[:candidates]]
        scores = list(rr.rerank(query, [chunk_text(self.chunks[i]) for i in top], batch_size=8))
        ranked = sorted(zip(top, scores), key=lambda x: -x[1])
        return [{**self.chunks[i], "score": round(float(s), 3)} for i, s in ranked[:k] if s >= min_score]

    def best_sentences(self, query: str, text: str, n: int = 2) -> str:
        """Extractive fallback answer: the sentences of `text` that best match the query."""
        import re
        _, rr = models()
        sents = [s.strip() for s in re.split(r"(?<=[.!?])\s+|\n+", text) if len(s.strip()) > 3]
        if not sents:
            return text
        scores = list(rr.rerank(query, sents))
        keep = sorted(np.argsort(scores)[::-1][:n])
        return " ".join(sents[i] for i in keep)
