"""Exercise the real Studio entry points and public catalog geometry."""

from io import BytesIO
from urllib.parse import urlencode

from PIL import Image, ImageDraw

import pytest

from create_defaults.bulk.catalog import load_catalog
from create_defaults.bulk.generators import GENERATORS
from create_defaults.bulk.planner import Planner
from create_defaults.bulk.poster_destinations import BRANCHED, belongs
from poster_server import guided, poster_categories
from poster_server.artwork import paths
from poster_server.catalog_retirement import changes, installed_records, plan
from poster_server.publication_plan import approved_member, destination_for, member_files
from poster_server.variants import WHITE, source_path
from test_guided_workflow import CatalogGitHubFixture, ORIGIN, field, logo, studio
from test_publisher import MERGE, image_bytes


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
    if category in BRANCHED:
        assert item['request'][WHITE]['guided']['destination'] == source_path(path, 'white')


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
    assert intent['destination'] == 'network/color/A New Network.jpg'
    assert item['request'][WHITE]['guided']['destination'] == 'network/white/A New Network.jpg'
    assert item['request'][WHITE]['guided']['logo_color'] == 'white'
    assert set(item['report']['companions']) == {'logo', 'standard', 'bigger'}
    editor = studio.author.get(f'/posters/new?revise={identity}', base_url=ORIGIN, follow_redirects=True)
    assert editor.status_code == 200
    assert b'A New Network' in editor.data
    assert b'save and preview both' in editor.data.lower()
    detail = studio.author.get(href, base_url=ORIGIN)
    assert b'alt="Color poster preview"' in detail.data
    assert b'alt="White poster preview"' in detail.data
    assert studio.author.get(href + '/1/white-poster', base_url=ORIGIN).mimetype == 'image/jpeg'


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
    assert member[WHITE]['destination'] == 'streaming/white/New Provider_movies.jpg'
    assert member[WHITE]['catalog_add']['composer']['logo'] == 'logos_streaming/white/New Provider.png'



def test_white_logo_can_be_corrected_independently_before_review(studio):
    category = 'network'
    key = poster_categories.named_variants(category, guided.catalog_targets(category))['color']
    url = f'/posters/new?action=add&category={category}&propose=1&poster={key}'
    form = studio.author.get(url, base_url=ORIGIN)
    new = studio.author.post(url, base_url=ORIGIN, data={
        'csrf': field(form, 'csrf'), 'background': field(form, 'background'),
        'white_background': field(form, 'white_background'), 'poster_name': 'A Pair', 'source': logo(),
    })
    assert new.status_code == 302, new.text
    href = new.location
    draft = studio.author.get(href, base_url=ORIGIN)
    assert studio.author.post(href+'/process', base_url=ORIGIN, data={'csrf': field(draft, 'csrf')}).status_code == 302
    color = studio.author.get(href+'/1/logo', base_url=ORIGIN).data
    old_white = studio.author.get(href+'/1/white-logo', base_url=ORIGIN).data
    identity = href.rsplit('/', 1)[1]
    form = studio.author.get(f'/posters/new?revise={identity}', base_url=ORIGIN, follow_redirects=True)
    upload = BytesIO()
    with Image.new('RGBA', (100, 100)) as artwork:
        ImageDraw.Draw(artwork).rectangle((0, 0, 50, 84), fill='red')
        artwork.save(upload, 'PNG')
    upload.seek(0)
    revised = studio.author.post(form.request.path + '?' + form.request.query_string.decode(), base_url=ORIGIN, data={
        'csrf': field(form, 'csrf'), 'expected_revision': field(form, 'expected_revision'),
        'background': field(form, 'background'), 'white_background': field(form, 'white_background'),
        'poster_name': 'A Pair', 'white_source': (upload, 'white.png'),
    })
    assert revised.status_code == 302, revised.text
    draft = studio.author.get(href, base_url=ORIGIN)
    assert studio.author.post(href+'/process', base_url=ORIGIN, data={'csrf': field(draft, 'csrf')}).status_code == 302
    assert studio.author.get(href+'/2/logo', base_url=ORIGIN).data == color
    new_white = studio.author.get(href+'/2/white-logo', base_url=ORIGIN).data
    assert new_white != old_white
    with Image.open(BytesIO(new_white)) as white_logo:
        assert white_logo.convert('RGBA').getpixel((5, 5)) == (255, 255, 255, 255)


