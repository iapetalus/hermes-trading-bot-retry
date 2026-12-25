# Trial events vs SEC filings

Checked 2026-12-24. Window: 60 days before to 10 days after each record's posting date. Forms: 8-K, 6-K, 10-Q, 10-K, 20-F.

| Ticker | Event | Posted | What the filings showed | Reading |
|---|---|---|---|---|
| ONWRF | NCT05941819 | 2026-12-22 | no filing in the window at all (files as a foreign private issuer) | no mention |
| BNTX | NCT04486378 | 2026-12-22 | only hit was 'treatment discontinuation' from adverse events | false positive |
| ISRG | NCT03849820 | 2026-12-22 | one filing in the window, nothing about the trial | no mention |
| AMGN | NCT05111626 | 2026-12-21 | only hits were 'impairment' of intangible assets and ordinary program language | false positive |
| SRPT | NCT04004065 | 2026-12-21 | only hit was 'suspended' about state net operating losses | false positive |
| REGN | NCT06421636 | 2026-12-18 | 10-Q (2026-10-30): 'we discontinued further clinical development of ... REGN7999 ... in iron overload in beta-thalassemia' | disclosed a month earlier |
| CGTX | NCT05893537 | 2026-12-18 | 10-Q (2026-11-05) lists this trial by NCT id with status 'concluded' | disclosed a month earlier |
| UTHR | NCT05203510 | 2026-12-17 | only hit was 'suspend' about a share repurchase program | false positive |
| AMGN | NCT03392064 | 2026-12-17 | only hits were 'impairment' of intangible assets and ordinary program language | false positive |

## What this means

- Two of nine were genuinely disclosed, both in 10-Qs filed about a month before the registry record changed. The registry is a lagging mirror, not a leak.
- Five were plain keyword false positives. Matching on 'termination' language without reading the passage is worthless.
- Two had no relevant filing, but both are companies that file rarely, so that is weak evidence of silence, not proof.
- Cognition's 10-Q carries a table of its trials with NCT ids and statuses. That table is a machine-readable disclosure record that updates quarterly, and it is a better starting point than the registry feed alone.
