# Private QA replica of Datasette #1681

This opt-in backend profile is only for the reviewed functional numeric-filter fixture. It is not private-repository execution. GitHub is used to read identity and resolve commits/trees; the runner never clones or executes anything from the private repository.

## Enrollment contract

Use `--self-host-qa-replica BASELINE_COMMIT CANDIDATE_COMMIT` with `--self-host`, a separate private `--state-dir`, local console sign-in (`--operators-file`), and the existing `--self-host-datasette-git-dir` / `--self-host-datasette-python` staged runtime. Both arguments must be distinct, full lowercase private fixture commit SHA-1s, neither an upstream commit. This local configuration is the opt-in; no request can enroll, alter pins, or change the repo/issue. GitHub read access is configured separately. Do not paste credentials into the UI or command arguments.

| Identity | Required value |
|---|---|
| Repository | `degenerateuser/patchtrial-e2e-qa`, GitHub repository ID `1482403090`, private |
| Issue | Same repository, issue `#1`, GitHub issue ID `6773389717` |
| Original/private baseline | Operator-enrolled commit; exact Git tree `49eb7aca66f6173541c840ee65bca0272dc5aca9` |
| Developer/private candidate | Different branch in the same repo, resolves to the enrolled candidate commit; exact Git tree `afe9e9c9884dbfbc750784fa70c9941d0e4f58b8` |
| Separately staged upstream baseline | `simonw/datasette` commit `f40d838429f0c3ef963bb1561024b630f5f24804` |
| Separately staged upstream reference | `simonw/datasette` commit `82ed8d47f9c45c3ca3a28f58c66efdcf0e3640fd` |

The private baseline may be supplied as the exact commit or a branch that resolves to it. Without exact identity and pin matches the private issue stays `NEEDS_RECIPE`, with no model draft ticket. No model call or provider input occurs in this profile.

The operator reported these approved fixture refs: `patchtrial-qa-baseline` at `7990067081bd25e8bb0d64d698b0be5b45284470` and `patchtrial-qa-developer-fix` at `aa0af5cef57022b20669d57512406945d44e4f30`. Pass those two commits to the opt-in flag. Their GitHub metadata and tree equality are checked at intake and selection; this document does not claim a new live check.

## HTTP and receipt contract

Use the existing `/api/self-host/intake`, `/approve`, `/candidate`, and `/verify`. The candidate uses `source: "developer"` and `developer: {"kind":"github_branch","branch":"…"}`. The private profile offers only `github_branch`, never a folder/snapshot, and issues no candidate token for an unreviewed resolved head. Review binds the exact resolved commits and trees, not whichever commit a branch later points to.

The intake plan keeps `case_id: "datasette-1681"`, with `profile: "datasette-1681-qa-replica"`. Its `baseline_commit` and `reference_commit` are the **private** pins. Its `runtime_comparison` separately contains `kind: "canonical-upstream-tree-equivalent"`, `repository: "simonw/datasette"`, `issue_number`, `github_id`, and `baseline` / `reference` objects with the **upstream** `commit`, corresponding Git `tree`, and checked app `archive_sha256` for each role. The approval binds that full plan. The selected developer candidate and decision identify the private commit and tree; the decision also binds `runtime_comparison_sha256`. The capture and `source_archive_sha256` are from the canonical upstream runtime only. Receipts do not include credentials or issue prose.

`VERIFIED` means the enrolled private commits reported the same trees as the reviewed upstream pair, and the **staged upstream** comparison reproduced the bug and verified the fix against the fixed, synthetic SQLite oracle. It does not mean private source was executed or private CI ran. The downloaded JSON can be checked without network, GitHub credentials, models, or any replay:

```sh
python -m patchtrial verify-self-host-replica RECEIPT --sha256 RECEIPT_SHA256 \
  --baseline-commit BASELINE_COMMIT --candidate-commit CANDIDATE_COMMIT
```

Use the two pins from the operator's independently reviewed fixture configuration and the checksum from the verification response. The verifier rechecks provenance and recomputes the verdict; incomplete evidence remains `HOLD`. Until the authorized owner verifies the real published fixture, local tests of the private source boundary use simulated GitHub metadata only.
