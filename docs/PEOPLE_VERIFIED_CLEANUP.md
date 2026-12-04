# Practical People cleanup

The default command derives retention from the paths and manifests produced by the current code. It does not need either historical audit. It reuses Workspaces, PublicationState, the shared orchestrator lease and PR46 cleanup lease; there is no new database, service or job manager.

| Producer-owned data | Rule |
| --- | --- |
| jobs/ID/.publish/ID/STYLE and jobs/ID/people_dirs/generated-style | Remove only after the existing successful publication timestamp is at least3days old, complete seven-style receipts match current GitHub, the manifest catalog hashes match, and no active/recovery reference requires the image |
| jobs/ID/input, original, .history, edge_chop_recovery, transaction binaries | Preserve original/retry/checkpoint/rollback data; no blanket age expiry |
| Failed, incomplete, active, validation-only or unregistered jobs | Preserve; report the specific blocker without disabling other eligible jobs |
| state SQLite, manifests, checkpoints, attempt/exhaustion sets | Preserve durable operational data; do not treat them as verbose logs |
| models and vendor | Keep reusable caches and dependencies |
| Persistent legacy artwork | No broad directory pruning; optional original approved inventory mode remains separate |
| Ordinary persistent text logs | Explicit whitelist,5MiB tail and3archives during locked maintenance; decision logs/CSV/JSON and existing failed-job logs excluded |
| Historical comparisons, migrations, validations, sandboxes | Outside routine pruning; no automatic deletion |

## Independent report / cleanup

From this implementation checkout:

```powershell
python -B -m create_people_posters.people_verified_cleanup --config C:/Users/bullmoose20/Defaults-Image-Creation/create_people_posters/config --report C:/Users/bullmoose20/Defaults-Image-Creation/config/people-retention-implementation/NEW-report.json
```

A report is read-only, including when state is absent. It does not reconstruct deleted publication records. Missing evidence blocks that job. It reports eligible bytes, reasons, publication deadlines and ordinary-log limits without launching a batch.

Apply adds `--apply-plan NEW-report.json --approved-commit FULL_SHA`, with a NEW output path. Obtain the full commit SHA directly from a maintainer's explicit approval through an independently trusted channel, and independently compare it with the revision they reviewed. The argument supplies that approval; an arbitrary SHA, the checkout, an enrollment record or a PR-authored file is not evidence of approval. The operator and their Python environment must be trusted. Before running any checkout code, the operator must independently check the checkout against the approved commit using trusted Git tools; a self-check cannot prevent malicious code from running before it checks itself. The worker additionally requires the local HEAD and tree to match that exact commit and the authenticated GitHub repository's commit and tree, rejects tracked changes, untracked files and hidden index entries, and rejects ignored Python source, bytecode and native modules that could shadow the People implementation. Use a clean checkout and `python -B` to avoid creating bytecode there. This verifies identity, not the maintainer's approval itself.

Approval must name the actual checked-out commit, including the final merge or squash commit where applicable. A missing approval or unavailable GitHub verification blocks apply. The worker rebuilds the plan under shared locks, requires an identical digest, rechecks current GitHub heads and local identity, and records deletion intent before each unlink. Interrupted work reconciles without double deletion or inventing reclaimed bytes. Legacy external Git submodule workspaces remain outside People processing and the source dirty check.

For the original audited jobs whose central database was removed, enrollment may explicitly reference the sealed original read-only audit export. Its exact SHA256 is pinned in the cleanup implementation. Only missing successful-job records with unchanged original manifests can use those existing receipts in memory. The worker still checks the original publication date, every current remote receipt, the seven-style cohort, exact cleanup catalog, local contents and current recovery references. Existing operational records always take priority. No database or historical manifest is reconstructed or refreshed.

Optional --approval PLAN.json selects the fixed original legacy-adoption inventory. That mode never expands to unrelated files. It is unnecessary for ordinary managed-job retention.

Ordinary log maintenance is a separate `--apply-logs --approved-commit FULL_SHA` invocation. It never rotates sel_remove_bg.log, remove_bg_birefnet.log, audit/scan/prep/sync decision logs, operational CSV sets or checkpoint/receipt JSON. Every caller must hold the same processing exclusion; no rotation during a running stage. Root logs were manually removed by the user in this session, so there is currently no root log payload to rotate.

## Routine launch and job completion

An enrollment record is not an independent implementation approval. An external scheduler can run this same command with `--apply-unattended --approved-commit FULL_SHA` and a new report path. The scheduler must obtain and configure the SHA independently from a maintainer, and the existing enrollment must explicitly mark unattended cleanup reviewed for that exact SHA. Without both, cleanup fails closed. For a new approved revision, perform a reviewed manual apply, review unattended operation for that revision, update the existing enrollment as documented for that review, and then update the scheduler's SHA. A stale SHA or changed checkout blocks cleanup. No scheduled task or service is installed by this change.

