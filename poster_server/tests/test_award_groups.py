"""Award family entry points, shared rules and bounded publication."""
from urllib.parse import urlencode

import pytest

from poster_server import award_groups, guided
from poster_server.publication_plan import approved_member, member_files, limits
from poster_server.publication_queue import receipts
from test_guided_workflow import ORIGIN, field, logo, studio
from test_publisher import image_bytes


@pytest.mark.parametrize('action', ['add', 'replace', 'delete'])
def test_choose_award_family_before_gallery(studio, action):
    for path in ('award/oscars/winner.jpg', 'award/oscars/winner/1927.jpg',
                 'award/bafta/winner.jpg', 'award/berlinale/winner.jpg'):
        studio.remote.put(path, image_bytes('JPEG', 'green'))
    url = '/posters/new?' + urlencode(dict(action=action, category='awards'))
    response = studio.author.get(url, base_url=ORIGIN)
    assert response.status_code == 200, response.text
    assert b'Choose an award family' in response.data
    for family in ('oscars', 'bafta', 'berlinale'):
        assert f'award_family={family}'.encode() in response.data
    response = studio.author.get(url + '&award_family=oscars', base_url=ORIGIN)
    assert response.status_code == 200, response.text
    assert b'Choose another award family' in response.data
    assert b'award_family=bafta' not in response.data
    if action == 'add':
        fresh = studio.author.get(url + '&award_family=oscars&propose=1', base_url=ORIGIN, follow_redirects=True)
        assert fresh.status_code == 200, fresh.text
        assert b'name="source"' not in fresh.data
        assert b'name="background"' not in fresh.data


def test_award_family_review_and_split_publication(studio):
    from poster_server.app import process
    from poster_server.publication_queue import _candidate, work
    from poster_server import catalog_retirement
    from test_guided_workflow import CatalogGitHubFixture
    from create_defaults.bulk.retirement import LEDGER_PATH
    from pathlib import Path
    import yaml

    family = 'oscars'
    records = award_groups.installed(family)
    path = 'award/oscars/winner.jpg'
    artwork = image_bytes('JPEG', 'green')
    for target in records:
        studio.remote.put(target, artwork)
    url = '/posters/new?' + urlencode(dict(action='replace', category='awards', poster=records[path]['id']))
    page = studio.author.get(url, base_url=ORIGIN)
    assert page.status_code == 200 and b'Modify Oscars' in page.data
    color = guided.nearby_background('#123456', guided.catalog_backgrounds())
    saved = studio.author.post(url, base_url=ORIGIN, headers={'Accept': 'application/json'},
                               data=dict(csrf=field(page, 'csrf'), background=color, source=logo()))
    assert saved.status_code == 201, saved.text
    href = saved.json['location']
    identity = href.rsplit('/', 1)[1]
    item = studio.store.item(identity)
    group = item['request']['era_group']
    assert group['kind'] == 'award'
    assert group['scope']['logo_changed'] and group['scope']['color_changed']
    assert len(group['targets']) == len(records) > 90
    assert len(group['preview_paths']) <= 3
    award_groups.validate_text(group)
    process(studio.store, identity, expected_revision=1)
    item = studio.store.inspect(identity)
    assert item['status'] == 'preview', item['report']
    assert len(item['report']['era_group']) == len(group['preview_paths'])
    studio.submit(href)
    assert studio.decision(href).status_code == 302
    approved = approved_member(studio.store, studio.store.inspect(identity))
    page = studio.plan(identity)
    assert page.status_code == 200 and b'Award family publication, part' in page.data, page.text
    studio.confirm(page)
    rows = receipts(studio.store)
    assert len(rows) > 1
    assert all(row['award_parts'] == len(rows) for row in rows)
    lease = work(studio.store)
    part = lease.batch['members'][0]
    assert part['award_slice']['index'] == 0
    _candidate(studio.store, part)
    assert work(studio.store) is None
    with studio.store.db() as db:
        import json
        parts = [json.loads(row['approval'])['members'][0] for row in db.execute('SELECT approval FROM poster_batches')]
    assert {file['destination'] for part in parts for file in member_files(part)} == {file['destination'] for file in member_files(approved)}
    assert sum(len(list(member_files(part))) for part in parts) == len(list(member_files(approved)))
    assert all(len([file for file in member_files(part) if file.get('change') != 'unchanged']) <= limits()[0] for part in parts)
    dic = CatalogGitHubFixture()
    for catalog_file in (*guided.CATALOG.glob('*.yml'), guided.CATALOG / 'index-v1.json'):
        dic.put(catalog_retirement.PREFIX + catalog_file.name, catalog_file.read_bytes())
    dic.put(catalog_retirement.LEDGER, LEDGER_PATH.read_bytes())
    logo_path = 'create_defaults/' + group['scope']['logo']
    dic.put(logo_path, (Path(guided.CATALOG.parents[1]) / group['scope']['logo']).read_bytes())
    _, tree = dic.head('main')
    snapshot = catalog_retirement.snapshot(dic, tree)
    edits = award_groups.catalog_changes(dic, tree, snapshot, [part], studio.store)
    catalog_path = catalog_retirement.PREFIX + 'awards.yml'
    assert edits[logo_path][1] == (studio.store.directory(identity, 1) / 'source').read_bytes()
    document = yaml.safe_load(edits[catalog_path][1])
    family_rows = [row for row in document['definitions']
                   if row['output']['directory'].removeprefix('_intermediates/').startswith('award/oscars')]
    assert family_rows and all(row['composer']['base_color'] == color for row in family_rows)
    assert all(row['composer']['base_color'] != color for row in document['definitions'] if row not in family_rows)


