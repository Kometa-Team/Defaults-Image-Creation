"""Country artwork uses one geographic map and background for both variants."""

from io import BytesIO
from urllib.parse import urlencode

from PIL import Image, ImageDraw
import pytest

from poster_server import guided, poster_categories
from poster_server.artwork import paths
from poster_server.publication_plan import approved_member, member_files
from poster_server.variants import WHITE, source_path
from test_guided_workflow import CatalogGitHubFixture, ORIGIN, field, logo, studio
from test_publisher import MERGE, image_bytes


def selection(path):
    return next(key for key, (_, target) in guided.catalog_targets('country').items() if target == path)


def map_upload(path='country/color/Chile.jpg'):
    return BytesIO(guided.catalog_logo('country', selection(path)).read_bytes()), 'color-map.png'


@pytest.mark.parametrize('starting', ['fresh', 'existing'])
def test_country_add_has_one_map_and_shared_background(studio, starting, monkeypatch):
    monkeypatch.setattr('poster_server.caption_policy.synced_names', lambda: {'new_region': 'NEW REGION'})
    base = 'country/color/Canada.jpg'
    if starting == 'existing':
        studio.remote.put(base, image_bytes('JPEG', 'green'))
        url = '/posters/new?' + urlencode(dict(action='add', category='country', base=base))
    else:
        url = '/posters/new?action=add&category=country&propose=1'
    page = studio.author.get(url, base_url=ORIGIN, follow_redirects=True)
    assert page.status_code == 200, page.text
    assert b'Color map (transparent PNG)' in page.data
    assert b'name="white_source"' not in page.data and b'name="white_background"' not in page.data
    assert b'name="use_color_logo"' not in page.data
    response = studio.author.post(page.request.path + '?' + page.request.query_string.decode(),
                                  base_url=ORIGIN, data={'csrf': field(page, 'csrf'), 'caption': 'New Region',
                                                        'source': map_upload(), 'background': field(page, 'background')})
    assert response.status_code == 302, response.text
    identity = studio.submit(response.location, render=True)
    item = studio.store.inspect(identity)
    color, white = item['request'], item['request'][WHITE]
    assert color['source_hash'] == white['source_hash']
    assert color['caption'] == white['caption'] == 'NEW REGION'
    assert color['guided']['background'] == white['guided']['background']
    assert color['guided']['country_layout'] == white['guided']['country_layout']
    width = color['guided']['country_layout']['logo_resize']
    with Image.open(studio.store.directory(identity, item['revision']) / 'source') as map_image:
        assert width <= 1500 and width * map_image.height / map_image.width <= 1800
    assert studio.decision(response.location).status_code == 302
    member = approved_member(studio.store, studio.store.inspect(identity))
    a, b = member['catalog_add']['composer'], member[WHITE]['catalog_add']['composer']
    assert a['base_color'] == b['base_color']
    assert a['logo'] == b['logo'] == 'logos_country/New Region.png'
    assert not a['white_wash'] and b['white_wash']
    assert member[WHITE]['catalog_add']['color_assignment']['relationship'] == 'country-pair'
    assert set(member['companions']) == {'logo', 'standard', 'bigger'}
    assert not member[WHITE]['companions']
    assert b'name="confirm"' in studio.plan(identity).data


def test_country_add_publishes_one_catalog_map_and_both_posters(studio, monkeypatch):
    monkeypatch.setattr('poster_server.caption_policy.synced_names', lambda: {'new_region': 'NEW REGION'})
    from create_defaults.bulk.retirement import LEDGER_PATH
    from poster_server import catalog_retirement
    from poster_server.publisher import run_once
    from poster_server.publication_queue import receipts

    url = '/posters/new?action=add&category=country&propose=1&poster=' + guided.template_example('country')
    page = studio.author.get(url, base_url=ORIGIN)
    response = studio.author.post(url, base_url=ORIGIN, data={
        'csrf': field(page, 'csrf'), 'caption': 'New Region', 'source': map_upload(),
        'background': field(page, 'background'),
    })
    assert response.status_code == 302, response.text
    identity = studio.submit(response.location, render=True)
    assert studio.decision(response.location).status_code == 302
    member = approved_member(studio.store, studio.store.inspect(identity))
    studio.confirm(studio.plan(identity))
    dic = CatalogGitHubFixture()
    for file in (*guided.CATALOG.glob('*.yml'), guided.CATALOG / 'index-v1.json'):
        dic.put(catalog_retirement.PREFIX + file.name, file.read_bytes())
    dic.put(catalog_retirement.LEDGER, LEDGER_PATH.read_bytes())
    assert run_once(studio.store, studio.remote, dic)
    assert dic.pr_writes == 1 and studio.remote.pr_writes == 0, receipts(studio.store)
    assert set(dic.files) == {catalog_retirement.PREFIX + 'country.yml',
                             catalog_retirement.PREFIX + 'index-v1.json',
                             'create_defaults/logos_country/New Region.png'}
    dic.default_files.update(dic.files)
    dic.default = MERGE
    dic.pull.update(state='closed', merged=True, merged_at='2026-12-19T12:00:00Z', merge_commit_sha=MERGE)
    studio.due()
    assert run_once(studio.store, studio.remote, dic)
    assert studio.remote.pr_writes == 1, receipts(studio.store)
    assert set(studio.remote.files) == {row['destination'] for row in member_files(member)}


