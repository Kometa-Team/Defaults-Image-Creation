# Read-only PR integrity cutover

This replaces hosted execution with one bounded, read-only check. Rendering,
generation, People processing, publication, recovery exercises and functional
regression remain external. Passing this check never approves execution,
publication or cleanup. Independently supplied maintainer-approved revisions
remain mandatory at the existing security-sensitive operational entrypoints.

## Trust and coverage

`pr-integrity.yml` uses `pull_request_target`, with only `contents: read` and
`pull-requests: read`. It has no checkout, candidate imports, candidate dependency
installation, caches, workflow artifacts, publication credentials or writes.
The inline loader authenticates the verifier's Git blob from the exact main
base revision. Candidate code, including edits to the verifier, is data only.
The authenticated API confirms the open PR's repository, base and head before
and after verification. A stale event, truncated tree, unavailable object or
ambiguous metadata fails closed. Requests, bytes, tree size and job time are
bounded. PyYAML 6.0.3 is the existing metadata parser, installed independently
of candidate requirements. Actions are pinned by commit.

The trusted base tree is the authority for preserved objects. The check compares
Git object identity and mode, rather than fetching or rendering the entire image
library. Existing artwork/fonts, historical receipt/pin inventories, compressed
evidence and publication/recovery records cannot change or disappear. Catalog
index/ledger envelopes, ownership, original UUIDs and reservations remain
consistent; changed definitions preserve historical identities and source
bindings. New reservations require matching definitions, unique UUIDs, confined
output paths and verified source hashes. Only changed catalog YAML is parsed.
New candidate approval/publication claims cannot authorize an operation.

Changed files must be regular Git blobs with mode 100644. Unsafe paths, portable
path collisions, symlink/gitlink/executable substitutions and changes to Git
attributes/submodule authority are rejected. The integrity workflow cannot be
edited by a candidate; deletion of the exact 16 retired workflows is permitted.
Current source changes do not need historical successor receipts. Original
historical objects remain in Git, with their receipts unchanged; external
historical verification authenticates those originals. This lightweight check
does not rerun the historical verification chain or qualify changed software.

This is intentionally conservative about evidence/artwork changes. A future
legitimate replacement needs an independently reviewed change to trusted policy
before it can pass, never a PR-authored exception/approval manifest. Nothing in
this cutover changes destination-repository publication behavior.

## Exact workflow removal inventory

All 16 files below are removed together in the integration PR, after the focused
security tests pass. Job counts include matrix expansion, before paths/conditions
and dependency cancellation; they are potential jobs, not observed execution.

| `.github/workflows/` file | Job templates | Maximum jobs | Protection retained / external responsibility |
| --- | ---: | ---: | --- |
| catalog-reservations-validation.yml | 1 | 2 | UUID/ownership/preimage metadata in integrity; reservation functional tests external |
| default-poster-validation.yml | 6 | 45 | Artwork/source evidence protected; rendering, negative functional tests and historical library checks external |
| dependency-provenance-validation.yml | 1 | 2 | Receipts and modes immutable; original provenance verification external |
| lifecycle-m6-validation.yml | 2 | 11 | Publication/recovery evidence immutable; lifecycle and recovery tests external |
| lifecycle-m7-validation.yml | 2 | 11 | Same evidence protection; recovery regression external |
| people-bulk-validation.yml | 2 | 3 | Source/evidence boundary retained; People processing/batching external |
| people-grayscale-sweeper.yml | 1 | 2 | Sweeper code is reviewed source; all image processing external |
| people-job-retention.yml | 1 | 2 | Approved-revision cleanup authentication, seven destination trees, receipts and recovery safeguards remain operational; cleanup external |
| people-storage-validation.yml | 1 | 2 | Publication/recovery records protected; storage/recovery tests external |
| phase5-m2-validation.yml | 2 | 3 | Evidence immutable; functional validation external |
| phase5-m3-validation.yml | 2 | 7 | Evidence immutable; functional validation external |
| phase5-m4-validation.yml | 2 | 31 | Source pins immutable; functional/contract validation external |
| phase5-m5-validation.yml | 2 | 75 | Historical identities immutable; full categories regression external |
| phase5-m6-validation.yml | 2 | 65 | Adoption/evidence source pins immutable; functional adoption regression external |
| phase6-playlist-validation.yml | 2 | 4 | Canonical approval/transport evidence immutable; staging/review/transport tests external |
| playlist-v2-validation.yml | 1 | 2 | Historical identity/approved assets immutable; renderer regression external |
| **Total** | **30** | **267** | **Replacement: one job, five-minute timeout** |

