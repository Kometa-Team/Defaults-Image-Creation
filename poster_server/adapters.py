"""Narrow adapters to existing, versioned production renderers and validators."""
import hashlib
import json
from pathlib import Path
from contextlib import ExitStack
import sys
from tempfile import TemporaryDirectory

from create_defaults.bulk.common import canonical, confined, sha256
from create_defaults.bulk.retirement import RETIREMENT_CATEGORIES

from . import poster_categories

ROOT = Path(__file__).resolve().parents[1]
# The legacy generic upload form continues to use its original templates.
# The guided editor resolves its own scoped category and artwork policy.
DEFAULT_CATEGORIES = tuple(category for category in RETIREMENT_CATEGORIES
                           if category.lower() in poster_categories.LEGACY)
NAME_ONLY_CATEGORIES = frozenset({'franchise', 'universe', 'studio'})
BASED_LAYOUT_PREDECESSOR = '2f71bdd7ae1d0755f12bf3d35f04d7e3c70506ee53632d592cb7de469b16fe92'
COUNTRY_LAYOUT_PREDECESSORS = {
    'c31b9473419c4bc9c7f6f46bec96f9b9cc7923a194789bf0b1a27daec608abf6',
    '088aac355963c27197dffd51b7056818fac1b0bc653011a7e6eb6cac0bbd920f',
}


def people_module():
    # Existing People modules use sibling imports. Only this trusted repository
    # directory is added, never an upload or writable workspace.
    folder = str(ROOT/'create_people_posters')
    if folder not in sys.path:
        sys.path.insert(0, folder)
    import create_people_poster
    return create_people_poster


def choices():
    from create_defaults.bulk.catalog import load_catalog
    people = people_module()
    return ([dict(kind='people', key=s, label='People · '+s.title()) for s in people.STYLES]
            + [dict(kind='default', key=d.id, label=d.category+' · '+d.data['display_name'])
               for d in load_catalog(DEFAULT_CATEGORIES) if (not d.data['dependencies'] and not d.data['generator']
                                                            and d.data['output']['remote_paths'].get('en'))])


def template(kind, key):
    application = {name: sha256(Path(__file__).with_name(name)) for name in ('adapters.py','worker.py')}
    if kind == 'people':
        module = people_module()
        if key not in module.STYLES:
            raise ValueError('Unsupported People style')
        version = module.renderer_fingerprint()
        version['files'] = {Path(p).relative_to(ROOT).as_posix(): h for p, h in version['files'].items()}
        return dict(kind=kind, key=key, version=version, application=application)
    if kind != 'default' or not isinstance(key, str) or len(key) > 160:
        raise ValueError('Unsupported poster selection')
    category = key.partition('.')[0]
    if category not in poster_categories.DISPLAY:
        raise ValueError('Unsupported poster category')
    if category in poster_categories.LEGACY:
        # Preserve the existing narrow lookup and template identity.
        from create_defaults.bulk.catalog import load_catalog
        definition = next(iter(load_catalog([poster_categories.DISPLAY[category]], posters=[key])), None)
    else:
        definition = poster_categories.catalog(category)[0].get(key)
    if definition is None or definition.id != key or not definition.data['output']['remote_paths'].get('en'):
        raise ValueError('Choose a public English poster')
    from create_defaults.bulk.planner import renderer_identity, SHARED_ASSETS
    data = definition.data
    assets = [*SHARED_ASSETS, data['composer']['font']]
    if not data['dependencies']:
        assets.append(data['composer']['logo'])
    hashes = {p: sha256(confined(ROOT/'create_defaults', p, must_exist=True)) for p in assets}
    return dict(kind=kind, key=key, definition=data, definition_sha256=definition.fingerprint,
                version=renderer_identity(), assets=hashes, application=application)


def fingerprint(value):
    return hashlib.sha256(canonical(value)).hexdigest()


