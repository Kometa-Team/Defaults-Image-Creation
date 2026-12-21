"""Exact companion artwork for guided poster submissions."""

from functools import lru_cache
import json
from pathlib import Path, PurePosixPath
import re
import shutil

from PIL import Image

from create_defaults.bulk.common import sha256
from create_defaults.bulk import overlays
from create_defaults.regular_files import regular
from create_people_posters.github_inventory_core import blob_sha

from .poster_categories import LEGACY, overlay_group

COMPANIONS = {
    'logo': 'logo.png',
    'standard': 'overlay-standard.png',
    'bigger': 'overlay-bigger.png',
}


def identity():
    return dict(studio=sha256(Path(__file__)), renderer=overlays.identity(), catalog=sha256(overlays.CATALOG))


def matches_identity(recorded, category):
    current = identity()
    previous = dict(current, studio='ba028b799b63a6cc501b5164ebef7cad4a0507b3326ef4cfa2256383c0083544')
    guided_predecessor = dict(current, studio='c9ffe703ae170af193e24f23881044c06a48ebd2fe3a0613054f25579cf1f42b')
    background_predecessor = dict(current, studio='5e421fbe52bdeb6a47b3c631b07eb251d52e2b62f14e4dac52bd3bbc26f84b13')
    return (recorded in (current, background_predecessor) or (category in LEGACY and recorded == guided_predecessor)
            or (category in {'genre', 'playlist'} and recorded == previous))


def poster_change(item):
    previous = item['request'].get('guided', {}).get('previous')
    if previous is None:
        return 'add'
    return 'unchanged' if previous['sha256'] == item['artifact_hash'] else 'replace'


@lru_cache(maxsize=1)
def policies():
    return {row['id']: row for row in json.loads(overlays.CATALOG.read_text(encoding='utf-8'))['groups']}


def paths(poster, *, logo_stem=None, logo_kind='logo'):
    if logo_kind != 'logo':
        return {}
    parts = PurePosixPath(poster).parts
    if len(parts) < 2:
        return {}
    root, *folders, filename = parts
    stem = logo_stem or filename.removesuffix('.jpg')
    if root == 'playlist':
        stem = re.sub(r' \((?:Timeline Order|Proper Viewing Order)\)$', '', stem, flags=re.IGNORECASE)
    white_logo = folders and folders[0] == 'white' and root in {'chart', 'network', 'streaming'}
    logo_root = f'{root}/logos/white' if white_logo else f'{root}/logos'
    result = {'logo': f'{logo_root}/{stem}.png'}
    group = policies().get(overlay_group(poster))
    if group:
        result.update((size, f"{rule['destination']}/{stem}.png")
                      for size, rule in group['sizes'].items())
    return result


def render_companions(intent, logo, directory):
    policy = policies().get(overlay_group(intent['destination']))
    generated = {}
    for asset, previous in intent['companions'].items():
        name = COMPANIONS[asset]
        if previous and (intent['reuse_companions'] or asset in intent.get('reuse_assets', ())):
            generated[asset] = None
            continue
        target = directory / name
        if asset == 'logo':
            shutil.copyfile(logo, target)
        else:
            overlays.render(dict(box=policy['sizes'][asset]['box'], trim=policy['trim']), logo, target)
        generated[asset] = dict(sha256=sha256(target), size=target.stat().st_size,
                                blob=blob_sha(target.read_bytes()))
    return generated


def check_companions(request, report, directory):
    intent = request.get('guided', {})
    if 'companions' not in intent:
        return
    generated = report['companions']
    expected = paths(intent['destination'], logo_stem=intent.get('companion_logo_stem'),
                     logo_kind=intent.get('logo_kind', 'logo'))
    if set(generated) != set(expected) or set(intent['companions']) != set(expected):
        raise ValueError('Companion artwork is incomplete')
    for asset in expected:
        name = COMPANIONS[asset]
        proof = generated[asset]
        if proof is None:
            if (not (intent['reuse_companions'] or asset in intent.get('reuse_assets', ()))
                    or not intent['companions'][asset]):
                raise ValueError('Companion artwork is missing')
            continue
        path = regular(directory, name)
        size = path.stat().st_size
        if size != proof['size'] or not 0 < size <= 12 * 1024**2:
            raise ValueError('Invalid companion artwork size')
        data = path.read_bytes()
        if blob_sha(data) != proof['blob'] or sha256(path) != proof['sha256']:
            raise ValueError('Companion artwork changed')
        with Image.open(path) as image:
            if image.format != 'PNG' or image.width * image.height > 24_000_000:
                raise ValueError('Invalid companion artwork')
            image.verify()


def companion_rows(item):
    intent = item['request'].get('guided', {})
    if 'companions' not in intent:
        return {}
    generated = item['report'].get('companions')
    if generated is None:
        return {}
    rows = {}
    for asset, path in paths(intent['destination'], logo_stem=intent.get('companion_logo_stem'),
                             logo_kind=intent.get('logo_kind', 'logo')).items():
        previous = intent['companions'][asset]
        proof = generated[asset]
        unchanged = proof is None or proof['blob'] == previous
        rows[asset] = dict(destination=path, previous={'path': path, 'blob': previous} if previous else None,
                           change='unchanged' if unchanged else 'replace' if previous else 'add')
        if proof is not None:
            rows[asset].update(proof)
    return rows
