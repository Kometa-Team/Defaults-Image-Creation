# Kometa Poster Studio

A single Python 3.13 application for private poster submissions and authenticated
maintainer review. GitHub publication is an opt-in worker. Start from this server branch;
it preserves PR #82's integration history without modifying that PR or #79/#80.

## Native setup

Create a dedicated environment **outside the checkout**. From the repository root:

Windows PowerShell:

```powershell
py -3.13 -m venv "$env:LOCALAPPDATA\KometaPoster\venv"
& "$env:LOCALAPPDATA\KometaPoster\venv\Scripts\Activate.ps1"
python -m pip install -r poster_server/requirements.txt
$env:POSTER_STORAGE = "$env:LOCALAPPDATA\KometaPoster\data"
python -B -m poster_server create-user owner --role maintainer
python -B -m poster_server create-user contributor --role contributor
python -B -m poster_server serve
```

Ubuntu WSL 2 / native Linux:

```sh
python3.13 -m venv ~/.venvs/kometa-posters
. ~/.venvs/kometa-posters/bin/activate
python -m pip install -r poster_server/requirements.txt
export POSTER_STORAGE="$HOME/.local/share/kometa-posters"
python -B -m poster_server create-user owner --role maintainer
python -B -m poster_server create-user contributor --role contributor
python -B -m poster_server serve
```

Passwords are prompted twice; there are no default credentials or public account
registration. Accounts and roles can only be created by the local operator.
Open **http://localhost:8000**. Sign in as a contributor or maintainer, save a draft,
review the automatically generated preview and submit. Maintainers may approve their
own submitted revisions and review other submissions. Contributors require a maintainer's
review. GitHub pull requests retain their independent review and merge process. Correction creates
a new revision; old decisions remain in history and the old revision is superseded.

`--storage PATH` before the subcommand overrides `POSTER_STORAGE`.
`serve --host 127.0.0.1 --port 8000` is the default. The server uses Waitress,
without a development debugger, reloader, Node build or external queue.

Keep the checkout and state on native ext4 in WSL, not `/mnt/c`. Linux state
uses the existing durable-filesystem check (ext4/xfs/btrfs/zfs); network/FUSE,
tmpfs and overlay state are rejected. Windows requires a private local directory,
not a UNC share. Protect that directory with the operator account's filesystem
permissions. Keep `session.key`, SQLite, source files and rendered revision files
together. Wait for active generation to finish, then stop the server before
copying that directory for a consistent backup. Restart after source/dependency
updates; do not edit a running deployment's source checkout.
Do not share state between different deployed source revisions or render profiles.

The session signing key is generated privately in state on first use and survives
restart. Do not commit or share it. Rotating it signs everyone out. Login attempts
are rate limited per direct client address; proxy forwarding headers are not
trusted. Sessions expire after eight hours. State-changing forms require a session
CSRF token; cookies are HttpOnly/SameSite Strict. Hostnames default to localhost
and loopback. For an eventual externally reachable installation, provide HTTPS,
set `POSTER_SECURE_COOKIE=1` and explicitly set `POSTER_HOSTS` to a comma-separated
hostname allowlist. Do not expose the HTTP development address publicly.

Clear `PEOPLE_OUTPUT_CONTRACT`, `POSTER_ASSET_DIR` and `POSTER_FONT_DIR` before
launch: this adapter uses the existing full-size checked-in resources, not an
ambient production batch profile. Processing inherits a narrow OS environment;
GitHub tokens, dotenv configuration and model settings are not passed to children.

## Docker

Use Docker Desktop **Linux containers** on Windows, or native Linux Docker.
Build from the Linux ext4 checkout in WSL when possible:

```sh
docker compose -f poster_server/compose.yml build
docker compose -f poster_server/compose.yml run --rm posters create-user owner --role maintainer
docker compose -f poster_server/compose.yml run --rm posters create-user contributor --role contributor
docker compose -f poster_server/compose.yml up -d
```

Open http://localhost:8000. The named `poster-data` volume supplies durable Linux
storage. Do not replace it with a Windows/network bind mount. The image runs as
UID 10001 with a read-only application filesystem, a bounded temporary filesystem
and 1536 MiB container limit. An existing volume must be writable by UID 10001.
The compose port binds to host loopback only. `docker compose ... down` keeps
state; do not use `down -v` unless intentionally discarding submissions/accounts.
This deployment is independent of Logscan; no shared database, container,
configuration or reverse-proxy changes are required.
If port 8000 is occupied, use `serve --port 8001` natively or set
`POSTER_PORT=8001` for Compose; this changes only the poster server's host port.

