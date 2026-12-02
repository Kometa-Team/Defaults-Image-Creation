# Default operations outside GitHub Actions

PR 1B removes live Default imports of legacy `ci/` admission modules. It uses
the existing generators, validators, fixture browser and transport. It does not
change publishing behavior or grant publication authority.

## Source integrity

`create_defaults/source_integrity.py` separates three kinds of checks:

* Historical inventory hashes stay in their original sealed manifests. Git
  objects are read with replacement objects disabled, exact `100644` blob modes,
  bounded object sizes, Git blob identity checks and the original SHA-256 values.
  Activation's original updates are resolved at the manifest integration in
  the retained history; adoption uses its original `source_commit`.
* The existing pre-extraction revision
  `cd6b6329e097dfefd01691f08b172fde1649fd4c` supplies retained source and artifact
  identities. It is evidence, not operational approval. Frozen renderer
  validation and the wash adapter still reject changes to the retained renderer.
  The wash compiles only the live renderer's verified inline operation; its
  historical bytes are used for comparison. Canonical records and calibration
  receipts remain unchanged. Current calibration expectations separately derive
  the live adapter and policy provenance after checking the retained record.
* The small `LIVE_SOURCES` set lists the source modules whose CI imports were
  extracted. Read-only activation/adoption validation verifies their exact
  committed bytes independently of their historical hashes, and reports
  `current_source_commit` separately. All other inventory members retain exact
  retained-byte checks. This identity proof does not approve arbitrary commits
  or authorize staging, cleanup or publication.

Routine rendering, preview, source inventory validation and canonical fixture
checks need no new approval. Missing historical Git objects fail closed; retain
the repository history rather than using a shallow source export.

## Existing operator commands

Run from the repository root using the repository's existing Python environment
and pinned requirements. Examples work in PowerShell and Linux shells:

```text
python -B -m create_defaults.bulk.baselines
python -B -c "from create_defaults.bulk.contracts.activation.protection import verify; print(verify())"
python -B -c "from create_defaults.bulk.contracts.adoption.sources import load_pins, verify_sources; print(verify_sources(load_pins()))"
python -B -m create_defaults.phase6.render_review --output-dir <new-review-directory>
```

Staging and approved transport keep their existing artifact, review, destination
preimage and recovery checks and require an independent approved implementation:

```text
python -B -m create_defaults.phase6.staging_app --state <new-state-directory> --expected-head <checkout-sha> --approved-commit <maintainer-approved-sha>
python -B -m create_defaults.phase6.verify_approved_transport --approved-dir <approved-jpegs> --output-dir <new-evidence-directory> --expected-head <checkout-sha> --approved-commit <maintainer-approved-sha>
```

Obtain the exact approved SHA directly from the maintainer after review, through
an independently trusted operator channel. Confirm the full 40-character SHA
before configuring a scheduler or invoking the command. Do not obtain approval
from the candidate checkout, its manifests, `git rev-parse HEAD`, or an arbitrary
commit on main. A SHA alone is not proof that the maintainer approved it: that
decision and the trusted delivery of the parameter are operator responsibilities.
To rotate it, obtain a fresh explicit decision for the new revision and replace
the scheduler's external argument. A stale argument rejects the new checkout.

The verifier requires the exact approved HEAD and independently checks its tree
through authenticated GET access to the expected GitHub source repository using
`GH_TOKEN` or `GITHUB_TOKEN`. It rejects dirty files, unexpected index flags,
ignored Python/native executable code, nonregular Git source modes and physical
source edits, and repeats the local checks after remote verification. Source
approval does not authorize changes to retained Phase 6 approved artifacts or
catalog UUID/ownership data. Those stay independently pinned.

Use an external virtual environment and `-B`; ignored bytecode or executable code
inside an operational checkout causes rejection. Use a fresh clean checkout
instead of deleting retained recovery or evidence directories. The trust model
assumes a trusted interpreter, installed dependencies and operator host. Git
environment overrides cannot redirect the verifier's object or index lookup.

## Focused tests

```text
python -B -m pytest create_defaults/tests/test_source_integrity.py create_defaults/tests/test_source_consumers.py -q
```

The retained regular-file tests are in `create_defaults/tests/test_regular_files.py`.
Existing focused staging collision, stale-state, catalog tampering and closing
proof tests remain in `create_defaults/phase6/tests`. Full historical discovery,
People, categories and contracts regression are not prerequisites to running
these focused checks. Historical test modules may still import legacy CI;
operational Default modules do not.

## Coordinated CI cutover dependencies

Workflows and historical admission modules are intentionally unchanged here.
PR 1A remains at `0b6fbc11055e70f2bdf256ebdfb71fafca326278`; its five workflow
categories reject changed People retention tests and source through the circular
startup-retention, README, retention, collection, M5 and source-only admission
chain. Those failures remain accepted cutover blockers.

PR 1B changes formerly pinned Default operational source. Existing historical
admission and tests asserting exact successor source will therefore reject it;
their historical receipts must not be resealed to make new code look old.
At the coordinated PR 3 cutover, replace those admission entrypoints with
independent PR integrity checks, keep historical proofs on their original Git
objects, and use external functional tests and live implementation verification
for current code. Preserve the existing publication/recovery and owner approval
boundaries. No new successor receipt is needed. PR 1B neither implements that
cutover nor starts PR 2.
