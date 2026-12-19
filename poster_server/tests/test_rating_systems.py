"""Test shared provider ratings and country rating system entry points."""

from urllib.parse import urlencode

import pytest

from create_defaults.bulk.poster_destinations import belongs
from poster_server import guided, rating_editor
from poster_server.artwork import paths
from poster_server.publication_plan import approved_member, member_files
from test_guided_workflow import CatalogGitHubFixture, ORIGIN, field, logo, studio
from test_publisher import MERGE, image_bytes


def test_content_rating_country_registry():
    from create_defaults.bulk.rating_systems import COUNTRIES

    assert len(COUNTRIES) == 249
    assert COUNTRIES['ca'] == 'Canada'
    assert belongs('content_rating/ca/PG.jpg', 'contentrating')
    assert belongs('content_rating/uk/PG.jpg', 'contentrating')
    assert belongs('content_rating/imdb/PG.jpg', 'contentrating')
    assert not belongs('content_rating/qq/PG.jpg', 'contentrating')
    assert not belongs('content_rating/logos/PG.jpg', 'contentrating')


@pytest.mark.parametrize(('group', 'code', 'caption'), [('cs', '19', 'AGE 19+'), ('mal', 'TV-14', 'RATED TV-14')])
def test_add_provider_rating_inherits_complete_system(studio, group, code, caption):
    key = rating_editor.systems()[group]
    url = f'/posters/new?action=add&category=contentrating&propose=1&poster={key}'
    page = studio.author.get(url, base_url=ORIGIN)
    assert page.status_code == 200, page.text
    assert b'name="source"' not in page.data and b'name="background"' not in page.data
    assert b'uses the existing catalog logo and background' in page.data
    response = studio.author.post(url, base_url=ORIGIN, data={'csrf': field(page, 'csrf'), 'poster_name': code})
    assert response.status_code == 302, response.text
    identity = studio.submit(response.location, render=True)
    item = studio.store.inspect(identity)
    assert item['request']['caption'] == caption
    assert item['request']['guided']['background'] == guided.replacement_defaults('contentrating', key)[0].upper()
    assert studio.decision(response.location).status_code == 302
    approved = approved_member(studio.store, studio.store.inspect(identity))
    assert approved['catalog_add']['composer']['logo'] == f'logos_content_rating/{group}.png'
    assert approved['catalog_add']['color_assignment']['relationship'] == 'rating-system'
    assert approved['destination'] == f'content_rating/{group}/{code}.jpg'
    assert {row['destination'] for row in member_files(approved)} == {
        approved['destination'], *paths(approved['destination'], logo_stem=group).values()}


@pytest.mark.parametrize(('mode', 'group', 'style', 'code'), [('country', 'ca', 'country', 'PG'), ('provider', 'plex', 'age', '12')])
def test_create_rating_system(studio, mode, group, style, code):
    url = f'/posters/new?action=add&category=contentrating&propose=1&rating_new={mode}'
    page = studio.author.get(url, base_url=ORIGIN)
    assert page.status_code == 200, page.text
    if mode == 'country':
        assert b'<option value="ca"' in page.data and b'<option value="qq"' not in page.data
    data = {'csrf': field(page, 'csrf'), 'poster_name': code, 'system': group, 'source': logo(),
            'background': field(page, 'background')}
    if mode == 'provider':
        data['style'] = style
    response = studio.author.post(url, base_url=ORIGIN, data=data)
    assert response.status_code == 302, response.text
    identity = studio.submit(response.location, render=True)
    assert studio.decision(response.location).status_code == 302
    member = approved_member(studio.store, studio.store.inspect(identity))
    assert member['destination'] == f'content_rating/{group}/{code}.jpg'
    composer = member['catalog_add']['composer']
    assert composer['logo_resize'] == (1500 if mode == 'country' else 1800)
    assert composer['logo_offset'] == (0 if mode == 'country' else -500)
    assert composer['text_offset'] == (0 if mode == 'country' else 850)
    assert composer['logo'] == (f'logos_content_rating/{group}_{code.lower()}.png'
                                if mode == 'country' else f'logos_content_rating/{group}.png')


