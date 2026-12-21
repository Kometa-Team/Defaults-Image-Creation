"""Award range and chart-provider group entry points and publication."""
import json
import pytest
from pathlib import Path
from urllib.parse import urlencode

from create_defaults.bulk.retirement import LEDGER_PATH
from poster_server import guided, series_groups
from poster_server.app import process
from poster_server.catalog_retirement import PREFIX, LEDGER, snapshot
from poster_server.publication_plan import approved_member, member_files
from poster_server.publisher import run_once
from poster_server.publication_queue import receipts
from test_guided_workflow import CatalogGitHubFixture, ORIGIN, field, logo, studio
from test_publisher import image_bytes, MERGE


def dic_fixture():
    dic = CatalogGitHubFixture()
    for file in (*guided.CATALOG.glob('*.yml'), guided.CATALOG / 'index-v1.json'):
        dic.put(PREFIX + file.name, file.read_bytes())
    dic.put(LEDGER, LEDGER_PATH.read_bytes())
    return dic


def test_award_range_add_publishes_selected_layouts(studio):
    url = '/posters/new?action=add&category=awards&series=1'
    page = studio.author.get(url, base_url=ORIGIN)
    assert page.status_code == 200 and b'Add an award family' in page.data
    color = guided.nearby_background('#123456', guided.catalog_backgrounds())
    response = studio.author.post(url, base_url=ORIGIN, headers={'Accept': 'application/json'}, data=dict(
        csrf=field(page, 'csrf'), family_name='New Awards', family_code='nfa-test', start='2026', end='2027',
        styles=['year', 'winner', 'nomination'], general_styles=['winner', 'nomination'], background=color, source=logo()))
    assert response.status_code == 201, response.text
    href = response.json['location']
    identity = href.rsplit('/', 1)[1]
    item = studio.store.item(identity)
    group = item['request']['era_group']
    expected = {f'award/nfa-test/{variant}{year}.jpg' for variant in ('', 'winner/', 'nomination/')
                for year in (2026, 2027)} | {'award/nfa-test/winner.jpg', 'award/nfa-test/nomination.jpg'}
    assert {row['path'] for row in group['targets']} == expected
    assert len(group['preview_paths']) <= 4
    series_groups.validate_text(group)
    process(studio.store, identity, expected_revision=1)
    assert studio.store.inspect(identity)['status'] == 'preview', studio.store.item(identity)['report']
    studio.submit(href)
    assert studio.decision(href).status_code == 302
    approved = approved_member(studio.store, studio.store.inspect(identity))
    assert {row['destination'] for row in member_files(approved) if row['destination'].endswith('.jpg')} == expected
    studio.confirm(studio.plan(identity))
    dic = dic_fixture()
    assert run_once(studio.store, studio.remote, dic)
    assert dic.pr_writes == 1, receipts(studio.store)
    index = json.loads(dic.blobs[dic.files[PREFIX + 'index-v1.json']])
    assert all(row['id'] in index['posters'] for row in approved['series_add']['records'])
    dic.default_files.update(dic.files)
    dic.default = MERGE
    dic.pull.update(state='closed', merged=True, merged_at='2026-12-19T12:00:00Z', merge_commit_sha=MERGE)
    studio.due()
    assert run_once(studio.store, studio.remote, dic)
    assert expected <= studio.remote.files.keys(), receipts(studio.store)


def test_chart_family_top_range_and_pair_preview(studio):
    url = '/posters/new?action=add&category=chart&series=1'
    page = studio.author.get(url, base_url=ORIGIN)
    assert page.status_code == 200 and b'Add a chart family' in page.data
    color = guided.nearby_background('#123456', guided.catalog_backgrounds())
    response = studio.author.post(url, base_url=ORIGIN, headers={'Accept': 'application/json'}, data=dict(
        csrf=field(page, 'csrf'), family_name='New Charts', family_code='testchart', start='1', end='3',
        mode='top', background=color, source=logo()))
    assert response.status_code == 201, response.text
    href = response.json['location']
    identity = href.rsplit('/', 1)[1]
    item = studio.store.item(identity)
    group = item['request']['era_group']
    expected = {f'chart/{branch}/testchart_top_{number}.jpg' for branch in ('color', 'white') for number in (1,2,3)}
    assert {row['path'] for row in group['targets']} == expected
    assert all(row['record']['composer']['base_color'] == color for row in group['targets'])
    assert len(group['preview_paths']) == 4
    process(studio.store, identity, expected_revision=1)
    item = studio.store.inspect(identity)
    assert item['status'] == 'preview', item['report']
    assert item['report']['white_variant']['artifact'] == 'poster.jpg'
    studio.submit(href)
    assert studio.decision(href).status_code == 302
    approved = approved_member(studio.store, studio.store.inspect(identity))
    assert {row['destination'] for row in member_files(approved) if row['destination'].endswith('.jpg')} == expected
    studio.confirm(studio.plan(identity))
    dic = dic_fixture()
    assert run_once(studio.store, studio.remote, dic)
    assert dic.pr_writes == 1, receipts(studio.store)
    assert 'create_defaults/logos_chart/testchart.png' in dic.files
    assert 'create_defaults/logos_chart/white/testchart.png' in dic.files


