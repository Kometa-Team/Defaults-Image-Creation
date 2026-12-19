"""Preimage checks for approving multiple exact guided revisions together."""

from .artwork import paths as companion_paths
from .catalog_rename import plan as rename_plan
from .era_groups import require_group
from .publication_plan import destination_for, matches_destination
from .storage import Invalid
from .variants import WHITE, validate_pair


def expected_artwork(item):
    """Use the captured, verified Git blob identities for one inventory lookup."""
    request = item['request']
    require_group(request)
    try:
        validate_pair(request, required_pair=True)
    except ValueError as error:
        raise Invalid(str(error)) from error

    checks = []

    def expect(path, previous):
        checks.append(dict(destination=path, previous=previous))

    for variant in (request, request.get(WHITE)):
        if not variant:
            continue
        intent = variant.get('guided', {})
        if 'previous' not in intent:
            raise Invalid('Open the submission to review its exact destination.')
        path = destination_for(dict(item, request=variant))
        expect(path, intent['previous'])
        if dependency := intent.get('dependency'):
            expect(dependency['path'], dependency)
        if rename := intent.get('rename'):
            original = rename['original']
            if rename_plan(original['path'], path) != rename['catalog']:
                raise Invalid('The catalog changed. Create a fresh rename request.')
            expect(original['path'], original)
            for row in rename['companions'].values():
                expect(row['source'], {'blob': row['blob']} if row['blob'] else None)
                expect(row['destination'], None)
        if 'companions' in intent:
            paths = companion_paths(path, logo_stem=intent.get('companion_logo_stem'),
                                    logo_kind=intent.get('logo_kind', 'logo'))
            for asset, companion in paths.items():
                blob = intent['companions'][asset]
                expect(companion, {'blob': blob} if blob else None)

    if group := request.get('era_group'):
        for row in group['targets']:
            expect(row['path'], row['previous'])
    return checks


def verify_artwork(checks, occupied):
    for check in checks:
        if not matches_destination(check, occupied):
            raise Invalid(f"{check['destination']} changed. Create and submit a fresh revision.")
