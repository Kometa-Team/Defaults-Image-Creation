"""Immediate Default consumers, independently of the legacy CI admission graph."""
import builtins
import json
from pathlib import Path
from types import SimpleNamespace

from PIL import Image
import pytest

from create_defaults import source_integrity as proof


@pytest.fixture(autouse=True)
def forbid_ci_imports(monkeypatch):
    original = builtins.__import__
    def guarded(name, *args, **kwargs):
        if name == 'ci' or name.startswith('ci.'):
            raise AssertionError('Operational Default consumer imported legacy CI: ' + name)
        return original(name, *args, **kwargs)
    monkeypatch.setattr(builtins, '__import__', guarded)


def test_live_wash_uses_live_renderer_and_preserves_alpha():
    from create_defaults.bulk.contracts.logos.wash import white_wash, SOURCE_SHA256
    image = Image.new('RGBA', (2, 2), (10, 20, 30, 123))
    result, identity = white_wash(image)
    assert result.getchannel('A').tobytes() == image.getchannel('A').tobytes()
    assert result.getpixel((0, 0)) == (255, 255, 255, 123)
    assert identity['source_sha256'] == SOURCE_SHA256


def test_renderer_projection_rejects_forged_input():
    with pytest.raises(ValueError, match='projection input'):
        proof.renderer_history(proof.ROOT, b'forged renderer')


def test_renderer_validation_rejects_physical_tampering(monkeypatch):
    from create_defaults.validation_manifest import text_digest
    name = 'create_defaults/create_poster.py'
    expected = proof.digest(proof.historical_blob(name, proof.RENDERER_BASE).decode('utf-8-sig').encode())
    assert proof.renderer_hash(proof.ROOT, expected) == text_digest(proof.ROOT / name)
    original = Path.read_bytes
    monkeypatch.setattr(Path, 'read_bytes', lambda p: original(p)+b'\n# unauthorized' if p == proof.ROOT/name else original(p))
    with pytest.raises(ValueError, match='protected Default source'):
        proof.renderer_hash(proof.ROOT, expected)


@pytest.mark.parametrize('name', [
    'destination-preflight-v1.json', 'evidence-consumption-v1.json',
    'phase3-final-acceptance-v1.json', 'translation-preflight-v1.json',
])
def test_canonical_fixture_still_verifies_original_preimage(name):
    from create_defaults.phase6.canonical_fixtures import current_fixture, HISTORICAL
    value = current_fixture(name)
    assert value['predecessor_sha256'] == HISTORICAL[name]


def test_canonical_fixture_rejects_modified_physical_bytes(monkeypatch):
    from create_defaults.phase6.canonical_fixtures import current_fixture
    target = proof.ROOT / 'create_defaults/phase6/canonical/destination-preflight-v1.json'
    original = Path.read_bytes
    monkeypatch.setattr(Path, 'read_bytes', lambda p: original(p)+b' ' if p == target else original(p))
    with pytest.raises(ValueError, match='protected Default source'):
        current_fixture('destination-preflight-v1.json')


def test_staging_cli_keeps_independent_approval_separate_from_expected_head(tmp_path, monkeypatch):
    from create_defaults.phase6 import staging_app, staging_lifecycle
    seen = []
    monkeypatch.setattr(proof, 'verify_checkout', lambda **kw: seen.append(kw))
    def app(fixtures, state, source_proof):
        source_proof()
        return SimpleNamespace(root=tmp_path, _save=lambda *args: None)
    monkeypatch.setattr(staging_lifecycle, 'BrowserStaging', app)
    monkeypatch.setattr(staging_app, 'server_for', lambda *args:
        SimpleNamespace(server_port=8765, serve_forever=lambda: None))
    staging_app.main(['--state', str(tmp_path), '--expected-head', 'a'*40,
                      '--approved-commit', 'b'*40])
    assert seen == [dict(expected_head='a'*40, approved_commit='b'*40, require_approval=True)]


def test_approved_transport_requires_explicit_operator_revision():
    from create_defaults.phase6 import verify_approved_transport
    with pytest.raises(SystemExit):
        verify_approved_transport.main(['--approved-dir', 'unused', '--output-dir', 'unused',
                                        '--expected-head', 'a'*40])


def test_real_activation_and_adoption_source_inventories():
    from create_defaults.bulk.contracts.activation.protection import verify
    from create_defaults.bulk.contracts.adoption.sources import load_pins, verify_sources
    activation = verify()
    adoption = verify_sources(load_pins())
    assert activation['production_files_verified'] == 190
    assert activation['current_source_commit'] == adoption['current_source_commit']
    assert not activation['publication_authorized'] and not adoption['publication_authorized']
