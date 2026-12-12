# Pilot recovery on kometatest

## What the pilot established

Adam Young (TMDb 2223768) had an approved revision. Both artifact reads and one batch seal succeeded. The failed batch's successful results request recorded a failure, so its HTTP 200 does not mean a GitHub PR or receipt succeeded.

After preflight checks both destination inventories and verifies the approved bytes, a seal binds the batch to exact Git blob identities. The publisher then locates any existing PR or ref. For a new branch it retrieves the target bytes again and checks the Logscan lease and current approval before posting Git blobs, a tree, a commit, and the ref. It performs the visible write check again before opening a draft PR. Ref and PR observations must pass content verification before Logscan accepts a receipt.

The old publisher reduced a non-rate-limited HTTP rejection to `remote_http_error`. The saved code cannot identify the service, operation, or status. If that code came from the failed batch's results request, the old transport's behavior narrows it to a non-rate-limited HTTP error below 500. An HTTP 409 from a fenced Logscan endpoint was reported as lease loss. Successful GitHub reads and the account's `push: true` do not distinguish a Logscan write-check failure from a GitHub validation, credential, or repository policy rejection. A read-only GitHub check found no publisher batch refs or associated PRs in either repository at review time. Unreferenced Git objects could still exist.

Logscan records a batch failure on that target's assignment and marks it Needs attention. Its lease response flags the same person as blocked in the paired batch if the other assignment has an error. The old preflight treated that flag as a new failure and split the paired batch with `publication_member_unavailable`. The repaired publisher checks actual collisions and approval integrity, then defers an otherwise valid paired member without changing its membership or recording a second failure.

The old image inherited checkout file modes during Docker COPY. Source files with mode 0600 and root ownership were unreadable by UID 10001. The image now installs its Python modules with mode 0444 and runs its entrypoint's help command as UID 10001 during the build.

## Stage the replacement image

Keep the publisher stopped while gathering evidence. After approval to stage the image on kometatest, use a checkout pinned to the reviewed DIC commit and the same Compose project and secret paths as the existing deployment. Run these commands from the repository root.

```sh
COMPOSE=create_people_posters/publisher/compose.yml
docker compose -f "$COMPOSE" config --quiet
docker compose -f "$COMPOSE" build people-publisher
docker run --rm --read-only --network none --cap-drop ALL --user 10001:10001 \
  kometa-people-publisher:local --help
```

The smoke test uses no credential files. Keep the periodic service stopped until recovery is reviewed. The existing Logscan control plane and database are used as-is.

New publisher errors contain an allowlisted method, endpoint category, status and reason. For example, a GitHub ruleset rejection may appear as `{"code":"remote_http_error","method":"POST","endpoint":"github.ref_create","status":422,"reason":"repository_rules_rejected"}`. This is an example, not the recovered pilot status. Share only these fields from the publisher or, for the old attempt, the method, category and status from redacted access logs. A provider's raw error body is unnecessary.

## Recover Adam Young's existing authorization

1. In Logscan, open the publication history for TMDb 2223768. Confirm the approved revision and record the original and transparent targets, any receipts, the failed sealed batch and the split batch. Keep a consistent backup of the Logscan database and artifacts using the existing backup procedure. If needed, use the read-only query below to identify active assignments and their historical batch IDs. Keep the IDs in the operator session.
2. Inspect GitHub for the exact deterministic branch in each repository and any PR using that head, including closed and merged PRs. A ref without a PR can be reused only after the publisher verifies its complete approved file set. An existing PR is reconciled by ID and content. Unexpected refs, PRs, or canonical files require investigation before a retry.
3. Correlate any available original access logs with the successful seal and subsequent results request. Check the last Logscan write-check status before diagnosing GitHub. Resolve any confirmed configuration or policy issue first. Check the credential's Contents and Pull requests write permissions separately if the evidence points to authorization.
4. Once a Maintainer explicitly authorizes recovery, use **Retry publication** on the existing publication. With the reported state, Logscan requeues the sealed failed batch under its existing ID. For a pending target from the previous split it creates a new active batch and retains the split record. Confirm both current assignments and their complete membership before running the publisher. If a batch includes other people, obtain explicit approval for that entire saved scope before a guarded attempt. Keep the approved revision, hashes, old scopes, receipts, and audit history intact.
5. With separate approval to let the publisher create the expected draft, run a single guarded attempt for the sealed batch ID. Check Logscan receipts and GitHub before a second guarded attempt for the current paired batch ID. A genuine collision, approval change, unknown inventory, or unexpected GitHub content is a stop condition. GitHub review and merge remain manual. Resume recurring polling only after both recovery attempts and any remaining backlog have been reviewed.

Read-only lookup against the configured Logscan SQLite database or a consistent snapshot. The query includes audit references and omits lease credentials.

```sh
sqlite3 -readonly -header "$LOGSCAN_DB" <<'SQL'
SELECT p.id AS publication_id, b.id AS batch_id, b.kind, b.status, b.sealed,
       b.pr, m.path, b.lease_until,
       CASE WHEN a.batch = b.id THEN 'active' ELSE 'historical' END AS assignment,
       CASE WHEN a.batch = b.id THEN a.error END AS assignment_error,
       t.state AS target_state
FROM people_publications p
JOIN people_publication_batch_members m ON m.publication = p.id
JOIN people_publication_batches b ON b.id = m.batch
LEFT JOIN people_publication_assignments a ON a.publication = p.id AND a.kind = b.kind
JOIN people_publication_targets t ON t.publication = p.id AND t.kind = b.kind
WHERE p.tmdb_id = 2223768
ORDER BY b.created, b.kind;
SQL
```

For each batch, set `REPOSITORY` to its exact image repository, `BATCH_ID` to the batch ID, and `KIND` to `original` or `transparent`. Use GitHub read-only queries from an authenticated operator shell.

```sh
BRANCH="logscan/batches/$BATCH_ID/$KIND"
gh api "repos/$REPOSITORY/git/matching-refs/heads/$BRANCH" \
  --jq ".[] | select(.ref == \"refs/heads/$BRANCH\") | .object.sha"
gh api --method GET "repos/$REPOSITORY/pulls" -f state=all -f "head=Kometa-Team:$BRANCH" \
  --jq '.[] | {number, state, draft, merged_at}'
```

After explicit approval, the guarded one-shot uses the existing Compose credential mounts. Include any deployment-specific batch caps as command arguments. Logscan still chooses its next batch, so if a different batch is leased, the command exits before contacting GitHub and leaves that lease to expire. The command cannot skip the queue or fall back to a legacy job.

```sh
docker compose -f "$COMPOSE" run --rm --no-deps people-publisher \
  --logscan-origin "$LOGSCAN_ORIGIN" \
  --logscan-token-file /run/secrets/logscan-publisher-token \
  --github-token-file /run/secrets/github-publisher-token \
  --max-batch-files "${PUBLISHER_MAX_BATCH_FILES:-100}" \
  --max-batch-bytes "${PUBLISHER_MAX_BATCH_BYTES:-1500000000}" \
  --once --expected-batch "$BATCH_ID"
```

If a verified PR appears after a lost response, retain it and let the publisher record that observation. If the draft was closed unmerged, review the state in Logscan before another Maintainer retry. A person reaches Published after the publisher verifies both actual merges and both exact approved files on the current default branches.
