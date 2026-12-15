"""Exercise host update and backup decisions without touching real containers."""

import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys

import pytest


SCRIPT = Path(__file__).resolve().parents[1] / "poster-studio"


@pytest.fixture
def deployment(tmp_path):
    app = tmp_path / "app"
    config = app / "poster_server"
    config.mkdir(parents=True)
    (app / ".env").write_text("POSTER_PUBLICATION_ENABLED=0\n")
    (config / "compose.yml").write_text("services: {}\n")
    (config / "poster-studio").write_text(SCRIPT.read_text())
    backups = tmp_path / "backups"
    script = tmp_path / "manage"
    source = SCRIPT.read_text()
    for old, new in (
        ("/opt/poster-studio-backups", backups),
        ("/opt/poster-studio", app),
        ("/usr/local/bin/poster-studio", tmp_path / "poster-studio"),
        ("/run/lock/poster-studio.lock", tmp_path / "lock"),
    ):
        source = source.replace(old, str(new))
    script.write_text(source)

    binaries = tmp_path / "bin"
    binaries.mkdir()
    trace = tmp_path / "trace"
    volume = tmp_path / "volume"
    (volume / "posters").mkdir(parents=True)
    db = volume / "posters/submissions.sqlite"
    with sqlite3.connect(db) as connection:
        connection.execute("CREATE TABLE submissions (id INTEGER PRIMARY KEY)")
    (volume / "posters/artifact.jpg").write_bytes(b"existing artifact")
    token = tmp_path / "host-token"
    token.write_bytes(b"fixture publisher token")
    fake = """import json, os, pathlib, sys

args = sys.argv[1:]
with open(os.environ["TRACE"], "a") as log:
    print(json.dumps([pathlib.Path(sys.argv[0]).name, *args]), file=log)
if pathlib.Path(sys.argv[0]).name == "git":
    if "rev-parse" in args:
        print("a" * 40)
    if "show" in args:
        print("services: {}")
    if "switch" in args:
        (pathlib.Path(args[1]) / "checkout-probe").write_text("source")
elif args[0] == "ps":
    if args[-1].endswith("=posters"):
        print("a" * 12)
    elif os.environ["PUBLISHER_STATE"] != "absent":
        print("b" * 12)
elif args[:2] == ["volume", "inspect"]:
    print(os.environ["VOLUME"])
elif args[0] == "inspect":
    if "/run/secrets/poster-github-token" in args[2]:
        print(os.environ["PUBLISHER_TOKEN"])
    elif ".Mounts" in args[2]:
        print("poster-studio_poster-data")
    else:
        print("running" if args[-1] == "a" * 12 else os.environ["PUBLISHER_STATE"])
"""
    for name in ("docker", "git"):
        executable = binaries / name
        executable.write_text(f"#!{sys.executable}\n" + fake)
        executable.chmod(0o755)

    def run(*args, publisher="absent", bad_backup=False, missing_token=False):
        if bad_backup:
            db.unlink()
        env = {
            **os.environ,
            "PATH": f"{binaries}:{os.environ['PATH']}",
            "TRACE": str(trace),
            "PUBLISHER_STATE": publisher,
            "VOLUME": str(volume),
            "PUBLISHER_TOKEN": "" if missing_token else str(token),
        }
        result = subprocess.run(["bash", str(script), *args], env=env, capture_output=True, text=True)
        calls = [json.loads(line) for line in trace.read_text().splitlines()] if trace.exists() else []
        return result, calls

    return run, backups


def test_install_creates_executable_host_command(deployment):
    run, backups = deployment
    result, _ = run("install")
    assert result.returncode == 0, result.stderr
    installed = backups.parent / "poster-studio"
    assert installed.read_bytes() == SCRIPT.read_bytes()
    assert installed.stat().st_mode & 0o777 == 0o755


@pytest.mark.parametrize("publisher", ["absent", "exited", "running"])
def test_update_preserves_publisher_state_and_verifies_backup(deployment, publisher):
    run, backups = deployment
    result, calls = run("update", publisher=publisher)
    assert result.returncode == 0, result.stderr
    [backup] = backups.glob("auto-*")
    assert (backups.parent / "app" / "checkout-probe").stat().st_mode & 0o777 == 0o644
    assert backup.stat().st_mode & 0o777 == 0o700
    assert (backup / ".env").stat().st_mode & 0o777 == 0o600
    token_backup = backup / "publisher-token"
    if publisher == "absent":
        assert not token_backup.exists()
    else:
        assert token_backup.read_bytes() == b"fixture publisher token"
        assert token_backup.stat().st_mode & 0o777 == 0o600
        assert "./publisher-token" in (backup / "SHA256SUMS").read_text()
    web_check = next(i for i, call in enumerate(calls) if "exec" in call)
    publisher_updates = [(i, call) for i, call in enumerate(calls) if "up" in call and call[-1] == "publisher"]
    if publisher == "absent":
        assert publisher_updates == []
    else:
        [(index, update)] = publisher_updates
        assert web_check < index
        assert ("--no-start" in update) == (publisher == "exited")


def test_bad_backup_restarts_old_containers_without_replacement(deployment):
    run, backups = deployment
    result, calls = run("update", publisher="running", bad_backup=True)
    assert result.returncode != 0
    assert "missing the Studio database" in result.stderr
    assert not list(backups.glob("auto-*"))
    assert not any("up" in call for call in calls)
    assert [call[-1] for call in calls if call[:2] == ["docker", "start"]] == ["a" * 12, "b" * 12]


def test_missing_publisher_token_aborts_before_stopping_services(deployment):
    run, backups = deployment
    result, calls = run("update", publisher="running", missing_token=True)
    assert result.returncode != 0
    assert "publisher token bind mount" in result.stderr
    assert not list(backups.glob("auto-*"))
    assert not any(call[:2] == ["docker", "stop"] or "up" in call for call in calls)


def test_verify_rejects_modified_artifact(deployment):
    run, backups = deployment
    result, _ = run("backup")
    assert result.returncode == 0, result.stderr
    [backup] = backups.glob("auto-*")
    result, _ = run("verify", str(backup))
    assert result.returncode == 0, result.stderr
    (backup / "data/posters/artifact.jpg").write_bytes(b"changed")
    result, _ = run("verify", str(backup))
    assert result.returncode != 0
