"""Exercise the real Studio entry points and public catalog geometry."""

from urllib.parse import urlencode

import pytest

from create_defaults.bulk.catalog import load_catalog
from create_defaults.bulk.generators import GENERATORS
from create_defaults.bulk.planner import Planner
from create_defaults.bulk.poster_destinations import belongs
from poster_server import guided, poster_categories
from poster_server.artwork import paths
from poster_server.catalog_retirement import changes, installed_records, plan
from poster_server.publication_plan import approved_member, destination_for
from test_guided_workflow import ORIGIN, field, logo, studio
from test_publisher import image_bytes


@pytest.mark.parametrize('category', poster_categories.EXAMPLES)
def test_catalog_category_entry_points(studio, category):
    path = poster_categories.EXAMPLES[category][1]
    key = next(key for key, (_, target) in guided.catalog_targets(category).items() if target == path)
    add = f'/posters/new?action=add&category={category}&propose=1'
    page = studio.author.get(add, base_url=ORIGIN)
    assert page.status_code == 200
    page = studio.author.get(add + '&' + urlencode({'q': path}), base_url=ORIGIN)
    assert path.encode() in page.data
    studio.remote.put(path, image_bytes('JPEG', (10, 20, 30)))
    guided.invalidate_replacement_inventory()
    for action in ('replace', 'delete'):
        page = studio.author.get(f'/posters/new?action={action}&category={category}', base_url=ORIGIN)
        assert page.status_code == 200
        assert b'/posters/published/' in page.data
    page = studio.author.get(f'/posters/new?action=replace&category={category}&poster={key}', base_url=ORIGIN)
    assert page.status_code == 200
    assert path.encode() in page.data
    target = studio.author.post(f'/posters/new?action=replace&category={category}&poster={key}', base_url=ORIGIN, data={
        'csrf': field(page, 'csrf'), 'published_blob': field(page, 'published_blob'),
    })
    assert target.status_code == 302, target.text
    item = studio.store.inspect(target.headers['Location'].rsplit('/', 1)[1])
    assert item['request']['guided']['destination'] == path
    assert destination_for(item) == path


@pytest.mark.parametrize(('path', 'kind'), [
    ('aspect/1.33.jpg', 'logo'), ('audio_language/other.jpg', 'text'),
    ('award/pca/2020.jpg', 'logo'), ('year/best/2024.jpg', 'poster'),
    ('separators/amethyst/collectionless.jpg', 'background'),
    ('streaming/white/All 4.jpg', 'logo'),
])
def test_real_catalog_preview_and_review(studio, path, kind):
    category = next(key for key in poster_categories.EXAMPLES if belongs(path, key))
    key = next(key for key, (_, target) in guided.catalog_targets(category).items() if target == path)
    if kind == 'poster':
        studio.remote.put('year/2024.jpg', image_bytes('JPEG', (10, 20, 30)))
    add = f'/posters/new?action=add&category={category}&catalog=1&poster={key}'
    form = studio.author.get(add, base_url=ORIGIN)
    assert form.status_code == 200, form.text
    response = studio.author.post(add, base_url=ORIGIN, data={'csrf': field(form, 'csrf')})
    assert response.status_code == 302, response.text
    href = response.headers['Location']
    identity = studio.submit(href, render=True)
    item = studio.store.inspect(identity)
    assert item['request']['guided']['logo_kind'] == kind
    if path == 'aspect/1.33.jpg':
        assert set(item['report']['companions']) == {'logo', 'standard', 'bigger'}
    if kind != 'logo':
        assert 'companions' not in item['report']
    assert studio.decision(href).status_code == 302
    plan_page = studio.plan(identity)
    assert path.encode() in plan_page.data
    assert b'name="confirm"' in plan_page.data


def test_overlay_variant_destinations_and_protected_families():
    assert paths('network/white/A.jpg') == {
        'logo': 'network/logos/white/A.png', 'standard': 'network/white/overlays/standard/A.png',
        'bigger': 'network/white/overlays/bigger/A.png',
    }
    assert paths('streaming/color/A_movies.jpg', logo_stem='A')['bigger'] == 'streaming/overlays/bigger/A.png'
    assert paths('chart/color/A.jpg')['standard'] == 'chart/overlays/standard/A.png'
    assert paths('chart/white/A.jpg')['standard'] == 'chart/white/overlays/standard/A.png'
    assert set(paths('country/white/A.jpg')) == {'logo'}
    assert paths('country/color/A.jpg')['bigger'] == 'country/overlays/bigger/A.png'
    assert paths('audio_language/en.jpg', logo_kind='text') == {}
    assert plan('year/best/2024.jpg') is not None
    assert plan('year/2024.jpg') is None
    assert not belongs('award/_intermediates/private.jpg', 'awards')
    assert not belongs('network/color/overlays/standard/logo.jpg', 'network')


