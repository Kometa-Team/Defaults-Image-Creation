# Focused CI cutover evidence — 2026-12-02

No full historical, contracts, categories, People composition or renderer
regression was run for this cutover. Prior #79/#80 evidence stays associated with
those commits; it is not a claim of full combined-candidate qualification.

## Exact candidates and environments

- Historical/main base: `cd6b6329e097dfefd01691f08b172fde1649fd4c`.
- Final bootstrap verifier and tests: `66601056cd14b425b09c887be5394ccc13994f42`.
- Combined production implementation: `876a2da13ad32a65664ba6fa8877942b2da97bc4`.
  Both original PR tips are ancestors, with no source conflicts or rewrites.
  Subsequent verifier-only and documentation commits do not change these tested
  production source blobs; the verifier's changed boundaries were tested below.
- Windows: Windows 11 build 22631, AMD64, CPython 3.13.17, PyYAML 6.0.3;
  isolated existing `.venv-external` environment outside the integration checkout.
- Linux: authorized Ubuntu 24.04.5 LTS WSL 2 on LENOVO, x86_64,
  kernel `6.18.58.1-microsoft-standard-WSL2`, native ext4,
  CPython 3.13.18, PyYAML 6.0.3 in the existing isolated qualification venv.
  Test workspace `/home/bullmoose20/repos/Defaults-Image-Creation-ci-cutover`.
  Windows mounts were used only to transfer exact Git bundles, never as the
  Linux test workspace. This is WSL 2 evidence, not bare-metal or hosted evidence.

## Focused results, reused without exhaustive reruns

| Group | Windows | Linux | Scope / exact evidence |
| --- | --- | --- | --- |
| Integrity core baseline | 42 passed, 4.60 s | Included in 54 passed, 3.80 s | Initial core at the bootstrap source; Windows workflow loader 6 passed separately in 0.20 s; subsequent security cases validated as focused deltas |
| Workflow loader / artifact and path additions | All affected cases passed; final pre-catalog subset 20 passed, 0.21 s | 54 passed, 3.80 s | Linux exact `e2a7867fb0c8f88ecb962786c3023247c517bedc`; no failures/skips |
| Changed catalog boundary including format/output preservation | 12 passed, 44 deselected, 0.42 s | 12 passed, 44 deselected, 0.21 s | Exact source blobs committed in `257f19cf07d077a4c5dd0cfd56095626fff5283d`; no skips; unchanged 44 cases reused |
| Directory alias / affected path cases | 14 passed, 43 deselected, 0.21 s | 14 passed, 43 deselected, 0.34 s | Final verifier `8184a324eda8a932caeaadaedefd7e559ef75464`; Linux exact combined candidate; unchanged cases reused |
| Retained authority/fixture audit delta | 26 passed, 41 deselected, 0.23 s | 26 passed, 41 deselected, 0.24 s | Exact verifier `66601056cd14b425b09c887be5394ccc13994f42`; adds ten modification/deletion cases for original canary authorization, historical-runtime index, acceptance, Playlist fixture and implementation authorization records |
| Retired-workflow original object boundary | 4 passed, 28 deselected, 9.50 s | 4 passed, 28 deselected, 5.31 s | New tests: original historical member works without live file; wrong hash and original executable mode fail; unrelated live source tampering fails |
| Activation/adoption immediate consumer and guard negatives | 8 passed, 79 deselected, 56.96 s | 8 passed, 79 deselected, 101.77 s | Real activation/adoption inventories; changed production source, controller injection, synthetic matching pin and pin removal cases. No contract regression fixture selected |
| Real inventories after physical workflow deletion | 1 passed, 8.37 s | Included in combined 8 above | Windows single-case recheck specifically because the physical file was removed; no entire group repeated |

The final verifier has **67 distinct passing security cases on each platform**,
using the unchanged baseline plus the focused deltas above, not a newly repeated
67-case run. There are no failing or skipped selected cases. Deselected cases
were intentionally outside these focused groups, not artificial skips.
The 12 integration cases passed independently on both platforms. The repeated
real-inventory proof is explicitly justified by workflow deletion.

