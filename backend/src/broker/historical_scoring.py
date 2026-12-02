"""Frozen decisions for already accepted v3 to v6 queues and historical comparisons."""
from typing import Protocol

SCORING_VERSION = "grouped-24-v6-experimental-1"
# Each group contributes its strongest agreeing rule, with document caps 8/5/5/5/1.
V4_GROUPS = (
    ((1, 8), (2, 8), (3, 6), (4, 6)),
    ((5, 5), (6, 3), (7, 3), (8, 3), (9, 3)),
    ((10, 5), (12, 4)),
    ((11, 5), (13, 4)),
    ((14, 1),),
)
# The first 14 positions retain their definitions. Four fallbacks stay within G1.
GROUPS = (V4_GROUPS[0] + ((15, 6), (16, 6), (17, 6), (18, 6)), *V4_GROUPS[1:])
SCHEMES = {
    "v6": (20, GROUPS, SCORING_VERSION),
    "v5": (18, GROUPS, "grouped-24-v5-1"),
    "v4": (14, V4_GROUPS, "grouped-24-v4-1"),
}
# Frozen for previously accepted v3 queue entries and baseline evaluation only.
LEGACY_V3_GROUPS = (
    ((1, 4), (2, 2), (3, 4), (4, 4)),
    ((5, 5), (6, 2), (7, 5), (21, 5), (22, 2), (23, 5)),
    ((8, 3), (9, 3), (10, 3), (11, 1)),
    ((12, 4), (13, 3), (14, 4)),
    ((15, 2), (16, 1), (17, 2), (18, 2)),
    ((19, 6), (20, 6), (24, 6), (25, 6)),
)


def scheme_definition(version):
    """Historical queues and assessments retain their original layout and weights."""
    if version == "v3":
        return 25, LEGACY_V3_GROUPS, "grouped-24-v2"
    return SCHEMES.get(version, (0, GROUPS, "unsupported"))


# Experimental decision path; these rules do not add points to the 24-point score.
FALLBACK_RULES = (
    ("A_dual_ids_dob", (1, 2)),
    ("B_dual_ids_phone", (15, 16)),
    ("C_dual_ids_email", (17, 18)),
    ("D_initial_dob_postcode_phone", (19,)),
    ("E_first_phone_email", (20,)),
)


class Scorer(Protocol):
    def score(self, left, right) -> dict: ...


class WeightedScorer:
    def score(self, left, right):
        compatible = all(getattr(left, k) == getattr(right, k) for k in ("token_version", "key_id", "method"))
        count, groups, scoring_version = scheme_definition(left.token_version)
        compatible &= left.token_version in {"v3", "v4", "v5", "v6"}
        lengths = (20, 25) if left.token_version == "v3" else (count,)
        compatible &= len(left.tokens) in lengths and len(right.tokens) in lengths
        matches = [i + 1 for i, (a, b) in enumerate(zip(left.tokens, right.tokens)) if compatible and a and a == b]
        scores = []
        for group in groups:
            scores.append(max([weight for position, weight in group if position in matches], default=0))
        total = sum(scores)
        weighted = "match" if total >= 12 and sum(v > 0 for v in scores) >= 2 else "review" if total >= 6 else "below_threshold"
        fallbacks = [name for name, positions in FALLBACK_RULES
                     if compatible and left.token_version == "v6" and set(positions).issubset(matches)]
        classification = "match" if fallbacks else weighted
        basis = "incompatible" if not compatible else "weighted_score" if weighted == "match" else "fallback_rule" if fallbacks else "insufficient_evidence"
        return {"scoring_version": scoring_version, "score": total, "matched_tokens": matches, "group_scores": scores,
                "compatible": compatible, "classification": classification,
                "weighted_classification": weighted, "decision_basis": basis, "fallback_rules": fallbacks}
