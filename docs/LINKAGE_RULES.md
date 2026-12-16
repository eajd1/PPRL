# Linkage rules

The adapter cleans and standardises hospital records locally. It constructs
the following ordered combinations, joins their components with `|` and
generates HMAC-SHA-256 tokens with the shared hospital-side secret. A
combination with any missing component produces a blank token; blank tokens
never provide match evidence. Hospitals must use the same v7 token scheme,
secret and key identifier for comparable tokens.

| Token | Combination | Group | Weight |
| --- | --- | --- | --- |
| 1 | Medicare ID, first initial, last initial | A | 8 |
| 2 | Medicare ID | A | 7 |
| 3 | Private healthcare ID, first name, last name | A | 8 |
| 4 | Private healthcare ID | A | 7 |
| 5 | First initial, last initial, date of birth | B | 4 |
| 6 | First name, last name, postcode | B | 3 |
| 7 | Phone | C | 5 |
| 8 | Email | D | 5 |
| 9 | Postcode, date of birth, first name | B | 3 |
| 10 | Postcode, date of birth, last name | B | 3 |
| 11 | First name, last name, date of birth | B | 5 |

Each group contributes only its strongest matching token. The group maxima are
8, 5, 5 and 5, for a maximum total of 23. Compatible records with a score of
10 or above qualify as a match; scores from 6 to 9 require review; lower scores
are below threshold. There is no mandatory Group B contribution. Token version,
key identifier and method must agree, and matching uses only nonblank tokens.
The broker's record and ambiguity checks still apply when assigning membership.
New submissions use v7. Stored records and queued submissions retain their
recorded scheme and scoring interpretation; compatibility scoring is needed to
process those records safely.

Input cleaning, patient consolidation and conflict review are described in
the [hospital integration guide](HOSPITAL_INTEGRATION_GUIDE.md). The test
population and measured outcomes are in
[synthetic linkage evaluation](LINKAGE_EVALUATION.md). Scores are operational
rules, not probabilities or a substitute for clinical verification.
