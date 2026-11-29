"""Pinned, disposable Playlist v2 ADD fixture authority.

This authority is solely for an owned synthetic trial.  It cannot authorize
production, publication, a real destination or an arbitrary v2 candidate.
"""
from dataclasses import dataclass
from contextlib import contextmanager
import hashlib
import json
from pathlib import Path
import tempfile
import threading
import weakref

from create_defaults.bulk.common import BulkError, confined, fingerprint, reject_links
from create_defaults.bulk.contracts.playlist.v2_candidate import candidate_package

HERE = Path(__file__).resolve().parent
FIXTURE_SHA256 = 'b61b737e92459d648f1758fe6a1c5895a8858f57dcd2c885c299bf36dba26190'
_DESTINATIONS = weakref.WeakKeyDictionary()
_CAPABILITIES = weakref.WeakKeyDictionary()
_ISSUED_TRIALS = weakref.WeakKeyDictionary()
_ISSUE_LOCK = threading.Lock()


def fail(reason):
    raise BulkError('playlist_v2_fixture_' + reason, 'Playlist v2 fixture rejected: ' + reason)


def fixture():
    raw = reject_links(HERE / 'PLAYLIST_V2_FIXTURE.json').read_bytes()
    if len(raw) > 8192 or hashlib.sha256(raw.replace(b'\r\n', b'\n')).hexdigest() != FIXTURE_SHA256:
        fail('fixture_pin')
    from create_defaults.bulk.contracts.models import decode_json
    value = decode_json(raw)
    package = candidate_package()
    if (value['version'] != 2 or value['kind'] != 'offline-playlist-v2-fixture'
            or value['simulation'] is not True or value['production_authorized'] is not False
            or value['publication_authorized'] is not False
            or (value['contract_sha256'], value['rules_sha256']) !=
               (package.contract.sha256, package.rules.sha256)):
        fail('fixture_scope')
    return value


@dataclass(frozen=True)
class _Destination:
    trial: object
    root: Path
    snapshot: str
    filesystem_identity: tuple


class FixtureDestination:
    """An empty private namespace, created inside the trial and never adopted."""
    __slots__ = ('__weakref__',)

    def __init__(self, trial):
        from create_defaults.bulk.lifecycle.previews import CompositionTrial
        if type(trial) is not CompositionTrial or trial._closed:
            fail('foreign_trial')
        root = Path(tempfile.mkdtemp(prefix='playlist-v2-destination-', dir=trial.root)).resolve()
        stat = root.stat()
        _DESTINATIONS[self] = _Destination(trial, root, fingerprint([]), (stat.st_dev, stat.st_ino))
        _destination(self, trial)


def _destination(destination, trial):
    context = _DESTINATIONS.get(destination) if type(destination) is FixtureDestination else None
    if (context is None or context.trial is not trial or trial._closed
            or not reject_links(context.root).resolve().is_relative_to(trial.root)
            or not context.root.is_dir()):
        fail('foreign_destination')
    # An empty tree is a complete namespace proof for this fixture. No caller
    # can supply a filtered inventory or point the object at a live checkout.
    stat = context.root.stat()
    if ((stat.st_dev, stat.st_ino) != context.filesystem_identity
            or list(context.root.iterdir()) or fingerprint([]) != context.snapshot):
        fail('destination_drift')
    return context


@dataclass(frozen=True)
class _Capability:
    trial: object
    registry: object
    candidate: object
    destination: object
    registry_head: object
    candidate_sha256: str
    fixture_sha256: str
    destination_snapshot: str
    operation_id: str


class FixtureAddCapability:
    __slots__ = ('__weakref__',)

    def __init__(self):
        fail('use_issuer')

    def verify(self, *, trial, registry, candidate, destination, operation, operation_id):
        context = _CAPABILITIES.get(self)
        if context is None:
            fail('unowned_capability')
        if (trial is not context.trial or registry is not context.registry
                or candidate is not context.candidate or destination is not context.destination
                or operation != 'ADD' or operation_id != context.operation_id):
            fail('capability_scope')
        try:
            _verify(context)
        except Exception:
            # Once drift is observed, restoring the old bytes/head cannot revive
            # this invocation; the owner must start a fresh trial.
            _CAPABILITIES.pop(self, None)
            raise
        if _CAPABILITIES.get(self) is not context:
            fail('unowned_capability')
        return self

    def close(self):
        if _CAPABILITIES.pop(self, None) is None:
            fail('unowned_capability')

    def require_trial(self, trial):
        context = _CAPABILITIES.get(self)
        if context is None:
            fail('unowned_capability')
        verify_add(self, registry=context.registry, candidate=context.candidate,
            operation='ADD', operation_id=context.operation_id, trial=trial)

    def require_definitions(self, definitions):
        context = _CAPABILITIES.get(self)
        if context is None:
            fail('unowned_capability')
        self.require_trial(context.trial)
        if definitions != context.candidate.data()['effective_definitions']:
            fail('fixture_candidate')

    @contextmanager
    def verification(self):
        context = _CAPABILITIES.get(self)
        if context is None:
            fail('unowned_capability')
        self.require_trial(context.trial)
        yield
        self.require_trial(context.trial)


