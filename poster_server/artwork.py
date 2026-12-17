"""Exact companion artwork for guided poster submissions."""

from pathlib import Path, PurePosixPath
import re
import shutil

from PIL import Image

from create_defaults.bulk.common import sha256
from create_defaults.bulk import overlays
from create_defaults.regular_files import regular
from create_people_posters.github_inventory_core import blob_sha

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
    return recorded == current or (category in {'genre', 'playlist'} and recorded == previous)


def poster_change(item):
    previous = item['request'].get('guided', {}).get('previous')
    if previous is None:
        return 'add'
    return 'unchanged' if previous['sha256'] == item['artifact_hash'] else 'replace'


def paths(poster, *, logo_stem=None):
    category, filename = PurePosixPath(poster).parts
    stem = logo_stem or filename.removesuffix('.jpg')
    if category == 'playlist':
        stem = re.sub(r' \((?:Timeline Order|Proper Viewing Order)\)$', '', stem, flags=re.IGNORECASE)
    return dict(logo=f'{category}/logos/{stem}.png',
                standard=f'{category}/overlays/standard/{stem}.png',
                bigger=f'{category}/overlays/bigger/{stem}.png')


def render_companions(intent, logo, directory):
    import json

    catalog = json.loads(overlays.CATALOG.read_text(encoding='utf-8'))
    policy = next(group for group in catalog['groups'] if group['id'] == intent['category'])
    generated = {}
    for asset, name in COMPANIONS.items():
        previous = intent['companions'][asset]
        if previous and intent['reuse_companions']:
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
    if set(generated) != COMPANIONS.keys():
        raise ValueError('Companion artwork is incomplete')
    for asset, name in COMPANIONS.items():
        proof = generated[asset]
        if proof is None:
            if not intent['reuse_companions'] or not intent['companions'][asset]:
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
    for asset, path in paths(intent['destination'], logo_stem=intent.get('companion_logo_stem')).items():
        previous = intent['companions'][asset]
        proof = generated[asset]
        unchanged = proof is None or proof['blob'] == previous
        rows[asset] = dict(destination=path, previous={'path': path, 'blob': previous} if previous else None,
                           change='unchanged' if unchanged else 'replace' if previous else 'add')
        if proof is not None:
            rows[asset].update(proof)
    return rows