@pytest.mark.parametrize('branch', ['color', 'white'])
def test_country_modify_from_either_branch_uses_one_map(studio, branch):
    from poster_server.country_settings import matches_updated_template
    from poster_server.adapters import fingerprint
    from copy import deepcopy

    selected = f'country/{branch}/Canada.jpg'
    primary = source_path(selected, 'color')
    for path in (primary, source_path(selected, 'white')):
        studio.remote.put(path, image_bytes('JPEG', 'green'))
    key = selection(primary)
    original = guided.catalog_logo('country', key).read_bytes()
    stem, _ = guided.mapped_logo('country', key)
    for companion in paths(primary, logo_stem=stem).values():
        studio.remote.put(companion, original)
    url = f'/posters/new?action=replace&category=country&poster={selection(selected)}'
    page = studio.author.get(url, base_url=ORIGIN)
    assert page.status_code == 200, page.text
    assert b'name="white_source"' not in page.data and b'name="white_background"' not in page.data
    color = guided.nearby_background('#123456', guided.catalog_backgrounds())
    data = {'csrf': field(page, 'csrf'), 'background': color, 'published_blob': field(page, 'published_blob'),
            'white_published_blob': field(page, 'white_published_blob')}
    if branch == 'white':
        data['source'] = map_upload()
    response = studio.author.post(url, base_url=ORIGIN, data=data)
    assert response.status_code == 302, response.text
    identity = studio.submit(response.location, render=True)
    item = studio.store.inspect(identity)
    a, b = item['request'], item['request'][WHITE]
    assert a['guided']['destination'] == primary
    assert a['source_hash'] == b['source_hash']
    assert a['guided']['background'] == b['guided']['background'] == color
    assert a['guided']['country_settings'] and b['guided']['country_settings']
    assert studio.decision(response.location).status_code == 302
    member = approved_member(studio.store, studio.store.inspect(identity))
    assert len(member['country_settings']['entries']) == 2
    for request, entry in zip((a,b), member['country_settings']['entries']):
        updated = deepcopy(request['template_snapshot'])
        updated['definition']['composer'].update(entry['composer'])
        updated['definition_sha256'] = fingerprint(updated['definition'])
        updated['assets'][entry['composer']['logo']] = request['source_hash']
        assert matches_updated_template(request, updated)
    if branch == 'color':
        assert item['report']['companions'] == dict(logo=None, standard=None, bigger=None)
    else:
        assert all(item['report']['companions'].values())


def test_country_modify_alias_gets_its_own_map_and_catalog_pair(studio):
    from create_defaults.bulk.retirement import LEDGER_PATH
    from poster_server import catalog_retirement
    from poster_server.publisher import run_once
    from poster_server.publication_queue import receipts

    primary = 'country/color/United States.jpg'
    secondary = source_path(primary, 'white')
    old_logo = 'logos_country/us.png'
    key = selection(primary)
    original = guided.catalog_logo('country', key).read_bytes()
    for path in (primary, secondary):
        studio.remote.put(path, image_bytes('JPEG', 'green'))
    for companion in paths(primary, logo_stem='us').values():
        studio.remote.put(companion, original)
    url = '/posters/new?action=replace&category=country&poster=' + selection(secondary)
    page = studio.author.get(url, base_url=ORIGIN)
    response = studio.author.post(url, base_url=ORIGIN, data={
        'csrf': field(page, 'csrf'), 'background': field(page, 'background'),
        'published_blob': field(page, 'published_blob'), 'white_published_blob': field(page, 'white_published_blob'),
        'source': map_upload(),
    })
    assert response.status_code == 302, response.text
    identity = studio.submit(response.location, render=True)
    assert studio.decision(response.location).status_code == 302
    member = approved_member(studio.store, studio.store.inspect(identity))
    change = member['country_settings']
    assert change['old_logo'] == old_logo
    assert change['new_logo'] != old_logo
    studio.confirm(studio.plan(identity))
    dic = CatalogGitHubFixture()
    for file in (*guided.CATALOG.glob('*.yml'), guided.CATALOG / 'index-v1.json'):
        dic.put(catalog_retirement.PREFIX + file.name, file.read_bytes())
    dic.put(catalog_retirement.LEDGER, LEDGER_PATH.read_bytes())
    dic.put('create_defaults/' + old_logo, original)
    assert run_once(studio.store, studio.remote, dic)
    assert dic.pr_writes == 1 and studio.remote.pr_writes == 0, receipts(studio.store)
    assert set(dic.files) == {catalog_retirement.PREFIX + 'country.yml', 'create_defaults/' + change['new_logo']}
    dic.default_files.update(dic.files)
    dic.default = MERGE
    dic.pull.update(state='closed', merged=True, merged_at='2026-12-19T12:00:00Z', merge_commit_sha=MERGE)
    studio.due()
    assert run_once(studio.store, studio.remote, dic)
    assert studio.remote.pr_writes == 1, receipts(studio.store)
    assert set(studio.remote.files) == {row['destination'] for row in member_files(member)
                                       if row.get('change') != 'unchanged'}
    assert paths(primary, logo_stem='us')['logo'] not in studio.remote.files


