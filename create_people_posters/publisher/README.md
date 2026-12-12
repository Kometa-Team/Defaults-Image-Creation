# Logscan People GitHub publisher

This service is separate from the Unraid AI worker. It reads approved source-only JPEG and transparent PNG artifacts from Logscan, checks the output contracts and hashes, and creates one pull request in each People image repository. It never merges PRs or writes directly to a default branch. A PR is not publication: both PRs must be merged and both current `main` branches must contain the approved bytes before Logscan can record Published.

**Do not deploy or enable this draft.** Logscan #183's lease exposes source and manifest hashes, but not the immutable manifest, source provenance, evidence and output metadata required to independently recompute the result revision and verify that the selected source belongs to the TMDb person. A follow-up must provide the exact inputs used by `verified_approval_result` before this service can meet the independent source-identity requirement. In addition, #183 refuses a first `merged_verified` receipt if the process crashes after opening a PR and the PR is merged before the `pr_open` receipt is recorded. It needs to accept a verified merged receipt without inventing an earlier open observation. Until fixed, this service stops safely with `canonical_name_collision` or `unrecorded_pr_closed_or_merged` in that case and needs Maintainer intervention.

## Credential and host requirements

Use a dedicated Logscan publisher token file and a separate GitHub fine-grained token or GitHub App installation token. Limit the GitHub credential to `Kometa-Team/People-Images-1500` and `Kometa-Team/People-Images-transparent-1500`, with repository contents read/write, pull requests read/write, and metadata read. Do not reuse the Unraid worker credential or mount its model cache, scratch or control directories. The two token files must be readable by container UID 10001, inaccessible to untrusted users and mounted read-only. Logscan must expose its separate publisher token through `PEOPLE_PUBLISHER_TOKEN_FILE`. Token rotation requires restarting the publisher because it reads its files at startup.

## Build and operation on kometatest

After this code, the Logscan control-plane follow-up, and the independent publisher have been reviewed and approved for deployment, use a checkout pinned to the reviewed commit. From the repository root:

```sh
docker build -f create_people_posters/publisher/Dockerfile -t kometa-people-publisher:local .
```

Configure `LOGSCAN_ORIGIN` as the HTTPS Logscan origin, and set `LOGSCAN_PUBLISHER_TOKEN_FILE` and `GITHUB_PUBLISHER_TOKEN_FILE` to the host paths of the separate secret files in your normal service environment. Do not put secret values in Compose files or command arguments. Then use:

```sh
docker compose -f create_people_posters/publisher/compose.yml up -d
docker compose -f create_people_posters/publisher/compose.yml ps
docker compose -f create_people_posters/publisher/compose.yml logs --tail 100 -f
```

Stop only this service with `docker compose -f create_people_posters/publisher/compose.yml stop`. The service keeps no local authority or required persistent state: deterministic branches and Logscan receipts allow a restarted process to reconstruct work. Logscan leases fence stale workers; an interrupted run may leave an unreferenced Git blob, branch or unrecorded PR, which must never be deleted automatically. The publisher polls every 60 seconds by default and rechecks already merged outputs before reporting the remaining merge.

## Troubleshooting

The service logs bounded codes, never tokens or API response bodies. `canonical_name_collision` means an existing name or path was found: do not overwrite it; review inventory and identity. `publisher_branch_conflict` or `pull_request_content_changed` means the deterministic branch or PR differs from the approved single file. `published_file_conflict` or `published_file_missing` means a merged default-branch image does not match the approved output. `publication_lease_lost` means another attempt may have taken over; inspect the Logscan state before retrying. HTTP authentication or availability failures require fixing the relevant credential or network connection; a Maintainer can use Logscan's explicit retry action. Closed PRs and partial merges retain their receipts. Replacement artwork is unsupported and must be rejected, not overwritten.