def template_matches(request, selected):
    original = request['template_snapshot']
    if fingerprint(original) != request['template_hash']:
        return False
    guided = request.get('guided', {})
    if 'companions' in guided:
        from .artwork import matches_identity
        if not matches_identity(guided.get('artwork_identity'), guided.get('category')):
            return False
    frame = guided.get('genre_frame')
    if frame:
        from .genre_frame import frame_matches
        if not frame_matches(frame, legacy='logo_color' not in guided):
            return False
    if original == selected:
        return True
    # Old revisions included every web module in the hash. The known legacy
    # adapter uses the same rendering path for requests without guided inputs.
    legacy_adapters = {
        '0f633c80366296ed68c0974548a8cd2cd7f1e377cfcee5e97efd19213fddb810',
        '41f48a7b1d91f2ffe94dd87510724c4045a2598c7afcc55d1dee7eb7171649fc',
    }
    old_code = original.get('application', {})
    new_code = selected.get('application', {})
    previous_adapter = 'e34c30566a3e9b533582b5385bc5ab90f1a72ca780c639adbcb7a6554276fe1b'
    categories_adapter = '3e42664bfc2b961c381d877061750d647e6f60ee83b8e8c5a5fd0eb22da0d171'
    color_predecessor = 'bcc5730cf0ff235bb34d7da0bc7f5b27e9e0dc3c28eb2694d24a544f63fd9b1c'
    naming_predecessor = 'dc0ad9d3a71a5636650bf4e6655cac61fecad2f0ea6ffb6ad783b91e930287da'
    catalog_predecessor = '17d77eb3ded7457aacb89f4cc63997e5733bbce5014c5c381c4811b706fcaeb1'
    pair_predecessor = '71c4ad735c9a0fa104c3916696b0b9703d73116aa0cbe81d5d97c85f174f8ab7'
    compatible = (old_code.get('adapters.py') in {categories_adapter, color_predecessor, naming_predecessor,
                                                  catalog_predecessor, pair_predecessor, BASED_LAYOUT_PREDECESSOR} | COUNTRY_LAYOUT_PREDECESSORS
                  or (old_code.get('adapters.py') in legacy_adapters and not guided)
                  or (old_code.get('adapters.py') == previous_adapter and not guided.get('genre_frame'))
                  or (old_code.get('adapters.py') == '279e8c820fe885ab7368da3a66cf55260a77cb5bd998f82f209aad55f64d9bf8'
                      and 'companions' not in guided))
    return (compatible
            and old_code.get('worker.py') == new_code.get('worker.py')
            and {k:v for k,v in original.items() if k != 'application'}
            == {k:v for k,v in selected.items() if k != 'application'})


def render(request, source, directory):
    from create_defaults.regular_files import regular
    from .variants import WHITE, validate_pair

    if WHITE not in request:
        return render_artwork(request, source, directory)
    validate_pair(request)
    variant = request[WHITE]
    white_source = regular(directory, 'white/source')
    if sha256(white_source) != variant['source_hash']:
        raise ValueError('White source changed before processing')
    color = render_artwork(request, source, directory)
    white = render_artwork(variant, white_source, directory / 'white')
    if sha256(white_source) != variant['source_hash']:
        raise ValueError('White source changed during processing')
    color['validation'][WHITE] = white
    return color


