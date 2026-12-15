# Logscan People GitHub publisher

The publisher runs separately from the AI worker. In Logscan a Maintainer previews and confirms **Publish selected** or **Publish all eligible**. Logscan plans independent JPEG and PNG batches from exact approved revisions and file sizes. Each sealed batch creates one draft PR for one repository. A person can belong to different JPEG and PNG batches. Logscan records Published only after the publisher verifies that person's two merges and exact approved bytes on both current default branches.

The publisher uses [Logscan PR #183 at bfb3570](https://github.com/Kometa-Team/Logscan/tree/bfb35701f35bd0aaf2034f943538457d2cc65001). Logscan attests source provenance and the immutable approval. The publisher independently hashes the approved artifacts, checks both repositories for collisions, and verifies the complete shared PR scope and merged files. Closed PRs leave each affected person eligible for an explicit retry of that side.

With the defaults, 267 eligible people fit in six planned PRs if each repository's 100-file groups fit the byte cap. At the maximum 20 MiB per artifact, a repository group instead fits 71 files and 267 can require eight planned PRs. The preview gives the count for the actual selected sizes and configured limits. Tighter publisher settings can split an unsealed plan, and a closed-PR retry can add a PR for the affected side.

## Credentials and configuration

Supply two distinct files readable by container UID/GID 10001 and inaccessible to other users. Use a random Logscan token of at least 32 characters. Configure the same token in Logscan through `PEOPLE_PUBLISHER_TOKEN_FILE`. Scope a GitHub fine-grained token or GitHub App installation token to Kometa-Team/People-Images-1500 and Kometa-Team/People-Images-transparent-1500 with Contents and Pull requests read/write and Metadata read. Protect both main branches through GitHub rules. Refresh an expiring token before its expiry and recreate the container after rotation so it reads the new files.

| Variable | Value |
| --- | --- |
| `LOGSCAN_ORIGIN` | Logscan HTTPS origin on port 443 |
| `LOGSCAN_PUBLISHER_TOKEN_FILE` | Absolute host path to the Logscan publisher token |
| `GITHUB_PUBLISHER_TOKEN_FILE` | Absolute host path to the GitHub token |
| `PUBLISHER_POLL_SECONDS` | Poll interval in seconds, 10–3600. Defaults to 60. |
| `PUBLISHER_MAX_BATCH_FILES` | File cap per repository PR, 1–100. Defaults to 100. |
| `PUBLISHER_MAX_BATCH_BYTES` | Approved bytes per repository PR, up to 1,500,000,000. Defaults to 1,500,000,000. |

## Validate and operate

From the DIC repository root, run the offline tests and smoke-test the image. The smoke test runs with networking disabled and requires no secrets.

    python -m pytest create_people_posters/tests/test_logscan_github_publisher.py create_people_posters/tests/test_logscan_publication_artifacts.py -q
    docker build -f create_people_posters/publisher/Dockerfile -t people-publisher:test .
    docker run --rm --read-only --network none people-publisher:test --help

Set the Python search path to the repository root and create_people_posters when running pytest. For the pinned contract test, install Flask and set `LOGSCAN_PUBLICATION_CONTRACT` to the exact `logscan_web/people_publication.py` from the paired Logscan checkout. The test also reads people_publication_batch.py in the same directory. This test runs the real Flask publication routes against an in-memory store and simulated GitHub, including shared draft PRs, publisher-side splits, an interrupted receipt, collisions, partial merges, and individual retry. It is skipped when that source file is unavailable.

After deployment approval, use a checkout pinned to the reviewed DIC commit and run these commands from its root with the configuration above.

    docker compose -f create_people_posters/publisher/compose.yml config --quiet
    docker compose -f create_people_posters/publisher/compose.yml up --build -d
    docker compose -f create_people_posters/publisher/compose.yml ps
    docker compose -f create_people_posters/publisher/compose.yml logs --tail 100 -f

The publisher runs unprivileged with a read-only filesystem and read-only mounts for the two credential files. It keeps no durable local state. Stop it with docker compose -f create_people_posters/publisher/compose.yml stop. Logscan retains approvals, receipts and audit history. Keep those records when rotating or revoking a credential, rolling back, or stopping the service.

## Review and recovery

See the [kometatest pilot recovery runbook](PILOT_RECOVERY.md) for the failed-batch diagnosis, safe image staging, and Adam Young's guarded retry.

- Wait for the draft PR link to appear in Logscan. Confirm the exact revision still has a current publication authorization before marking it ready or merging, then review and merge on GitHub. The publisher verifies the existing PR by number, repository, head, path and artifact. For a claimed merge, it checks GitHub's merge evidence and verifies the exact approved bytes at the current main commit.
- An interrupted write can leave an unreferenced Git object, branch, or draft PR. The publisher uses deterministic branches and resumes from verified GitHub state after a lease expires. If a PR closes or merges before its first receipt, the next attempt verifies and reports the observed state. Leave those branches intact while diagnosing an interruption. A timeout or rate limit defers the attempt so the next lease can observe whether a remote write succeeded.
- If a recorded PR closes without merging, Logscan marks Needs attention. An explicit Maintainer retry authorizes a new draft on a different deterministic branch. Previously verified receipts remain in the audit history and the publisher rechecks their contents before completing publication.
- `canonical_name_collision` and `incomplete_inventory` mean the publisher cannot establish absence in both repositories. Inspect the repositories and approved identity before retrying. `publisher_branch_conflict` and `pull_request_content_changed` indicate that the proposed change differs from the sealed file set. `published_file_conflict` and `published_file_missing` mean the current destination fails byte verification.
- `publication_lease_lost` means the current attempt is fenced off and Logscan can reissue the lease. `remote_http_error` can indicate credentials or repository policy. Check both token scopes and Logscan service health. HTTP errors include an allowlisted method, endpoint category, status and reason. Logs omit credentials, request URLs and message bodies.