def test_provider_group_modify_and_publish(studio):
    from create_defaults.bulk.retirement import LEDGER_PATH
    from poster_server import catalog_retirement
    from poster_server.publisher import run_once
    from poster_server.publication_queue import receipts

    group = 'mal'
    records = rating_editor.records()
    selected = next(path for path in records if path == 'content_rating/mal/G.jpg')
    members = [path for path in records if rating_editor.folder(path) == group]
    assert len(members) == 7
    for destination in members:
        studio.remote.put(destination, image_bytes('JPEG', 'green'))
    key = records[selected].id
    old_logo = guided.catalog_logo('contentrating', key).read_bytes()
    for companion in paths(selected, logo_stem=group).values():
        studio.remote.put(companion, old_logo)
    url = '/posters/new?' + urlencode(dict(action='replace', category='contentrating', poster=key))
    page = studio.author.get(url, base_url=ORIGIN)
    assert page.status_code == 200 and b'all 7 ratings' in page.data
    color = guided.nearby_background('#123456', guided.catalog_backgrounds())
    response = studio.author.post(url, base_url=ORIGIN, data={
        'csrf': field(page, 'csrf'), 'background': color, 'source': logo(),
    })
    assert response.status_code == 302, response.text
    from poster_server.app import process
    identity = response.location.rsplit('/', 1)[1]
    process(studio.store, identity, expected_revision=1)
    item = studio.store.inspect(identity)
    assert item['status'] == 'preview', item['report']
    studio.submit(response.location)
    group_request = item['request']['era_group']
    assert len(group_request['targets']) == 7
    assert len(item['report']['era_group']) == 2
    assert group_request['scope']['logo_changed']
    assert studio.decision(response.location).status_code == 302
    approved = approved_member(studio.store, studio.store.inspect(identity))
    assert {row['destination'] for row in member_files(approved)} == set(members) | set(paths(selected, logo_stem=group).values())
    studio.confirm(studio.plan(identity))

    dic = CatalogGitHubFixture()
    for file in (*guided.CATALOG.glob('*.yml'), guided.CATALOG / 'index-v1.json'):
        dic.put(catalog_retirement.PREFIX + file.name, file.read_bytes())
    dic.put(catalog_retirement.LEDGER, LEDGER_PATH.read_bytes())
    dic.put('create_defaults/logos_content_rating/mal.png', old_logo)
    assert run_once(studio.store, studio.remote, dic)
    assert dic.pr_writes == 1 and studio.remote.pr_writes == 0, receipts(studio.store)
    assert set(dic.files) == {catalog_retirement.PREFIX + 'contentrating.yml',
                             'create_defaults/logos_content_rating/mal.png'}
    dic.default_files.update(dic.files)
    dic.default = MERGE
    dic.pull.update(state='closed', merged=True, merged_at='2026-12-17T12:00:00Z', merge_commit_sha=MERGE)
    studio.due()
    assert run_once(studio.store, studio.remote, dic)
    assert studio.remote.pr_writes == 1, receipts(studio.store)
    assert set(studio.remote.files) == {row['destination'] for row in member_files(approved)}
    studio.remote.default_files.update(studio.remote.files)
    studio.remote.default = MERGE
    studio.remote.pull.update(state='closed', merged=True, merged_at='2026-12-17T12:00:00Z', merge_commit_sha=MERGE)
    studio.due()
    assert run_once(studio.store, studio.remote, dic)
    assert receipts(studio.store)[0]['state'] == 'published'


def test_existing_provider_add_publishes_catalog_entry_without_replacing_logo(studio):
    from create_defaults.bulk.retirement import LEDGER_PATH
    from poster_server import catalog_retirement
    from poster_server.publisher import run_once
    from poster_server.publication_queue import receipts

    key = rating_editor.systems()['cs']
    url = f'/posters/new?action=add&category=contentrating&propose=1&poster={key}'
    path = 'content_rating/cs/19.jpg'
    raw = guided.catalog_logo('contentrating', key).read_bytes()
    for companion in paths(path, logo_stem='cs').values():
        studio.remote.put(companion, raw)
    page = studio.author.get(url, base_url=ORIGIN)
    response = studio.author.post(url, base_url=ORIGIN, data={'csrf': field(page, 'csrf'), 'poster_name': '19'})
    assert response.status_code == 302, response.text
    identity = studio.submit(response.location, render=True)
    assert studio.decision(response.location).status_code == 302
    studio.confirm(studio.plan(identity))
    dic = CatalogGitHubFixture()
    for file in (*guided.CATALOG.glob('*.yml'), guided.CATALOG / 'index-v1.json'):
        dic.put(catalog_retirement.PREFIX + file.name, file.read_bytes())
    dic.put(catalog_retirement.LEDGER, LEDGER_PATH.read_bytes())
    dic.put('create_defaults/logos_content_rating/cs.png', raw)
    assert run_once(studio.store, studio.remote, dic)
    assert dic.pr_writes == 1 and studio.remote.pr_writes == 0, receipts(studio.store)
    assert set(dic.files) == {catalog_retirement.PREFIX + 'contentrating.yml',
                             catalog_retirement.PREFIX + 'index-v1.json'}
    dic.default_files.update(dic.files)
    dic.default = MERGE
    dic.pull.update(state='closed', merged=True, merged_at='2026-12-17T12:00:00Z', merge_commit_sha=MERGE)
    studio.due()
    assert run_once(studio.store, studio.remote, dic)
    assert studio.remote.pr_writes == 1, receipts(studio.store)
    assert set(studio.remote.files) == {path}

