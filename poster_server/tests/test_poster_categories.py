"""Exercise the real Studio entry points and public catalog geometry."""

from html import unescape
from io import BytesIO
import re
from urllib.parse import urlencode

from PIL import Image, ImageDraw

import pytest

from create_defaults.bulk.catalog import load_catalog
from create_defaults.bulk.generators import GENERATORS
from create_defaults.bulk.planner import Planner
from create_defaults.bulk.poster_destinations import belongs
from poster_server import guided, poster_categories
from poster_server.artwork import paths
from poster_server.catalog_retirement import changes, installed_records, plan
from poster_server.publication_plan import approved_member, destination_for, member_files
from poster_server.variants import LANGUAGE_PAIRS, PAIRED, WHITE, source_path
from test_guided_workflow import CatalogGitHubFixture, ORIGIN, field, logo, studio
from test_publisher import MERGE, image_bytes


@pytest.mark.parametrize('category', poster_categories.EXAMPLES)
def test_catalog_category_entry_points(studio, category):
    path = poster_categories.EXAMPLES[category][1]
    key = next(key for key, (_, target) in guided.catalog_targets(category).items() if target == path)
    family_query = '&award_family=pca' if category == 'awards' else '&chart_family=plex' if category == 'chart' else ''
    add = f'/posters/new?action=add&category={category}&propose=1' + family_query
    page = studio.author.get(add, base_url=ORIGIN, follow_redirects=True)
    assert page.status_code == 200
    assert (b'Artwork settings' in page.data or b'Save and preview both' in page.data
            or b'Choose a rating system' in page.data or b'Shared artwork settings' in page.data)
    assert b'Find a catalog poster' not in page.data
    catalog = f'/posters/new?action=add&category={category}&catalog=1' + family_query
    page = studio.author.get(catalog + '&' + urlencode({'q': path}), base_url=ORIGIN)
    assert path.encode() in page.data
    studio.remote.put(path, image_bytes('JPEG', (10, 20, 30)))
    guided.invalidate_replacement_inventory()
    reference = studio.author.get('/posters/new?' + urlencode({'action': 'add', 'category': category, 'base': path}),
                                  base_url=ORIGIN, follow_redirects=True)
    assert reference.status_code == 200, reference.text
    assert b'Published starting point' in reference.data
    assert b'Find a catalog poster' not in reference.data
    for action in ('replace', 'delete'):
        page = studio.author.get(f'/posters/new?action={action}&category={category}' + family_query, base_url=ORIGIN)
        assert page.status_code == 200
        assert b'/posters/published/' in page.data
    page = studio.author.get(f'/posters/new?action=replace&category={category}&poster={key}', base_url=ORIGIN)
    assert page.status_code == 200
    assert path.encode() in page.data
    data = {'csrf': field(page, 'csrf')}
    if category in {'year', 'decade'}:
        data.update(background='#123456', font=poster_categories.catalog(category)[0][key].data['composer']['font'])
    elif category in {'contentrating', 'awards', 'chart'}:
        data['background'] = guided.nearby_background('#123456', guided.catalog_backgrounds())
    else:
        data['published_blob'] = field(page, 'published_blob')
    target = studio.author.post(f'/posters/new?action=replace&category={category}&poster={key}',
                                base_url=ORIGIN, data=data)
    assert target.status_code == 302, target.text
    item = studio.store.inspect(target.headers['Location'].rsplit('/', 1)[1])
    assert item['request']['guided']['destination'] == path
    assert destination_for(item) == path
    if category in PAIRED:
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


