# People worker host management

The `people-worker` host command manages one existing Docker Compose worker.
It needs Bash, Git, Docker, Docker Compose (plugin or standalone), `flock`, GNU
tar and core utilities on the host. Host Python is not required. Run it with
permissions to manage the Docker daemon and read the deployment configuration.

## Initial installation on the existing Unraid host

After this change is merged, obtain the reviewed DIC `main` checkout on the host.
From the checkout, run the following **once** as the host administrator:

```sh
sudo bash create_people_posters/worker/people-worker install
```

Installation creates an atomic CLI link at `/usr/local/bin/people-worker` to a
versioned CLI, drain helper and readiness probe under `/usr/local/lib/people-worker`.
It does not
change the running worker. The defaults use the existing NZWHS01 deployment:
`/mnt/user/appdata/people-worker-production/compose.yml`, service
`people-worker`, container `logscan-people-worker`, the deployment's `control`
and `secrets` directories, and the model cache under
`/mnt/user/appdata/people-worker-qualification/models`. The current Compose file
must mount `control` at `/control`, `secrets` at `/run/worker-secrets`, and pass
`--control-dir /control`. The running worker must contain the same lease gate as
the checked-out release. An unknown gate fails closed; its image tag alone is
not proof that it is safe to drain.

For another Linux host, set `PEOPLE_WORKER_HOME`, `PEOPLE_WORKER_MODELS` and,
if needed, `PEOPLE_WORKER_CONTROL`, `PEOPLE_WORKER_CONTAINER` and
`PEOPLE_WORKER_SERVICE` in the administrator's environment for **every**
invocation, including installation. The deployment secrets must be under
`$PEOPLE_WORKER_HOME/secrets` and mounted at `/run/worker-secrets`; put any
other credentials under separate backup management. `PEOPLE_WORKER_BIN_DIR` and
`PEOPLE_WORKER_LIB_DIR` change installation paths. Keep environment settings
private and controlled by the operator; the tool never writes them to Compose.

## Normal operations

```sh
sudo people-worker status
sudo people-worker backup
sudo people-worker verify /path/printed/by/backup
sudo people-worker update
sudo people-worker logs
```

Update fetches the repository's `main`, optionally accepts a commit contained in
that branch (`people-worker update REVISION`), builds a revision-tagged image,
checks its pinned model cache and command startup, and only then creates a
drain marker. The worker's lease lock remains held through replacement and the
authenticated, read-only readiness probe. The probe verifies the model cache,
credential and Logscan connectivity without acquiring a job. The original
Compose file, credentials, scratch files and model cache are never rewritten.
The image override and source/image metadata live in
`.people-worker-management` under the deployment directory. Use this CLI for
subsequent updates and rollback so that the override remains in effect.

`status` reports the source revision only when the running image matches its
recorded image ID. `logs` deliberately displays only fixed worker messages,
because arbitrary container logs may contain secrets. Use the host's existing
restricted logging procedure when more detail is necessary.

The backup contains Compose, `.env` and `secrets` when present, and management
image metadata. It is private, checksummed and verified after creation. It does
not include the model cache or scratch evidence: protect scratch separately if
it must survive host loss. Only verified backups created by this tool are
pruned, keeping ten by default; `PEOPLE_WORKER_BACKUP_KEEP` changes the count.
Review storage capacity and back up external credentials separately.

## Failed update and rollback

Build or cache validation failure leaves the running worker untouched. A drain
timeout or failed deployment deliberately leaves `/control/drain` in place. On
deployment or readiness failure, the CLI attempts to restore the previous image
but leaves the marker in place even if that succeeds. **Do not remove it while
an attempt may still be running.** Inspect the container, Logscan job state,
mounts and saved image; verify that the current worker and its server protocol
are compatible. When the situation is understood and the worker is ready to
poll again, the host administrator can remove the marker explicitly:

```sh
sudo rm /mnt/user/appdata/people-worker-production/control/drain
```

Use the configured control directory if it differs. The marker also survives an
interrupted management process. Never delete scratch files or lease evidence to
clear a failed upgrade. The default drain wait is 1,800 seconds; set
`PEOPLE_WORKER_DRAIN_TIMEOUT` to change it.

To roll back a completed update, first review compatibility with the current
Logscan worker protocol and model pins, then explicitly confirm the decision:

```sh
sudo people-worker rollback --confirm-compatible
```

Rollback verifies the saved local image and cache, backs up configuration,
drains active work, starts the prior image, and requires readiness. It does not
roll back Logscan's database or alter credentials. If it fails, follow the drain
recovery procedure above. The previous image is also tagged locally as
`kometa-people-worker:management-rollback`; do not prune it while it is needed.

For disaster recovery, verify a trusted backup before inspecting its archive.
Restore selected configuration files only after reviewing paths and permissions;
never extract an untrusted archive as root. Restore the separately protected
scratch and model cache if needed, verify the server and worker are compatible,
then bring the service online under operator supervision.