## Mount under Logscan on kometatest

Run Poster Studio as its own Compose service with its own data volume and a
loopback port distinct from Logscan. Mount the workspace on the same HTTPS
hostname as Logscan so the browser can present the current Logscan cookie.
Set these values for the Poster Studio Compose project:

| Variable | Value |
| --- | --- |
| `POSTER_URL_PREFIX` | `/posters` |
| `POSTER_HOSTS` | The existing public Logscan hostname |
| `POSTER_SECURE_COOKIE` | `1` |
| `POSTER_LOGSCAN_ORIGIN` | The existing Logscan HTTPS origin, without a path |
| `POSTER_PORT` | An unused loopback port |

The reverse proxy must forward `/posters/` and all its children to that port,
preserving the full URI and the public Host. Redirect bare `/posters` to
`/posters/` over HTTPS. Give poster generation sufficient time for the
existing 90-second processing timeout. All other routes stay with Logscan.
Set `LOGSCAN_POSTER_STUDIO_ENABLED=1` on the matching Logscan deployment to
enable its `/api/poster-studio/actor` endpoint. Poster Studio needs to reach the
configured HTTPS origin from its container.

This mode uses existing Logscan Discord accounts. Logscan checks current guild
membership and the same Maintainer roles used in People. Poster Studio uses
its own cookie under `/posters` for form protection and pins the request to the
current Logscan account. It keeps submission history in its own SQLite
database. Local Poster Studio passwords are used only in standalone mode.
The mounted workspace offers Default templates; the existing People workspace
remains in Logscan.

## Update Poster Studio on kometatest

The host CLI manages the existing `poster-studio` Compose project from
`/opt/poster-studio`. From a reviewed checkout containing the CLI, run once:

```sh
sudo bash /opt/poster-studio/poster_server/poster-studio install
```

Run `poster-studio help` for the available commands. For normal operation:

```sh
sudo poster-studio status
sudo poster-studio cleanup
sudo poster-studio start
sudo poster-studio backup
sudo poster-studio update
```

The `status` command reports the number of backup directories, actual backup
storage usage, free space on the backup filesystem, and the ten-backup
automatic retention policy. It shows deployment settings from `/opt/poster-studio/.env` and defaults
for unset options, including publication enablement and batch limits. Edit
`/opt/poster-studio/.env` and recreate the relevant services to apply configuration changes.
Credential values remain private.

Backup and update reserve one of the ten backup directory slots before copying
the Studio volume, then check available disk space. Retention includes every
directory in the backup root, including manually saved backups. The CLI prefers
the most recent checksum-verified backups, then fills any remaining slots with
the most recent unverified copies. Abandoned staging directories and failed
backup attempts are cleaned up. Run `sudo poster-studio cleanup` to apply
retention immediately while the services remain running. The status command
reports the total, automatic and other backup directory counts. Keep archives
that require longer retention outside the CLI backup root.

The `start` command starts the existing Studio web container and checks its
HTTP endpoint. It leaves the publisher's state alone. On a host with an
older CLI, the web container can also be resumed with:

```sh
sudo docker compose -p poster-studio --env-file /opt/poster-studio/.env \
  -f /opt/poster-studio/poster_server/compose.yml start posters
```

Update fetches DIC `main` and builds the shared runtime image once while the
original containers are still running. Older revisions with separate web
and publisher images still build both. The CLI reports elapsed time for
fetch, build, backup copy, checksum creation, verification, and replacement.
Backup time can grow with the amount of saved artwork. Use `poster-studio update REVISION` to select a reviewed
full commit SHA reachable from `main`. Install and update keep the deployment
environment file and the existing named volume.

Before replacing the services, the CLI stops writers, copies the entire
Studio data mount, and verifies file checksums and SQLite integrity. The
private backup also records the Compose file, environment file, checkout
revision and previous service states. When a publisher container exists, the
CLI copies its token bind mount to the private backup as `publisher-token`.
Backups are retained under
`/opt/poster-studio-backups`. Verify a backup with
`sudo poster-studio verify BACKUP_DIRECTORY`.

