# Remote People CPU worker

For host installation, verified configuration backups, upgrades and rollback,
see [People worker host management](MANAGEMENT.md).

This worker belongs to Defaults-Image-Creation. Logscan owns queue admission,
Discord identity, leases, artifact intake and human review. Logscan PR #130 is
required for this protocol. This image never publishes, approves or claims work.
The two targets remain `People-Images-1500` and
`People-Images-transparent-1500`, using `source-only-1000x1500-v1`.

## Processing and isolation

The adapter calls the existing normalization, noncolor detection, DDColor,
BiRefNet Portrait, alpha validation, edge diagnostics, alternate-source recovery
and source-only renderer. DDColor runs only when existing noncolor rules require
it. Each stage gets a new interpreter so model memory is released between stages.
Inference resolution, models, decontamination and output quality are unchanged.
Up to two owner-selected recovery inputs come from the same immutable manifest;
the worker never searches for replacement artwork or infers identity from names.

`remote_worker_models.json` records exact weights, DDColor configuration and
vendor Python hashes from the Phase 0 cache at processing source
`8bd645bc00301a130e24c4ff32fbe77f4231bcca`. `requirements-worker.txt` preserves
that measured CPU environment. These are release pins, not authorization receipts.
Provide a separately vetted persistent cache with the manifest's relative paths;
do not mount another application's home or download executable model code at job
time. Cache identity is checked before polling and before every job. Mount it
read-only, with no concurrent writer. Unexpected Python/native vendor modules or
symlinks fail closed. Model interpreters get a fresh bytecode path and offline
Python socket checks, with no worker, Discord or publication credential in their
environment. This is isolation for trusted pinned processing code, not a sandbox
for arbitrary Python supplied by a contributor.

The existing YuNet face diagnostic is report-only. If its optional local model is
unavailable, outbound model downloads are blocked and evidence explicitly reports
`face_check_available: false`; it is not recorded as a passing face check. Edge
warnings and exhausted recovery remain visible for human review. This worker does
not claim that worker-reported model evidence is remote attestation.

## Build and configure (no deployment authorization implied)

From the repository root:

```sh
docker build -t kometa-people-worker:local -f create_people_posters/worker/Dockerfile .
```

The image pins the Python 3.13 base digest and CPU-only dependencies, with no CUDA
requirement. GPU support is intentionally disabled. The unchanged pipeline was
measured in Phase 0 at a 10 GiB allocation and about 9.267 GiB peak. The template
proposes 16 GiB, two CPUs and no additional swap, one job at a time. Host/Unraid
qualification remains required; installed host RAM is not permission for an
unbounded container. `kometatest`'s 4 GB allocation cannot host these models.

An authorized Logscan operator registers a separate worker credential using
`PEOPLE_WORKERS.md`. Store the emitted value in a private regular file (mode 0600
inside Linux, readable by UID 10001). Never put its value in command arguments,
environment variables, logs or Git. Docker Compose file secrets retain host file
permissions; configure ownership/read access explicitly before use. On Windows,
protect the host file with an equivalent restricted ACL. Rotation requires
replacing the secret file and restarting the worker; disabling/rotation fences
any live attempt. Enrollment does not grant human approval authority.

For the Unraid-compatible Compose template, configure:

| Variable | Meaning |
|---|---|
| `PEOPLE_LOGSCAN_ORIGIN` | Public HTTPS origin on port 443, without paths or credentials |
| `PEOPLE_MODEL_CACHE` | Dedicated vetted model cache, mounted read-only |
| `PEOPLE_WORKER_SCRATCH` | Dedicated scratch directory, owned by UID 10001 |
| `PEOPLE_WORKER_CREDENTIAL_FILE` | Private per-worker secret file |

The template uses non-root UID 10001, a read-only root, dropped capabilities,
no-new-privileges, a PID limit and no inbound port. Do not add privileged mode,
host networking, the Docker socket, Plex shares or management-interface mounts.
Only dedicated model/scratch/credential paths are needed. No GitHub token belongs
on this worker. HTTPS uses certificate/hostname verification, rejects redirects,
resolves and pins public IP addresses per connection and rejects mixed private
DNS answers. Proxy environment variables are not consumed. Jobs can select only
fixed authenticated Logscan artifact endpoints.

For isolated staging qualification only, the explicit `--staging-ssh-tunnel`
flag permits exactly `http://127.0.0.1:18001`; it cannot be combined with a
TMDb credential. The worker probes that endpoint without credentials before
polling. Production HTTPS validation and TLS verification are unchanged. The
separate Unraid qualification package uses host networking to reach an existing
loopback-only SSH forward, checks that the listener belongs to SSH and returns
HTTP 200, and requires the operator to verify the SSH destination and host key.
An HTTP probe cannot authenticate the remote service or prove staging isolation;
host networking also provides the container access to the host network stack.
Never use this exception with a production credential or production queue.

For a separately authorized bounded test, use `--once` with the existing CLI:

```text
python create_people_posters/remote_worker.py --origin https://logscan.example.org --credential-file /run/secrets/worker_credential --cache /models --scratch /scratch --once
```

On Windows use `py -3.13` with an isolated compatible environment instead. The
supported CPU inference image is Linux; Windows transport/security checks alone
do not qualify native Windows model inference.

## Recovery and rollback

Each worker handles one job. The server enforces one globally active job and
finite retries. Heartbeats use the actual remaining server TTL; revocation,
transport uncertainty or a short lease cancels the model subprocess. A bounded
result retry sends identical bytes. Uncertain uploads retain local state and are
reconciled by the server's immutable result/fencing rules; they never overwrite
another attempt. A killed container is recovered by server lease expiry.

Scratch uses server job IDs, never contributor filenames. At least 2 GiB free
space is required. Admission stops at the 2 GiB retained-run budget. Only this
worker's explicitly acknowledged terminal runs beyond the latest three are
eligible for local deletion; interrupted/ambiguous and unknown directories are
preserved for operator review. Model caches and Logscan durable artifacts are
never deleted. A dedicated filesystem/quota is recommended to enforce a hard host
disk ceiling independently of these preflight checks.

Before any authorized rollout, verify the worker image digest, cache hashes,
limits, mounts and UID. Use disposable job fixtures to verify CPU processing,
revocation, restart and upload retry. Back up Logscan state and preserve returned
artifacts. Roll back by pausing the Logscan queue, revoking the worker, stopping
the container and retaining scratch/model volumes. Revert the image only after
its compatibility with the server contract and pinned cache is verified. No
database migration is introduced in this repository. Do not roll back by deleting
server jobs, approvals or publication evidence.

Focused tests (no model loads):

```text
py -3.13 -m pytest -q create_people_posters/tests/test_remote_worker.py
```

On Linux use the isolated environment's Python. Local test evidence and remaining
container/model qualification limits are recorded in the PR, not inferred from
the example configuration.
