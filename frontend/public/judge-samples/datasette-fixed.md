> **Synthetic sample.** These observations were constructed offline; no app was run.

## PatchTrial verification

**Case:** [Datasette #1681: Decimal filters](https://github.com/simonw/datasette/issues/1681)
**Recomputed from receipt:** VERIFIED (7/7 checks passed)
**Evidence:** Retained-capture fixture

- Baseline: `f40d838429f0c3ef963bb1561024b630f5f24804`
- Reference: `82ed8d47f9c45c3ca3a28f58c66efdcf0e3640fd`

| Observation | Baseline | Reference |
| --- | --- | --- |
| Greater than 2 | 5, 6 | 5, 6 |
| Greater than 3.5 | No rows | 6 |
| Greater than -2 | No rows | 2, 3, 4, 5, 6 |

Not a new execution or an attestation of the runner, source, or reviewer. The check compares saved observations with pinned local fixtures and recomputes the receipt's internal hashes.