def test_country_add_rejects_white_only_and_separate_settings(studio):
    url = '/posters/new?action=add&category=country&propose=1&poster=' + guided.template_example('country')
    page = studio.author.get(url, base_url=ORIGIN)
    data = {'csrf': field(page, 'csrf'), 'background': field(page, 'background'), 'caption': 'New Region'}
    flat = BytesIO()
    with Image.new('RGBA', (100, 100)) as image:
        ImageDraw.Draw(image).ellipse((10, 10, 90, 90), fill='white')
        image.save(flat, 'PNG')
    flat.seek(0)
    for inputs in ({}, {'source': (flat, 'white.png')},
                   {'source': logo(), 'white_source': logo()},
                   {'source': logo(), 'white_background': '#123456'},
                   {'source': logo(), 'caption': 'Canada'}):
        response = studio.author.post(url, base_url=ORIGIN, headers={'Accept': 'application/json'},
                                      data={**data, **inputs})
        assert response.status_code == 409, response.text

def test_country_map_fit_retains_transparency_for_rectangular_geography():
    from poster_server.country_editor import map_source

    with BytesIO() as raw:
        with Image.new('RGBA', (120, 80)) as image:
            ImageDraw.Draw(image).rectangle((10, 10, 109, 69), fill='blue')
            image.save(raw, 'PNG')
        prepared, resize = map_source(raw.getvalue())
    with Image.open(BytesIO(prepared)) as image:
        assert image.getchannel('A').getextrema() == (0, 255)
        assert image.getbbox() == (1, 1, 101, 61)
        assert resize <= 1500


def test_country_corrected_add_changes_both_names_and_keeps_map(studio):
    url = '/posters/new?action=add&category=country&propose=1&poster=' + guided.template_example('country')
    page = studio.author.get(url, base_url=ORIGIN)
    response = studio.author.post(url, base_url=ORIGIN, data={
        'csrf': field(page, 'csrf'), 'caption': 'New Region', 'source': map_upload(),
        'background': field(page, 'background'),
    })
    assert response.status_code == 302, response.text
    identity = response.location.rsplit('/', 1)[1]
    prior = studio.store.inspect(identity)
    correct = studio.author.get(f'/posters/new?revise={identity}', base_url=ORIGIN, follow_redirects=True)
    assert correct.status_code == 200, correct.text
    assert b'value="New Region"' in correct.data
    response = studio.author.post(correct.request.path + '?' + correct.request.query_string.decode(),
                                  base_url=ORIGIN, data={
                                      'csrf': field(correct, 'csrf'), 'expected_revision': field(correct, 'expected_revision'),
                                      'caption': 'Another Region', 'background': field(correct, 'background')})
    assert response.status_code == 302, response.text
    item = studio.store.inspect(identity)
    assert item['revision'] == 2
    assert item['request']['source_hash'] == item['request'][WHITE]['source_hash'] == prior['request']['source_hash']
    assert item['request']['guided']['destination'] == 'country/color/Another Region.jpg'
    assert item['request'][WHITE]['guided']['destination'] == 'country/white/Another Region.jpg'


def test_other_countries_pair_keeps_text_and_shared_background(studio):
    primary = 'country/color/Other Countries.jpg'
    for path in (primary, source_path(primary, 'white')):
        studio.remote.put(path, image_bytes('JPEG', 'green'))
    url = '/posters/new?action=replace&category=country&poster=' + selection(source_path(primary, 'white'))
    page = studio.author.get(url, base_url=ORIGIN)
    assert page.status_code == 200
    assert b'name="source"' not in page.data
    response = studio.author.post(url, base_url=ORIGIN, data={
        'csrf': field(page, 'csrf'), 'background': guided.nearby_background('#123456', guided.catalog_backgrounds()),
        'published_blob': field(page, 'published_blob'), 'white_published_blob': field(page, 'white_published_blob'),
    })
    assert response.status_code == 302, response.text
    identity = studio.submit(response.location, render=True)
    item = studio.store.inspect(identity)
    assert item['request']['guided']['logo_kind'] == item['request'][WHITE]['guided']['logo_kind'] == 'text'
    assert studio.decision(response.location).status_code == 302
    change = approved_member(studio.store, studio.store.inspect(identity))['country_settings']
    assert change['old_logo'] == change['new_logo'] == 'transparent.png'
