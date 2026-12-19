"""Exercise host update and backup decisions without touching real containers."""

import json
import os
from pathlib import Path
import sqlite3
import shutil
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
    fake = """import json, os, pathlib, signal, sys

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
elif pathlib.Path(sys.argv[0]).name == "cp":
    if os.environ["INTERRUPT_AT"] == "copy" and args[:3] == ["-a", "--", os.environ["VOLUME"] + "/."]:
        os.kill(os.getppid(), signal.SIGHUP)
        sys.exit(0)
    os.execv("/bin/cp", ["/bin/cp", *args])
elif args[0] == "compose" and "up" in args and args[-1] == "posters" and os.environ["INTERRUPT_AT"] == "cutover":
    os.kill(os.getppid(), signal.SIGHUP)
elif args[0] == "compose" and "--images" in args:
    print("poster-studio-runtime:local" if os.environ["SHARED_IMAGE"] == "1" else args[-1] + ":old")
elif args[0] == "ps":
    if args[-1].endswith("=posters"):
        if os.environ["STUDIO_STATE"] != "absent":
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
        print(os.environ["STUDIO_STATE"] if args[-1] == "a" * 12 else os.environ["PUBLISHER_STATE"])
"""
    for name in ("docker", "git", "cp"):
        executable = binaries / name
        executable.write_text(f"#!{sys.executable}\n" + fake)
        executable.chmod(0o755)

    def run(
        *args, publisher="absent", studio="running", bad_backup=False, missing_token=False, shared_image=True, interrupt_at=""
    ):
        if bad_backup:
            db.unlink()
        env = {
            **os.environ,
            "PATH": f"{binaries}:{os.environ['PATH']}",
            "TRACE": str(trace),
            "STUDIO_STATE": studio,
            "SHARED_IMAGE": str(int(shared_image)),
            "INTERRUPT_AT": interrupt_at,
            "PUBLISHER_STATE": publisher,
            "VOLUME": str(volume),
            "PUBLISHER_TOKEN": "" if missing_token else str(token),
        }
        result = subprocess.run(["bash", str(script), *args], env=env, capture_output=True, text=True)
        calls = [json.loads(line) for line in trace.read_text().splitlines()] if trace.exists() else []
        return result, calls

    return run, backups


@pytest.mark.parametrize("argument,code", [("help", 0), ("--help", 0), ("122", 1)])
def test_help_lists_current_commands_without_touching_deployment(deployment, argument, code):
    run, backups = deployment
    result, calls = run(argument)
    assert result.returncode == code
    output = result.stdout if code == 0 else result.stderr
    assert all(f"  {command} " in output for command in ("status", "start", "cleanup", "backup", "verify", "update", "install", "help"))
    assert not calls and not backups.exists()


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
    [build] = [call for call in calls if "build" in call]
    assert build[-2:] == ["build", "posters"]
    assert "Copying Studio data to backup finished in" in result.stdout
    assert "Verifying backup checksums and SQLite finished in" in result.stdout
    assert "Backup directories: 1" in result.stdout
    web_check = next(i for i, call in enumerate(calls) if "exec" in call)
    publisher_updates = [(i, call) for i, call in enumerate(calls) if "up" in call and call[-1] == "publisher"]
    if publisher == "absent":
        assert publisher_updates == []
    else:
        [(index, update)] = publisher_updates
        assert web_check < index
        assert ("--no-start" in update) == (publisher == "exited")


@pytest.mark.parametrize("studio", ["running", "exited"])
def test_start_checks_existing_web_without_updating_or_touching_publisher(deployment, studio):
    run, backups = deployment
    result, calls = run("start", studio=studio, publisher="exited")
    assert result.returncode == 0, result.stderr
    assert "Poster Studio HTTP check passed." in result.stdout
    starts = [call[-1] for call in calls if call[:2] == ["docker", "start"]]
    assert starts == (["a" * 12] if studio == "exited" else [])
    assert all(call[0] == "docker" and not any("publisher" in arg for arg in call) for call in calls)
    assert not any({"build", "up", "stop"}.intersection(call) for call in calls)
    assert not backups.exists()


def test_start_reports_a_missing_web_container(deployment):
    run, _ = deployment
    result, calls = run("start", studio="absent")
    assert result.returncode != 0
    assert "Studio web container is missing" in result.stderr
    assert len(calls) == 1
    assert calls[0][:2] == ["docker", "ps"]


def test_update_builds_distinct_images_for_older_revisions(deployment):
    run, _ = deployment
    result, calls = run("update", publisher="exited", shared_image=False)
    assert result.returncode == 0, result.stderr
    [build] = [call for call in calls if "build" in call]
    assert build[-3:] == ["build", "posters", "publisher"]


@pytest.mark.parametrize("interrupt_at", ["copy", "cutover"])
def test_hangup_recovers_web_and_resumes_publisher_only_before_cutover(deployment, interrupt_at):
    run, backups = deployment
    result, calls = run("update", publisher="running", interrupt_at=interrupt_at)
    assert result.returncode == 129, result.stderr
    assert "Attempting to bring the Studio web container back online" in result.stderr
    starts = [call[-1] for call in calls if call[:2] == ["docker", "start"]]
    assert starts == (["a" * 12, "b" * 12] if interrupt_at == "copy" else ["a" * 12])
    assert not any("up" in call and call[-1] == "publisher" for call in calls)
    assert len(list(backups.glob("auto-*"))) == int(interrupt_at == "cutover")


