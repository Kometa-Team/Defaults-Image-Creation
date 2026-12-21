"""Create award year series and edit or extend complete chart providers."""

from copy import deepcopy
from hashlib import sha256
from io import BytesIO
from pathlib import PurePosixPath
import re

from flask import abort, g, jsonify, redirect, render_template, request, url_for
from PIL import Image
from werkzeug.datastructures import FileStorage

from create_defaults.bulk.common import fingerprint
from create_defaults.regular_files import regular
from . import guided, category_add, poster_categories, series_groups
from .adapters import ROOT, template
from .artwork import identity as artwork_identity, paths as companion_paths
from .award_family_add import family_name, family_code
from .caption_policy import bundled_translations, normalized_text
from .era_groups import capture_preimages
from .replacement import companion_blobs
from .publication_plan import collision_key
from .storage import Invalid, MAX_UPLOAD
from .variants import source_path

AWARD_LAYOUTS = {
    'year': ('Year', 'award/pca/1975.jpg', ''),
    'winner': ('Winners per year', 'award/pca/winner/1975.jpg', 'winner/'),
    'nomination': ('Nominations per year', 'award/pca/nomination/1975.jpg', 'nomination/'),
    'best': ('Best Picture Winner', 'award/pca/best/1975.jpg', 'best/'),
    'best_director': ('Best Director Winners', 'award/oscars/best_director/1927.jpg', 'best_director/'),
    'director_nomination': ('Best Director Nominations', 'award/oscars/director_nomination/1927.jpg', 'director_nomination/'),
    'picture_nomination': ('Best Picture Nominations', 'award/oscars/picture_nomination/1927.jpg', 'picture_nomination/'),
}
AWARD_GENERAL = {
    'winner': ('Winners', 'award/pca/winner.jpg'),
    'nomination': ('Nominations', 'award/pca/nomination.jpg'),
    'best_picture_winner': ('Best Picture Winners', 'award/pca/best_picture_winner.jpg'),
    'best_director_winner': ('Best Director Winners', 'award/pca/best_director_winner.jpg'),
    'best_director_nomination': ('Best Director Nominations', 'award/oscars/best_director_nomination.jpg'),
    'best_picture_nomination': ('Best Picture Nominations', 'award/oscars/best_picture_nomination.jpg'),
    'best_animated_feature_film_winner': ('Best Animated Feature Film Winners', 'award/oscars/best_animated_feature_film_winner.jpg'),
    'best_animated_feature_film_nomination': ('Best Animated Feature Film Nominations', 'award/oscars/best_animated_feature_film_nomination.jpg'),
    'best_live_action_short_film_winner': ('Best Live Action Short Film Winners', 'award/oscars/best_live_action_short_film_winner.jpg'),
    'best_live_action_short_film_nomination': ('Best Live Action Short Film Nominations', 'award/oscars/best_live_action_short_film_nomination.jpg'),
    'grand_jury_winner': ('Grand Jury Winner', 'award/sundance/grand_jury_winner.jpg'),
    'all_time': ('All Time', 'award/nfr/all_time.jpg'),
}


def choose_template(category, path):
    return next((key for key, (_, target) in guided.catalog_targets(category).items() if target == path), None)


def number_range(start, end, *, minimum, maximum):
    if not re.fullmatch(r'[0-9]{1,4}', start or '') or not re.fullmatch(r'[0-9]{1,4}', end or ''):
        raise Invalid('Enter a valid start and end value.')
    start, end = int(start), int(end)
    if not minimum <= start <= end <= maximum:
        raise Invalid(f'Choose a range between {minimum} and {maximum}, with the start before or equal to the end.')
    return range(start, end + 1)


def white_logo(raw):
    try:
        with Image.open(BytesIO(raw)) as image:
            if image.format != 'PNG' or image.width * image.height > 24_000_000:
                raise ValueError()
            alpha = image.convert('RGBA').getchannel('A')
            white = Image.new('RGBA', alpha.size, 'white')
            white.putalpha(alpha)
            output = BytesIO()
            white.save(output, 'PNG')
            return output.getvalue()
    except (OSError, ValueError, Image.DecompressionBombError):
        raise Invalid('Upload a transparent PNG logo.') from None