def _verify(context):
    from create_defaults.bulk.lifecycle.previews import CompositionTrial
    from create_defaults.bulk.lifecycle.identities import IdentityRegistry
    from create_defaults.bulk.lifecycle.candidates import PosterCandidate
    trial, registry, candidate = context.trial, context.registry, context.candidate
    value = fixture()
    if (type(trial) is not CompositionTrial or trial._closed or type(registry) is not IdentityRegistry
            or type(candidate) is not PosterCandidate or candidate.registry is not registry
            or registry.identity != value['registry_owner'] or registry.operations.root != trial.config.cache_dir
            or context.fixture_sha256 != FIXTURE_SHA256 or context.operation_id != value['operation']):
        fail('owner')
    trial.require(candidate)
    if registry.view().head != context.registry_head or candidate.registry_head != context.registry_head:
        fail('registry_revision')
    destination = _destination(context.destination, trial)
    if destination.snapshot != context.destination_snapshot:
        fail('destination_snapshot')
    fresh = candidate.verify()
    if fresh.sha256 != context.candidate_sha256 or candidate.sha256 != context.candidate_sha256:
        fail('candidate_changed')
    identity = value['identity']
    entry = registry.view().entry(identity)
    definitions = candidate.data()['effective_definitions']
    if (set(candidate.graph.index().outputs) != {identity} or set(definitions) != {identity}
            or candidate.data()['families'] or entry['id'] != identity
            or entry['category'] != 'Playlist' or entry['variant'] != value['variant']
            or entry['origin'] != 'assigned' or entry['revision'] != 1
            or entry['tombstone_sha256'] is not None or entry['aliases']
            or entry['semantic'] != dict(parent=None, key='proper-viewing-fixture', role='single', language='en')
            or entry['names'] != value['names'] or entry['original_names'] != value['names']
            or fingerprint(definitions[identity]) != value['definition_sha256']):
        fail('fixture_candidate')
    definition = definitions[identity]
    expected_content = {identity: dict(display_name=value['names']['display_name'],
        source=value['names']['source'], background_proposal=definition['composer']['base_color'],
        content_type=value['variant'])}
    if json.loads(candidate.content_json) != expected_content:
        fail('fixture_content')
    source = value['names']['source']
    for path in (confined(trial.config.asset_dir, source['path'], must_exist=True), HERE / 'assets/bsg.png'):
        if hashlib.sha256(reject_links(path).read_bytes()).hexdigest() != source['sha256']:
            fail('source_hash')
    if registry.view().head != context.registry_head:
        fail('registry_revision')
    _destination(context.destination, trial)


def issue(trial, registry, candidate, destination, *, operation, operation_id):
    """Issue one invocation-bound capability; repeated verification is idempotent."""
    from create_defaults.bulk.lifecycle.previews import CompositionTrial
    from create_defaults.bulk.lifecycle.identities import IdentityRegistry
    from create_defaults.bulk.lifecycle.candidates import PosterCandidate
    if (type(trial) is not CompositionTrial or type(registry) is not IdentityRegistry
            or type(candidate) is not PosterCandidate):
        fail('owner')
    value = fixture()
    if operation != 'ADD' or operation_id != value['operation']:
        fail('operation_scope')
    destination_context = _destination(destination, trial)
    context = _Capability(trial, registry, candidate, destination, candidate.registry_head,
        candidate.sha256, FIXTURE_SHA256, destination_context.snapshot, operation_id)
    _verify(context)
    with _ISSUE_LOCK:
        if trial in _ISSUED_TRIALS:
            fail('duplicate_invocation')
        capability = object.__new__(FixtureAddCapability)
        _CAPABILITIES[capability] = context
        _ISSUED_TRIALS[trial] = True
    return capability


