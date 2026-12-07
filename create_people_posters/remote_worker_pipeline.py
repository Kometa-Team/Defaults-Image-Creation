"""Thin offline adapter around the existing CPU People processing functions."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import shutil
import sys
import time
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parent
sys.path[:0] = [str(ROOT.parent), str(ROOT)]
CONTRACT = "source-only-1000x1500-v1"
PINS = ROOT / "remote_worker_models.json"


class ProcessingError(RuntimeError):
    def __init__(self, operation, returncode):
        self.outcome = "oom" if returncode in {-9, 137} else "invalid_output"
        super().__init__("CPU processing stage failed: " + operation)


class CandidateRejected(ValueError):
    def __init__(self, reason, qa, details=None):
        self.reason, self.qa, self.details = reason, qa, details or {}
        super().__init__("No source passed the required edge checks")


def sha256(path):
    with Path(path).open("rb") as handle:
        return hashlib.file_digest(handle, "sha256").hexdigest()


def verify_cache(cache):
    from people_workspaces import reject_links

    cache = Path(cache).absolute()
    reject_links(cache)
    pins = json.loads(PINS.read_text(encoding="utf-8-sig"))
    for relative, expected in pins["files"].items():
        path = cache / relative
        reject_links(path)
        if not path.is_file() or sha256(path) != expected:
            raise ValueError("Pinned model/vendor cache identity mismatch: " + relative)
    vendor = cache / "vendor" / "DDColor"
    actual = {path.relative_to(cache).as_posix() for path in vendor.rglob("*.py")}
    expected = {path for path in pins["files"] if path.startswith("vendor/")}
    if actual != expected:
        raise ValueError("Unexpected executable vendor source")
    for path in vendor.rglob("*"):
        reject_links(path)
        if path.suffix.lower() in {".so", ".pyd", ".dll", ".pth", ".zip", ".whl"}:
            raise ValueError("Unexpected vendor executable module")
    return pins


def stage_environment(work, cache):
    # Explicit allowlist: publication, Discord and worker credentials never enter
    # model interpreters, and no private dotenv file is read from the checkout.
    env = {key: os.environ[key] for key in ("PATH", "SYSTEMROOT", "WINDIR", "COMSPEC") if key in os.environ}
    home = work / "home"
    home.mkdir(exist_ok=True)
    env.update(
        HOME=str(home),
        USERPROFILE=str(home),
        TEMP=str(work),
        TMP=str(work),
        TMPDIR=str(work),
        PYTHONDONTWRITEBYTECODE="1",
        PEOPLE_CONFIG_DIR=str(work / "runtime"),
        PEOPLE_OUTPUT_CONTRACT=CONTRACT,
        HF_HUB_OFFLINE="1",
        HF_HOME=str(work / "hf"),
        TORCH_HOME=str(work / "torch"),
        NUMBA_CACHE_DIR=str(work / "numba"),
        COLORIZE_DDCOLOR_VENDOR_DIR=str(cache / "vendor" / "DDColor"),
        COLORIZE_VENDOR_DIR=str(cache / "vendor"),
        COLORIZE_DDCOLOR_MODELS_DIR=str(cache / "ddcolor"),
        COLORIZE_OUTPUT_COLOR=str(work / "unused-color"),
        COLORIZE_INPUT_OTHER=str(work / "unused-input"),
        COLORIZE_DEVICE="cpu",
        REMOVE_BG_DEVICE="cpu",
        REMBG_HOME=str(cache / "rembg"),
        U2NET_HOME=str(cache / "rembg"),
        OMP_NUM_THREADS="2",
        MKL_NUM_THREADS="2",
        OPENBLAS_NUM_THREADS="2",
        NUMEXPR_NUM_THREADS="2",
    )
    return env


def run_pipeline(sources, work, cache, *, cancel_event=None, quality_evidence=False, allow_head_chop=False):
    from create_people_posters.people_process import run_process
    from create_people_posters.people_workspaces import reject_links

    work, cache = Path(work).absolute(), Path(cache).absolute()
    reject_links(work)
    if work == cache or work in cache.parents or cache in work.parents:
        raise ValueError("Scratch and model cache must be separate")
    work.mkdir(parents=True, exist_ok=False)
    pins = verify_cache(cache)
    history = []
    if not 1 <= len(sources) <= 3 or len({sha256(path) for path in sources}) != len(sources):
        raise ValueError("Require distinct bounded owner-selected sources")
    for index, source in enumerate(sources):
        reject_links(Path(source))
        candidate = work / f"candidate-{index}"
        candidate.mkdir()
        env = stage_environment(candidate, cache)
        stages = []
        for operation in ("normalize", "ddcolor", "rembg", "render"):
            if cancel_event is not None and cancel_event.is_set():
                raise InterruptedError("Processing lease was fenced")
            started = time.monotonic()
            result = run_process(
                [
                    sys.executable,
                    "-I",
                    "-B",
                    "-X",
                    f"pycache_prefix={candidate / 'bytecode'}",
                    str(ROOT / "remote_worker_pipeline.py"),
                    "--stage",
                    operation,
                    "--input",
                    str(Path(source).absolute()),
                    "--work",
                    str(candidate),
                    "--cache",
                    str(cache),
                    *(["--quality-evidence"] if quality_evidence else []),
                ],
                env=env,
                cwd=work,
                timeout=900,
                cancel_event=cancel_event,
            )
            if result.returncode:
                raise ProcessingError(operation, result.returncode)
            record = json.loads((candidate / f"{operation}.json").read_text(encoding="utf8"))
            if quality_evidence and record.get("quality_failure"):
                reason = record["quality_failure"]
                qa = dict.fromkeys(("head_chop", "color", "alpha", "face_crop"), "unavailable")
                qa["color" if reason == "noncolor" else "alpha"] = "failed"
                if reason == "invalid_alpha":
                    qa["color"] = "passed"
                raise CandidateRejected(reason, qa)
            stages.append({"operation": operation, "seconds": time.monotonic() - started, **record})
        final = stages[-1]
        history.append({"source_sha256": sha256(source), "stages": stages, "edge_issues": final["edge_issues"]})
        if not final["edge_issues"] or (quality_evidence and allow_head_chop and set(final["edge_issues"]) <= {"top"}):
            for kind, extension in (("original", "jpg"), ("transparent", "png")):
                shutil.copyfile(candidate / f"{kind}.{extension}", work / f"{kind}.{extension}")
            return {
                "contract": CONTRACT,
                "models": {
                    "ddcolor": pins["files"]["ddcolor/pytorch_model.bin"],
                    "birefnet-portrait": pins["files"]["rembg/models/birefnet-portrait/birefnet-portrait.onnx"],
                },
                "processing_source": pins["processing_source"],
                "adapter_sha256": sha256(Path(__file__)),
                "model_manifest_sha256": sha256(PINS),
                "selected_input_sha256": sha256(source),
                "recovery": history,
                "recovery_exhausted": bool(final["edge_issues"]),
                "face_check_available": final["face_check_available"],
                "face_issues": final["face_issues"],
                "edge_issues": final["edge_issues"],
            }
    raise CandidateRejected("head_chop", {"head_chop": "failed", "color": "passed", "alpha": "passed",
                                         "face_crop": "unavailable" if not final["face_check_available"] else
                                         ("failed" if final["face_issues"] else "passed")}, final)


def offline_stage(args):
    # Pin before importing executable model/vendor code. The interpreter has a
    # fresh, isolated bytecode path, so stale vendor pyc files cannot be imported.
    def offline(event, values):
        if event in {"socket.connect", "socket.getaddrinfo", "socket.bind"}:
            raise RuntimeError("Model processing is offline")

    sys.addaudithook(offline)
    from people_workspaces import reject_links
    from PIL import Image

    work, source, cache = args.work.absolute(), args.input.absolute(), args.cache.absolute()
    for path in (work, source, cache):
        reject_links(path)
    record = {}
    if args.stage == "normalize":
        from recover_edge_chops import noncolor_summary, normalize_to_download

        normalize_to_download(source, work / "normalized.jpg")
        record["needs_colorization"] = bool(noncolor_summary(source))
    elif args.stage == "ddcolor":
        from colorize_noncolor_ddcolor import DDColorBatchColorizer, valid_output
        from recover_edge_chops import noncolor_summary

        needed = json.loads((work / "normalize.json").read_text())["needs_colorization"]
        if needed:
            colorizer = DDColorBatchColorizer(str(cache / "ddcolor"), "cpu", 512)
            colorizer.colorize(work / "normalized.jpg", work / "colorized.jpg", 95)
        else:
            shutil.copyfile(work / "normalized.jpg", work / "colorized.jpg")
        if not valid_output(work / "colorized.jpg", (1000, 1500)) or noncolor_summary(work / "colorized.jpg"):
            if not args.quality_evidence:
                raise ValueError("Existing color validation rejected the original")
            record["quality_failure"] = "noncolor"
        record["colorization_skipped"] = not needed
    elif args.stage == "rembg":
        from recover_edge_chops import local_candidate
        from remove_bg_birefnet import LocalRemover, Settings, validate_output

        remover = LocalRemover(Settings(home=cache / "rembg", device="cpu"))
        try:
            try:
                local_candidate(
                    SimpleNamespace(local_work_root=work, local_remover=remover),
                    work / "colorized.jpg",
                    work / "cutout.png",
                )
                record["validation"] = validate_output(work / "cutout.png", (1000, 1500))
                record["model_sha256"] = remover.model_sha256
            except RuntimeError as error:
                cause = error.__cause__
                failure = getattr(cause, "_people_failure", None)
                if not (args.quality_evidence and isinstance(cause, ValueError)
                        and getattr(failure, "record", {}).get("operation") == "output_validation"):
                    raise
                record["quality_failure"] = "invalid_alpha"
        finally:
            remover.close()
    else:
        from create_people_poster import output_path, render_batch
        from edge_chop import detect_edge_chops
        from face_crop import detect_face_crop_issues
        from recover_edge_chops import noncolor_summary
        from remove_bg_birefnet import validate_output

        config = work / "render"
        for directory in ("Downloads", "original"):
            (config / "people_dirs" / directory).mkdir(parents=True)
        # This constant is an internal source-only filename, never a person ID
        # inference or a destination filename derived from the person's name.
        name = "Remote Source"
        shutil.copyfile(work / "cutout.png", config / "people_dirs" / "Downloads" / f"{name}.png")
        shutil.copyfile(work / "colorized.jpg", config / "people_dirs" / "original" / f"{name}.jpg")
        rendered = render_batch(config, [name])
        if rendered["failed"]:
            raise ValueError("Existing source-only renderer rejected the pair")
        for kind, extension in (("original", ".jpg"), ("transparent", ".png")):
            shutil.copyfile(output_path(config / "people_dirs", kind, name, extension), work / (kind + extension))
        try:
            validate_output(work / "transparent.png", (1000, 1500))
        except ValueError:
            if not args.quality_evidence:
                raise
            (work / "render.json").write_text(json.dumps({"quality_failure": "invalid_alpha"}), encoding="utf8")
            return
        with Image.open(work / "original.jpg") as image:
            if image.format != "JPEG" or image.mode != "RGB" or image.size != (1000, 1500):
                raise ValueError("Invalid original output")
        if args.quality_evidence and noncolor_summary(work / "original.jpg"):
            (work / "render.json").write_text(json.dumps({"quality_failure": "noncolor"}), encoding="utf8")
            return
        raw_edge = detect_edge_chops(work / "cutout.png")
        edge = detect_edge_chops(work / "transparent.png")
        if raw_edge.error or edge.error:
            raise ValueError("Existing edge validation failed")
        face = detect_face_crop_issues(work / "transparent.png")
        record.update(
            edge_issues=list(dict.fromkeys([*raw_edge.issues, *edge.issues])),
            face_issues=list(face.issues), face_check_available=not bool(face.error)
        )
    (work / f"{args.stage}.json").write_text(json.dumps(record), encoding="utf8")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--stage", choices=("normalize", "ddcolor", "rembg", "render"))
    parser.add_argument("--input", type=Path)
    parser.add_argument("--work", type=Path)
    parser.add_argument("--cache", type=Path, required=True)
    parser.add_argument("--check-models", action="store_true")
    parser.add_argument("--quality-evidence", action="store_true")
    args = parser.parse_args()
    if args.check_models:
        verify_cache(args.cache)
        print("Pinned model and vendor identities verified")
    elif args.stage and args.input and args.work:
        offline_stage(args)
    else:
        parser.error("Provide an explicit stage/input/work or --check-models")


if __name__ == "__main__":
    from create_people_posters.people_process import guard_cli

    guard_cli()
    main()