Negative coverage includes protected artwork/receipt/pin/recovery modification
and deletion, fake candidate approvals, a modified candidate checker plus tampered
receipt, workflow authority changes, unsafe paths, symlink/mode/gitlink
substitution, case/Unicode/directory aliases, malformed JSON, forged Git blobs,
truncated API trees, stale PR heads, catalog ownership/UUID/source/path/seal
tampering, changed original identities, and base-loader blob/path/size/ref errors.
Candidate Python containing an exception is accepted as data and never executed.

The external activation inventory proof, not the new hosted job, is the focused
test bottleneck: it repeatedly authenticates 190 members and performs physical
copies for isolated negative cases (56.96 s Windows / 101.77 s Linux). The new
verifier avoids that work. An initial baseline catalog probe took 68.15 s because
it parsed every YAML file through separate Git reads; that was removed before
finalization. The changed-file implementation's real baseline consistency probe
took 0.64 s. No full-library invocation was used to fix legacy admission failures.

## Actual-object and authenticated API checks

The trusted local verifier accepted both exact preserved PR tips against the
historical/main base: #79 changed 11 files (0.524 s); #80 changed 15 files
(0.481 s). It accepted the combined candidate against the bootstrap: 43 changed
files, **2,559 protected objects unchanged** at the initial verifier boundary, no candidate code executed and no
publication authorization granted. An initial CLI probe supplied an abbreviated
base SHA and correctly rejected it; the exact 40-character invocation passed.
The final audit expanded that boundary to **2,594 protected objects**, covering
retained canary and acceptance records in addition to the original checks.

The authenticated read-only API path independently confirmed the current open PR
base/head records before and after each check: #79 passed in 9.393 s, #80 in
6.280 s, 12 GET requests total, zero API writes. This tests real GitHub transport
and PR binding; it does not qualify a hosted workflow or its merge-check wiring.

The independent People historical-retention proof also passed on the combined
Windows tree: original commit `36083d9f3b693c54d339e1bedc32e12be07383bd`,
12 members, publication authorization false. No cleanup or publication was run.

## Remaining gaps and cutover gates

- Hosted workflow execution and required-check association cannot be validated
  until the additive bootstrap reaches main. This is a mandatory owner gate
  before merging the integration PR, not a claimed passing hosted result.
- Repository policy must permit the base-owned `pull_request_target` job. Owner
  must confirm review enforcement and required checks; authenticated push-only
  access cannot establish all settings. No settings were changed.
- Full external Windows/Linux regression of the combined production candidate
  has not been performed. Existing broader evidence on #79/#80 is retained with
  its original SHA. No end-to-end destination publication, destructive cleanup,
  real recovery execution or artwork generation was performed.
- Legacy `ci/` admission modules and their historical tests remain in Git. The
  new workflow never imports or runs them. Source-import audit found no live
  operational `ci/` imports in People/Defaults; remaining matches are tests in
  `phase4/m6_tests`, `phase4/m7_tests`, `reliability_tests` and historical suites.
  The standalone People historical proof still reads the preserved
  `ci/people-retention-maintenance-v1.json` receipt as data; no live admission
  module import is required. Do not delete that historical data during cleanup.
- The bootstrap's final documentation commit uses `[skip ci]` to avoid launching
  the 16 explicitly retired heavyweight PR workflows for a documentation/tested
  bootstrap. This is disclosed, not a passing result. It does not suppress the
  new `pull_request_target` workflow once installed on main. Required legacy
  contexts may remain pending until the owner performs the coordinated cutover.
  See [GitHub's event-specific skip behavior](https://docs.github.com/en/actions/how-tos/manage-workflow-runs/skip-workflow-runs).

See `CI_CUTOVER.md` for the exact removal inventory, retained safeguards,
integration sequence and rollback. No PR or production branch was merged.
