"""Current 11-token scoring with no fallback or mandatory Group B contribution."""
from typing import Protocol
from . import historical_scoring

TOKEN_VERSION = "v7"
SCORING_VERSION = "grouped-23-v7-3"
THRESHOLD_MATCH = 10
THRESHOLD_REVIEW = 6
GROUP_LABELS = ("A", "B", "C", "D")
GROUPS = (
    ((1, 8), (2, 7), (3, 8), (4, 7)),
    ((5, 4), (6, 3), (9, 3), (10, 3), (11, 5)),
    ((7, 5),),
    ((8, 5),),
)
MAX_SCORE = sum(max(weight for _, weight in group) for group in GROUPS)


def scheme_definition(version):
    if version == TOKEN_VERSION:
        return 11, GROUPS, SCORING_VERSION
    return historical_scoring.scheme_definition(version)


class Scorer(Protocol):
    def score(self, left, right) -> dict: ...


class WeightedScorer:
    def score(self, left, right):
        # Accepted historical queues keep their original interpretation.
        # New API submissions are restricted to v7 by the input validators.
        if left.token_version != TOKEN_VERSION:
            return historical_scoring.WeightedScorer().score(left, right)
        compatible = (
            all(getattr(left, key) == getattr(right, key)
                for key in ("token_version", "key_id", "method"))
            and len(left.tokens) == 11 and len(right.tokens) == 11
        )
        matches = [i + 1 for i, (a, b) in enumerate(zip(left.tokens, right.tokens))
                   if compatible and a and a == b]
        scores = [max((weight for position, weight in group if position in matches), default=0)
                  for group in GROUPS]
        total = sum(scores)
        classification = ("match" if compatible and total >= THRESHOLD_MATCH
                          else "review" if compatible and total >= THRESHOLD_REVIEW
                          else "below_threshold")
        return {"scoring_version": SCORING_VERSION, "score": total,
                "max_score": MAX_SCORE, "group_labels": list(GROUP_LABELS),
                "matched_tokens": matches, "group_scores": scores,
                "compatible": compatible, "classification": classification,
                "decision_basis": "incompatible" if not compatible else "weighted_score"}