Update restores the Studio container to its previous running or stopped
state. If it was running, the CLI tests the mounted HTTP endpoint before
resuming a previously running publisher. An absent publisher stays absent
and a stopped publisher stays stopped. Logscan and the People publisher use
their own deployment tools.

If a build fails, the original containers keep running. If the backup fails
or the session receives a hangup, interrupt, or termination signal during
backup, the CLI attempts to resume the previously running services. If an
interruption lands during replacement, use `sudo poster-studio start` to
bring the existing web container back and inspect the publisher separately.
An interrupted replacement can leave the publisher stopped. The CLI does not automatically roll a
database back to an earlier schema.

## Collection publication

In the Logscan-mounted workspace, choose **Add**, **Modify**, or **Delete**.
The guided workspace supports all 21 English poster categories. Studio uses
each category's catalog layout, filename rules and logo or caption settings.
Text-only posters use the catalog's transparent source internally. Best Of
posters use the verified published base JPEG.

- Add starts fresh with the category layout or uses a published poster as a
  starting point. For a new destination, Studio prepares the DIC artwork
  catalog entry and logo after approval and publication confirmation. It
  verifies the catalog merge before opening the artwork draft.
- Modify binds the exact current JPEG and the proposed artwork. A
  changed current image requires a new revision and review.
- Delete captures the exact published JPEG, destination and contributor
  reason. Studio checks the installed DIC catalog and expanded generator
  outputs before queueing and publishing a deletion. Resolve any displayed
  dependency before publication.

The Publication page is available to Logscan Maintainers. Preview selected
approvals or all eligible approvals, review the planned draft count and
exclusions, and confirm the preview to queue the exact approved revisions.
The worker verifies the approved JPEG bytes after a merge for additions and
replacements. For deletions it verifies that the exact path is absent.
Each submission shows its publication status and GitHub PR when available.

Set `POSTER_PUBLICATION_ENABLED=1` to expose confirmation. The default is
read-only preview. For a rollout approved by the operator, configure the
worker with a GitHub App installation token or a fine-grained token scoped to
`Kometa-Team/Default-Images` with Contents and Pull requests read/write.
Set `POSTER_GITHUB_TOKEN_FILE` to the absolute path to the token file on the
Docker host. It must be readable by UID 10001. Only the publisher mounts it.
For automatic catalog retirements, the same credential also needs Contents and
Pull requests read/write on `Kometa-Team/Defaults-Image-Creation`. The worker
uses that repository only for the approved catalog step. Both repositories
retain their normal review and merge controls.
Start both services in the same Compose project:

```sh
docker compose -f poster_server/compose.yml --profile publication up -d --build
```

Defaults are 90 files and 64 MiB per draft. Use `POSTER_BATCH_MAX_FILES` and
`POSTER_BATCH_MAX_BYTES` to lower the limits. Both services use the same
settings and the worker checks them independently. Each file is capped at
12 MiB. GitHub owners merge drafts through the normal repository process.

The worker checks a deterministic branch and all existing PR states before
writing. A restart reuses recorded or rediscovered work. The publication
history retains per-revision status and the PR link. A verified merge receipt
also includes the default-branch commit at which the worker independently
verified the approved bytes. Use **Retry batch** for recoverable failures.
If a GitHub owner closed a draft without merging, create a new revision and
obtain fresh approval before publishing it again. The same volume stores
approvals, leases, and receipts. Stopping the worker preserves them.

Submissions shows the requested action and offers Add, Modify, and Delete
filters. Select rows to open a review list or confirm withdrawing those
requests from the Studio queue.

The Add, Modify, and Delete galleries share search and page-size controls.
Choose **Start fresh** for the category’s default layout or select a
published poster under **Start from an existing poster**. Both choices open
the artwork form directly. The form uses the category’s name, code, caption
and artwork fields. Use **Add artwork to an existing catalog entry** if the
catalog already defines the destination. The uploaded PNG suggests an editable caption for Genre, Seasonal,
and Playlist posters. Genre and Seasonal filenames follow the caption, and
Playlist filenames use the playlist name and caption. For Franchise, Universe,
and Studio, the PNG suggests an editable poster name that determines the
filename. Choose a name that is available in the category.
In Modify, **Rename published poster** uses the published JPEG, logo, and
overlays with the new name. This request needs no upload or rendering. Studio
preserves shared artwork and verifies the DIC catalog merge before preparing
the Default-Images rename for GitHub review.
Genre, Playlist, Franchise, Universe, Seasonal, Aspect, Content Rating, and
Resolution default to white logos. Keeping the original colors flags an
exception in the Maintainer queue and approval screen. Studio accepts either
treatment for Studio and Video Format. Chart, Country, Network, and Streaming
submit Color and White in one revision. Studio previews the two posters
side by side and supports a separate PNG for the White variant. One
Maintainer decision and one publication batch cover the pair. Previews
display each background in HEX and RGB. Studio renders Standard and Bigger companion overlays where the
catalog defines them. Existing shared companion files can be reused across
posters in the same branch.