def test_chart_family_combines_catalog_captions_and_custom_text(studio, monkeypatch):
    from poster_server import caption_policy
    from poster_server.series_editor import chart_caption_options

    names = {}
    monkeypatch.setattr(caption_policy, 'synced_names', lambda: names)
    url = '/posters/new?action=add&category=chart&series=1'
    page = studio.author.get(url, base_url=ORIGIN)
    options = chart_caption_options()
    assert {'POPULAR', 'WATCHED', 'TRENDING', 'TOP 250', 'NOW PLAYING'} <= options.keys()
    assert 'TOP 1' not in options
    assert b'name="include_top" value="1" data-chart-top checked' in page.data
    assert b'name="chart_styles" value="POPULAR"' in page.data
    assert b'name="custom_captions"' in page.data
    color = guided.nearby_background('#123456', guided.catalog_backgrounds())
    response = studio.author.post(url, base_url=ORIGIN, headers={'Accept': 'application/json'}, data=dict(
        csrf=field(page, 'csrf'), family_name='New Charts', family_code='testchart',
        mode='selection', include_top='1', start='1', end='2', chart_styles=['POPULAR', 'WATCHED', 'TOP 250'],
        custom_captions='Trending\nCustom Curated Picks\npopular', background=color, source=logo()))
    assert response.status_code == 201, response.text
    href = response.json['location']
    identity = href.rsplit('/', 1)[1]
    item = studio.store.item(identity)
    group = item['request']['era_group']
    filenames = {'testchart_top_1', 'testchart_top_2', 'New Charts Popular', 'New Charts Watched',
                 'New Charts Top 250', 'New Charts Trending', 'New Charts Custom Curated Picks'}
    expected = {f'chart/{branch}/{filename}.jpg' for branch in ('color', 'white') for filename in filenames}
    assert {row['path'] for row in group['targets']} == expected
    assert len(group['preview_paths']) == 4
    assert all(row['record']['composer']['base_color'] == color for row in group['targets'])
    known = [row for row in group['targets'] if row['path'].endswith('New Charts Popular.jpg')]
    assert all(row['record']['caption']['mode'] == 'translation' for row in known)
    with pytest.raises(caption_policy.MissingTranslation) as issue:
        series_groups.validate_text(group)
    assert issue.value.value == 'Custom Curated Picks'
    status = studio.author.get(href + '/1/caption-status', base_url=ORIGIN)
    assert status.json['state'] == 'missing'
    names['custom_curated_picks'] = 'CUSTOM CURATED PICKS'
    series_groups.validate_text(group)
    process(studio.store, identity, expected_revision=1)
    assert studio.store.inspect(identity)['status'] == 'preview', studio.store.item(identity)['report']
    corrected = studio.author.get('/posters/new?revise=' + identity, base_url=ORIGIN, follow_redirects=True)
    assert corrected.status_code == 200
    assert b'name="chart_styles" value="POPULAR" checked' in corrected.data
    assert b'Custom Curated Picks' in corrected.data


def test_extend_chart_family_with_multiple_captions_and_no_ranks(studio):
    url = '/posters/new?action=add&category=chart&chart_family=plex&propose=1'
    page = studio.author.get(url, base_url=ORIGIN)
    assert page.status_code == 200, page.text
    assert b'name="chart_styles" value="PLEX PEOPLE WATCHING" disabled' in page.data
    assert b'name="chart_styles" value="TOP 250"' in page.data
    response = studio.author.post(url, base_url=ORIGIN, headers={'Accept': 'application/json'}, data=dict(
        csrf=field(page, 'csrf'), mode='selection',
        chart_styles=['PLEX PEOPLE WATCHING', 'TOP 250'], custom_captions='Top rated\nTop 250'))
    assert response.status_code == 201, response.text
    item = studio.store.item(response.json['location'].rsplit('/', 1)[1])
    group = item['request']['era_group']
    assert {row['path'] for row in group['targets']} == {
        f'chart/{branch}/Plex {name}.jpg' for branch in ('color', 'white') for name in ('Top 250', 'Top Rated')}
    assert {row['record']['composer']['logo'] for row in group['targets']} == {
        'logos_chart/Plex.png', 'logos_chart/white/Plex.png'}
    series_groups.validate_text(group)


