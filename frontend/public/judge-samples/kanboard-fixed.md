> **Synthetic sample.** These observations were constructed offline; no app was run.

## PatchTrial verification

**Case:** [Kanboard #5376: Saved estimate](https://github.com/kanboard/kanboard/issues/5376)
**Recomputed from receipt:** VERIFIED (7/7 checks passed)
**Evidence:** Retained-capture fixture

- Baseline: `86a7fff9d484f65f1620888ae51da7b27a168b03`
- Reference: `63bd9f1bb6e9b460e189592c80f014d5ea772217`

| Observation | Baseline | Reference |
| --- | --- | --- |
| Saved estimate | 0 h | 5 h |
| Task moved | Yes | Yes |
| Automatic timer started | Yes | Yes |

Not a new execution or an attestation of the runner, source, or reviewer. The check compares saved observations with pinned local fixtures and recomputes the receipt's internal hashes.
