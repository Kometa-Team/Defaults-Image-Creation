"""Calendar palette and typography changes remain one reviewed publication."""

from io import BytesIO
from pathlib import PurePosixPath
from urllib.parse import urlencode

from PIL import Image
import pytest

from poster_server import era_groups, guided, poster_categories
from poster_server.publication_plan import approved_member, member_files
from test_guided_workflow import CatalogGitHubFixture, ORIGIN, field, studio
from test_publisher import MERGE, image_bytes


@pytest.mark.parametrize(('path', 'color', 'font', 'count'), [
    ('decade/1990.jpg', True, False, 15),
    ('year/1995.jpg', True, False, 15),
    ('year/1995.jpg', False, True, 11),
    ('decade/1990.jpg', False, True, 11),
    ('year/1995.jpg', True, True, 25),
])
def test_calendar_scope_preserves_palette_and_typography(path, color, font, count):
    records = era_groups.installed()
    scope = dict(path=path, color_changed=color, font_changed=font, color='#123456',
                 font='fonts/Barlow-Regular.ttf', font_size=400)
    targets, updates = era_groups.targets_for(records, scope)
    assert len(updates) == count
    assert len(targets) == count * 2
    for row in targets:
        base = row['parent'] or row['path']
        assert row['settings'] == updates[base]['composer']
        year = int(PurePosixPath(base).stem)
        category = base.split('/')[0]
        changes_color = color and (category == 'decade' if path.startswith('decade/') else
                                   category == 'year' and year % 10 == 5)
        assert row['settings']['base_color'] == ('#123456' if changes_color else records[base]['composer']['base_color'])
        changes_font = font and year // 10 == 199
        assert row['settings']['font'] == ('fonts/Barlow-Regular.ttf' if changes_font else records[base]['composer']['font'])


def test_calendar_group_modify_render_review_and_catalog_publication(studio):
    from poster_server.app import process
    from create_defaults.bulk.retirement import LEDGER_PATH
    from poster_server import catalog_retirement
    from poster_server.publisher import run_once
    from poster_server.publication_queue import receipts

    records = era_groups.installed()
    category = 'year'
    path = 'year/1995.jpg'
    base = records[path]
    font = 'fonts/Barlow-Regular.ttf'
    scope = dict(path=path, color_changed=False, font_changed=True, color=base['composer']['base_color'],
                 font=font, font_size=era_groups.font_choices(records)[font])
    targets, _ = era_groups.targets_for(records, scope)
    for target in targets:
        studio.remote.put(target['path'], image_bytes('JPEG', 'green'))
    # Opening the Best Of version uses the same decade-group editor.
    key = next(key for key, (_, target) in guided.catalog_targets(category).items() if target == 'year/best/1995.jpg')
    url = '/posters/new?' + urlencode(dict(action='replace', category=category, poster=key))
    page = studio.author.get(url, base_url=ORIGIN)
    assert page.status_code == 200 and b'Shared artwork settings' in page.data
    response = studio.author.post(url, base_url=ORIGIN, headers={'Accept': 'application/json'},
                                  data=dict(csrf=field(page, 'csrf'), background=scope['color'], font=font))
    assert response.status_code == 201, response.text
    href = response.json['location']
    identity = href.rsplit('/', 1)[1]
    item = studio.store.item(identity)
    assert len(item['request']['era_group']['targets']) == 22
    process(studio.store, identity, expected_revision=1)
    item = studio.store.inspect(identity)
    assert item['status'] == 'preview', item['report']
    assert len(item['report']['era_group']) == 22
    image = studio.author.get(href + '/1/era-21', base_url=ORIGIN)
    assert image.status_code == 200
    with Image.open(BytesIO(image.data)) as poster:
        assert poster.size == (2000, 3000)
    assert b'22 related posters' in studio.author.get(href, base_url=ORIGIN).data
    studio.submit(href)
    review = studio.reviewer.get(href + '/destination', base_url=ORIGIN)
    assert b'22 related posters' in review.data
    assert studio.decision(href, page=review).status_code == 302
    approved = approved_member(studio.store, studio.store.inspect(identity))
    files = {row['destination'] for row in member_files(approved)}
    assert files == {row['path'] for row in targets}
    studio.confirm(studio.plan(identity))

    dic = CatalogGitHubFixture()
    for catalog_file in (*guided.CATALOG.glob('*.yml'), guided.CATALOG / 'index-v1.json'):
        dic.put(catalog_retirement.PREFIX + catalog_file.name, catalog_file.read_bytes())
    dic.put(catalog_retirement.LEDGER, LEDGER_PATH.read_bytes())
    assert run_once(studio.store, studio.remote, dic)
    assert dic.pr_writes == 1 and studio.remote.pr_writes == 0, receipts(studio.store)
    assert {catalog_retirement.PREFIX + 'year.yml', catalog_retirement.PREFIX + 'decade.yml'} == dic.files.keys()
    dic.default_files.update(dic.files)
    dic.default = MERGE
    dic.pull.update(state='closed', merged=True, merged_at='2026-12-17T12:00:00Z', merge_commit_sha=MERGE)
    studio.due()
    assert run_once(studio.store, studio.remote, dic)
    assert studio.remote.pr_writes == 1, receipts(studio.store)
    assert studio.remote.files.keys() == files


