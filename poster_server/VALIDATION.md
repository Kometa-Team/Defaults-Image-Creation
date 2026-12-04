# First working server — validation, 2026-12-03

Implementation base: PR #82's preserved
`78f9e88238cf7b172ce213c81f90f97d0343f38a`, containing both #79 and #80.
Only the new `poster_server/` directory changes. Existing workflows, production
modules, artwork, UUIDs, historical evidence, approvals and the other PR branches
are unchanged. The server draft targets the integration branch so its diff does
not mix server development with CI cutover changes.

## Actual platform evidence

| Platform / exact source | Focused result | Duration |
| --- | --- | --- |
| Windows 11 build 22631, x64, Python 3.13.17; `c7b3c4f0e12c863154145efb5d8e9bfe20406001` | Complete new application suite: **26 passed, 1 skipped** | 121.00 s |
| Same Windows environment; final launch implementation `b2d0cd5ee263b3eea0c3cff92be0e2b8c8e28188` | Credential/timeout/normalized-interpreter assertion: **1 passed**, 24 deselected; both actual Waitress HTTP flows: **2 passed** | 11.09 s + 26.55 s |
| Ubuntu 24.04.5 LTS, authorized WSL 2, x86_64, Python 3.13.18; `b2d0cd5ee263b3eea0c3cff92be0e2b8c8e28188` | Complete new application suite: **27 passed, zero skipped** | 88.14 s |

The Windows skip is native symlink creation denied by that environment. The
identical-byte artifact symlink substitution test actually ran and passed on
Linux ext4. Windows full-suite evidence is deliberately kept at its original SHA;
the final portable-launch change received the focused Windows companion checks
above. It is not labelled as another complete Windows run at the final SHA.
Subsequent evidence-only commits do not change any tested Python/template files.

Both platforms used clean, dedicated virtual environments with the new narrow
requirements profile; `pip check` passed. Linux workspace:
`/home/bullmoose20/repos/Defaults-Image-Creation-poster-server`, verified ext4,
kernel `6.18.58.1-microsoft-standard-WSL2`. Windows mounts were only used to
transfer Git bundles/dependency inputs, not to execute Linux tests or store state.
Windows and Linux checked out the same committed source. WSL evidence is not
bare-metal Linux or Docker qualification.

## What the tests executed

- Separate authenticated contributor/maintainer accounts and real session/CSRF
  forms, role forgery rejection, ownership protection and rejection of self-review
  even when the contributor also has a maintainer role.
- Real staged People Transparent and grayscale JPEG rendering; real Default
  Genre rendering; actual production output validators, expected 2000×3000
  dimensions, output modes and exact artifact hashes.
- Actual local Waitress HTTP round trips for People Transparent and Default
  Playlist, each including sign-in, source upload, generation, image retrieval,
  submission and a separate maintainer's exact-revision approval. These paths
  use real production renderers, not renderer mocks.
- Approve, reject with a reason, request changes, retained decision history,
  ordinary application restart and new-revision invalidation of prior approval.
- Source/artifact/request/template tampering, stale review bindings, malformed
  uploads, disguised file types, oversized uploads, path traversal, hostile Host,
  HTML escaping, login throttling, failed processing and expired processing leases.
- Credential-free worker environment, existing guarded subprocess authorization,
  timeout failure, a single processing slot and absent publication/cleanup routes.

The real HTTP cases dominate runtime (10–13 seconds each on these machines),
followed by Default image generation and physical template/resource hash checks.
The isolated security cases reuse copies of one real generated preview, rather
than rerendering it for each negative test. No full historical, categories,
contracts, People composition, full-library or admission regression was run.

A separate headless Chrome smoke check rendered the real login HTML/CSS at
1280×900 against a running local Waitress instance. The full workflow was tested
over real HTTP forms; full browser-driven interaction automation is not claimed.

## Corrected development failures

The initial adapter passed a metadata dictionary where existing typography
validation requires a renderer fingerprint string; the adapter now supplies that
fingerprint. Host-rejection testing found a Flask routing-error path that tried
to construct a redirect without a trusted URL adapter; invalid hosts now receive
a plain 400 response. Both fixes received focused positive/negative validation.

The initial Linux real-HTTP test failed before launching a worker. The existing
People diagnostic guard classifies the POSIX `PWD` variable as a password alias.
It therefore rejected an absolute source-prefixed script argument. Python also
preserved `source/../venv/bin/python` when the venv was invoked relatively. The
adapter now uses a fixed script path relative to trusted source and normalizes
the interpreter path **lexically**, preserving virtualenv symlink semantics. No
credential filter, historical source verifier or production module was weakened.
The corrected test checks captured arguments outside the deliberately caught
timeout exception. The final Linux suite passes with the real guard enabled.

An initial sparse-checkout export omitted the new directory; it was corrected
before qualification. That attempt collected no tests and is not passing evidence.

## Unverified / deliberately limited

- Docker Compose configuration parses successfully. Docker CLI is installed,
  but the Windows/Docker Desktop Linux engine pipe was absent from both Windows
  and WSL access. No image build or container smoke result is claimed. Native
  Linux Docker-host deployment remains unverified; no daemon was installed or
  started, and no remote host was used.
- Only the representative People Transparent/BW and Default Genre/Playlist
  combinations above were rendered in focused tests. The seven People styles are
  exposed through their existing APIs; other combinations are not an exhaustive
  new qualification of the underlying library.
- The web slice supports individual Genre/Playlist definitions in English.
  Other categories, overlays, generated families, translated layouts, model
  inference, publication and destructive cleanup are not web features.
- No public HTTPS/proxy deployment, penetration test or multi-host operation was
  performed. The supplied launcher/deployment binds locally; external use needs
  HTTPS, secure cookies, an explicit hostname allowlist and operator review.
- No GitHub write credentials reach processing, no image repository is modified
  and no production publication, cleanup or blocked-CI workaround is attempted.