def test_award_year_caption_preserves_translation_and_rejects_missing_text():
    from poster_server.category_add import caption_for
    from poster_server.caption_policy import validate_caption
    from poster_server.storage import Invalid

    records = award_groups.installed('oscars')
    definition = next(row for path, row in records.items()
                      if path.startswith('award/oscars/winner/') and row['caption']['mode'] == 'translation')
    caption, settings = caption_for('awards', definition['id'], '', '2085')
    assert caption.endswith('2085') and 'WINNER' in caption
    request = dict(kind='default', template_snapshot={'definition': definition}, caption=caption,
                   guided=dict(action='add', category='awards', proposed=True, destination='award/oscars/winner/2085.jpg', **settings))
    validate_caption(request)
    request['caption'] = 'WINNERS 2084'
    with pytest.raises(Invalid):
        validate_caption(request)
    with pytest.raises(Invalid):
        validate_caption(dict(kind='default', caption='TRANSLATION NOT FOUND',
                              guided={'category': 'awards', 'action': 'add', 'proposed': True}))


def test_award_publication_retry_resumes_queued_parts(tmp_path):
    import json
    from poster_server.storage import Store
    from poster_server.publication_queue import work, retry

    store = Store(tmp_path)
    identity = 'a' * 32
    primary, secondary = 'award/oscars/winner.jpg', 'award/oscars/1927.jpg'
    member = dict(id=identity, revision=1, destination=primary, previous=None, size=10, sha256='a'*64,
                  era_artwork=[dict(id=identity, revision=1, destination=secondary, previous=None, deferred=True)])
    with store.db() as db:
        for index, path in enumerate((primary, secondary)):
            batch = str(index + 1) * 64
            part = dict(member, award_slice=dict(index=index, total=2, paths=[path]))
            db.execute("INSERT INTO poster_batches(id,actor,approval,state,created,available) VALUES(?,?,?,'queued',?,0)",
                       (batch, 22, json.dumps({'members': [part]}), index))
            db.execute("INSERT INTO poster_batch_members(batch,submission,revision,destination,state) VALUES(?,?,1,?,'queued')",
                       (batch, identity, primary))
    lease = work(store)
    assert lease.id == '1'*64
    assert work(store) is None
    lease.finish('needs_attention', error='Temporary issue')
    assert {row['state'] for row in receipts(store)} == {'needs_attention'}
    retry(store, {'role': 'maintainer', 'id': 22}, lease.id)
    assert {row['state'] for row in receipts(store)} == {'queued'}
    lease = work(store)
    assert lease.id == '1'*64
    lease.finish('pr_open', pr=3)
    assert work(store).id == '2'*64
