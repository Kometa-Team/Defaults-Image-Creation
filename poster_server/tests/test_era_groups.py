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
    group = item['request']['era_group']
    assert len(item['report']['era_group']) == 4
    assert set(group['preview_paths']) == {'decade/1990.jpg', 'decade/best/1990.jpg',
                                          'year/1995.jpg', 'year/best/1995.jpg'}
    folder = studio.store.directory(identity, 1)
    assert not (folder/'era-publication').exists()
    assert len(list(folder.rglob('*.jpg'))) == 4
    index = next(index for index, row in enumerate(group['targets']) if row['path'] == 'year/best/1995.jpg')
    image = studio.author.get(href + f'/1/era-{index}', base_url=ORIGIN)
    assert image.status_code == 200
    with Image.open(BytesIO(image.data)) as poster:
        assert poster.size == (2000, 3000)
    detail = studio.author.get(href, base_url=ORIGIN)
    assert b'22 related posters' in detail.data and b'Previewing 4 of 22 posters' in detail.data
    assert detail.text.count('loading="lazy"') == 4
    studio.submit(href)
    review = studio.reviewer.get(href + '/destination', base_url=ORIGIN)
    assert b'22 related posters' in review.data
    assert studio.decision(href, page=review).status_code == 302
    approved = approved_member(studio.store, studio.store.inspect(identity))
    files = {row['destination'] for row in member_files(approved)}
    assert files == {row['path'] for row in targets}
    deferred = [row for row in member_files(approved) if row.get('deferred')]
    assert len(deferred) == 18
    assert all('sha256' not in row['previous'] for row in deferred)
    studio.confirm(studio.plan(identity))
    assert not (folder/'era-publication').exists()

    dic = CatalogGitHubFixture()
    for catalog_file in (*guided.CATALOG.glob('*.yml'), guided.CATALOG / 'index-v1.json'):
        dic.put(catalog_retirement.PREFIX + catalog_file.name, catalog_file.read_bytes())
    dic.put(catalog_retirement.LEDGER, LEDGER_PATH.read_bytes())
    assert run_once(studio.store, studio.remote, dic)
    assert dic.pr_writes == 1 and studio.remote.pr_writes == 0, receipts(studio.store)
    import json
    manifest = json.loads((folder/'era-publication/result.json').read_text())
    assert len(manifest['validation']['era_group']) == 22
    assert {catalog_retirement.PREFIX + 'year.yml', catalog_retirement.PREFIX + 'decade.yml'} == dic.files.keys()
    dic.default_files.update(dic.files)
    dic.default = MERGE
    dic.pull.update(state='closed', merged=True, merged_at='2026-12-17T12:00:00Z', merge_commit_sha=MERGE)
    studio.due()
    assert run_once(studio.store, studio.remote, dic)
    assert studio.remote.pr_writes == 1, receipts(studio.store)
    assert studio.remote.files.keys() == files
    studio.remote.default_files.update(studio.remote.files)
    studio.remote.default = MERGE
    studio.remote.pull.update(state='closed', merged=True, merged_at='2026-12-17T12:00:00Z', merge_commit_sha=MERGE)
    studio.due()
    assert run_once(studio.store, studio.remote, dic)
    assert receipts(studio.store)[0]['state'] == 'published'
    assert studio.remote.pr_writes == 1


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
    assert len(item['report']['era_group']) == 2
    group = item['request']['era_group']
    assert group['preview_paths'] == ['year/1995.jpg', 'year/best/1995.jpg']
    detail = studio.author.get(href, base_url=ORIGIN)
    assert b'Previewing 2 of 30 posters' in detail.data
    assert detail.text.count('loading="lazy"') == 2
    folder = studio.store.directory(identity, 1)
    assert not (folder/'era-publication').exists()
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
    assert len([row for row in member_files(approved) if row.get('deferred')]) == 28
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