def test_retiring_generated_child_keeps_siblings_and_removes_dependency(monkeypatch):
    import json

    child = 'year/best/2024.jpg'
    binding = plan(child)
    assert binding
    records = installed_records()
    snapshot = records, guided.artwork_references(), '1' * 40, {}
    edits = changes(snapshot, [{'destination': child, 'retirement': binding}])
    _, data = next(iter(edits.values()))
    retired = json.loads(data)['posters']
    monkeypatch.setattr('create_defaults.bulk.catalog.read_retirements', lambda: retired)
    expanded, _, _ = Planner(generators=GENERATORS).expand(load_catalog(['Year']))
    destinations = {row.data['output']['remote_paths'].get('en') for row in expanded.values()}
    assert child not in destinations
    assert {'year/best/2023.jpg', 'year/2024.jpg'} <= destinations


def test_provider_new_name_and_white_branch(studio):
    category = 'network'
    key = poster_categories.named_variants(category, guided.catalog_targets(category))['white']
    url = f'/posters/new?action=add&category={category}&propose=1&poster={key}'
    page = studio.author.get(url, base_url=ORIGIN)
    response = studio.author.post(url, base_url=ORIGIN, data={
        'csrf': field(page, 'csrf'), 'background': field(page, 'background'),
        'poster_name': 'A new network', 'source': logo(),
    })
    assert response.status_code == 302, response.text
    href = response.headers['Location']
    identity = studio.submit(href, render=True)
    item = studio.store.inspect(identity)
    intent = item['request']['guided']
    assert intent['destination'] == 'network/white/A New Network.jpg'
    assert intent['logo_color'] == 'white'
    assert set(item['report']['companions']) == {'logo', 'standard', 'bigger'}
    editor = studio.author.get(f'/posters/new?revise={identity}', base_url=ORIGIN, follow_redirects=True)
    assert editor.status_code == 200
    assert b'A New Network' in editor.data


def test_add_from_existing_uses_the_same_branch_and_a_distinct_background(studio):
    category = 'chart'
    base = 'chart/color/Simkl Trending Today.jpg'
    studio.remote.put(base, image_bytes('JPEG'))
    picker = studio.author.get('/posters/new?' + urlencode({'action': 'add', 'category': category, 'base': base}),
                              base_url=ORIGIN)
    assert picker.status_code == 200, picker.text
    assert b'<option selected>chart/color</option>' in picker.data
    key = next(key for key, (_, path) in guided.catalog_targets(category).items()
               if path.startswith('chart/color/') and path != base)
    endpoint = '/posters/new?' + urlencode({'action': 'add', 'category': category, 'base': base, 'poster': key})
    form = studio.author.get(endpoint, base_url=ORIGIN)
    color = field(form, 'background')
    assert color not in guided.catalog_backgrounds()
    response = studio.author.post(endpoint, base_url=ORIGIN, data={'csrf': field(form, 'csrf'), 'background': color})
    assert response.status_code == 302, response.text


def test_adding_new_year_stores_the_year_as_filename_and_caption(studio):
    category = 'year'
    key = guided.template_example(category)
    url = f'/posters/new?action=add&category={category}&propose=1&poster={key}'
    page = studio.author.get(url, base_url=ORIGIN)
    response = studio.author.post(url, base_url=ORIGIN, data={
        'csrf': field(page, 'csrf'), 'background': field(page, 'background'), 'poster_name': '2050',
    })
    assert response.status_code == 302, response.text
    identity = studio.submit(response.location, render=True)
    assert studio.decision(response.location).status_code == 302
    member = approved_member(studio.store, studio.store.inspect(identity))
    assert member['destination'] == 'year/2050.jpg'
    assert member['catalog_add']['caption']['text'] == '2050'
    assert member['catalog_add']['composer']['logo'] == 'transparent.png'


def test_streaming_variant_reuses_color_logo_and_both_existing_overlay_sizes(studio):
    category = 'streaming'
    key = poster_categories.named_variants(category, guided.catalog_targets(category))['color · movies']
    files = paths('streaming/color/New Provider.jpg')
    for asset, path in files.items():
        studio.remote.put(path, logo(padding=12 if asset == 'bigger' else 0)[0].getvalue())
    url = f'/posters/new?action=add&category={category}&propose=1&poster={key}'
    page = studio.author.get(url, base_url=ORIGIN)
    response = studio.author.post(url, base_url=ORIGIN, data={
        'csrf': field(page, 'csrf'), 'background': field(page, 'background'), 'poster_name': 'New Provider',
    })
    assert response.status_code == 302, response.text
    identity = studio.submit(response.location, render=True)
    assert studio.decision(response.location).status_code == 302
    member = approved_member(studio.store, studio.store.inspect(identity))
    assert member['destination'] == 'streaming/color/New Provider_movies.jpg'
    assert member['catalog_add']['composer']['logo'] == 'logos_streaming/New Provider.png'
    assert member['catalog_add']['caption']['key'] == 'key_names.MOVIES'
    assert all(row['change'] == 'unchanged' for row in member['companions'].values())
