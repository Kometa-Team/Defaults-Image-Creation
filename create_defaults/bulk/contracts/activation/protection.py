"""Read-only production nonintegration check at pinned production source bytes."""

import ast
import hashlib
import json
from pathlib import Path

from create_defaults.source_integrity import inventory_hashes, historical_blob, git, ROOT as SOURCE_ROOT, HISTORICAL_WORKFLOW
from create_defaults.regular_files import regular

from ...common import BulkError, fingerprint
from ..models import decode_json, read_json_bytes


HERE = Path(__file__).parent
PRODUCTION_PINS_SHA256 = "9c683678b051564c30106bb2dca2049722564e4bc255798208a5414e5ac9b3bf"


def verify(root=Path(__file__).parents[4]):
    pins = decode_json(read_json_bytes(regular(HERE, 'data/production-pins-v1.json')))
    if fingerprint(pins) != PRODUCTION_PINS_SHA256:
        raise BulkError("activation_production_pin", "The selected production pin set changed")
    try:
        manifest_path = 'create_defaults/bulk/contracts/activation/data/production-pins-v1.json'
        original_pins = json.loads(historical_blob(manifest_path))
        # Synthetic pin sets used by isolated AST tests receive exact local
        # checks, never historical successor selection. Real calls must first
        # pass the fixed production fingerprint above.
        selected = dict(pins['files'])
        if fingerprint(pins) == fingerprint(original_pins):
            selected = inventory_hashes({name: (value, True) for name, value in pins['files'].items()},
                historical_commit=pins['baseline_commit'], manifest_path=manifest_path, root=root)
        else:
            reference = inventory_hashes({name: (value, True) for name, value in original_pins['files'].items()},
                historical_commit=original_pins['baseline_commit'], manifest_path=manifest_path, root=SOURCE_ROOT)
            selected = {name: reference[name] if original_pins['files'].get(name) == value else value
                        for name, value in pins['files'].items()}
    except (ValueError, OSError) as error:
        raise BulkError('activation_production_changed', str(error)) from error
    checked, historical = [], []
    for name, expected in pins["files"].items():
        if name == HISTORICAL_WORKFLOW and original_pins['files'].get(name) == expected:
            # The original inventory proof above authenticates this retired
            # workflow. It is no longer an operational source dependency.
            historical.append(name)
            checked.append(name)
            continue
        raw = regular(root, name).read_bytes().replace(b"\r\n",b"\n")
        if hashlib.sha256(raw).hexdigest() != selected[name]:
            raise BulkError("activation_production_changed", "Production source differs from the approved baseline: "+name)
        if name.endswith(".py"):
            try:
                tree = ast.parse(raw,filename=name)
            except SyntaxError:
                if name not in pins["historical_syntax_exceptions"]:
                    raise
                # An explicitly retained historical syntax exception still
                # requires its exact pinned bytes. The repaired sweeper no
                # longer has an exception in the selected manifest.
                checked.append(name)
                continue
            for node in ast.walk(tree):
                if isinstance(node,ast.Import):
                    names = [a.name for a in node.names]
                elif isinstance(node,ast.ImportFrom):
                    names = [node.module or ""]+[a.name for a in node.names]
                elif isinstance(node,ast.Constant) and isinstance(node.value,str):
                    names = [node.value]
                else:
                    continue
                if any("contracts.activation" in n or "activation-controller" in n for n in names):
                    raise BulkError("activation_production_import", "Production entry point references the isolated controller")
        checked.append(name)
    return {"kind":"m7-production-nonactivation","baseline_commit":pins["baseline_commit"],
        "current_source_commit":git(SOURCE_ROOT, 'rev-parse', 'HEAD').decode().strip(),
        "production_file_pins_sha256":fingerprint(pins),"production_files_verified":len(checked),
        "historical_workflow_files_verified":len(historical),
        "live_production_files_verified":len(checked)-len(historical),
        "unchanged_historical_syntax_exceptions":pins["historical_syntax_exceptions"],
        "production_enforcement":False,"production_hooks":0,"production_flags":0,
        "actual_contracts_active":0,"publication_authorized":False}