def test_grouped_category_choices_and_filters(studio):
    import json
    from uuid import uuid4

    start = studio.author.get('/posters/new?action=add', base_url=ORIGIN)
    assert b'>Decade / Year<' in start.data and b'>Audio / Subtitle Language<' in start.data
    for category in ('year', 'decade', 'audiolanguage', 'subtitlelanguage'):
        assert f'category={category}"'.encode() not in start.data
    language = studio.author.get('/posters/new?action=add&category=language', base_url=ORIGIN, follow_redirects=True)
    assert language.status_code == 200 and b'Start fresh' in language.data
    assert b'category=audiolanguage' in language.data
    calendar = studio.author.get('/posters/new?action=replace&category=calendar', base_url=ORIGIN, follow_redirects=True)
    assert calendar.status_code == 200
    assert b'category=year' in calendar.data and b'category=decade' in calendar.data

    owner = studio.store.logscan_user({'id': '11', 'name': 'Contributor', 'maintainer': False})
    with studio.store.db() as db:
        for category in ('audiolanguage', 'subtitlelanguage', 'year', 'decade', 'genre'):
            identity = uuid4().hex
            db.execute('INSERT INTO submissions VALUES(?,?,1)', (identity, owner['id']))
            request = dict(kind='default', title='Test ' + category, guided=dict(action='add', category=category))
            db.execute("INSERT INTO revisions VALUES(?,1,?,'test',NULL,NULL,NULL,'ready_for_review',0)",
                       (identity, json.dumps(request)))
    for group, members in [('language', ('audiolanguage', 'subtitlelanguage')), ('calendar', ('year', 'decade'))]:
        page = studio.author.get('/posters/?category=' + group, base_url=ORIGIN)
        for category in members:
            assert ('Test ' + category).encode() in page.data
        assert b'Decade / Year (2)' in page.data and b'Audio / Subtitle Language (2)' in page.data
        assert b'Add (2)' in page.data
        assert b'Test genre' not in page.data
    old = studio.author.get('/posters/?category=year', base_url=ORIGIN)
    assert b'Test year' in old.data and b'Test decade' in old.data


def test_deferred_publication_only_includes_changed_artwork(tmp_path, monkeypatch):
    import hashlib
    from types import SimpleNamespace
    from create_people_posters.github_inventory_core import blob_sha
    from poster_server.adapters import fingerprint
    from poster_server.publication_plan import BRANCH, REPOSITORY, limits
    from poster_server.publisher import files_for

    def artwork(path, color):
        path.parent.mkdir(parents=True, exist_ok=True)
        with Image.new('RGB', (2000, 3000), color) as image:
            image.save(path, format='JPEG')
        data = path.read_bytes()
        return dict(size=len(data), sha256=hashlib.sha256(data).hexdigest(), blob=blob_sha(data))

    primary = artwork(tmp_path/'poster.jpg', 'green')
    unchanged = artwork(tmp_path/'era-publication/era/0.jpg', 'blue')
    changed = artwork(tmp_path/'era-publication/era/1.jpg', 'red')
    identity = 'a' * 32
    member = dict(id=identity, revision=1, destination='year/1995.jpg', previous=None,
                  size=primary['size'], sha256=primary['sha256'], era_artwork=[
        dict(id=identity, revision=1, destination='year/2005.jpg', deferred=True, asset='era/0.jpg',
             previous=dict(path='year/2005.jpg', blob=unchanged['blob'])),
        dict(id=identity, revision=1, destination='year/2015.jpg', deferred=True, asset='era/1.jpg',
             previous=dict(path='year/2015.jpg', blob='b' * 40)),
    ])
    members = [member]
    batch = dict(members=members, bytes=limits()[1], membership_sha256=fingerprint(members))
    lease = SimpleNamespace(batch=batch, id=fingerprint(dict(repository=REPOSITORY, branch=BRANCH, members=members)),
                            store=SimpleNamespace(directory=lambda *args: tmp_path))
    monkeypatch.setattr(era_groups, 'publication_artifacts', lambda *args: {
        'year/2005.jpg': unchanged, 'year/2015.jpg': changed})
    expected = files_for(lease)
    assert set(expected) == {'year/1995.jpg', 'year/2015.jpg'}
    assert expected['year/2015.jpg'][2] == changed['blob']

def test_calendar_template_accepts_the_pre_based_on_adapter_only():
    from copy import deepcopy
    from poster_server.adapters import BASED_LAYOUT_PREDECESSOR, fingerprint, template, template_matches
    from poster_server.era_groups import matches_calendar_template
    from poster_server.guided import template_example

    selected = template('default', template_example('decade'))
    previous = deepcopy(selected)
    previous['application']['adapters.py'] = BASED_LAYOUT_PREDECESSOR
    old_hash = fingerprint(previous)
    row = {'template_hash': old_hash}
    assert matches_calendar_template(selected, row)
    assert template_matches({'template_snapshot': previous, 'template_hash': old_hash}, selected)
    changed = deepcopy(selected)
    changed['definition']['composer']['base_color'] = '#012345'
    assert not matches_calendar_template(changed, row)
