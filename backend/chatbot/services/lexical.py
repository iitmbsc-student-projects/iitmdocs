"""Lexical reranking for FAQ question search.

Dense question-to-question search alone is unreliable for short questions. The
embedding model scores the *topic* of a question well but is nearly blind to the
interrogative that decides which FAQ is being asked for: "When is paradox?" comes
back closest to "What is paradox event?" instead of "When is the Paradox
conducted?" (issue #204).

This module scores how much of the question's wording appears in each candidate
question and adds that to the cosine score, so a question that repeats the
user's words ("when", "is", "paradox") outranks one that only shares the topic.
Rare words count more than common ones, and stop words are kept, because "when"
versus "what" is exactly the signal being thrown away.

The cosine score itself is never rewritten - the returned `cosine_similarity`
stays the value the database computed - only the order of the rows changes.
"""
from __future__ import annotations

import math
import re
from collections import Counter
from typing import Sequence

# Words are compared case-insensitively and without punctuation. Stop words are
# deliberately NOT removed: "when" vs "what" is the signal that decides between
# two FAQs about the same topic.
_WORD_RE = re.compile(r"[a-z0-9]+")

# How much a candidate's wording coverage may add to its cosine score. Cosine
# similarities between FAQ questions sit in a narrow band - the four "paradox"
# questions all land between 0.61 and 0.81 - so this term is deliberately on the
# scale of the gaps it is meant to break. Tuned on the labelled query set in the
# issue write-up: 0.05 fixes the reported pair and improves top-1 hits from 9/12
# to 11/12; 0.08 and above start losing queries where the extra word overlap is
# coincidental.
LEXICAL_WEIGHT = 0.05

# The dense search fetches this many rows before reranking, so the reranker has
# something to choose from. Never smaller than the number of rows asked for.
MIN_CANDIDATES = 20
CANDIDATE_MULTIPLIER = 4


def tokenize(text: str) -> list[str]:
    """Split one question into lowercase word tokens.

    Example: tokenize("When is the Paradox conducted?") is
    ["when", "is", "the", "paradox", "conducted"].
    """
    return _WORD_RE.findall((text or "").lower())


def _inverse_document_frequencies(documents: Sequence[Sequence[str]]) -> dict[str, float]:
    """Score every token of `documents` by how rare it is in those documents.

    Example: for two documents where "paradox" appears in both and "conducted" in
    one, "conducted" gets the higher weight.
    """
    document_frequency = Counter()
    for tokens in documents:
        document_frequency.update(set(tokens))
    total = len(documents) or 1
    return {
        term: math.log(1 + (total - seen + 0.5) / (seen + 0.5))
        for term, seen in document_frequency.items()
    }


def coverage_scores(
    query: str,
    documents: Sequence[Sequence[str]],
    corpus: Sequence[Sequence[str]] | None = None,
) -> list[float]:
    """Score how much of `query`'s wording each document repeats, in 0..1.

    The score is the share of the query's total term weight that the document
    contains, so 1.0 means every word the user typed appears in the candidate and
    0.0 means none of them do. Term weights come from `corpus` when it is given
    and from `documents` otherwise; passing the whole FAQ pool keeps the score
    stable no matter how many candidates the dense search happened to return.

    Example: coverage_scores("when is paradox", [["what", "is", "paradox", "event"],
    ["when", "is", "the", "paradox", "conducted"]]) scores the second 1.0 and the
    first below it, because only the second contains "when".
    """
    query_terms = tokenize(query) if isinstance(query, str) else list(query)
    weights = _inverse_document_frequencies(corpus if corpus is not None else documents)
    query_weight = sum(weights.get(term, 0.0) for term in set(query_terms))
    if not query_terms or query_weight <= 0:
        return [0.0 for _ in documents]

    scores: list[float] = []
    for tokens in documents:
        present = set(tokens)
        matched = sum(weights.get(term, 0.0) for term in set(query_terms) if term in present)
        scores.append(matched / query_weight)
    return scores


def rerank(
    query: str,
    rows: Sequence[dict],
    limit: int,
    question_key: str = "question",
    corpus: Sequence[str] | None = None,
) -> list[dict]:
    """Order FAQ rows by cosine similarity plus how much of the question they repeat.

    Rows keep their original `cosine_similarity`; only their order can change.
    Fewer than `limit` rows are returned when fewer were passed in. `corpus` is
    the pool the term weights are measured against, normally every question the
    programme can see.

    Example: rerank("When is paradox?", [{"question": "What is paradox event?",
    "cosine_similarity": 0.8126}, {"question": "When is the Paradox conducted?",
    "cosine_similarity": 0.7846}], 5) puts the second row first.
    """
    candidates = list(rows)
    if len(candidates) <= 1:
        return candidates[:limit]

    corpus_tokens = (
        [tokenize(question) for question in corpus] if corpus is not None else None
    )
    coverage = coverage_scores(
        query,
        [tokenize(row.get(question_key) or "") for row in candidates],
        corpus_tokens,
    )
    fused = [
        float(row.get("cosine_similarity") or 0.0) + LEXICAL_WEIGHT * score
        for row, score in zip(candidates, coverage)
    ]
    # Ties fall back to the dense order, which is the order `rows` arrived in.
    order = sorted(range(len(candidates)), key=lambda index: (-fused[index], index))
    return [candidates[index] for index in order[:limit]]