def test_add_chart_from_existing_inherits_both_logos_and_the_shared_background(studio):
    category = 'chart'
    base = 'chart/color/Simkl Trending Today.jpg'
    studio.remote.put(base, image_bytes('JPEG'))
    form = studio.author.get('/posters/new?' + urlencode({'action': 'add', 'category': category, 'base': base}),
                             base_url=ORIGIN, follow_redirects=True)
    assert form.status_code == 200, form.text
    assert b'Published starting point' in form.data
    assert b'Find a catalog poster' not in form.data
    assert b'name="background"' not in form.data
    color = guided.catalog_backgrounds_by_path(category)[base]
    response = studio.author.post(form.request.path + '?' + form.request.query_string.decode(), base_url=ORIGIN, data={
        'csrf': field(form, 'csrf'), 'mode': 'single', 'caption': 'POPULAR',
        'poster_name': 'A New Chart',
    })
    assert response.status_code == 302, response.text
    item = studio.store.inspect(response.location.rsplit('/', 1)[1])
    assert item['request']['guided']['destination'] == 'chart/color/A New Chart.jpg'
    assert item['request'][WHITE]['guided']['destination'] == 'chart/white/A New Chart.jpg'
    assert item['request']['guided']['background'] == item['request'][WHITE]['guided']['background'] == color
    assert item['request']['era_group']['scope']['logos']['color']['path'] == 'logos_chart/simkl.png'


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


@pytest.mark.parametrize('category', ['network', 'audiolanguage'])
def test_publication_keeps_both_posters_in_one_catalog_and_artwork_draft(studio, category, monkeypatch):
    monkeypatch.setattr('poster_server.caption_policy.synced_names', lambda: {'cherokee': 'CHEROKEE'})
    from create_defaults.bulk.retirement import LEDGER_PATH
    from poster_server import catalog_retirement
    from poster_server.publication_queue import receipts
    from poster_server.publisher import run_once

    key = guided.template_example(category)
    url = f'/posters/new?action=add&category={category}&propose=1&poster={key}'
    page = studio.author.get(url, base_url=ORIGIN)
    data = {'csrf': field(page, 'csrf'), 'background': field(page, 'background')}
    if category == 'network':
        data.update(white_background=field(page, 'white_background'), poster_name='Paired Channel', source=logo())
    else:
        data.update(poster_name='chr')
    response = studio.author.post(url, base_url=ORIGIN, data=data)
    assert response.status_code == 302, response.text
    identity = studio.submit(response.location, render=True)
    assert studio.decision(response.location).status_code == 302
    approved = approved_member(studio.store, studio.store.inspect(identity))
    artwork_paths = {row['destination'] for row in member_files(approved)}
    if category == 'network':
        assert {'network/color/Paired Channel.jpg', 'network/white/Paired Channel.jpg'} <= artwork_paths
    else:
        assert artwork_paths == {'audio_language/chr.jpg', 'subtitle_language/chr.jpg'}
        primary, partner = approved['catalog_add'], approved[WHITE]['catalog_add']
        assert primary['composer']['base_color'] == partner['composer']['base_color']
        assert partner['color_assignment']['parent'] == primary['id']
        assert primary['caption']['text'] == 'CHEROKEE AUDIO'
        assert partner['caption']['text'] == 'CHEROKEE SUBTITLES'
        detail = studio.author.get(response.location, base_url=ORIGIN)
        assert b'Audio Language poster preview' in detail.data and b'Subtitle Language poster preview' in detail.data
        assert response.location.encode() in studio.author.get('/posters/?category=subtitlelanguage', base_url=ORIGIN).data
    studio.confirm(studio.plan(identity))

    dic = CatalogGitHubFixture()
    for path in (*guided.CATALOG.glob('*.yml'), guided.CATALOG / 'index-v1.json'):
        dic.put(catalog_retirement.PREFIX + path.name, path.read_bytes())
    dic.put(catalog_retirement.LEDGER, LEDGER_PATH.read_bytes())
    assert run_once(studio.store, studio.remote, dic)
    assert dic.pr_writes == 1 and studio.remote.pr_writes == 0
    if category == 'network':
        assert {'create_defaults/logos_network/Paired Channel.png',
                'create_defaults/logos_network/white/Paired Channel.png'} <= dic.files.keys()
    else:
        assert {catalog_retirement.PREFIX + 'audiolanguage.yml',
                catalog_retirement.PREFIX + 'subtitlelanguage.yml'} <= dic.files.keys()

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