def read_upload(field):
    upload = request.files.get(field)
    if not upload:
        return None
    if not upload.filename.lower().endswith('.png'):
        raise Invalid('Upload a transparent PNG logo.')
    raw = upload.stream.read(MAX_UPLOAD + 1)
    if not raw or len(raw) > MAX_UPLOAD:
        raise Invalid('The logo must be at most 8 MiB.')
    return raw


def existing_source(path):
    raw = (ROOT/'create_defaults'/path).read_bytes()
    if len(raw) > MAX_UPLOAD:
        raise Invalid('The catalog logo is too large.')
    return raw


def award_rows(family, records, styles, years, general=()):
    if (not styles and not general or set(styles) - AWARD_LAYOUTS.keys()
            or set(general) - AWARD_GENERAL.keys() or len(styles) != len(set(styles))
            or len(general) != len(set(general))):
        raise Invalid('Choose at least one award layout.')
    for style in styles:
        _, example, folder = AWARD_LAYOUTS[style]
        directory = f'award/{family}/' + folder
        key = next((row['id'] for path, row in records.items()
                    if PurePosixPath(path).parent.as_posix() + '/' == directory
                    and re.fullmatch(r'[0-9]{4}(?:-[0-9]+)?', PurePosixPath(path).stem)), None)
        key = key or choose_template('awards', example)
        if not key:
            raise Invalid('The selected award layout is unavailable.')
        definition = poster_categories.catalog('awards')[0][key].data
        for year in years:
            path = f'{directory}{year:04d}.jpg'
            # Preserve the selected layout translation, substituting only its year.
            caption = category_add.award_year_caption(definition, f'{year:04d}')
            yield path, key, caption
    for style in general:
        path = f'award/{family}/{style}.jpg'
        key = records[path]['id'] if path in records else choose_template('awards', AWARD_GENERAL[style][1])
        if not key:
            raise Invalid('The selected general award layout is unavailable.')
        spec = deepcopy(poster_categories.catalog('awards')[0][key].data['caption'])
        yield path, key, spec


def chart_caption_text(record):
    return normalized_text(bundled_translations().resolve(record['caption'], 'en').text)


def chart_number(text):
    match = re.fullmatch(r'TOP ([1-9]|[12][0-9]|30)', text)
    return int(match[1]) if match else None


def chart_caption_options():
    """Offer each distinct English caption with its existing translated artwork pair."""
    options = {}
    for records in series_groups.chart_families().values():
        for path, record in sorted(records.items()):
            if series_groups.branch_for(path) != 'color':
                continue
            text = chart_caption_text(record)
            white = records.get(source_path(path, 'white'))
            if not text or chart_number(text) or not white or chart_caption_text(white) != text:
                continue
            options.setdefault(text, {'color': record, 'white': white})
    return dict(sorted(options.items()))


def chart_filename(family_label, text, branch):
    label = normalized_text(family_label)
    stem = guided.caption_filename_stem(text)
    if text != label and not text.startswith(label + ' '):
        stem = f'{family_label} {stem}'
    stem = ' '.join(re.sub(r'[<>:"/\\|?*]', ' ', stem).split())
    return guided.named_poster_path('chart', stem, None, directory=f'chart/{branch}')


