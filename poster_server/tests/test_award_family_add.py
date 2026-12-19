"""Create, correct, approve and publish an award family with one shared logo."""
import json

from create_defaults.bulk.retirement import LEDGER_PATH
from poster_server import guided, poster_categories
from poster_server.caption_policy import validate_caption
from poster_server.catalog_retirement import PREFIX, LEDGER
from poster_server.publication_plan import approved_member
from poster_server.publication_queue import receipts
from poster_server.publisher import run_once
from test_guided_workflow import CatalogGitHubFixture, ORIGIN, field, logo, studio
from test_publisher import MERGE


def test_add_award_family_and_first_poster(studio, monkeypatch):
    name = 'Toronto Screen Awards'
    code = 'tsa'
    color = guided.nearby_background('#123456', guided.catalog_backgrounds())
    chooser = studio.author.get('/posters/new?action=add&category=awards', base_url=ORIGIN)
    assert b'Add an award family' in chooser.data
    for action in ('replace', 'delete'):
        chooser = studio.author.get(f'/posters/new?action={action}&category=awards', base_url=ORIGIN)
        assert b'Add an award family' not in chooser.data
    url = '/posters/new?action=add&category=awards&award_new=1&propose=1'
    page = studio.author.get(url, base_url=ORIGIN)
    assert page.status_code == 200, page.text
    assert b'data-logo-filename' in page.data and b'First poster' in page.data
    payload = dict(csrf=field(page, 'csrf'), family_name=name, family_code=code,
                   layout='year', year='2026', background=color)
    saved = studio.author.post(url, base_url=ORIGIN, data=dict(payload, source=logo()),
                               headers={'Accept': 'application/json'})
    assert saved.status_code == 201, saved.text
    location = saved.json['location']
    identity = location.rsplit('/', 1)[1]
    item = studio.store.item(identity)
    assert item['request']['guided']['destination'] == f'award/{code}/2026.jpg'
    assert item['request']['caption'] == '2026'
    validate_caption(item['request'])
    # Neither a second first poster nor a second family with the same name
    # may reserve a competing logo and background before the first is published.
    duplicate = studio.author.post(url, base_url=ORIGIN,
                                   data=dict(payload, layout='winner', year='', source=logo()))
    assert duplicate.status_code == 409 and b'pending addition' in duplicate.data
    duplicate_name = studio.author.post(url, base_url=ORIGIN,
                                        data=dict(payload, family_code='another-code', source=logo()))
    assert duplicate_name.status_code == 409 and b'pending addition' in duplicate_name.data

    corrected = studio.author.get('/posters/new?revise=' + identity, base_url=ORIGIN, follow_redirects=True)
    assert corrected.status_code == 200 and b'Add an award family' in corrected.data
    assert name.encode() in corrected.data and b'value="2026"' in corrected.data
    revision_url = corrected.request.path + '?' + corrected.request.query_string.decode()
    correction = studio.author.post(revision_url, base_url=ORIGIN,
                                    data=dict(payload, csrf=field(corrected, 'csrf'), expected_revision=1,
                                              layout='winner', year=''))
    assert correction.status_code == 302, correction.text
    item = studio.store.item(identity)
    assert item['revision'] == 2
    assert item['request']['caption'] == ''
    assert item['request']['guided']['destination'] == f'award/{code}/winner.jpg'
    validate_caption(item['request'])
    # Render the corrected draft using the normal worker and submit it.
    from poster_server.app import process
    process(studio.store, identity, expected_revision=2)
    item = studio.store.inspect(identity)
    assert item['status'] == 'preview', item['report']
    studio.submit(location)
    assert studio.decision(location).status_code == 302
    member = approved_member(studio.store, studio.store.inspect(identity))
    assert member['catalog_add']['composer']['logo'] == f'logos_award/{code}.png'
    assert member['catalog_add']['composer']['base_color'] == color
    assert member['catalog_add']['display_name'] == name
    assert member['catalog_add']['caption']['key'] == 'key_names.WINNERS'
    assert member['catalog_add']['color_assignment']['origin'] == 'independent'
    studio.confirm(studio.plan(identity))

    dic = CatalogGitHubFixture()
    for catalog_file in (*guided.CATALOG.glob('*.yml'), guided.CATALOG / 'index-v1.json'):
        dic.put(PREFIX + catalog_file.name, catalog_file.read_bytes())
    dic.put(LEDGER, LEDGER_PATH.read_bytes())
    assert run_once(studio.store, studio.remote, dic)
    assert dic.pr_writes == 1 and studio.remote.pr_writes == 0, receipts(studio.store)
    assert set(dic.files) == {PREFIX + 'awards.yml', PREFIX + 'index-v1.json', f'create_defaults/logos_award/{code}.png'}
    dic.default_files.update(dic.files)
    index = json.loads(dic.blobs[dic.default_files[PREFIX + 'index-v1.json']])
    assert index['posters'][f'awards.{identity}']['category'] == 'Awards'
    dic.default = MERGE
    dic.pull.update(state='closed', merged=True, merged_at='2026-12-19T12:00:00Z', merge_commit_sha=MERGE)
    studio.due()
    assert run_once(studio.store, studio.remote, dic)
    assert studio.remote.pr_writes == 1, receipts(studio.store)
    assert f'award/{code}/winner.jpg' in studio.remote.files
    studio.remote.default_files.update(studio.remote.files)
    studio.remote.default = MERGE
    studio.remote.pull.update(state='closed', merged=True, merged_at='2026-12-19T12:00:00Z', merge_commit_sha=MERGE)
    studio.due()
    assert run_once(studio.store, studio.remote, dic)
    assert receipts(studio.store)[0]['state'] == 'published'

    # Once the merged catalog is installed, the new family is a normal
    # selectable award family with its recorded name and shared settings.
    original = poster_categories.catalog
    definitions, generated = original('awards')
    definition = guided.Definition.create(member['catalog_add'])
    monkeypatch.setattr(poster_categories, 'catalog', lambda category:
                        (dict(definitions, **{definition.id: definition}), generated) if category == 'awards' else original(category))
    guided.category_catalog.cache_clear()
    guided.catalog_targets.cache_clear()
    guided.catalog_backgrounds_by_path.cache_clear()
    guided.invalidate_replacement_inventory()
    try:
        chooser = studio.author.get('/posters/new?action=add&category=awards', base_url=ORIGIN)
        assert f'award_family={code}'.encode() in chooser.data
        assert name.encode() in chooser.data
        fresh = studio.author.get(f'/posters/new?action=add&category=awards&award_family={code}&propose=1',
                                  base_url=ORIGIN, follow_redirects=True)
        assert fresh.status_code == 200 and name.encode() in fresh.data
        assert b'name="source"' not in fresh.data and b'name="background"' not in fresh.data
        modify = studio.author.get(f'/posters/new?action=replace&category=awards&poster={definition.id}', base_url=ORIGIN)
        assert modify.status_code == 200 and name.encode() in modify.data
    finally:
        guided.category_catalog.cache_clear()
        guided.catalog_targets.cache_clear()
        guided.catalog_backgrounds_by_path.cache_clear()
        guided.invalidate_replacement_inventory()


def test_new_award_family_rejects_duplicate_or_reserved_codes(studio):
    url = '/posters/new?action=add&category=awards&award_new=1&propose=1'
    page = studio.author.get(url, base_url=ORIGIN)
    for code in ('oscars', 'bafta', 'logos', '_private', 'bad/folder'):
        response = studio.author.post(url, base_url=ORIGIN,
                                      data=dict(csrf=field(page, 'csrf'), family_name='New Awards', family_code=code,
                                                layout='winner', year='', background='#123456', source=logo()))
        assert response.status_code == 409, response.text
