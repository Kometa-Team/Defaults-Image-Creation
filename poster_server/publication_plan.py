"""Read-only publication preview for exact approved Default poster revisions."""

from collections import Counter
import os
from pathlib import PurePosixPath

import requests

from create_defaults.bulk.common import BulkError, path_key, relative_path
from create_defaults.bulk.library_publication import batch_plan
from create_defaults.bulk.library_sources import sealed
from create_defaults.bulk.remote import GitHubError, ReadOnlyGitHub
from create_defaults.regular_files import regular

from .adapters import fingerprint
from .storage import Invalid

REPOSITORY = 'Kometa-Team/Default-Images'
BRANCH = 'master'
DIRECTORIES = {'genre', 'playlist'}
MAX_FILES = 90
MAX_BYTES = 64 * 1024**2
MAX_ARTIFACT_BYTES = 12 * 1024**2


def collision_key(path):
    return path_key(str(PurePosixPath(path).with_suffix('')))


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
    parts = PurePosixPath(destination).parts
    if len(parts) != 2 or parts[0] not in DIRECTORIES or not parts[1].endswith('.jpg'):
        raise Invalid('No eligible English catalog destination')
    return destination


def approved_member(store, item):
    intent = item['request'].get('guided', {})
    deleting = intent.get('action') == 'delete'
    if item['status'] != 'approved' or item['artifact'] != ('source' if deleting else 'poster.jpg'):
        raise Invalid('Current revision is not an approved JPEG')
    destination = destination_for(item)
    if intent.get('proposed') or deleting:
        from .guided import DEFINITION_REQUIRED, deletion_dependency
        dependency = DEFINITION_REQUIRED if intent.get('proposed') else deletion_dependency(destination)
        if dependency:
            raise Invalid(dependency)
    approval = next((row for row in reversed(store.history(item['id']))
                     if row['revision'] == item['revision'] and row['decision'] == 'approved'), None)
    if (not approval or approval['binding'] != item['binding']
            or approval['actor'] == item['owner']):
        raise Invalid('Exact Maintainer approval is unavailable')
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
    if deleting:
        if not previous or size != previous['size'] or item['artifact_hash'] != previous['sha256']:
            raise Invalid('The approved deletion target no longer matches its exact JPEG')
        member['action'] = 'delete'
    return member


def destinations(github, paths):
    wanted = {PurePosixPath(path).parts[0] for path in paths}
    head, tree = github.head(BRANCH)
    root = github.tree(tree)
    if root.get('truncated') is not False:
        raise GitHubError('Incomplete default branch inventory')
    occupied = {}
    for folder in wanted:
        entries = [entry for entry in root['tree'] if path_key(entry['path']) == path_key(folder)]
        if not entries:
            continue
        if len(entries) != 1 or entries[0]['path'] != folder or entries[0]['mode'] != '040000':
            occupied.update((collision_key(path),None) for path in paths if path.startswith(folder + '/'))
            continue
        subtree = github.tree(entries[0]['sha'])
        if subtree.get('truncated') is not False:
            raise GitHubError('Incomplete destination inventory')
        for entry in subtree['tree']:
            path = f"{folder}/{entry['path']}"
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


def preview(store, actor, selected=None, *, client=None):
    if actor['role'] != 'maintainer':
        raise Invalid('Only a Maintainer can plan publication')
    max_files, max_bytes = limits()
    rows = {item['id']: item for item in store.list(actor, kind='default') if item['status'] == 'approved'}
    if selected is not None and (not selected or len(selected) != len(set(selected)) or set(selected) - rows.keys()):
        raise Invalid('Select current approved revisions and retry')
    from .caption_policy import validate_caption
    from .guided import validate_filename_choice
    excluded, members = [], []
    for identity in sorted(rows if selected is None else selected):
        try:
            item = store.inspect(identity)
            member = approved_member(store, item)
            validate_filename_choice(item['request'])
            validate_caption(item['request'])
        except Invalid as error:
            excluded.append(dict(id=identity, reason=str(error)))
            continue
        members.append(member)
    if members:
        try:
            paths = [member['destination'] for member in members]
            if client is not None:
                head, occupied = destinations(client, paths)
            else:
                with requests.Session() as session:
                    head, occupied = destinations(ReadOnlyGitHub(session=session, max_bytes=4 * 1024**2), paths)
        except (GitHubError, BulkError, KeyError, TypeError, ValueError):
            raise Invalid('Cannot verify the current Default-Images destination. Try again later.') from None
    else:
        head, occupied = None, {}

    counts = Counter(collision_key(member['destination']) for member in members)
    eligible = []
    for member in members:
        key = collision_key(member['destination'])
        if counts[key] > 1:
            reason = 'More than one approved revision targets this path'
        elif not matches_destination(member, occupied):
            reason = ('Approved deletion target changed' if member.get('action') == 'delete' else
                      'Approved replacement preimage changed' if member['previous'] else
                      'Destination already exists or collides with an existing path')
        elif (member.get('action') != 'delete' and member['previous']
              and member['previous']['sha256'] == member['sha256']):
            reason = 'Current artwork already matches the approved JPEG'
        elif not 0 < member['size'] <= min(max_bytes, MAX_ARTIFACT_BYTES):
            reason = 'Approved JPEG exceeds the configured batch byte limit'
        else:
            eligible.append(member)
            continue
        excluded.append(dict(id=member['id'], destination=member['destination'], reason=reason))

    manifest = sealed(dict(kind='approved-library-publication-manifest',
                           baseline=dict(repository=REPOSITORY, branch=BRANCH, head=head),
                           members=eligible))
    plan = batch_plan(manifest, max_files=max_files, max_bytes=max_bytes)
    return dict(plan=plan, excluded=excluded)