@pytest.mark.parametrize(('category', 'name', 'caption', 'path'), [
    ('aspect', '2.55', '', 'aspect/2.55.jpg'),
    ('audiolanguage', 'ace', '', 'audio_language/ace.jpg'),
    ('awards', '2085', '', 'award/pca/2085.jpg'),
    ('based', '', 'A Novel', 'based/Novel.jpg'),
    ('contentrating', 'TV-STUDIO', '', 'content_rating/us/TV-STUDIO.jpg'),
    ('country', '', 'New Region', 'country/color/New Region.jpg'),
    ('decade', '2060', '', 'decade/2060.jpg'),
    ('network', 'New Channel', '', 'network/color/New Channel.jpg'),
    ('resolution', '2160p-hdr', '', 'resolution/2160p-hdr.jpg'),
    ('separators', '', 'Independent Releases', 'separators/amethyst/Independent Releases.jpg'),
    ('streaming', 'New Service', '', 'streaming/color/New Service.jpg'),
    ('subtitlelanguage', 'ceb', '', 'subtitle_language/ceb.jpg'),
    ('videoformat', 'web-pro', '', 'video_format/web-pro.jpg'),
    ('year', '2060', '', 'year/2060.jpg'),
])
@pytest.mark.parametrize('starting', ['fresh', 'existing'])
def test_add_browser_save_creates_new_destination_with_a_full_catalog(studio, category, name, caption, path, starting):
    for _, existing in guided.catalog_targets(category).values():
        studio.remote.default_files[existing] = 'a' * 40
    if starting == 'existing':
        base = poster_categories.EXAMPLES[category][1]
        studio.remote.put(base, image_bytes('JPEG', 'green'))
        url = '/posters/new?' + urlencode({'action': 'add', 'category': category, 'base': base})
    else:
        url = f'/posters/new?action=add&category={category}&propose=1'
    page = studio.author.get(url, base_url=ORIGIN, follow_redirects=True)
    if category == 'awards' and starting == 'fresh':
        assert b'Choose an award family' in page.data
        page = studio.author.get(url + '&award_family=pca', base_url=ORIGIN, follow_redirects=True)
    if category == 'contentrating' and starting == 'fresh':
        assert b'Choose a rating system' in page.data
        page = studio.author.get(url + '&poster=' + guided.template_example(category), base_url=ORIGIN)
    assert page.status_code == 200, page.text
    assert b'Find a catalog poster' not in page.data
    assert b'Add artwork to an existing catalog entry' not in page.data
    if starting == 'fresh':
        assert (guided.CATEGORIES[category]['name'] + ' criteria').encode() in page.data
        assert f'/posters/examples/{category}.jpg'.encode() in page.data
        if category in PAIRED:
            assert b'variant=color' in page.data and b'variant=white' in page.data
    else:
        assert b'Published starting point' in page.data
    data = {'csrf': field(page, 'csrf')}
    if name:
        data['poster_name'] = name
    if caption:
        data['caption'] = caption
    if b'name="source"' in page.data and category != 'awards':
        data['source'] = logo()
    for background in ('background', 'white_background'):
        if f'name="{background}"'.encode() in page.data:
            data[background] = field(page, background)
    response = studio.author.post(page.request.path + '?' + page.request.query_string.decode(),
                                  base_url=ORIGIN, headers={'Accept': 'application/json'}, data=data)
    assert response.status_code == 201, response.text
    assert response.mimetype == 'application/json'
    location = response.json['location']
    item = studio.store.inspect(location.rsplit('/', 1)[1])
    assert item['request']['guided']['destination'] == path
    if category in PAIRED:
        assert item['request'][WHITE]['guided']['destination'] == source_path(path, 'white')
    if category in LANGUAGE_PAIRS:
        primary, partner = item['request'], item['request'][WHITE]
        from poster_server.language_codes import english_caption, name_for
        expected = (english_caption(name, category), english_caption(name, partner['guided']['category']))
        assert (primary['caption'], partner['caption']) == expected
        assert primary['guided']['caption_input'] == partner['guided']['caption_input'] == name_for(name)
        assert primary['guided']['background'] == partner['guided']['background']
        assert 'white_background' not in data
        assert primary['guided']['background'] not in guided.catalog_backgrounds()
        assert primary['guided']['iso_language_code'] == partner['guided']['iso_language_code'] == name
    if category == 'awards':
        assert item['request']['guided']['background'] == guided.catalog_backgrounds_by_path(category)['award/pca/winner.jpg']
        assert item['request']['guided']['award_family_source']
        assert b'name="source"' not in page.data and b'name="background"' not in page.data
    if category == 'separators':
        assert item['request']['guided']['background'] == guided.catalog_backgrounds_by_path(category)[
            'separators/amethyst/collectionless.jpg']
    if starting == 'fresh' and category in {'audiolanguage', 'separators', 'awards'}:
        identity = studio.submit(location, render=True)
        assert studio.decision(location).status_code == 302
        approved = approved_member(studio.store, studio.store.inspect(identity))
        assert approved['catalog_add']['composer']['logo'] == {
            'audiolanguage': 'transparent.png', 'separators': '@base/amethyst.png',
            'awards': 'logos_award/PCA.png',
        }[category]
        if category == 'awards':
            assert approved['catalog_add']['color_assignment']['relationship'] == 'award-family'
            assert approved['catalog_add']['caption']['text'] == '2085'