To request several deletions, select the posters across gallery pages, then
review the selection. Give each poster a reason or use a shared reason.
Studio checks the exact files again and submits separate requests for Maintainer
review. Each approved deletion still needs publication authorization and
GitHub review. For an English-only catalog entry with no remaining dependents, the Maintainer
reviews the exact catalog retirement and JPEG as one request. This includes
individual generated posters. The retirement ledger excludes the approved
poster from future generator runs and preserves the rest of its family. After publication authorization, the publisher opens a
DIC retirement-ledger draft against `main`, verifies its merge and that the
entry is inactive in the catalog, then opens the artwork draft against Default-Images `master`.
Studio shows both PRs in Maintainer review and publication. A base poster that still has dependent catalog entries requires those
dependencies to be resolved before publication. Maintainers can open a
generated submission's family from the review queue.
Deletion review snapshots count toward the disk budget.

## Reused capabilities and deliberate limits

- People: `create_people_poster.Renderer`, its seven existing styles, cutout
  normalization, grayscale and lettering rules, `bulk_regeneration_plan.image_header`
  and `bulk_regenerate.atomic_poster`. Transparent output additionally checks the
  existing `SIZE`, RGBA mode and real alpha. Original accepts an exact-size photo.
- Defaults: existing catalog definitions, generators and schema loader,
  `effective_parameters`, English `Translations`, `typography.evaluate`,
  `create_poster`, Playlist's bounded composition style, and the existing full
  decode/mode/canvas output validator in `bulk.workers`.
- Processing: existing sanitized `people_process.run_process`, 90-second timeout,
  one database-enforced rendering lease and the existing worker RSS budget. No
  orchestrator startup, repository acquisition, model download, publication or
  cleanup entrypoint is called.
- Storage: existing regular-file/symlink, atomic-write, SHA-256 and durable-state
  helpers. A small account/submission database is new because Defaults' existing
  `Reviews` explicitly supplies development attribution without authentication,
  and its `Store` migrates a broad domain-specific operational database. Those
  modules do not provide browser authentication or contributor ownership.
- The narrow server profile reconciles the existing Python APIs without installing
  both conflicting broad requirement profiles (Defaults pins fonttools 4.60.2;
  People requires >=4.67). This application uses 4.67, records its actual renderer
  environment and needs neither rembg nor DDColor/BiRefNet/GPU dependencies.

Studio exposes the seven People styles and the English Defaults poster
catalog. The standalone Overlays workflow, translation authoring, background
removal and colorization remain CLI capabilities. New drafts use an existing
catalog definition as a template and bind the exact proposed artwork for review.

Each revision keeps the exact original source, validated artifact, SHA-256s,
request metadata and template snapshot (including production source/resource and
adapter identities). Preview and review recheck bytes and current template identity;
changes make approval stale. Maintainer decisions bind an exact revision and hash
set. Approval remains a local review decision, never publication authorization.
There is no GitHub write API, proposed-publication endpoint or cleanup endpoint.

Resource limits include 8 MiB per upload, one PNG/JPEG frame, 24 million decoded
pixels, a 120-character title, a 200-character caption and 2 GiB of private artifact
storage with reserved generation headroom. No automatic deletion is implemented. One image processes at a time;
another draft can be retried when the slot is free. A stale processing lease is
marked failed after 150 seconds on the next access, safely exceeding the child
timeout; restart never infers approval or silently restarts work.

## Focused tests

```sh
python -m pip install -r poster_server/requirements-test.txt
python -B -m pytest -q -p no:cacheprovider poster_server/tests
```

These tests use isolated private storage, real production rendering, authenticated
forms, negative upload/role/tampering cases and actual local Waitress HTTP round
trips with separate contributor and maintainer sessions. No historical/full-library
regression, production publication or real cleanup is needed. Platform-specific
results and unverified deployment environments are recorded in `VALIDATION.md`.