def test_rating_system_add_rejects_bad_country_and_shared_setting_changes(studio):
    country_url = '/posters/new?action=add&category=contentrating&propose=1&rating_new=country'
    page = studio.author.get(country_url, base_url=ORIGIN)
    response = studio.author.post(country_url, base_url=ORIGIN, headers={'Accept': 'application/json'}, data={
        'csrf': field(page, 'csrf'), 'system': 'qq', 'poster_name': 'PG',
        'source': logo(), 'background': field(page, 'background'),
    })
    assert response.status_code == 409
    assert 'ISO 3166' in response.json['error']
    key = rating_editor.systems()['cs']
    url = f'/posters/new?action=add&category=contentrating&propose=1&poster={key}'
    page = studio.author.get(url, base_url=ORIGIN)
    data = {'csrf': field(page, 'csrf')}
    for inputs in ({'poster_name': '18'}, {'poster_name': 'G'},
                   {'poster_name': '19', 'background': '#123456'},
                   {'poster_name': '19', 'source': logo()}):
        response = studio.author.post(url, base_url=ORIGIN, headers={'Accept': 'application/json'},
                                      data={**data, **inputs})
        assert response.status_code == 409, response.text


def test_common_sense_color_modify_keeps_shared_logo(studio):
    from poster_server.app import process

    records = rating_editor.records()
    selected = 'content_rating/cs/1.jpg'
    members = [path for path in records if rating_editor.folder(path) == 'cs']
    assert len(members) == 19
    for path in members:
        studio.remote.put(path, image_bytes('JPEG', 'green'))
    key = records[selected].id
    raw = guided.catalog_logo('contentrating', key).read_bytes()
    for companion in paths(selected, logo_stem='cs').values():
        studio.remote.put(companion, raw)
    url = '/posters/new?' + urlencode(dict(action='replace', category='contentrating', poster=key))
    page = studio.author.get(url, base_url=ORIGIN)
    assert b'all 19 ratings' in page.data
    response = studio.author.post(url, base_url=ORIGIN, data={
        'csrf': field(page, 'csrf'), 'background': guided.nearby_background('#123456', guided.catalog_backgrounds()),
    })
    assert response.status_code == 302, response.text
    identity = response.location.rsplit('/', 1)[1]
    process(studio.store, identity, expected_revision=1)
    item = studio.store.inspect(identity)
    assert item['status'] == 'preview', item['report']
    assert len(item['request']['era_group']['targets']) == 19
    assert len(item['report']['era_group']) == 2
    assert item['report']['companions'] == dict(logo=None, standard=None, bigger=None)
    studio.submit(response.location)
    assert studio.decision(response.location).status_code == 302
    approved = approved_member(studio.store, studio.store.inspect(identity))
    assert {row['destination'] for row in member_files(approved) if row.get('change') != 'unchanged'} == set(members)

def test_country_add_can_reuse_its_official_rating_palette(studio):
    key = rating_editor.systems()['nz']
    url = f'/posters/new?action=add&category=contentrating&propose=1&poster={key}'
    page = studio.author.get(url, base_url=ORIGIN)
    response = studio.author.post(url, base_url=ORIGIN, data={
        'csrf': field(page, 'csrf'), 'poster_name': 'R20', 'background': '#FF0000', 'source': logo(),
    })
    assert response.status_code == 302, response.text
    identity = studio.submit(response.location, render=True)
    assert studio.decision(response.location).status_code == 302
    member = approved_member(studio.store, studio.store.inspect(identity))
    assert member['rating_system']['palette_reuse']
    assert member['catalog_add']['composer']['base_color'] == '#FF0000'
    assert member['catalog_add']['composer']['logo'] == 'logos_content_rating/nz_r20.png'