def test_start_from_existing_aspect_text_layout_generates_numeric_logo(studio):
    base = 'aspect/other.jpg'
    studio.remote.put(base, image_bytes('JPEG', 'green'))
    form = studio.author.get('/posters/new?' + urlencode({'action': 'add', 'category': 'aspect', 'base': base}),
                             base_url=ORIGIN, follow_redirects=True)
    assert b'Published starting point' in form.data
    assert b'name="source"' not in form.data
    assert b'name="caption"' not in form.data
    assert b'name="logo_color"' not in form.data
    response = studio.author.post(form.request.path + '?' + form.request.query_string.decode(), base_url=ORIGIN, data={
        'csrf': field(form, 'csrf'), 'background': field(form, 'background'),
        'poster_name': '2.55',
    })
    assert response.status_code == 302, response.text
    item = studio.store.inspect(response.location.rsplit('/', 1)[1])
    assert item['request']['guided']['destination'] == 'aspect/2.55.jpg'
    assert item['request']['guided']['logo_kind'] == 'logo'
    assert item['request']['guided']['logo_source'] == 'generated'
    assert item['request']['caption'] == ''



def test_aspect_add_browser_save_response_opens_the_saved_draft(studio):
    base = 'aspect/1.78.jpg'
    studio.remote.put(base, image_bytes('JPEG', 'green'))
    form = studio.author.get('/posters/new?' + urlencode({'action': 'add', 'category': 'aspect', 'base': base}),
                             base_url=ORIGIN, follow_redirects=True)
    response = studio.author.post(form.request.path + '?' + form.request.query_string.decode(),
                                  base_url=ORIGIN, headers={'Accept': 'application/json'}, data={
                                      'csrf': field(form, 'csrf'), 'background': field(form, 'background'),
                                      'poster_name': '1.88',
                                  })
    author = studio.store.logscan_user({'id': '11', 'name': 'Contributor', 'maintainer': False})
    rows = studio.store.list(author)
    assert len(rows) == 1
    assert response.status_code == 201, 'The draft was saved but the browser received a redirect.'
    assert response.mimetype == 'application/json'
    href = response.json['location']
    assert href.endswith(rows[0]['id'])
    assert studio.store.inspect(rows[0]['id'])['request']['guided']['destination'] == 'aspect/1.88.jpg'
    assert studio.author.get(href, base_url=ORIGIN).status_code == 200
    identity = studio.submit(href, render=True)
    item = studio.store.inspect(identity)
    assert item['request']['guided']['logo_source'] == 'generated'
    assert set(item['report']['companions']) == {'logo', 'standard', 'bigger'}
    assert studio.decision(href).status_code == 302
    assert approved_member(studio.store, studio.store.inspect(identity))['catalog_add']['composer']['logo'] == 'logos_aspect/1.88.png'


