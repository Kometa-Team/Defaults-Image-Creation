"""Load the checked-in category data without any PowerShell/capture dependency."""

from collections import defaultdict
from dataclasses import replace
from pathlib import Path
import json

from .common import BulkError, fingerprint
from .config import CATEGORIES, select_categories
from .definitions import load_definitions
from .retirement import is_retired, read_retirements


CATALOG = Path(__file__).resolve().parent / "catalog"


def load_catalog(categories=(), *, posters=(), include_retired=False):
    retirements = {} if include_retired else read_retirements()
    selected = select_categories(categories)
    identities = None
    retired_children = defaultdict(list)
    if posters or retirements:
        index = json.loads((CATALOG / "index-v1.json").read_text(encoding="utf-8"))
        if index["sha256"] != fingerprint({k: v for k, v in index.items() if k != "sha256"}):
            raise BulkError("corrupt_catalog", "Scoped catalog index hash mismatch")
        for identity, retirement in retirements.items():
            entry = index['posters'].get(identity)
            if entry and entry['definition'] != identity:
                retired_children[entry['definition']].append((identity, retirement['path']))
    if posters:
        identities, needed_categories, visited = set(), set(), set()
        members = {}
        for poster_id, entry in index["posters"].items():
            members.setdefault(entry["definition"], []).append(poster_id)
        def include(identity):
            if identity in visited:
                return
            item = index["posters"].get(identity)
            if item is None:
                raise BulkError("invalid_selection", "Unknown poster identity")
            if identity in retirements or item["definition"] in retirements:
                raise BulkError("retired_poster", "The requested poster or a required dependency has been retired")
            visited.add(identity)
            identities.add(item["definition"])
            needed_categories.add(item["category"])
            # A family selector expands every generated child. Include the
            # dependencies of every member, not only the family metadata row.
            if item["definition"] == identity:
                for member in members.get(identity, ()):
                    if member not in retirements:
                        include(member)
            for dep in item["dependencies"]:
                include(dep)
        for identity in posters:
            include(identity)
        if selected and any(index["posters"][p]["category"] not in selected for p in posters):
            raise BulkError("invalid_selection", "Poster outside selected category")
        selected = tuple(needed_categories)
    if not selected:
        raise BulkError("empty_selection", "Select at least one poster category")
    if "Overlays" in selected and not any(value.casefold() == "all" for value in categories):
        raise BulkError("overlay_not_implemented", "Overlay production is deferred to Package D")
    paths = [CATALOG / (category.lower() + ".yml") for category in CATEGORIES if category in selected and category != "Overlays"]
    definitions = load_definitions(paths, profiles_path=CATALOG / "profiles.yml", identities=identities)
    return tuple(
        replace(item, retired_children=tuple(retired_children[item.id])) if item.id in retired_children else item
        for item in definitions if not is_retired(item.data, retirements)
    )
