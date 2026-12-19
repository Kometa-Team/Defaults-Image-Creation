"""Based On forms, fixed heading, typography and catalog publication."""

import pytest

from poster_server import guided, poster_categories
from poster_server.publication_plan import approved_member
from test_guided_workflow import ORIGIN, field, studio


@pytest.mark.parametrize('phrase,caption,path', [
    ('A Biography', 'BASED ON A\nBIOGRAPHY', 'based/Biography.jpg'),
    ('True Events', 'BASED ON\nTRUE EVENTS', 'based/True Events.jpg'),
    ('Based on an Anime', 'BASED ON AN\nANIME', 'based/Anime.jpg'),
    ('A Documentary', 'BASED ON A\nDOCUMENTARY', 'based/Documentary.jpg'),
])
def test_based_on_add_generates_fixed_heading_and_catalog_caption(studio, phrase, caption, path):
    page = studio.author.get('/posters/new?action=add&category=based&propose=1',
                             base_url=ORIGIN, follow_redirects=True)
    assert page.status_code == 200, page.text
    assert b'name="poster_name"' not in page.data and b'name="source"' not in page.data
    assert b'value="A Biography"' in page.data and b'value="True Events"' in page.data
    assert b'value="A Book"' not in page.data
    url = page.request.path + '?' + page.request.query_string.decode()
    response = studio.author.post(url, base_url=ORIGIN, data={
        'csrf': field(page, 'csrf'), 'background': field(page, 'background'), 'caption': phrase,
    })
    assert response.status_code == 302, response.text
    identity = studio.submit(response.location, render=True)
    item = studio.store.inspect(identity)
    assert item['request']['caption'] == caption
    assert item['request']['guided']['destination'] == path
    assert studio.decision(response.location).status_code == 302
    approved = approved_member(studio.store, studio.store.inspect(identity))
    assert approved['catalog_add']['caption']['text'] == caption
    assert approved['catalog_add']['caption']['mode'] == 'shared'
    assert approved['catalog_add']['composer']['font'] == 'fonts/Comfortaa-Medium.ttf'
    assert approved['catalog_add']['composer']['font_size'] == (220 if phrase == 'A Documentary' else 250)
    assert b'name="confirm"' in studio.plan(identity).data


def test_based_on_all_suggestions_fit_catalog_typography():
    from poster_server.based_on import SUGGESTIONS, checked_caption

    key = guided.template_example('based')
    definition = poster_categories.catalog('based')[0][key]
    for phrase in SUGGESTIONS:
        caption, _ = checked_caption(phrase, definition)
        assert caption.split('\n')[0] in {'BASED ON', 'BASED ON A', 'BASED ON AN'}


def test_based_on_rejects_duplicates_and_conflicting_names(studio):
    page = studio.author.get('/posters/new?action=add&category=based&propose=1',
                             base_url=ORIGIN, follow_redirects=True)
    url = page.request.path + '?' + page.request.query_string.decode()
    data = {'csrf': field(page, 'csrf'), 'background': field(page, 'background')}
    for inputs in ({'caption': 'A Book'}, {'caption': 'Based on a'},
                   {'caption': 'A Biography', 'poster_name': 'My Poster'},
                   {'caption': 'A Very Long ' * 7 + 'Story'}, {'caption': 'A Biography\nA Novel'}):
        response = studio.author.post(url, base_url=ORIGIN, headers={'Accept': 'application/json'},
                                      data={**data, **inputs})
        assert response.status_code == 409, response.text

def test_based_on_corrected_add_keeps_and_updates_source_type(studio):
    page = studio.author.get('/posters/new?action=add&category=based&propose=1',
                             base_url=ORIGIN, follow_redirects=True)
    url = page.request.path + '?' + page.request.query_string.decode()
    response = studio.author.post(url, base_url=ORIGIN, data={
        'csrf': field(page, 'csrf'), 'background': field(page, 'background'), 'caption': 'A Memoir',
    })
    assert response.status_code == 302, response.text
    identity = response.location.rsplit('/', 1)[1]
    corrected = studio.author.get(f'/posters/new?revise={identity}', base_url=ORIGIN,
                                 follow_redirects=True)
    assert corrected.status_code == 200, corrected.text
    assert b'value="A Memoir"' in corrected.data
    response = studio.author.post(corrected.request.path + '?' + corrected.request.query_string.decode(),
                                  base_url=ORIGIN, data={
                                      'csrf': field(corrected, 'csrf'),
                                      'expected_revision': field(corrected, 'expected_revision'),
                                      'background': field(corrected, 'background'),
                                      'caption': 'A Podcast',
                                  })
    assert response.status_code == 302, response.text
    item = studio.store.inspect(identity)
    assert item['revision'] == 2
    assert item['request']['caption'] == 'BASED ON A\nPODCAST'
    assert item['request']['guided']['destination'] == 'based/Podcast.jpg'
