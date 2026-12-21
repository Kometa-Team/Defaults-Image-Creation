"""Read-only publication preview for exact approved Default poster revisions."""

from collections import Counter
import os
from pathlib import PurePosixPath

import requests

from create_defaults.bulk.common import BulkError, path_key, relative_path
from create_defaults.bulk.library_publication import batch_plan
from create_defaults.bulk.library_sources import sealed
from create_defaults.bulk.remote import GitHubError, ReadOnlyGitHub
from create_defaults.bulk.poster_destinations import DIRECTORIES as CATEGORY_DIRECTORIES, belongs, category_for
from create_defaults.regular_files import regular

from .adapters import fingerprint
from .storage import Invalid
from .variants import WHITE, validate_pair, white_item

REPOSITORY = 'Kometa-Team/Default-Images'
BRANCH = 'master'
DIRECTORIES = frozenset(CATEGORY_DIRECTORIES.values())
MAX_FILES = 90
MAX_BYTES = 64 * 1024**2
MAX_ARTIFACT_BYTES = 12 * 1024**2


def collision_key(path):
    return str(PurePosixPath(path_key(path)).with_suffix(''))


def limits():
    try:
        files = int(os.environ.get('POSTER_BATCH_MAX_FILES', MAX_FILES))
        size = int(os.environ.get('POSTER_BATCH_MAX_BYTES', MAX_BYTES))
    except ValueError:
        raise Invalid('Publication batch limits must be positive integers') from None
    if not 1 <= files <= MAX_FILES or not 1 <= size <= MAX_BYTES:
        raise Invalid('Publication batch limits exceed this service?s file or byte caps')
    return files, size


def destination_for(item):
    request = item['request']
    selected = request['template_snapshot']
    if request['kind'] != 'default' or fingerprint(selected) != request['template_hash']:
        raise Invalid('Approved template changed')
    intent = request.get('guided', {})
    if intent.get('action') == 'delete':
        output = selected['target']
    elif rename := intent.get('rename'):
        if selected['target'] != rename['original']['path']:
            raise Invalid('The approved rename source changed')
        output = intent['destination']
    else:
        output = selected['definition']['output']['remote_paths'].get('en')
        if intent.get('proposed'):
            output = intent['destination']
    if intent and intent['destination'] != output:
        raise Invalid('The approved destination no longer matches the catalog')
    try:
        destination = relative_path(output)
    except BulkError:
        raise Invalid('No eligible English catalog destination') from None
    category = category_for(destination)
    if category is None:
        raise Invalid('No eligible English catalog destination')
    if not belongs(destination, intent.get('category', category)):
        raise Invalid('The approved artwork belongs to a different category')
    return destination