def chart_rows(family, records, mode, start, end, name, caption, *, label, include_top=False,
               selected=(), custom=''):
    if mode not in {'top', 'single', 'selection'}:
        raise Invalid('Choose valid chart captions.')
    options = chart_caption_options()
    existing = {chart_caption_text(row) for row in records.values()}
    seen = set(existing)
    prefix = next((match[1] for path in records
                   if (match := re.fullmatch(r'(.*)_top_[0-9]+\.jpg', PurePosixPath(path).name))),
                  None) or re.sub(r'[^a-z0-9]+', '_', family).strip('_')
    if set(selected) - options.keys() or len(custom) > 8000:
        raise Invalid('Choose valid chart captions.')

    ranks = list(number_range(start, end, minimum=1, maximum=30)) if mode == 'top' or include_top else []
    custom_values = [value.strip() for value in custom.splitlines() if value.strip()]
    for value in custom_values:
        if (number := chart_number(normalized_text(value))) and number not in ranks:
            ranks.append(number)
    for number in ranks:
        text = f'TOP {number}'
        if text in seen:
            continue
        seen.add(text)
        for branch in ('color', 'white'):
            key = choose_template('chart', f'chart/{branch}/netflix_top_{number}.jpg')
            if not key:
                raise Invalid('The selected chart rank layout is unavailable.')
            spec = deepcopy(poster_categories.catalog('chart')[0][key].data['caption'])
            yield f'chart/{branch}/{prefix}_top_{number}.jpg', key, spec

    for value in (*selected, *custom_values):
        text = normalized_text(value)
        if text in seen:
            continue
        seen.add(text)
        pair = options.get(text)
        for branch in ('color', 'white'):
            if pair:
                key = pair[branch]['id']
                spec = deepcopy(pair[branch]['caption'])
            else:
                key = choose_template('chart', f'chart/{branch}/Plex People Watching.jpg')
                rendered, settings = category_add.caption_for('chart', key, value)
                spec = settings.get('catalog_caption') or dict(mode='shared', text=rendered, key=None,
                                                              template_key=None, case='upper', direction='auto', fallback=None)
            yield chart_filename(label, text, branch), key, spec

    # Retain the explicit filename for corrected revisions from the former
    # single-chart form.
    if mode == 'single' or name.strip() or caption.strip():
        if not name.strip() or not caption.strip():
            raise Invalid('Enter a chart name and English caption.')
        if normalized_text(caption) not in seen:
            for branch in ('color', 'white'):
                key = choose_template('chart', f'chart/{branch}/Plex People Watching.jpg')
                path = guided.named_poster_path('chart', name, None, directory=f'chart/{branch}')
                rendered, settings = category_add.caption_for('chart', key, caption, name)
                spec = settings.get('catalog_caption') or dict(mode='shared', text=rendered, key=None,
                                                              template_key=None, case='upper', direction='auto', fallback=None)
                yield path, key, spec