@pytest.mark.parametrize('starting', ['fresh', 'existing'])
def test_aspect_add_browser_validation_returns_the_actual_error(studio, starting):
    base = 'aspect/1.78.jpg'
    studio.remote.put(base, image_bytes('JPEG', 'green'))
    args = {'action': 'add', 'category': 'aspect'}
    args.update({'base': base} if starting == 'existing' else {'propose': '1'})
    page = studio.author.get('/posters/new?' + urlencode(args), base_url=ORIGIN, follow_redirects=True)
    response = studio.author.post(page.request.path + '?' + page.request.query_string.decode(),
                                  base_url=ORIGIN, headers={'Accept': 'application/json'}, data={
                                      'csrf': field(page, 'csrf'), 'background': field(page, 'background'),
                                      'poster_name': 'not-a-ratio',
                                  })
    assert response.status_code == 409, response.text
    assert 'aspect ratio' in response.json['error'].lower()
    author = studio.store.logscan_user({'id': '11', 'name': 'Contributor', 'maintainer': False})
    assert not studio.store.list(author)


@pytest.mark.parametrize('category', poster_categories.EXAMPLES)
def test_start_fresh_displays_published_category_examples(studio, category, monkeypatch):
    from poster_server import category_add, replacement

    key = category_add.layout_for(category)
    path = guided.catalog_targets(category)[key][1]
    expected = {}
    if category in PAIRED:
        expected = {source_path(path, 'color'): 'red', source_path(path, 'white'): 'blue'}
    else:
        expected = {path: 'green'}
    for path, color in expected.items():
        studio.remote.put(path, image_bytes('JPEG', color))
    monkeypatch.setattr(replacement, 'raw_image', lambda session, path, digest, image_format, head:
                        studio.remote.blobs[digest])

    url = f'/posters/new?action=add&category={category}&propose=1'
    if category == 'contentrating':
        url += '&poster=' + key
    if category == 'awards':
        url += '&award_family=pca'
    if category == 'chart':
        url += '&series=1'
    page = studio.author.get(url, base_url=ORIGIN, follow_redirects=True)
    assert page.status_code == 200, page.text
    assert guided.CATEGORIES[category]['criteria'].encode() in page.data
    links = [unescape(link) for link in re.findall(r'src="([^"]+/examples/[^"]+)"', page.text)]
    assert len(links) == len(expected)
    pixels = []
    for link in links:
        response = studio.author.get(link, base_url=ORIGIN, follow_redirects=True)
        assert response.status_code == 200, response.text if response.status_code != 200 else ''
        assert response.mimetype == 'image/jpeg'
        with Image.open(BytesIO(response.data)) as image:
            pixels.append(image.getpixel((0, 0)))
    colors = [max(range(3), key=lambda channel: pixel[channel]) for pixel in pixels]
    assert colors == ([0, 2] if category in PAIRED else [1])


def test_language_pair_modify_and_correction_from_subtitle(studio):
    primary, partner = 'subtitle_language/en.jpg', 'audio_language/en.jpg'
    for path in (primary, partner):
        studio.remote.put(path, image_bytes('JPEG', 'green'))
    category = 'subtitlelanguage'
    key = next(key for key, (_, path) in guided.catalog_targets(category).items() if path == primary)
    url = f'/posters/new?action=replace&category={category}&poster={key}'
    page = studio.author.get(url, base_url=ORIGIN)
    assert page.status_code == 200, page.text
    assert b'Shared background color' in page.data
    assert b'name="white_background"' not in page.data
    data = {'csrf': field(page, 'csrf'), 'background': '#123456',
            'published_blob': field(page, 'published_blob'),
            'white_published_blob': field(page, 'white_published_blob')}
    response = studio.author.post(url, base_url=ORIGIN, headers={'Accept': 'application/json'}, data=data)
    assert response.status_code == 201, response.text
    href = response.json['location']
    identity = href.rsplit('/', 1)[1]
    item = studio.store.inspect(identity)
    assert item['request']['guided']['destination'] == primary
    assert item['request'][WHITE]['guided']['destination'] == partner
    assert item['request']['guided']['background'] == item['request'][WHITE]['guided']['background'] == '#123456'
    page = studio.author.get(f'/posters/new?revise={identity}', base_url=ORIGIN, follow_redirects=True)
    assert b'value="#123456"' in page.data
    data.update(csrf=field(page, 'csrf'), expected_revision=field(page, 'expected_revision'), background='#234567')
    response = studio.author.post(page.request.path + '?' + page.request.query_string.decode(),
                                  base_url=ORIGIN, headers={'Accept': 'application/json'}, data=data)
    assert response.status_code == 201, response.text
    item = studio.store.inspect(identity)
    assert item['revision'] == 2
    assert item['request']['guided']['background'] == item['request'][WHITE]['guided']['background'] == '#234567'