def approved_member(store, item, *, require_pair=True):
    intent = item['request'].get('guided', {})
    deleting = intent.get('action') == 'delete'
    rename = intent.get('rename')
    if item['status'] != 'approved' or item['artifact'] != ('source' if deleting or rename else 'poster.jpg'):
        raise Invalid('Current revision is not an approved JPEG')
    if require_pair:
        from .era_groups import require_group
        require_group(item['request'])
    try:
        validate_pair(item['request'], required_pair=require_pair)
    except ValueError as error:
        raise Invalid(str(error)) from error
    destination = destination_for(item)
    approval = next((row for row in reversed(store.history(item['id']))
                     if row['revision'] == item['revision'] and row['decision'] == 'approved'), None)
    if not approval or approval['binding'] != item['binding']:
        raise Invalid('Exact Maintainer approval is unavailable')
    retirement = store.retirement(approval['sequence']) if deleting else None
    catalog_add = intent.get('action') == 'add' and intent.get('proposed')
    series_add = item['request'].get('era_group', {}).get('kind') == 'series_add'
    if (intent.get('proposed') and not catalog_add) or (deleting and retirement is None):
        from .guided import DEFINITION_REQUIRED, deletion_dependency
        dependency = DEFINITION_REQUIRED if intent.get('proposed') else deletion_dependency(destination)
        if dependency:
            if deleting:
                from .catalog_retirement import plan as catalog_plan
                if catalog_plan(destination):
                    raise Invalid('Review catalog retirement on the submission before authorizing both changes.')
            raise Invalid(dependency)
    try:
        size = regular(store.directory(item['id'], item['revision']), item['artifact']).stat().st_size
    except (OSError, ValueError):
        raise Invalid('Approved JPEG is unavailable') from None
    previous = store.replacement(item['id'],item['revision'],approval['sequence'])
    if intent and previous != intent['previous']:
        raise Invalid('Approval no longer binds the selected destination')
    member = dict(id=item['id'],revision=item['revision'],binding=item['binding'],
                  approval=approval['sequence'],destination=destination,size=size,
                  sha256=item['artifact_hash'],previous=previous)
    if dependency := intent.get('dependency'):
        member['dependency'] = dependency
    if rename:
        original = rename['original']
        if size != original['size'] or item['artifact_hash'] != original['sha256']:
            raise Invalid('The approved rename no longer matches its published JPEG')
        member['rename'] = rename
    from .artwork import companion_rows
    companions = companion_rows(item)
    if companions:
        member['companions'] = companions
    if (companions or WHITE in item['request']) and previous and previous['sha256'] == member['sha256']:
        member['change'] = 'unchanged'
    if WHITE in item['request']:
        white = white_item(item)
        white_prior = white['request']['guided']['previous']
        white_member = dict(id=item['id'], revision=item['revision'], destination=destination_for(white),
                            sha256=white['artifact_hash'], previous=white_prior,
                            size=regular(store.directory(item['id'], item['revision']), white['artifact']).stat().st_size)
        white_member['companions'] = companion_rows(white)
        if white_prior and white_prior['sha256'] == white['artifact_hash']:
            white_member['change'] = 'unchanged'
        if catalog_add and not series_add:
            from .catalog_addition import binding
            white_member['catalog_add'] = binding(white, white_member['companions'].get('logo'), white=True)
        member[WHITE] = white_member
    if item['request'].get('era_group'):
        from .era_groups import member_artwork

        group = item['request']['era_group']
        member['era_artwork'] = member_artwork(item)
        if group.get('kind') in {'series_add', 'chart', 'separator'}:
            from .series_groups import binding
            operation = 'series_add' if series_add else 'separator_settings' if group.get('kind') == 'separator' else 'chart_settings'
            member[operation] = binding(item)
        else:
            settings_key = {'rating': 'rating_settings', 'award': 'award_settings'}.get(group.get('kind'), 'era_settings')
            member[settings_key] = dict(scope=group['scope'], updates=group['updates'],
                                        paths=[row['path'] for row in group['targets']])
        if previous and previous['sha256'] == member['sha256']:
            member['change'] = 'unchanged'
    if catalog_add and not series_add:
        from .catalog_addition import binding

        member['catalog_add'] = binding(item, companions.get('logo'))
        if intent.get('award_family_source'):
            member['award_source_hash'] = item['source_hash']
        if family := intent.get('award_family_new'):
            member['award_family_new'] = family
        if rating := intent.get('rating_system'):
            member['rating_system'] = dict(rating, source_hash=item['source_hash'])
    if intent.get('aspect_color'):
        from .aspect_settings import binding as aspect_binding

        member['aspect_color'] = aspect_binding(item['request'])
    if intent.get('country_settings'):
        from .country_settings import binding as country_binding

        member['country_settings'] = country_binding(item)
    if deleting:
        if not previous or size != previous['size'] or item['artifact_hash'] != previous['sha256']:
            raise Invalid('The approved deletion target no longer matches its exact JPEG')
        member['action'] = 'delete'
        if retirement is not None:
            member['retirement'] = retirement
    return member


def member_files(member, *, prefix=''):
    selected = member.get('award_slice')
    for file in all_member_files(member, prefix=prefix):
        if selected is None or file['destination'] in selected['paths']:
            yield file


def all_member_files(member, *, prefix=''):
    if rename := member.get('rename'):
        original = rename['original']
        yield from rename_files(member, original, member['destination'])
        for row in rename['companions'].values():
            if row['blob']:
                previous = dict(path=row['source'], blob=row['blob'], size=row['size'], sha256=row['sha256'])
                yield from rename_files(member, previous, row['destination'], shared=row['shared'])
        return
    yield {**member, 'asset': prefix + ('source' if member.get('action') == 'delete' else 'poster.jpg')}
    if dependency := member.get('dependency'):
        yield dict(id=member['id'], revision=member['revision'], destination=dependency['path'],
                   previous=dependency, size=dependency['size'], sha256=dependency['sha256'],
                   change='unchanged')
    from .artwork import COMPANIONS
    for asset, row in member.get('companions', {}).items():
        yield dict(row, id=member['id'], revision=member['revision'], asset=prefix + COMPANIONS[asset])
    if WHITE in member:
        yield from member_files(member[WHITE], prefix='white/')
    yield from member.get('era_artwork', ())


def rename_files(member, original, destination, *, shared=False):
    proof = dict(id=member['id'], revision=member['revision'], size=original['size'], sha256=original['sha256'])
    yield dict(proof, destination=original['path'], previous=original,
               action='delete', change='unchanged' if shared else 'remove', rename_target=destination)
    yield dict(proof, destination=destination, previous=None, copy_from=original)