def render_artwork(request, source, directory):
    """Called only in the bounded child process, without GitHub credentials."""
    from PIL import Image
    selected = template(request['kind'], request['template'])
    if not template_matches(request, selected):
        raise ValueError('Template changed before rendering')
    label = request['title']
    warnings = []
    if request['kind'] == 'people':
        module = people_module()
        style = request['template']
        if style == 'original':
            with Image.open(source) as image:
                if image.size != module.SIZE:
                    raise ValueError('Original requires the existing exact poster canvas')
                output = image.convert('RGB')
        else:
            from bulk_regeneration_plan import image_header
            image_header(source)  # Existing PNG/alpha/size/CRC source validator.
            with Image.open(source) as image:
                result = module.Renderer().render_independent(image, label, (style,), filename=label)
            if result['errors']:
                raise ValueError('The selected style or lettering needs source correction')
            output = result['outputs'][style]
            warnings = result['warnings']
        if style == 'transparent':
            target = directory/'poster.png'
            output.save(target, 'PNG')
            from bulk_regeneration_plan import image_header
            image_header(target)
            with Image.open(target) as check:
                check.load()
                if check.size != module.SIZE or check.mode != 'RGBA' or check.getchannel('A').getextrema()[0] == 255:
                    raise ValueError('Transparent output violates the existing contract')
        else:
            from bulk_regenerate import atomic_poster
            target = directory/'poster.jpg'
            atomic_poster(output, target, style)  # Existing decode/mode/canvas/hash proof.
        output.close()
        diagnostics = dict(validator='People prepare_cutout/image_header/atomic_poster', warnings=warnings)
    else:
        from create_defaults.create_poster import PosterOptions, create_poster
        from create_defaults.bulk.planner import effective_parameters
        from create_defaults.bulk.translations import Translations
        from create_defaults.bulk.typography import evaluate
        from create_defaults.bulk.workers import _check_image
        from create_defaults.poster_styles import PLAYLIST
        data = selected['definition']
        options = dict(data['composer'])
        caption = Translations({'en': ROOT/'create_defaults/fixtures/english/en.yml'}).resolve(data['caption'], 'en').text
        guided = request.get('guided') or {}
        options['text'] = '' if guided.get('poster_name_only') else request['caption'] or caption
        if guided:
            if guided['background']:
                options['base_color'] = guided['background']
            if data['category'] == 'Based' and guided.get('proposed') and 'based_font_size' in guided:
                options['font_size'] = guided['based_font_size']
            if data['category'] == 'Country' and guided.get('country_pair'):
                options.update(guided['country_layout'])
                options['white_wash'] = (guided['logo_kind'] == 'text'
                                         or '/white/' in guided['destination'])

            if guided['proposed'] and data['category'] == 'Genre':
                options['text'] = request['title'].upper()
        options = effective_parameters(options)
        font = confined(ROOT/'create_defaults', options['font'], must_exist=True)
        geometry = evaluate(font, sha256(font), options['text'], options['font_size'],
                            options['text_offset'], fingerprint(selected['version']), proposals=False)
        if geometry['state'] == 'geometric_failure':
            raise ValueError('Caption does not fit the existing template')
        options['font'] = font
        options['logo'] = source
        target = directory/'poster.jpg'
        from .artwork import render_companions
        companions = None
        frame = guided.get('genre_frame')
        logo_color = guided.get('logo_color')
        with ExitStack() as scratch:
            if frame or logo_color == 'white':
                folder = scratch.enter_context(TemporaryDirectory(prefix='studio-logo-', dir=directory))
                options['logo'] = Path(folder) / 'logo.png'
                if frame:
                    from .genre_frame import compose, frame_matches
                    if not frame_matches(frame, legacy=logo_color is None):
                        raise ValueError('Genre frame changed before rendering')
                    compose(source, options['logo'], options['logo_resize'] or 2000,
                            keep_colors=logo_color == 'original')
                    if not frame_matches(frame, legacy=logo_color is None):
                        raise ValueError('Genre frame changed during rendering')
                else:
                    with Image.open(source) as uploaded:
                        alpha = uploaded.convert('RGBA').getchannel('A')
                        white = Image.new('RGBA', alpha.size, 'white')
                        white.putalpha(alpha)
                        white.save(options['logo'], 'PNG')
            if logo_color is not None:
                options['white_wash'] = False
            create_poster(PosterOptions(**options), output_path=target, asset_dir=ROOT/'create_defaults',
                          style=PLAYLIST.id if data['category'] == 'Playlist' else None)
            if 'companions' in guided:
                companions = render_companions(guided, options['logo'], directory)
        _check_image(target)  # Existing real output validator, including full decode.
        diagnostics = dict(validator='Definition.create/typography.evaluate/workers._check_image',
                           typography=geometry['state'], warnings=[])
        if companions is not None:
            diagnostics['companions'] = companions
    if not template_matches(request, template(request['kind'], request['template'])):
        raise ValueError('Template changed during rendering')
    return dict(artifact=target.name, artifact_hash=sha256(target), validation=diagnostics,
                template_hash=request['template_hash'], publication_authorized=False)
