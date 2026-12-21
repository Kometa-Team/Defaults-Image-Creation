"""Separator caption changes bind every named color and one catalog series."""
import json

from poster_server import caption_policy, separator_groups, series_groups
from poster_server.app import process
from poster_server.catalog_retirement import PREFIX, snapshot
from poster_server.publication_plan import approved_member, member_files
from test_guided_workflow import ORIGIN, field, studio
from test_publisher import image_bytes, MERGE
from poster_server.publisher import run_once
from poster_server.publication_queue import receipts
from test_series_families import dic_fixture


def test_add_separator_caption_across_all_colors(studio, monkeypatch):
    names = {}
    monkeypatch.setattr(caption_policy, 'synced_names', lambda: names)
    url = '/posters/new?action=add&category=separators'
    page = studio.author.get(url, base_url=ORIGIN)
    assert page.status_code == 200, page.text
    assert b'name="caption"' in page.data
    assert b'name="source"' not in page.data and b'name="background"' not in page.data
    original = separator_groups.children(separator_groups.parents()['collectionless.jpg'])
    saved = studio.author.post(url, base_url=ORIGIN, headers={'Accept': 'application/json'}, data={
        'csrf': field(page, 'csrf'), 'caption': 'Curated Discovery'})
    assert saved.status_code == 201, saved.text
    href = saved.json['location']
    identity = href.rsplit('/', 1)[1]
    item = studio.store.item(identity)
    group = item['request']['era_group']
    targets = {row['path']: row['record'] for row in group['targets']}
    expected = {path.replace('collectionless.jpg', 'curated_discovery.jpg') for path in original}
    assert set(targets) == expected
    assert len(group['preview_paths']) == 2
    assert {row['composer']['logo'] for row in targets.values()} == {row['composer']['logo'] for row in original.values()}
    status = studio.author.get(href + '/1/caption-status', base_url=ORIGIN)
    assert status.json['state'] == 'missing' and status.json['value'] == 'Curated Discovery'
    names['curated_discovery'] = 'CURATED DISCOVERY'
    series_groups.validate_text(group)
    process(studio.store, identity, expected_revision=1)
    assert studio.store.inspect(identity)['status'] == 'preview', studio.store.item(identity)['report']
    studio.submit(href)
    assert studio.decision(href).status_code == 302
    approved = approved_member(studio.store, studio.store.inspect(identity))
    assert {row['destination'] for row in member_files(approved)} == expected
    dic = dic_fixture()
    _, tree = dic.head('main')
    edits = separator_groups.catalog_changes(dic, tree, snapshot(dic, tree), [approved])
    assert set(edits) == {PREFIX + 'separators.yml', PREFIX + 'index-v1.json'}
    index = json.loads(edits[PREFIX + 'index-v1.json'][1])
    assert all(index['posters'][record['id']]['definition'] == group['definition']['id'] for record in targets.values())
    corrected = studio.author.get('/posters/new?revise=' + identity, base_url=ORIGIN, follow_redirects=True)
    assert corrected.status_code == 200 and b'value="CURATED DISCOVERY"' in corrected.data

    studio.confirm(studio.plan(identity))
    assert run_once(studio.store, studio.remote, dic), receipts(studio.store)
    assert dic.pr_writes == 1, receipts(studio.store)
    dic.default_files.update(dic.files)
    dic.default = MERGE
    dic.pull.update(state='closed', merged=True, merged_at='2026-12-21T12:00:00Z', merge_commit_sha=MERGE)
    studio.due()
    assert run_once(studio.store, studio.remote, dic), receipts(studio.store)
    assert expected <= studio.remote.files.keys(), receipts(studio.store)


def test_modify_separator_caption_across_all_colors(studio):
    original = separator_groups.children(separator_groups.parents()['genre.jpg'])
    for path in original:
        studio.remote.put(path, image_bytes('JPEG', 'green'))
    chooser = studio.author.get('/posters/new?action=replace&category=separators', base_url=ORIGIN)
    assert chooser.status_code == 200 and b'Choose a separator' in chooser.data
    selection = original['separators/amethyst/genre.jpg']['id']
    url = f'/posters/new?action=replace&category=separators&poster={selection}'
    page = studio.author.get(url, base_url=ORIGIN)
    assert page.status_code == 200 and b'value="GENRE"' in page.data
    assert b'name="source"' not in page.data and b'name="background"' not in page.data
    saved = studio.author.post(url, base_url=ORIGIN, headers={'Accept': 'application/json'}, data={
        'csrf': field(page, 'csrf'), 'caption': 'Popular'})
    assert saved.status_code == 201, saved.text
    href = saved.json['location']
    identity = href.rsplit('/', 1)[1]
    group = studio.store.item(identity)['request']['era_group']
    assert {row['path'] for row in group['targets']} == set(original)
    for row in group['targets']:
        assert separator_groups.caption_text(row['record']) == 'POPULAR COLLECTIONS'
        assert row['record']['composer']['base_color'] == original[row['path']]['composer']['base_color']
        assert row['record']['composer']['logo'] == original[row['path']]['composer']['logo']
    process(studio.store, identity, expected_revision=1)
    assert studio.store.inspect(identity)['status'] == 'preview', studio.store.item(identity)['report']
    studio.submit(href)
    assert studio.decision(href).status_code == 302
    approved = approved_member(studio.store, studio.store.inspect(identity))
    assert {row['destination'] for row in member_files(approved)} == set(original)
    dic = dic_fixture()
    _, tree = dic.head('main')
    edits = separator_groups.catalog_changes(dic, tree, snapshot(dic, tree), [approved])
    assert set(edits) == {PREFIX + 'separators.yml'}
