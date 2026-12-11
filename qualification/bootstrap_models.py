"""Download only the worker's pinned cache, before processing, under an external lock."""
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import re
import stat
import sys
import tempfile
import urllib.parse
import urllib.request

MANIFEST_SHA256 = "5eab8e553405aba5f06d48443bb0da24cba143da563b334866d8490553299ae9"
DDCOLOR_REVISION = "2adb63f2656ac41cbdf7b894cddd94121a3faf13"
HF_REVISION = "060f67494e31883a4b13cb27f889f3154847ada4"
HF_BASE = f"https://huggingface.co/piddnad/ddcolor_modelscope/resolve/{HF_REVISION}/"
GITHUB_BASE = f"https://raw.githubusercontent.com/piddnad/DDColor/{DDCOLOR_REVISION}/"
BIREFNET = "https://github.com/danielgatis/rembg/releases/download/v0.0.0/BiRefNet-portrait-epoch_150.onnx"
MAX_WEIGHT = 2_500_000_000
MAX_ASSET = 5_000_000


class BootstrapError(Exception):
    pass


def source_for(relative):
    if ".." in PurePosixPath(relative).parts or relative.startswith("/") or "\\" in relative:
        raise BootstrapError("Unsafe manifest path")
    if relative == "ddcolor/pytorch_model.bin":
        return HF_BASE + "pytorch_model.bin", MAX_WEIGHT
    if relative == "ddcolor/config.json":
        return HF_BASE + "config.json", MAX_ASSET
    if relative == "rembg/models/birefnet-portrait/birefnet-portrait.onnx":
        return BIREFNET, MAX_WEIGHT
    prefix = "vendor/DDColor/"
    if relative.startswith(prefix) and re.fullmatch(r"[A-Za-z0-9_./-]+\.py", relative[len(prefix):]):
        return GITHUB_BASE + relative[len(prefix):], MAX_ASSET
    raise BootstrapError("Unexpected manifest path")


def safe_path(root, relative, *, directory=False):
    parts = PurePosixPath(relative).parts
    if not parts or any(part in {".", ".."} for part in parts) or PurePosixPath(relative).is_absolute() or "\\" in relative:
        raise BootstrapError("Unsafe cache path")
    current = root
    for index, part in enumerate(parts):
        current = current / part
        last = index == len(parts) - 1
        try:
            mode = current.lstat().st_mode
        except FileNotFoundError:
            if not last or directory:
                current.mkdir(mode=0o755)
            continue
        if stat.S_ISLNK(mode):
            raise BootstrapError("Symlinks are not allowed in the model cache")
        if (not last or directory) and not stat.S_ISDIR(mode):
            raise BootstrapError("Invalid cache directory")
        if last and not directory and not stat.S_ISREG(mode):
            raise BootstrapError("Invalid cache file")
    return current


def digest(path):
    value = hashlib.sha256()
    with path.open("rb") as source:
        for chunk in iter(lambda: source.read(1024 * 1024), b""):
            value.update(chunk)
    return value.hexdigest()


class HTTPSRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        if urllib.parse.urlsplit(newurl).scheme != "https":
            raise BootstrapError("Refusing non-HTTPS redirect")
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def download(url, out, max_bytes):
    if urllib.parse.urlsplit(url).scheme != "https":
        raise BootstrapError("Refusing non-HTTPS source")
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), HTTPSRedirect())
    request = urllib.request.Request(url, headers={"User-Agent": "people-worker-qualification/1"})
    count = 0
    with opener.open(request, timeout=90) as response:
        while True:
            chunk = response.read(1024 * 1024)
            if not chunk:
                break
            count += len(chunk)
            if count > max_bytes:
                raise BootstrapError("Source exceeds size limit")
            out.write(chunk)


def bootstrap(root, files, fetch=download):
    root = Path(root)
    if root.is_symlink() or not root.is_dir():
        raise BootstrapError("Model root must be a real directory")
    for parent, dirs, names in os.walk(root, followlinks=False):
        for name in (*dirs, *names):
            if (Path(parent) / name).is_symlink():
                raise BootstrapError("Symlinks are not allowed in the model cache")
    # Check every manifest entry and existing file before any network request.
    for relative, expected in files.items():
        source_for(relative)
        if not re.fullmatch(r"[0-9a-f]{64}", expected):
            raise BootstrapError("Invalid manifest hash")
        target = safe_path(root, relative)
        if target.exists() and digest(target) != expected:
            raise BootstrapError("Existing cache file has an incorrect hash: " + relative)
    staging = safe_path(root, ".bootstrap-staging", directory=True)
    for stale in staging.iterdir():
        info = stale.lstat()
        if not stale.name.startswith("download-") or not stat.S_ISREG(info.st_mode):
            raise BootstrapError("Unexpected staging entry")
        stale.unlink()
    for relative, expected in files.items():
        target = safe_path(root, relative)
        if target.exists():
            if digest(target) != expected:
                raise BootstrapError("Existing cache file has an incorrect hash: " + relative)
            print("Verified existing " + relative, flush=True)
            continue
        url, limit = source_for(relative)
        fd, temp_name = tempfile.mkstemp(prefix="download-", dir=staging)
        temp = Path(temp_name)
        try:
            print("Downloading " + relative, flush=True)
            with os.fdopen(fd, "wb") as output:
                fetch(url, output, limit)
                output.flush()
                os.fsync(output.fileno())
            if digest(temp) != expected:
                raise BootstrapError("Downloaded file has an incorrect hash: " + relative)
            # The wrapper holds an exclusive lock on the model root; the worker
            # holds its shared lock for its entire lifetime.
            if target.exists() or target.is_symlink():
                raise BootstrapError("Cache changed during download")
            os.replace(temp, target)
        finally:
            temp.unlink(missing_ok=True)
    print("All pinned model and vendor files verified.", flush=True)


def main():
    manifest = Path("/opt/kometa/create_people_posters/remote_worker_models.json").read_bytes()
    if hashlib.sha256(manifest.replace(b"\r\n", b"\n")).hexdigest() != MANIFEST_SHA256:
        raise BootstrapError("Worker manifest does not match the pinned commit")
    files = json.loads(manifest.decode("utf-8-sig"))["files"]
    bootstrap("/models", files)
    sys.path.insert(0, "/opt/kometa")
    from create_people_posters.remote_worker_pipeline import verify_cache
    verify_cache("/models")


if __name__ == "__main__":
    try:
        main()
    except Exception as exc:
        # Network exceptions can include signed CDN URLs. Never print them.
        message = str(exc) if isinstance(exc, BootstrapError) else type(exc).__name__
        print("Model setup failed: " + message, file=sys.stderr)
        raise SystemExit(1) from None