def test_chart_modify_family_logo_and_color(studio):
    family = 'plex'
    records = series_groups.chart_families()[family]
    image = image_bytes('JPEG', 'green')
    for path in records:
        studio.remote.put(path, image)
    chooser = studio.author.get('/posters/new?action=replace&category=chart', base_url=ORIGIN)
    assert chooser.status_code == 200 and b'Choose a chart family' in chooser.data
    assert b'chart_family=plex' in chooser.data
    gallery = studio.author.get('/posters/new?action=replace&category=chart&chart_family=plex', base_url=ORIGIN)
    assert gallery.status_code == 200 and b'Plex' in gallery.data
    key = records['chart/color/Plex People Watching.jpg']['id']
    url = '/posters/new?' + urlencode(dict(action='replace', category='chart', poster=key))
    page = studio.author.get(url, base_url=ORIGIN)
    assert page.status_code == 200 and b'Modify Plex' in page.data, page.text
    color = guided.nearby_background('#123456', guided.catalog_backgrounds())
    response = studio.author.post(url, base_url=ORIGIN, headers={'Accept': 'application/json'},
                                  data=dict(csrf=field(page, 'csrf'), background=color, source=logo()))
    assert response.status_code == 201, response.text
    href = response.json['location']
    identity = href.rsplit('/', 1)[1]
    item = studio.store.item(identity)
    group = item['request']['era_group']
    assert len(group['targets']) == len(records)
    assert len(group['preview_paths']) <= 4
    assert all(row['record']['composer']['base_color'] == color for row in group['targets'])
    process(studio.store, identity, expected_revision=1)
    assert studio.store.inspect(identity)['status'] == 'preview', studio.store.item(identity)['report']
    studio.submit(href)
    assert studio.decision(href).status_code == 302
    approved = approved_member(studio.store, studio.store.inspect(identity))
    assert {row['destination'] for row in member_files(approved) if row['destination'].endswith('.jpg')} == set(records)
    dic = dic_fixture()
    for proof in group['scope']['logos'].values():
        dic.put('create_defaults/' + proof['path'], (Path(guided.CATALOG.parents[1]) / proof['path']).read_bytes())
    _, tree = dic.head('main')
    edits = series_groups.catalog_changes(dic, tree, snapshot(dic, tree), [approved], studio.store)
    assert set(edits) == {PREFIX + 'chart.yml', 'create_defaults/logos_chart/Plex.png',
                          'create_defaults/logos_chart/white/Plex.png'}


def test_extend_existing_award_family_range(studio):
    url = '/posters/new?action=add&category=awards&award_family=pca&series=1'
    page = studio.author.get(url, base_url=ORIGIN)
    assert page.status_code == 200 and b'Existing catalog years' in page.data
    assert b'name="source"' not in page.data and b'name="background"' not in page.data
    response = studio.author.post(url, base_url=ORIGIN, headers={'Accept': 'application/json'}, data=dict(
        csrf=field(page, 'csrf'), start='2029', end='2032', styles=['winner', 'nomination'],
        general_styles=['winner', 'nomination']))
    assert response.status_code == 201, response.text
    item = studio.store.item(response.json['location'].rsplit('/', 1)[1])
    group = item['request']['era_group']
    assert {row['path'] for row in group['targets']} == {
        f'award/pca/{style}/{year}.jpg' for style in ('winner', 'nomination') for year in ('2030', '2031', '2032')}
    assert all(row['record']['composer']['logo'] == 'logos_award/PCA.png' for row in group['targets'])
    assert all(row['record']['composer']['base_color'] == '#B26AAA' for row in group['targets'])
    series_groups.validate_text(group)
    corrected = studio.author.get('/posters/new?revise=' + item['id'], base_url=ORIGIN, follow_redirects=True)
    assert corrected.status_code == 200 and b'value="2032"' in corrected.data