def test_year_color_group_previews_automatically_and_persists_palette(studio):
    import time
    import yaml
    from poster_server import catalog_retirement

    category = 'year'
    path = 'year/1995.jpg'
    records = era_groups.installed()
    color = guided.nearby_background('#123456', guided.catalog_backgrounds())
    original = records[path]['composer']
    scope = dict(path=path, color_changed=True, font_changed=False, color=color,
                 font=original['font'], font_size=original['font_size'])
    targets, _ = era_groups.targets_for(records, scope)
    for row in targets:
        studio.remote.put(row['path'], image_bytes('JPEG', 'green'))
    key = records[path]['id']
    url = '/posters/new?' + urlencode(dict(action='replace', category=category, poster=key))
    page = studio.author.get(url, base_url=ORIGIN)
    response = studio.author.post(url, base_url=ORIGIN, headers={'Accept': 'application/json'},
                                  data=dict(csrf=field(page, 'csrf'), background=color, font=original['font']))
    assert response.status_code == 201, response.text
    href = response.json['location']
    identity = href.rsplit('/', 1)[1]
    page = studio.author.get(href, base_url=ORIGIN)
    assert b'data-auto-preview' in page.data
    response = studio.author.post(href + '/process', base_url=ORIGIN,
                                  data=dict(csrf=field(page, 'csrf'), revision=field(page, 'revision')))
    assert response.status_code == 302
    deadline = time.monotonic() + 620
    while studio.store.item(identity)['status'] == 'processing' and time.monotonic() < deadline:
        time.sleep(1)
    item = studio.store.inspect(identity)
    assert item['status'] == 'preview', item['report']
    assert len(item['report']['era_group']) == 30
    group = item['request']['era_group']
    assert all(row['settings']['base_color'] == color for row in group['targets'])
    studio.submit(href)
    assert studio.decision(href).status_code == 302
    approved = approved_member(studio.store, studio.store.inspect(identity))
    dic = CatalogGitHubFixture()
    from create_defaults.bulk.retirement import LEDGER_PATH
    for catalog_file in (*guided.CATALOG.glob('*.yml'), guided.CATALOG / 'index-v1.json'):
        dic.put(catalog_retirement.PREFIX + catalog_file.name, catalog_file.read_bytes())
    dic.put(catalog_retirement.LEDGER, LEDGER_PATH.read_bytes())
    _, tree = dic.head('main')
    edits = era_groups.catalog_changes(dic, tree, catalog_retirement.snapshot(dic, tree), [approved])
    assert set(edits) == {catalog_retirement.PREFIX + 'year.yml'}
    changed = yaml.safe_load(edits[catalog_retirement.PREFIX + 'year.yml'][1])
    for row in changed['definitions']:
        name = row['composer'].get('out_name')
        if row.get('generator') or not str(name).isdigit():
            continue
        if int(name) % 10 == 5:
            assert row['composer']['base_color'] == color
        else:
            assert row['composer']['base_color'] == records[f'year/{name}.jpg']['composer']['base_color']


def test_calendar_review_checks_all_blobs_without_downloading_images(studio, monkeypatch):
    from poster_server.replacement import current_artwork
    from poster_server.storage import Invalid

    paths = ['year/1995.jpg', 'year/best/1995.jpg', 'year/2005.jpg']
    for path in paths:
        studio.remote.put(path, image_bytes('JPEG', 'green'))
    observed = current_artwork(paths)
    group = {'guided': {'previous': observed[paths[0]][0]},
             'era_group': {'targets': [dict(path=path, previous=observed[path][0]) for path in paths]}}
    def unavailable(*args, **kwargs):
        pytest.fail('Review must not download the previously verified JPEGs')
    monkeypatch.setattr(studio.remote, 'blob', unavailable)
    assert era_groups.review_preimages(group) == observed[paths[0]][0]
    studio.remote.put(paths[-1], image_bytes('JPEG', 'red'))
    with pytest.raises(Invalid, match='related calendar poster changed'):
        era_groups.review_preimages(group)