After the approved manual apply creates `state/verified-retention/enrollment.json`, the operator reviews unattended operation and explicitly sets its `unattended_reviewed` field to the JSON boolean `true`. Its `head` must already equal the approved commit recorded by that apply; do not use the enrollment as the source of the scheduler's approval. The scheduler can supply the independently approved SHA as its own environment variable and pass it as an argument, for example:

```text
# Linux: configure the environment variable in the external scheduler
python -B -m create_people_posters.people_verified_cleanup --config /path/to/config --report /path/to/new-report.json --apply-unattended --approved-commit "$PEOPLE_CLEANUP_APPROVED_COMMIT"

# PowerShell: configure the environment variable in the external scheduler
python -B -m create_people_posters.people_verified_cleanup --config C:/path/to/config --report C:/path/to/new-report.json --apply-unattended --approved-commit $env:PEOPLE_CLEANUP_APPROVED_COMMIT
```

Each scheduled invocation needs a new report path. On rotation, independently obtain the maintainer-approved new SHA, repeat the manual apply and unattended review, then update the scheduler variable; a prior enrollment or old SHA will not authorize the new revision. The variable must be supplied by the external scheduler and passed explicitly; an environment file in the checkout or production configuration is not an approval authority.

The People orchestrator's existing job retention remains separate. Verified unattended cleanup is run by the external operator or scheduler using the command above; it uses the existing shared processing lease and fails closed if another operation owns it.

The same ordinary-log whitelist and5MiB/3archive bounds apply to inactive, owned, successfully published/completed job logs during completion maintenance. Failed, retired-failed, incomplete and active job logs remain untouched. Decision logs and JSON/CSV evidence are excluded in every directory.

No Windows scheduled task or service is installed. This completion trigger replaces the previously proposed timer at the user's request. The just-finished successful job retains its full three-day window; older eligible payloads are compacted. With no subsequent job, expiry alone does not run cleanup. Independent manual cleanup remains available.

The latest bounded summary is state/verified-retention/storage-report.json: config folder sizes and file counts, eligible bytes, retained job bytes and reasons, failed-job totals and growth, ordinary-log limits, warnings, and actual cleanup results. Add --storage-report to the independent read-only command for the same summary without changing production state. Keep the existing20GiB job budget and disk-space guard.

Failed status is not an age-based deletion grant. Completion maintenance highlights retained failed payloads and accumulating bytes for review. A later success must be matched by person/TMDb identity and all seven current remote publication receipts. Compaction of an older failed job also requires an exact approved candidate list, a preserved survivor/source and recovery-reference check, and retiring that operation from retries before removing required paths. The five historical failed jobs are not silently adopted or deleted by this hook. Their removed central publication ledger is not reconstructed from status flags.

Separately approved failed compaction uses --apply-failed-plan FILE --failed-approval-sha256 DIGEST --approved-commit FULL_SHA with a new --report output. The exact catalog contains original manifest hashes, every requested person/TMDb identity, complete later seven-style receipts, exact deletion identities, pinned duplicate survivors, and all preserved input/metadata hashes. It admits only exact published generated copies or duplicates with an independently retained identical survivor. The worker rejects active operations, changed evidence, incomplete identities/cohorts, checkpoint/transaction references, missing or reappearing files, disposable survivors and unknown paths. It uses the same processing and cleanup locks, pinned unlink and durable deletion journal as successful-job cleanup. A retention-retired.json marker prevents both explicit and implicit resumption of the superseded failed operation; original manifests, sources and recovery evidence remain available. Interrupted unlink is reconciled without double-counting recovery.

Before approval, --review-failed-plan FILE --failed-approval-sha256 DIGEST --report NEWFILE runs the same file, survivor, receipt and reference preflight read-only. It needs no deletion grant and creates no production state, lock, retirement marker or deletion journal. Apply repeats every check under shared locks and additionally requires the independently approved implementation; a dry run never enables deletion.

To permit this exact approved catalog during subsequent successful job completions, retain it at state/verified-retention/failed-approval.json and bind its reviewed digest as failed_approval_sha256 in the same reviewed enrollment. No digest means no failed-payload deletion. New failed jobs require a new exact review; an existing approval cannot expand to them. Optional per-file not_before deferrals remain enforced. This separate approval does not change the three-day rule for successful jobs. A sealed, explicitly reviewed publication-receipt export can supply historical proof when the user has removed its original database; the worker checks those receipts against current GitHub and never recreates the database.

## Current manual cleanup

The user confirmed manually clearing the old config folders. The remaining jobs/models/vendor/.env are not adopted as disposable based on that action. The source-based strategy is independent of the deleted legacy artwork/audit inventory. Old jobs without their removed central receipts remain protected; newly produced jobs will use their own normal publication ledger and cleanup catalog. Five older jobs already contain only compact logs/manifests. The other three successful payloads were not overdue at the audit snapshot.

The original historical inventories, rendering and publication behavior remain unchanged. Existing unit controls cover source-derived routine cleanup, missing evidence, per-job isolation, three-day boundaries, seven-style/current-remote verification, source/checkpoint/rollback preservation, locks, interruptions, log exclusions, exact scope and historical pin preservation.