def test_bad_backup_restarts_old_containers_without_replacement(deployment):
    run, backups = deployment
    result, calls = run("update", publisher="running", bad_backup=True)
    assert result.returncode != 0
    assert "missing the Studio database" in result.stderr
    assert not list(backups.iterdir())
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

def test_status_reports_backup_storage_and_safe_settings(deployment):
    run, backups = deployment
    with (backups.parent / "app/.env").open("a") as document:
        document.write('POSTER_BATCH_MAX_FILES="45" # cap\nPOSTER_BATCH_MAX_BYTES=33554432\n')
        document.write("POSTER_GITHUB_TOKEN_FILE=/private/token\nUNRELATED_SECRET=secret-value\n")
    before, calls = run("status")
    assert before.returncode == 0, before.stderr
    assert "Backup directories: 0" in before.stdout
    assert "Backup filesystem available:" in before.stdout
    assert "Automatic backup retention: 10" in before.stdout
    assert "POSTER_BATCH_MAX_FILES=45 [.env]" in before.stdout
    assert "POSTER_BATCH_MAX_BYTES=33554432 [.env]" in before.stdout
    assert "POSTER_PUBLICATION_ENABLED=0 [.env]" in before.stdout
    assert "POSTER_GITHUB_TOKEN_FILE=configured [.env]" in before.stdout
    assert "/private/token" not in before.stdout and "secret-value" not in before.stdout
    assert not backups.exists() and not calls

    backups.mkdir()
    for name in ("auto-20010101T000000Z-AbCd1234", "manual-backup"):
        directory = backups / name
        directory.mkdir()
        (directory / "artifact").write_bytes(b"x" * 8192)
    after, calls = run("status")
    assert after.returncode == 0, after.stderr
    assert "Backup directories: 2" in after.stdout
    assert "Automatic backup directories: 1" in after.stdout
    assert "Other backup directories: 1" in after.stdout
    expected = subprocess.check_output(["du", "-sh", str(backups)], text=True).split()[0]
    assert f"Total backup storage used: {expected}" in after.stdout
    assert not calls


def test_cleanup_caps_all_48_backup_directories_without_stopping_services(deployment):
    run, backups = deployment
    result, calls = run("backup")
    assert result.returncode == 0, result.stderr
    [verified] = backups.glob("auto-*")
    older = []
    for index in range(42):
        path = backups / f"auto-20010101T0000{index:02d}Z-AbCd1234"
        shutil.copytree(verified, path)
        os.utime(path, (1000000000 + index, 1000000000 + index))
        older.append(path)
    manual = backups / "manual backup"
    shutil.copytree(verified, manual)
    os.utime(manual, (1100000000, 1100000000))
    old_manual = backups / "older manual backup"
    shutil.copytree(verified, old_manual)
    os.utime(old_manual, (900000000, 900000000))
    incomplete = backups / "auto-20000101T000000Z-AbCd1234"
    incomplete.mkdir()
    corrupt = backups / "auto-20000102T000000Z-AbCd1234"
    shutil.copytree(verified, corrupt)
    (corrupt / "data/posters/artifact.jpg").write_bytes(b"modified")
    pending = backups / ".pending-AbCd1234"
    pending.mkdir()
    before, status_calls = run("status")
    assert "Backup directories: 48" in before.stdout
    assert "Cleanup available for 38 excess backup directories" in before.stdout
    assert status_calls == calls

    result, cleanup_calls = run("cleanup")
    assert result.returncode == 0, result.stderr
    assert cleanup_calls == calls
    assert "Automatic backup retention: 10 total directories" in result.stdout
    assert "Backup directories: 10" in result.stdout
    assert set(backups.iterdir()) == {verified, manual, *older[-8:]}
    checked, _ = run("verify", str(manual))
    assert checked.returncode == 0, checked.stderr

    result, _ = run("backup")
    assert result.returncode == 0, result.stderr
    assert len(list(backups.iterdir())) == 10
    assert not older[-8].exists()


def test_cleanup_retains_newest_unverified_copies_when_no_verified_backup_exists(deployment):
    run, backups = deployment
    backups.mkdir()
    for index in range(14):
        directory = backups / f"manual-{index:02d}"
        directory.mkdir()
        os.utime(directory, (1000000000 + index, 1000000000 + index))
    result, calls = run("cleanup")
    assert result.returncode == 0, result.stderr
    assert not calls
    assert {directory.name for directory in backups.iterdir()} == {
        f"manual-{index:02d}" for index in range(4, 14)
    }


def test_insufficient_backup_space_is_detected_before_stopping_services(deployment):
    run, backups = deployment
    df = backups.parent / "bin/df"
    df.write_text("#!/bin/sh\nprintf 'Filesystem 1024-blocks Used Available Capacity Mounted on\\nfixture 100 99 1 99%% /\\n'\n")
    df.chmod(0o755)
    result, calls = run("backup")
    assert result.returncode != 0
    assert "Insufficient free space for a verified backup" in result.stderr
    assert not any(call[:2] == ["docker", "stop"] for call in calls)