def member_cost(member):
    changed = [file for file in member_files(member) if file.get('change') != 'unchanged']
    if any(file.get('deferred') for file in changed):
        # Reserve a full batch for one approved recipe; enforce actual bytes after rendering.
        return len(changed), limits()[1]
    return len(changed), sum(file['size'] for file in changed if not file.get('rename_target'))


def award_slices(member, max_files, max_bytes):
    # One approval covers the complete family. Keep the existing transport
    # caps by giving each part an exact, disjoint destination inventory.
    files = list(all_member_files(member))
    unchanged = [file['destination'] for file in files if file.get('change') == 'unchanged']
    # Captions vary across the family, but the background, logo and canvas
    # are shared. Leave room for variation from the reviewed sample JPEGs.
    estimate = min(max_bytes, max(file.get('size', 0) for file in files if file['destination'].endswith('.jpg')) * 2)
    chunks = []
    paths, size = [], 0
    for file in files:
        if file.get('change') == 'unchanged':
            continue
        cost = estimate if file.get('deferred') else file.get('size', 0)
        if paths and (len(paths) == max_files or size + cost > max_bytes):
            chunks.append(paths)
            paths, size = [], 0
        paths.append(file['destination'])
        size += cost
    if paths:
        chunks.append(paths)
    if not chunks:
        return []
    chunks[0].extend(unchanged)
    return [dict(member, award_slice=dict(index=index, total=len(chunks), paths=paths))
            for index, paths in enumerate(chunks)]


def path_access(members):
    paths, writes = set(), set()
    for member in members:
        for file in member_files(member):
            key = collision_key(file['destination'])
            paths.add(key)
            if file.get('change') != 'unchanged':
                writes.add(key)
    return paths, writes


def destinations(github, paths, *, tree_cache=None):
    folders = {PurePosixPath(path).parent.parts for path in paths}
    head, tree = github.head(BRANCH)
    inventories = {} if tree_cache is None else tree_cache

    def entries(tree):
        if tree not in inventories:
            inventory = github.tree(tree)
            if inventory.get('truncated') is not False:
                raise GitHubError('Incomplete destination inventory')
            inventories[tree] = inventory['tree']
            if tree_cache is not None and len(inventories) > 32:
                inventories.pop(next(iter(inventories)))
        return inventories[tree]

    occupied = {}
    for folder in folders:
        parent = tree
        for part in folder:
            matches = [entry for entry in entries(parent) if path_key(entry['path']) == path_key(part)]
            if not matches:
                break
            if len(matches) != 1 or matches[0]['path'] != part or matches[0]['mode'] != '040000':
                occupied.update((collision_key(path), None) for path in paths
                                if PurePosixPath(path).parent.parts == folder)
                break
            parent = matches[0]['sha']
        else:
            for entry in entries(parent):
                path = '/'.join((*folder, entry['path']))
                # Award variants legitimately use winner.jpg and winner/ in
                # the same directory. Only a directory named like an image
                # can collide with an artwork filename.
                if entry['mode'] == '040000' and PurePosixPath(path).suffix.lower() not in {'.jpg', '.jpeg', '.png'}:
                    continue
                key = collision_key(path)
                if key in occupied or entry['mode'] != '100644':
                    occupied[key] = None
                else:
                    occupied[key] = dict(path=path, blob=entry['sha'])
    return head, occupied


def matches_destination(member, occupied):
    key = collision_key(member['destination'])
    previous = member['previous']
    if previous is None:
        return key not in occupied
    entry = occupied.get(key)
    return entry == {'path': member['destination'], 'blob': previous['blob']}


def family_batch(member):
    return any(member.get(key) for key in ('award_settings', 'series_add', 'chart_settings', 'separator_settings'))


def catalog_operation(member):
    return next((key for key in ('retirement', 'rename', 'catalog_add', 'era_settings', 'aspect_color', 'rating_settings', 'country_settings', 'award_settings', 'series_add', 'chart_settings', 'separator_settings') if member.get(key)), None)


def checked_approved_member(store, item):
    from .caption_policy import validate_caption
    from .guided import validate_filename_choice

    member = approved_member(store, item)
    validate_filename_choice(item['request'])
    validate_caption(item['request'])
    if WHITE in item['request']:
        validate_caption(item['request'][WHITE])
    return member


