# Logscan People GitHub publisher

The publisher runs separately from the AI worker. It leases publication requests that a Logscan Maintainer authorized for an exact approved revision, downloads the fenced JPEG and PNG, verifies their SHA-256 digests and image formats, and checks both artwork repositories before creating either PR. It adds one ordinary file per draft PR. A Maintainer reviews and merges each PR in GitHub. Logscan records Published after both merges and the publisher verifies the approved bytes on both current main branches.

The publisher uses [Logscan PR #183 at f918c712](https://github.com/Kometa-Team/Logscan/tree/f918c712688b36f67a9e3ade42916d4ab7990eb1). That API validates the selected source and immutable approval before granting or renewing a lease. It returns the bound hashes and output bytes. Independent verification of the original TMDb source or recomputation of the result revision would require the manifest, source bytes and evidence from Logscan. Review that trust boundary before approving any activation. Publication of replacements requires a separate authorization contract.

## Credentials and configuration

Supply two distinct files readable by container UID/GID 10001 and inaccessible to other users. Use a random Logscan token of at least 32 characters. Configure the same token in Logscan through `PEOPLE_PUBLISHER_TOKEN_FILE`. Scope a GitHub fine-grained token or GitHub App installation token to Kometa-Team/People-Images-1500 and Kometa-Team/People-Images-transparent-1500 with Contents and Pull requests read/write and Metadata read. Protect both main branches through GitHub rules. Refresh an expiring token before its expiry and recreate the container after rotation so it reads the new files.

| Variable | Value |
| --- | --- |
| `LOGSCAN_ORIGIN` | Logscan HTTPS origin on port 443 |
| `LOGSCAN_PUBLISHER_TOKEN_FILE` | Absolute host path to the Logscan publisher token |
| `GITHUB_PUBLISHER_TOKEN_FILE` | Absolute host path to the GitHub token |
| `PUBLISHER_POLL_SECONDS` | Poll interval in seconds, 10–3600. Defaults to 60. |

## Validate and operate

From the DIC repository root, run the offline tests and smoke-test the image. The smoke test runs with networking disabled and requires no secrets.

    python -m pytest create_people_posters/tests/test_logscan_github_publisher.py create_people_posters/tests/test_logscan_publication_artifacts.py -q
    docker build -f create_people_posters/publisher/Dockerfile -t people-publisher:test .
    docker run --rm --read-only --network none people-publisher:test --help

Set the Python search path to the repository root and create_people_posters when running pytest. For the pinned contract test, install Flask and set `LOGSCAN_PUBLICATION_CONTRACT` to the exact `logscan_web/people_publication.py` from the pinned commit. This test runs the real Flask publication routes against an in-memory store and simulated GitHub, including partial merges and Maintainer retry. It is skipped when that source file is unavailable.

After deployment approval, use a checkout pinned to the reviewed DIC commit and run these commands from its root with the configuration above.

    docker compose -f create_people_posters/publisher/compose.yml config --quiet
    docker compose -f create_people_posters/publisher/compose.yml up --build -d
    docker compose -f create_people_posters/publisher/compose.yml ps
    docker compose -f create_people_posters/publisher/compose.yml logs --tail 100 -f

The publisher runs unprivileged with a read-only filesystem and read-only mounts for the two credential files. It keeps no durable local state. Stop it with docker compose -f create_people_posters/publisher/compose.yml stop. Logscan retains approvals, receipts and audit history. Keep those records when rotating or revoking a credential, rolling back, or stopping the service.

## Review and recovery

- Wait for the draft PR link to appear in Logscan before marking the PR ready or closing it. Review and merge on GitHub. The publisher verifies the existing PR by number, repository, head, path and artifact. For a claimed merge, it checks GitHub's merge evidence and verifies the exact approved bytes at the current main commit.
- An interrupted write can leave an unreferenced Git object, branch, or draft PR. The publisher uses deterministic branches and resumes from verified GitHub state after a lease expires. Leave those branches intact while diagnosing an interruption. A timeout or rate limit defers the attempt so the next lease can observe whether a remote write succeeded.
- If a recorded PR closes without merging, Logscan marks Needs attention. An explicit Maintainer retry authorizes a new draft on a different deterministic branch. Previously verified receipts remain in the audit history and the publisher rechecks their contents before completing publication.
- `canonical_name_collision` and `incomplete_inventory` mean the publisher cannot establish absence in both repositories. Inspect the repositories and approved identity before retrying. `publisher_branch_conflict` and `pull_request_content_changed` indicate that the proposed change differs from the approved single file. `published_file_conflict` and `published_file_missing` mean the current destination fails byte verification.
- `unrecorded_pr_closed_or_merged` means someone closed or merged the draft before its first receipt. The pinned API requires a recorded open observation before accepting a closed or merged receipt. If the draft was closed unmerged, reopen it for recovery, then wait for its Logscan link. A merged PR in this state needs control-plane intervention.
- `publication_lease_lost` means the current attempt is fenced off and Logscan can reissue the lease. `remote_http_error` can indicate credentials or repository policy. Check both token scopes and Logscan service health. Logs contain bounded codes and omit credentials and API response bodies.