def test_language_pair_rejects_mismatched_background_and_duplicate_from_other_category(studio):
    def create(category, **overrides):
        page = studio.author.get(f'/posters/new?action=add&category={category}&propose=1',
                                 base_url=ORIGIN, follow_redirects=True)
        assert page.status_code == 200, page.text
        data = {'csrf': field(page, 'csrf'), 'background': field(page, 'background'),
                'poster_name': 'sco'}
        data.update(overrides)
        return studio.author.post(page.request.path + '?' + page.request.query_string.decode(),
                                  base_url=ORIGIN, headers={'Accept': 'application/json'}, data=data)

    wrong_name = create('audiolanguage', caption='English')
    assert wrong_name.status_code == 409 and 'must match' in wrong_name.json['error']
    existing = create('audiolanguage', poster_name='en')
    assert existing.status_code == 409 and 'already has a catalog entry' in existing.json['error']
    invalid = create('audiolanguage', poster_name='qaa')
    assert invalid.status_code == 409 and 'recognized ISO 639' in invalid.json['error']
    mismatch = create('audiolanguage', white_background='#123456')
    assert mismatch.status_code == 409 and 'same background' in mismatch.json['error']
    created = create('audiolanguage')
    assert created.status_code == 201
    page = studio.author.get('/posters/new?action=add&category=subtitlelanguage&propose=1',
                             base_url=ORIGIN, follow_redirects=True)
    assert b'value="sco"' not in page.data
    identity = created.json['location'].rsplit('/', 1)[1]
    page = studio.author.get('/posters/new?revise=' + identity, base_url=ORIGIN, follow_redirects=True)
    assert b'value="sco" selected' in page.data
    duplicate = create('subtitlelanguage')
    assert duplicate.status_code == 409 and 'another Studio submission' in duplicate.json['error']


def test_iso_language_registry_and_available_dropdown(studio):
    from pathlib import PurePosixPath
    from poster_server import language_codes

    codes = language_codes.names()
    for category in LANGUAGE_PAIRS:
        catalog_codes = {PurePosixPath(path).stem for _, path in guided.catalog_targets(category).values()}
        assert catalog_codes - codes.keys() == {'other'}
        assert {code for code in codes if len(code) == 2} <= catalog_codes
    page = studio.author.get('/posters/new?action=add&category=language', base_url=ORIGIN, follow_redirects=True)
    assert page.status_code == 200
    page = studio.author.get('/posters/new?action=add&category=audiolanguage&propose=1',
                             base_url=ORIGIN, follow_redirects=True)
    assert page.status_code == 200
    assert b'<select name="poster_name" required>' in page.data
    assert b'Cherokee (chr)' in page.data
    assert b'name="caption"' not in page.data
    for code in ('en', 'eng', 'fil', 'other', 'qaa', 'und'):
        assert f'value="{code}"'.encode() not in page.data


@pytest.mark.parametrize('ratio', ['0.56', '1.0', '1.88', '2.39', '4.0'])
def test_generated_aspect_icon_geometry(ratio):
    from poster_server.aspect_icon import render

    image = Image.open(BytesIO(render(ratio)))
    alpha = image.getchannel('A')
    left, _, right, _ = alpha.crop((0, 0, image.width, 1)).getbbox()
    height = alpha.crop((left, 0, left + 1, image.height)).getbbox()[3]
    assert abs((right - left) - float(ratio) * height) <= 2
    assert image.height * 1800 / image.width <= 1510
    assert image.getpixel((left, 0)) == (255, 255, 255, 255)
    assert image.getpixel((left + 60, 60))[3] == 0