def test_approval_rechecks_both_current_jpegs(studio):
    category = 'network'
    color = 'network/color/#0.jpg'
    white = source_path(color, 'white')
    studio.remote.put(color, image_bytes('JPEG', 'green'))
    studio.remote.put(white, image_bytes('JPEG', 'blue'))
    key = next(code for code, (_, path) in guided.catalog_targets(category).items() if path == color)
    url = f'/posters/new?action=replace&category={category}&poster={key}'
    page = studio.author.get(url, base_url=ORIGIN)
    response = studio.author.post(url, base_url=ORIGIN, data={
        'csrf': field(page, 'csrf'), 'published_blob': field(page, 'published_blob'),
        'white_published_blob': field(page, 'white_published_blob'),
        'source': logo(), 'white_source': logo(),
    })
    assert response.status_code == 302, response.text
    studio.submit(response.location, render=True)
    review = studio.reviewer.get(response.location+'/destination', base_url=ORIGIN)
    assert b'alt="White poster preview"' in review.data
    studio.remote.put(white, image_bytes('JPEG', 'purple'))
    fail = studio.decision(response.location, page=review)
    assert fail.status_code == 409, fail.text
    assert b'canonical destination changed' in fail.data


def test_publication_keeps_new_color_and_white_in_one_catalog_and_artwork_draft(studio):
    from create_defaults.bulk.retirement import LEDGER_PATH
    from poster_server import catalog_retirement
    from poster_server.publication_queue import receipts
    from poster_server.publisher import run_once

    category = 'network'
    key = poster_categories.named_variants(category, guided.catalog_targets(category))['color']
    url = f'/posters/new?action=add&category={category}&propose=1&poster={key}'
    page = studio.author.get(url, base_url=ORIGIN)
    response = studio.author.post(url, base_url=ORIGIN, data={
        'csrf': field(page, 'csrf'), 'background': field(page, 'background'),
        'white_background': field(page, 'white_background'), 'poster_name': 'Paired Channel',
        'source': logo(),
    })
    assert response.status_code == 302, response.text
    identity = studio.submit(response.location, render=True)
    assert studio.decision(response.location).status_code == 302
    approved = approved_member(studio.store, studio.store.inspect(identity))
    artwork_paths = {row['destination'] for row in member_files(approved)}
    assert {'network/color/Paired Channel.jpg', 'network/white/Paired Channel.jpg'} <= artwork_paths
    studio.confirm(studio.plan(identity))

    dic = CatalogGitHubFixture()
    for path in (*guided.CATALOG.glob('*.yml'), guided.CATALOG / 'index-v1.json'):
        dic.put(catalog_retirement.PREFIX + path.name, path.read_bytes())
    dic.put(catalog_retirement.LEDGER, LEDGER_PATH.read_bytes())
    assert run_once(studio.store, studio.remote, dic)
    assert dic.pr_writes == 1 and studio.remote.pr_writes == 0
    assert {'create_defaults/logos_network/Paired Channel.png',
            'create_defaults/logos_network/white/Paired Channel.png'} <= dic.files.keys()

    dic.default_files.update(dic.files)
    dic.default = MERGE
    dic.pull.update(state='closed', merged=True, merged_at='2026-12-17T12:00:00Z', merge_commit_sha=MERGE)
    studio.due()
    assert run_once(studio.store, studio.remote, dic)
    assert studio.remote.pr_writes == 1
    assert studio.remote.files.keys() == artwork_paths

    studio.remote.default_files.update(studio.remote.files)
    studio.remote.default = MERGE
    studio.remote.pull.update(state='closed', merged=True, merged_at='2026-12-17T12:00:00Z', merge_commit_sha=MERGE)
    studio.due()
    assert run_once(studio.store, studio.remote, dic)
    assert receipts(studio.store)[0]['state'] == 'published'