def editor(store, category, action, previous, prior_item, *, key=None, base=None):
    saved = prior_item['request'] if prior_item else {}
    intent = saved.get('guided', {})
    prior = saved.get('era_group', {})
    form = intent.get('series_recipe', {})
    modifying = action == 'replace'
    existing = form.get('family') or request.args.get('chart_family' if category == 'chart' else 'award_family')
    if category == 'chart' and (key or base):
        path = base or guided.catalog_targets(category).get(key, (None, None))[1]
        existing = series_groups.chart_family(path)
        if not existing:
            abort(404)
    new = not existing
    if modifying and (category != 'chart' or new):
        abort(404)
    if prior_item and not form:
        # Old chart modifications may be corrected through the new family form.
        if not modifying or intent.get('category') != 'chart' or intent.get('action') != 'replace':
            raise Invalid('Start a new submission to change the family.')
    records = series_groups.family_records(category, existing) if existing else {}
    if existing and not records:
        abort(404)
    original_color, logos = series_groups.source_settings(category, records) if records else (None, {})
    label = (series_groups.chart_name(existing, records) if category == 'chart'
             else poster_categories.award_family_name(existing)) if existing else ''
    if request.method in {'GET', 'HEAD'}:
        sample_key = key or (choose_template(category, base) if base else None) or (
            next(iter(records.values()))['id'] if records else
            guided.template_example('chart') if category == 'chart' else choose_template('awards', AWARD_LAYOUTS['year'][1]))
        chart_options, existing_captions = {}, set()
        if category == 'chart' and not modifying:
            chart_options = chart_caption_options()
            existing_captions = {chart_caption_text(row) for row in records.values()}
            form = dict(form)
            remaining_ranks = any(f'TOP {number}' not in existing_captions for number in range(1, 31))
            form.setdefault('include_top', form.get('mode') == 'top' if form else remaining_ranks)
        current_years = [int(PurePosixPath(path).stem[:4]) for path in records
                         if re.fullmatch(r'[0-9]{4}(?:-[0-9]+)?', PurePosixPath(path).stem)] if category == 'awards' else []
        extent = (min(current_years), max(current_years)) if current_years else None
        if extent and not form:
            next_year = extent[1] + 1
            form = dict(start=str(next_year), end=str(next_year + 4),
                        styles=[style for style, (_, _, folder) in AWARD_LAYOUTS.items()
                                if any(PurePosixPath(path).parent.as_posix() + '/' == f'award/{existing}/{folder}'
                                       for path in records if re.fullmatch(r'[0-9]{4}(?:-[0-9]+)?', PurePosixPath(path).stem))])
        color = (intent.get('background') if request.args.get('reset') != '1' else None) or original_color or guided.nearby_background(
            '#123456', guided.catalog_backgrounds() | store.draft_backgrounds(previous))
        return render_template('series_editor.html', category=category, action=action, family=existing, new=new,
                               name=label, modifying=modifying, color=color, form=form, layouts=AWARD_LAYOUTS, general_layouts=AWARD_GENERAL, extent=extent,
                               sample_key=sample_key, previous=previous, revision=prior_item['revision'] if prior_item else None,
                               count=len(records), policy=guided.CATEGORIES[category], base=base,
                               chart_options=chart_options, existing_captions=existing_captions)
    allowed = {'csrf', 'expected_revision', 'family_name', 'family_code', 'start', 'end', 'styles',
               'background', 'mode', 'poster_name', 'caption', 'general_styles', 'include_top', 'chart_styles', 'custom_captions'}
    if (set(request.form) - allowed or set(request.files) - {'source', 'white_source'}
            or any(len(request.form.getlist(field)) != 1 for field in request.form if field not in {'styles', 'general_styles', 'chart_styles'})):
        raise Invalid('Choose valid family settings.')
    revision = request.form.get('expected_revision', type=int)
    if prior_item and revision != prior_item['revision']:
        raise Invalid('The submission changed. Reopen the current revision.')
    color = request.form.get('background', original_color or '').upper()
    if not re.fullmatch(r'#[0-9A-F]{6}', color):
        raise Invalid('Enter a background color in #RRGGBB format.')
    if new:
        name = family_name(request.form.get('family_name', '') or guided.logo_filename_stem(request.files.get('source'), 100))
        family = family_code(name, request.form.get('family_code', ''))
        known = series_groups.chart_families() if category == 'chart' else {
            poster_categories.award_family(path): None for _, path in guided.catalog_targets(category).values()}
        labels = {series_groups.chart_name(code).casefold() if category == 'chart'
                  else poster_categories.award_family_name(code).casefold() for code in known}
        if family in known or name.casefold() in labels:
            raise Invalid('This family already exists. Open the existing family.')
        logos = {'color': f"logos_{'chart' if category == 'chart' else 'award'}/{family}.png"}
        if category == 'chart':
            logos['white'] = f'logos_chart/white/{family}.png'
    else:
        name, family = label, existing
        if not modifying and color != original_color:
            raise Invalid('New posters use the existing family background.')
    if (new or modifying and color != original_color) and color in guided.catalog_backgrounds() | store.draft_backgrounds(previous):
        raise Invalid('Choose a unique background color for this family.')
    supplied = read_upload('source')
    supplied_white = read_upload('white_source')
    if category == 'awards' and supplied_white:
        raise Invalid('Award families use one logo.')
    if not new and not modifying and (supplied or supplied_white):
        raise Invalid('Add posters using the existing logo. Modify the family to change it.')
    sources = {}
    logo_proofs = {}
    for branch, path in logos.items():
        old = None if new else existing_source(path)
        raw = supplied if branch == 'color' else supplied_white
        if branch == 'white' and raw is None and supplied is not None:
            raw = white_logo(supplied)
        if branch == 'white' and raw is not None and supplied_white is not None:
            raw = white_logo(raw)
        if (raw is None and prior_item and (new or modifying) and request.args.get('reset') != '1'
                and (prior or intent.get('logo_source') not in {'catalog', 'published', 'reference'})
                and (branch == 'color' or 'white_variant' in saved)):
            relative = 'white/source' if branch == 'white' else 'source'
            raw = regular(store.directory(previous, prior_item['revision']), relative).read_bytes()
            expected = saved['white_variant']['source_hash'] if branch == 'white' else saved['source_hash']
            if sha256(raw).hexdigest() != expected:
                raise Invalid('The saved family logo changed. Upload it again.')
        if branch == 'white' and raw is None and new:
            raw = white_logo(sources['color'])
        raw = raw if raw is not None else old
        if not raw:
            raise Invalid('Upload the family logo.')
        sources[branch] = raw
        logo_proofs[branch] = dict(path=path, before=sha256(old).hexdigest() if old else None,
                                   after=sha256(raw).hexdigest())
    start, end = request.form.get('start', ''), request.form.get('end', '')
    styles = request.form.getlist('styles')
    general = request.form.getlist('general_styles')
    mode = request.form.get('mode', 'top')
    include_top = mode == 'top' or request.form.get('include_top') == '1'
    chart_styles = request.form.getlist('chart_styles')
    custom_captions = request.form.get('custom_captions', '')
    chart_title, chart_caption = request.form.get('poster_name', ''), request.form.get('caption', '')
    if modifying:
        selected_rows = [(path, row['id'], row['caption']) for path, row in sorted(records.items())]
    elif category == 'awards':
        selected_rows = list(award_rows(family, records, styles,
                                        number_range(start, end, minimum=1000, maximum=9999) if styles else (), general))
    else:
        selected_rows = list(chart_rows(family, records, mode, start, end, chart_title, chart_caption,
                                        label=name, include_top=include_top, selected=chart_styles,
                                        custom=custom_captions))
    if category == 'chart' and not modifying and not selected_rows:
        raise Invalid('Select at least one new chart rank or caption for this family.')
    if not selected_rows or len(selected_rows) > 9999:
        raise Invalid('Choose a smaller family range or at least one artwork layout.')
    if not modifying:
        reserved = {collision_key(path) for _, path in guided.catalog_targets(category).values()}
        if category == 'chart':
            destinations = [collision_key(row[0]) for row in selected_rows]
            own_paths = {collision_key(path) for path in records}
            if len(destinations) != len(set(destinations)) or set(destinations) & (reserved - own_paths):
                raise Invalid('Two chart captions would use the same filename, or a filename is already used by another family.')
        selected_rows = [row for row in selected_rows if collision_key(row[0]) not in reserved]
        if category == 'chart':
            # Only create a complete new pair. Existing entries are handled in Modify.
            paths = {row[0] for row in selected_rows}
            if any(source_path(path, 'white' if branch == 'color' else 'color') not in paths
                   for path in paths for branch in [series_groups.branch_for(path)]):
                raise Invalid('A chart rank already has one catalog variant. Complete the existing pair first.')
        if not selected_rows:
            raise Invalid('All selected posters already have catalog entries.')
    primary = next(path for path, _, _ in selected_rows if series_groups.branch_for(path) == 'color')
    if modifying and key:
        selected_path = guided.catalog_targets(category)[key][1]
        primary = source_path(selected_path, 'color')
    white_path = source_path(primary, 'white') if category == 'chart' else None
    # Preview a couple of distinct layouts or ranks, keeping each chart pair together.
    sample = [primary]
    if white_path:
        sample.append(white_path)
        alternatives = [path for path, _, _ in selected_rows
                        if series_groups.branch_for(path) == 'color' and path != primary]
        if alternatives:
            sample.extend((alternatives[-1], source_path(alternatives[-1], 'white')))
    else:
        seen = {PurePosixPath(primary).parent}
        for path, _, _ in selected_rows:
            parent = PurePosixPath(path).parent
            if parent not in seen:
                sample.append(path)
                seen.add(parent)
            if len(sample) == 4:
                break
        if len(sample) == 1 and selected_rows[-1][0] != primary:
            sample.append(selected_rows[-1][0])
    cache = {}
    targets, updates = [], {}
    root_id = next(iter(records.values()))['id'] if records else None
    for index, (path, selection, spec) in enumerate(selected_rows):
        if selection not in cache:
            cache[selection] = template('default', selection)
        chosen = cache[selection]
        branch = series_groups.branch_for(path)
        if modifying:
            record = deepcopy(records[path])
            record['composer']['base_color'] = color
            after = deepcopy(chosen)
            after['definition'] = record
            after['definition_sha256'] = fingerprint(record)
            after['assets'][logos[branch]] = logo_proofs[branch]['after']
            updates[path] = dict(before=fingerprint(records[path]), after=fingerprint(record))
            after_hash = fingerprint(after)
        else:
            identity = category + '.studio-' + sha256(path.casefold().encode()).hexdigest()[:24]
            record = series_groups.new_record(chosen, path, spec, color, logos[branch], identity,
                                              root_id, name if root_id is None else PurePosixPath(path).stem)
            root_id = root_id or identity
            after_hash = None
        composer = record['composer']
        targets.append(dict(path=path, key=selection, parent=None, record=record,
                            settings=dict(base_color=color, font=composer['font'], font_size=composer['font_size']),
                            original_color=original_color, template_hash=fingerprint(chosen),
                            after_template_hash=after_hash, font_sha256=chosen['assets'][composer['font']],
                            artifact='poster.jpg' if path == primary else 'white/poster.jpg' if path == white_path else f'era/{index}.jpg'))
    observed = capture_preimages(targets, sample)
    if not modifying and any(observed.values()):
        raise Invalid('One or more requested family posters already exist.')
    for row in targets:
        row['previous'] = observed[row['path']]
    group = dict(kind='chart' if modifying else 'series_add', scope=dict(
        category=category, group=family, name=name, path=primary, white_path=white_path, new=new,
        color=color, shared=True, color_changed=color != original_color,
        logo_changed=any(proof['after'] != proof['before'] for proof in logo_proofs.values()),
        logos=logo_proofs), targets=targets, updates=updates, preview_paths=sample)
    prepared = {}
    for branch, path in [('color', primary), ('white', white_path)]:
        if not path:
            continue
        row = next(row for row in targets if row['path'] == path)
        stem = PurePosixPath(logos[branch]).stem
        proofs = companion_blobs(companion_paths(path, logo_stem=stem))
        if new and any(proofs.values()):
            raise Invalid('The family logo filename is already in use.')
        details = dict(action=action, category=category, destination=path, previous=observed[path],
                       proposed=not modifying, background=color, logo_kind='logo', catalog_editor=True,
                       logo_source='catalog' if not new and not modifying else 'upload',
                       companions=proofs, companion_logo_stem=stem, artwork_identity=artwork_identity(),
                       reuse_companions=logo_proofs[branch]['before'] == logo_proofs[branch]['after'],
                       series_recipe=dict(family=existing, family_name=name, family_code=family, custom_code=bool(request.form.get('family_code', '').strip()),
                                          start=start, end=end, styles=styles, general_styles=general, mode=mode,
                                          poster_name=chart_title, caption=chart_caption,
                                          include_top=include_top, chart_styles=chart_styles, custom_captions=custom_captions),
                       series_group=True, shared_family_source=not new and not modifying)
        meta = dict(kind='default', template=row['key'], title=name, caption='')
        prepared[branch] = (meta, FileStorage(BytesIO(sources[branch]), filename='logo.png'), details)
    meta, upload, details = prepared['color']
    identity = store.create(g.user, meta, upload, previous, guided=details, expected_revision=revision,
                            white=prepared.get('white'), era_group=group)
    location = url_for('detail', identity=identity)
    return (jsonify(location=location), 201) if request.accept_mimetypes.best == 'application/json' else redirect(location)
