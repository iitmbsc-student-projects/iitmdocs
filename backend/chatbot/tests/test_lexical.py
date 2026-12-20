"""Lexical FAQ reranking tests.

Flow: hand the reranker the row lists the dense search can produce and assert
that wording, not just topic, decides the order. No Ollama, Postgres or
embedding model is contacted - the cosine scores are the real ones measured for
issue #204, kept here as fixed inputs.
"""
from django.test import SimpleTestCase

from chatbot.services.lexical import coverage_scores, rerank, tokenize

# Measured with bge-m3 (the model the FAQ table is embedded with) for the query
# "When is paradox?". The dense order is the bug reported in issue #204: the
# "what" question wins by 0.028 even though the user asked "when".
PARADOX_ROWS = [
    {"id": 1, "question": "What is paradox event?", "answer": "a", "cosine_similarity": 0.8126},
    {"id": 2, "question": "When is the Paradox conducted?", "answer": "b", "cosine_similarity": 0.7846},
    {"id": 3, "question": "Can a qualifier student attend Paradox?", "answer": "c", "cosine_similarity": 0.6104},
    {"id": 4, "question": "Tell me more about Paradox festival", "answer": "d", "cosine_similarity": 0.6059},
]


class TokenizeTests(SimpleTestCase):
    def test_keeps_interrogatives(self):
        """Stop words carry the intent, so they must survive tokenisation."""
        self.assertEqual(
            tokenize("When is the Paradox conducted?"),
            ["when", "is", "the", "paradox", "conducted"],
        )

    def test_drops_punctuation_and_case(self):
        self.assertEqual(tokenize("What is paradox event?!"), ["what", "is", "paradox", "event"])

    def test_empty_text(self):
        self.assertEqual(tokenize(""), [])


class CoverageScoreTests(SimpleTestCase):
    def test_wording_beats_topic(self):
        """'when ... conducted' must outscore 'what ... event' for a 'when' query."""
        scores = coverage_scores(
            "When is paradox?",
            [
                tokenize("What is paradox event?"),
                tokenize("When is the Paradox conducted?"),
            ],
        )
        self.assertEqual(scores[1], 1.0)
        self.assertLess(scores[0], 1.0)

    def test_no_overlap_scores_zero(self):
        scores = coverage_scores("placement", [tokenize("When is the Paradox conducted?")])
        self.assertEqual(scores, [0.0])

    def test_empty_query_scores_zero(self):
        self.assertEqual(coverage_scores("", [tokenize("anything")]), [0.0])

    def test_score_does_not_depend_on_the_number_of_candidates(self):
        """A bounded score keeps the fix working whatever the shortlist looks like."""
        pair = [tokenize("What is paradox event?"), tokenize("When is the Paradox conducted?")]
        self.assertEqual(coverage_scores("when is paradox", pair)[1], 1.0)
        self.assertEqual(coverage_scores("when is paradox", pair * 5)[1], 1.0)

    def test_corpus_keeps_weights_stable_across_shortlists(self):
        """Passing the whole FAQ pool is what makes the weight pool-independent."""
        corpus = [
            tokenize("What is paradox event?"),
            tokenize("When is the Paradox conducted?"),
            tokenize("Can a qualifier student attend Paradox?"),
            tokenize("Tell me more about Paradox festival"),
        ]
        pair = corpus[:2]
        self.assertEqual(coverage_scores("when is paradox", pair, corpus),
                         coverage_scores("when is paradox", corpus, corpus)[:2])


class RerankTests(SimpleTestCase):
    def test_issue_204_pair_is_reordered(self):
        """The regression this module exists for: the 'when' FAQ must come first."""
        ordered = rerank("When is paradox?", PARADOX_ROWS, 5)
        self.assertEqual(ordered[0]["question"], "When is the Paradox conducted?")
        self.assertEqual(ordered[1]["question"], "What is paradox event?")

    def test_cosine_scores_are_never_rewritten(self):
        ordered = rerank("When is paradox?", PARADOX_ROWS, 5)
        by_id = {row["id"]: row["cosine_similarity"] for row in ordered}
        self.assertEqual(by_id, {1: 0.8126, 2: 0.7846, 3: 0.6104, 4: 0.6059})

    def test_returns_at_most_the_requested_number_of_rows(self):
        self.assertEqual(len(rerank("When is paradox?", PARADOX_ROWS, 2)), 2)

    def test_no_rows(self):
        self.assertEqual(rerank("When is paradox?", [], 5), [])

    def test_single_row_is_returned_unchanged(self):
        self.assertEqual(rerank("When is paradox?", PARADOX_ROWS[:1], 5), PARADOX_ROWS[:1])

    def test_identical_scores_keep_the_dense_order(self):
        """With no lexical signal the reranker must not shuffle the shortlist."""
        rows = [
            {"id": 1, "question": "What is the fee?", "cosine_similarity": 0.9},
            {"id": 2, "question": "When is the exam?", "cosine_similarity": 0.8},
        ]
        ordered = rerank("placement salary", rows, 5)
        self.assertEqual([row["id"] for row in ordered], [1, 2])

    def test_wording_wins_over_a_small_dense_lead(self):
        """A 0.03 dense lead is inside the noise band and must not decide alone."""
        rows = [
            {"id": 1, "question": "What is paradox event?", "cosine_similarity": 0.8126},
            {"id": 2, "question": "When is the Paradox conducted?", "cosine_similarity": 0.7846},
        ]
        self.assertEqual(rerank("when is paradox", rows, 2)[0]["id"], 2)

    def test_corpus_reorders_the_issue_204_pair(self):
        """With the real pool as the corpus, the reported pair still flips."""
        corpus = [row["question"] for row in PARADOX_ROWS]
        ordered = rerank("When is paradox?", PARADOX_ROWS, 5, corpus=corpus)
        self.assertEqual(ordered[0]["question"], "When is the Paradox conducted?")

    def test_missing_question_key_is_tolerated(self):
        rows = [
            {"id": 1, "cosine_similarity": 0.9},
            {"id": 2, "cosine_similarity": 0.8},
        ]
        self.assertEqual([row["id"] for row in rerank("when is paradox", rows, 5)], [1, 2])