Actual runtime savings have not been measured on GitHub. The maximum job count
falls from 267 to 1 (99.6%); actual savings depend on filters and skipped jobs.
There is no hosted Windows/Linux regression matrix in the replacement.

## Compatibility and intentionally retired failures

People PR #79 is preserved at `0b6fbc11055e70f2bdf256ebdfb71fafca326278`;
Defaults PR #80 at `1a7de736e9bb20c6f30638b82b3aed26cf81816f`.
Neither branch is rewritten or automatically merged. Their legacy failures
(`Incomplete combined successor diff`, `Unreviewed startup-retention successor`
and `Unreviewed README publication successor`) freeze current software/test bytes
to historical admission chains. Those gates are retired, not repaired. Historical
receipts, source objects, physical hash and file-mode proofs are not rewritten.

The activation production inventory in #80 also lists the old Default validation
workflow. Removing that workflow needs one actual runtime compatibility change:
authenticate that original member from its pinned Git objects, without requiring
it as a live executable file. All live production members still receive physical
byte and regular-file checks, and the independent activation AST guard remains.
This is limited to that inventory's original workflow member; no arbitrary source
exception or admission successor is introduced. Adoption has no workflow members,
and neither inventory overlaps #79's changed production sources.

## Safe integration sequence (owner actions; no automatic merge)

1. Review and merge the additive bootstrap PR first. It adds the trusted verifier,
   its focused tests and the new workflow while retaining the original 16. The
   new check cannot authenticate its own first introduction: the base lacks the
   verifier. Owner review of this bootstrap is the trust-establishment step.
   Old successor-admission failures during bootstrap are expected. Do not spend
   regression time making those obsolete gates green.
2. Review the separate combined integration PR containing the exact #79/#80 tips,
   the narrow activation inventory correction and the 16 workflow deletions.
   Initially its base is the bootstrap branch. After bootstrap reaches main,
   retarget it to main and refresh against that exact trusted base. This triggers
   the base-owned verifier against the combined head. Review the complete diff
   and external evidence, including the acknowledged full-regression gaps.
3. Confirm the `PR integrity` run validates the latest actual base/head. Confirm
   repository Actions policy permits `pull_request_target` and the check appears
   in the PR merge checks. Only then retire old required-status contexts and,
   where supported, require `PR integrity` from GitHub Actions alongside existing
   owner review. No permissions, branch rules or repository settings are changed
   by this implementation. Do not merge if the trusted check is absent or stale.
4. Merge the combined cutover atomically after owner approval; do not separately
   merge #79/#80 afterward. Their exact source commits are retained in the merge
   graph. The owner may close the original drafts as integrated/superseded.
5. External operators explicitly approve the actual resulting merged commit for
   sensitive operations. Squash/rebase/merge can produce a different SHA: neither
   main nor an enrollment record implicitly rotates approval. Stale or missing
   approval continues to reject execution. PR-first publication work remains a
   separate, later change.

The authenticated account has push permission, not maintain/admin. Effective
main rules returned an empty list and classic protection returned 404; that is
not sufficient visibility to certify owner-level branch protection. Owner
confirmation of required checks/review enforcement is a cutover gate. Hosted
behavior cannot be qualified before the bootstrap is on main. No manual API
check/status writes or new approval infrastructure are introduced to work around
it. GitHub documents eligible workflow events and required-check behavior in
[required status check troubleshooting](https://docs.github.com/en/pull-requests/how-tos/merge-and-close-pull-requests/troubleshooting-required-status-checks)
and [pull_request_target security](https://docs.github.com/en/actions/reference/security/securely-using-pull_request_target).

## External focused verification

From a trusted copy of the bootstrap, with the repository's Python environment:

```
python -B -m pytest -q -p no:cacheprovider tests/test_pr_integrity.py
python -I tools/pr_integrity.py --git-dir PATH_TO_REPOSITORY --base BASE_SHA --head HEAD_SHA
```

The second command reads exact Git objects without checking out or importing
candidate code. SHA arguments must come from independently checked PR/base
records. It reports integrity only, never approval. See `CI_CUTOVER_RESULTS.md`
for platform-specific evidence and remaining gaps. Existing #79/#80 focused and
regression evidence remains associated with its original SHA, not automatically
relabelled as qualification of the combined candidate.

## Rollback

Before merge, a failed check blocks cutover; retain existing workflows until the
focused tests and owner review pass. After merge, revert the combined cutover
commit if integrity behavior or external operation is broken. Restore retired
required contexts only with their workflows; avoid leaving impossible required
checks. Bootstrap can remain as read-only verification. Rollback never deletes
recovery state, receipts, approved artwork or historical objects, and never grants
execution authority to an unapproved revision. Explicit operator approval of the
chosen rollback revision is still required for sensitive operations.
