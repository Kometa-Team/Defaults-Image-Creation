"""The fixed heading and source type for English Based On artwork."""

from pathlib import PurePosixPath
import re
import unicodedata

from .storage import Invalid

SUGGESTIONS = (
    'A True Story', 'True Events', 'History', 'A Biography', 'A Memoir',
    'True Crime', 'A Book', 'A Short Story', 'A Comic', 'A Comic Book',
    'A Graphic Novel', 'A Novel', 'A Manga', 'A Video Game', 'A Board Game',
    'A Toy', 'A Musical', 'A Play', 'A Fairy Tale', 'Mythology', 'Folklore',
    'A Legend', 'A Movie', 'A TV Series', 'An Anime', 'A Documentary',
    'A Podcast', 'An Article', 'A Song', 'Religious Texts',
)


def source_phrase(value):
    """Allow a pasted full phrase as well as the editable source portion."""
    if not isinstance(value, str) or any(ord(char) < 32 or char == '\\' for char in value):
        raise Invalid('Enter a single-line source type for the Based On poster.')
    phrase = unicodedata.normalize('NFC', ' '.join(value.split()))
    phrase = re.sub(r'^based on(?: |$)', '', phrase, count=1, flags=re.I)
    if (not phrase or len(phrase) > 104 or any(token in phrase for token in ('<<', '>>'))
            or 'TRANSLATION NOT FOUND' in phrase.upper() or phrase.lower().startswith('based on ')):
        raise Invalid('Enter the source type after Based On, such as A Biography or True Events.')
    return phrase


def compose(value):
    phrase = source_phrase(value)
    article, subject = '', phrase
    match = re.fullmatch(r'(a|an) (.+)', phrase, flags=re.I)
    if match:
        article, subject = match.groups()
    elif phrase.lower() in {'a', 'an'}:
        raise Invalid('Enter the source type after the article.')
    heading = 'BASED ON' + (' ' + article.upper() if article else '')
    return subject, heading + '\n' + subject.upper(), phrase


def destination(value):
    from .guided import named_poster_path

    subject, _, _ = compose(value)
    if subject.lower().endswith(('.jpg', '.jpeg', '.png')):
        raise Invalid('Enter a source type without a filename extension.')
    return named_poster_path('based', subject, None)


def suggestions(store, previous=None):
    from .guided import catalog_targets
    from .publication_plan import collision_key

    reserved = {collision_key(path) for _, path in catalog_targets('based').values()}
    reserved.update(collision_key(path) for path in store.pending_destinations(previous))
    return [phrase for phrase in SUGGESTIONS if collision_key(destination(phrase)) not in reserved]


def validate(request):
    intent = request['guided']
    _, caption, _ = compose(intent.get('caption_input', ''))
    path = destination(intent['caption_input'])
    if (request['caption'] != caption or intent['destination'] != path
            or request['title'] != PurePosixPath(path).stem):
        raise Invalid('The Based On heading, source type and filename must match. Create a corrected revision.')


def checked_caption(value, definition):
    """Verify the fixed font and line breaks before saving a new draft."""
    from create_defaults.bulk.planner import renderer_identity
    from create_defaults.bulk.typography import evaluate
    from create_defaults.bulk.common import BulkError, confined, sha256
    from .adapters import ROOT, fingerprint

    _, caption, phrase = compose(value)
    composer = definition.data['composer']
    font = confined(ROOT / 'create_defaults', composer['font'], must_exist=True)
    try:
        result = evaluate(font, sha256(font), caption, composer['font_size'],
                          composer['text_offset'], fingerprint(renderer_identity()), proposals=True)
    except (BulkError, ValueError) as error:
        raise Invalid('Use source text supported by the Based On poster font.') from error
    size = composer['font_size']
    if result['state'] != 'fits_current':
        proposal = result['proposal']
        if not proposal or proposal['font_size'] < 200:
            raise Invalid('The source text is too long for the Based On layout. Shorten it to fit.')
        size = proposal['font_size']
    return caption, dict(caption_input=phrase, based_font_size=size)