def verify_add(capability, *, registry, candidate, operation, operation_id, trial=None):
    """Re-enter the owned fixture proof without trusting caller-supplied roots."""
    if type(capability) is not FixtureAddCapability:
        fail('unowned_capability')
    context = _CAPABILITIES.get(capability)
    if context is None:
        fail('unowned_capability')
    if trial is not None and trial is not context.trial:
        fail('capability_scope')
    return capability.verify(trial=context.trial, registry=registry, candidate=candidate,
        destination=context.destination, operation=operation, operation_id=operation_id)


def source_quality_fixture(capability, config, view, entry, report):
    """Reuse only the existing BSG fixture's exact source-quality observation."""
    if type(capability) is not FixtureAddCapability or capability not in _CAPABILITIES:
        fail('unowned_capability')
    context = _CAPABILITIES[capability]
    verify_add(capability, registry=context.registry, candidate=context.candidate,
        operation='ADD', operation_id=context.operation_id)
    current = context.registry.view()
    if (config.asset_dir != context.trial.config.asset_dir or config.cache_dir != context.trial.config.cache_dir
            or not config.offline or not reject_links(config.workspace_dir).resolve().is_relative_to(context.trial.root)
            or view.snapshot.sha256 != current.snapshot.sha256
            or entry != current.entry(fixture()['identity'])):
        fail('quality_context')
    from create_defaults.phase6.playlist import manifest
    row = next(r for r in manifest()['requests'] if r['request'] == 'bsg')
    review = row['fixture_quality_review']
    if report != review['report'] and 'fixture_quality_pillow13' in row:
        successor = row['fixture_quality_pillow13']
        if (set(successor) != {'pillow_version','before_report_sha256','report_sha256','soft_edge_samples'}
                or successor['pillow_version'] != '13.0.0'
                or fingerprint(review['report']) != review['report_sha256']
                or successor['before_report_sha256'] != review['report_sha256']
                or type(successor['soft_edge_samples']) is not int):
            fail('unreviewed_fixture_quality')
        selected = {**review['report'], 'halo_observations': {
            **review['report']['halo_observations'], 'soft_edge_samples': successor['soft_edge_samples']}}
        if fingerprint(selected) != successor['report_sha256']:
            fail('unreviewed_fixture_quality')
        review = {**review, 'report': selected, 'report_sha256': successor['report_sha256']}
    if (set(review) != {'kind','reviewer','decision','report','report_sha256','simulation',
            'real_approval','production_authorized','publication_authorized'}
            or review['kind'] != 'offline-source-quality-fixture'
            or review['reviewer'] != 'synthetic.actor.source-quality'
            or review['decision'] != 'ACKNOWLEDGED_FOR_FIXTURE_ONLY'
            or review['simulation'] is not True
            or any(review[k] is not False for k in ('real_approval','production_authorized','publication_authorized'))
            or report != review['report'] or fingerprint(report) != review['report_sha256']
            or report['sha256'] != row['logo']['sha256'] or report['sha256'] != fixture()['names']['source']['sha256']
            or report['integrity'] != 'valid' or report['mode'] != 'RGBA' or report['alpha_min'] != 0
            or not report['clear_pixels']
            or set(report['default_transparency_blockers']) - {'rectangular_alpha_background_not_proven_transparent'}):
        fail('unreviewed_fixture_quality')
    return {k:v for k,v in review.items() if k != 'report'}


def preparation_membership(value):
    """Parse only the pinned fixture ADD shape; this never creates authority."""
    pinned = fixture()
    return (value['required_members'] == [pinned['identity']]
        and set(value['source']['files']) == {'genre.yml','playlist.yml','profiles.yml','index-v1.json'}
        and value['source']['simulation'] is True and value['source']['production_authorized'] is False
        and len(value['members']) == 1
        and value['members'][0]['identity'] == pinned['identity']
        and value['members'][0]['destination'] == pinned['names']['public_path']
        and value['members'][0]['previous_sha256'] is None
        and value['members'][0]['previous_git_blob'] == '0'*40)


def require_phase3(capability, request, definition):
    if type(capability) is not FixtureAddCapability or capability not in _CAPABILITIES:
        fail('unowned_capability')
    context = _CAPABILITIES[capability]
    capability.require_trial(context.trial)
    value = fixture()
    if (request.identity != value['identity'] or request.variant != value['variant']
            or (request.package.contract.sha256, request.package.rules.sha256) !=
               (value['contract_sha256'], value['rules_sha256'])
            or fingerprint(definition) != value['definition_sha256']
            or definition['languages'] != ['en']):
        fail('phase3_scope')
    for _, path, _ in request.resolution.source_pins:
        if not reject_links(path).resolve().is_relative_to(context.trial.root):
            fail('phase3_source_root')
    return FIXTURE_SHA256