def test_aspect_rejects_duplicate_ratio_and_manual_logo(studio):
    page = studio.author.get('/posters/new?action=add&category=aspect&propose=1',
                             base_url=ORIGIN, follow_redirects=True)
    assert b'name="source"' not in page.data and b'name="logo_color"' not in page.data
    url = page.request.path + '?' + page.request.query_string.decode()
    data = {'csrf': field(page, 'csrf'), 'background': field(page, 'background')}
    for value in ('2.20', '0.49', '4.01', '1.888', '1.88.jpg'):
        response = studio.author.post(url, base_url=ORIGIN, headers={'Accept': 'application/json'},
                                      data={**data, 'poster_name': value})
        assert response.status_code == 409, response.text
        assert 'aspect ratio' in response.json['error'].lower()
    response = studio.author.post(url, base_url=ORIGIN, headers={'Accept': 'application/json'},
                                  data={**data, 'poster_name': '1.88', 'source': logo()})
    assert response.status_code == 409

def test_aspect_modify_publishes_only_color_and_updates_catalog(studio):
    from copy import deepcopy
    from create_defaults.bulk.retirement import LEDGER_PATH
    from poster_server import catalog_retirement
    from poster_server.adapters import fingerprint
    from poster_server.aspect_settings import matches_updated_template
    from poster_server.publication_queue import receipts
    from poster_server.publisher import run_once

    path = 'aspect/1.33.jpg'
    key = next(key for key, (_, destination) in guided.catalog_targets('aspect').items()
               if destination == path)
    original_logo = guided.catalog_logo('aspect', key).read_bytes()
    studio.remote.put(path, image_bytes('JPEG', 'green'))
    for companion in paths(path).values():
        studio.remote.put(companion, original_logo)
    url = f'/posters/new?action=replace&category=aspect&poster={key}'
    page = studio.author.get(url, base_url=ORIGIN)
    assert page.status_code == 200
    for field_name in ('source', 'poster_name', 'caption', 'logo_color'):
        assert f'name="{field_name}"'.encode() not in page.data
    color = guided.nearby_background('#123456', guided.catalog_backgrounds())
    response = studio.author.post(url, base_url=ORIGIN, data={
        'csrf': field(page, 'csrf'), 'published_blob': field(page, 'published_blob'), 'background': color,
    })
    assert response.status_code == 302, response.text
    identity = studio.submit(response.location, render=True)
    item = studio.store.inspect(identity)
    assert (studio.store.directory(identity, item['revision']) / 'source').read_bytes() == original_logo
    assert item['report']['companions'] == dict(logo=None, standard=None, bigger=None)
    updated = deepcopy(item['request']['template_snapshot'])
    updated['definition']['composer']['base_color'] = color
    updated['definition_sha256'] = fingerprint(updated['definition'])
    assert matches_updated_template(item['request'], updated)
    updated['definition']['composer']['base_color'] = '#000001'
    assert not matches_updated_template(item['request'], updated)
    assert studio.decision(response.location).status_code == 302
    approved = approved_member(studio.store, studio.store.inspect(identity))
    assert approved['aspect_color']['color'] == color
    assert {row['destination'] for row in member_files(approved) if row.get('change') != 'unchanged'} == {path}
    studio.confirm(studio.plan(identity))

    dic = CatalogGitHubFixture()
    for file in (*guided.CATALOG.glob('*.yml'), guided.CATALOG / 'index-v1.json'):
        dic.put(catalog_retirement.PREFIX + file.name, file.read_bytes())
    dic.put(catalog_retirement.LEDGER, LEDGER_PATH.read_bytes())
    assert run_once(studio.store, studio.remote, dic)
    assert dic.pr_writes == 1 and studio.remote.pr_writes == 0
    assert set(dic.files) == {catalog_retirement.PREFIX + 'aspect.yml'}
    dic.default_files.update(dic.files)
    dic.default = MERGE
    dic.pull.update(state='closed', merged=True, merged_at='2026-12-17T12:00:00Z', merge_commit_sha=MERGE)
    studio.due()
    assert run_once(studio.store, studio.remote, dic)
    assert studio.remote.pr_writes == 1
    assert set(studio.remote.files) == {path}
    studio.remote.default_files.update(studio.remote.files)
    studio.remote.default = MERGE
    studio.remote.pull.update(state='closed', merged=True, merged_at='2026-12-17T12:00:00Z', merge_commit_sha=MERGE)
    studio.due()
    assert run_once(studio.store, studio.remote, dic)
    assert receipts(studio.store)[0]['state'] == 'published'