def local_publication_blocker(member, max_files, max_bytes):
    files = list(member_files(member))
    count, size = member_cost(member)
    if not count or (WHITE not in member and not member.get('era_artwork') and not member.get('companions')
                     and member.get('action') != 'delete' and member['previous']
                     and member['previous']['sha256'] == member['sha256']):
        return 'Current artwork already matches the approved artwork'
    oversized = count > max_files or size > max_bytes
    if family_batch(member) and not member.get('award_slice'):
        oversized = any(member_cost(part)[1] > max_bytes
                        for part in award_slices(member, max_files, max_bytes))
    if oversized or any(
            not 0 < file['size'] <= MAX_ARTIFACT_BYTES for file in files
            if file.get('change') != 'unchanged' and not file.get('deferred')):
        return 'Approved artwork exceeds the configured batch file or byte limit'
    return None


def live_inventory(paths, *, client=None):
    try:
        if client is not None:
            return destinations(client, paths)
        with requests.Session() as session:
            return destinations(ReadOnlyGitHub(session=session, max_bytes=4 * 1024**2), paths)
    except (GitHubError, BulkError, KeyError, TypeError, ValueError):
        raise Invalid('Cannot verify the current Default-Images destination. Try again later.') from None


def preview(store, actor, selected=None, *, client=None):
    if actor['role'] != 'maintainer':
        raise Invalid('Only a Maintainer can plan publication')
    max_files, max_bytes = limits()
    rows = {item['id']: item for item in store.list(actor, kind='default') if item['status'] == 'approved'}
    if selected is not None and (not selected or len(selected) != len(set(selected)) or set(selected) - rows.keys()):
        raise Invalid('Select current approved revisions and retry')
    excluded, members = [], []
    candidates = selected if selected is not None else [
        identity for identity, row in rows.items() if row.get('publication_state') is None
    ]
    for identity in sorted(candidates):
        try:
            member = checked_approved_member(store, store.inspect(identity))
        except Invalid as error:
            excluded.append(dict(id=identity, reason=str(error)))
            continue
        members.append(member)
    if members:
        paths = [file['destination'] for member in members for file in member_files(member)]
        head, occupied = live_inventory(paths, client=client)
    else:
        head, occupied = None, {}

    counts = Counter(collision_key(file['destination']) for member in members for file in member_files(member))
    _, writes = path_access(members)
    eligible = []
    for member in members:
        files = list(member_files(member))
        if any(counts[collision_key(file['destination'])] > 1 and collision_key(file['destination']) in writes
               for file in files):
            reason = 'More than one approved revision targets this artwork path'
        elif any(not matches_destination(file, occupied) for file in files):
            reason = ('Approved deletion target changed' if member.get('action') == 'delete' else
                      'Approved replacement preimage changed' if member['previous'] else
                      'Destination already exists or collides with an existing path')
        else:
            reason = local_publication_blocker(member, max_files, max_bytes)
            if reason is None:
                eligible.append(member)
                continue
        excluded.append(dict(id=member['id'], destination=member['destination'], reason=reason))

    manifest = sealed(dict(kind='approved-library-publication-manifest',
                           baseline=dict(repository=REPOSITORY, branch=BRANCH, head=head),
                           members=eligible))
    awards = [member for member in eligible if family_batch(member)]
    ordinary = sealed(dict(kind=manifest['kind'], baseline=manifest['baseline'],
                           members=[member for member in eligible if not family_batch(member)]))
    plan = batch_plan(ordinary if awards else manifest, max_files=max_files, max_bytes=max_bytes, member_cost=member_cost)
    if any(catalog_operation(member) for member in eligible):
        batches = []
        for change in (None, 'retirement', 'rename', 'catalog_add', 'era_settings', 'aspect_color', 'rating_settings', 'country_settings', 'award_settings', 'series_add', 'chart_settings', 'separator_settings'):
            if change in {'award_settings', 'series_add', 'chart_settings', 'separator_settings'}:
                for member in awards:
                    if catalog_operation(member) != change:
                        continue
                    for part in award_slices(member, max_files, max_bytes):
                        grouped = sealed(dict(kind=manifest['kind'], baseline=manifest['baseline'], members=[part]))
                        batches.extend(batch_plan(grouped, max_files=max_files, max_bytes=max_bytes, member_cost=member_cost)['batches'])
                continue
            group = [member for member in eligible if catalog_operation(member) == change]
            grouped = sealed(dict(kind=manifest['kind'], baseline=manifest['baseline'], members=group))
            batches.extend(batch_plan(grouped, max_files=max_files, max_bytes=max_bytes, member_cost=member_cost)['batches'])
        plan.pop('sha256')
        plan['publication_manifest_sha256'] = manifest['sha256']
        plan['batches'] = [dict(batch, sequence=index) for index, batch in enumerate(batches, start=1)]
        plan = sealed(plan)
    return dict(plan=plan, excluded=excluded)
