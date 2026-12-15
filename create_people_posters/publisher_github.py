"""GitHub repository reads, additive writes, and verification for People artwork."""

import base64
import hashlib
import re
import unicodedata
from dataclasses import dataclass
from functools import lru_cache
from pathlib import PurePosixPath
from urllib.parse import quote

from publisher_http import MAX_IMAGE_BYTES, PublisherError

REPOS = {
    "original": "Kometa-Team/People-Images-1500",
    "transparent": "Kometa-Team/People-Images-transparent-1500",
}
GIT = re.compile(r"[0-9a-f]{40}\Z")
MERGE_TIME = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z")
IMAGE_SUFFIXES = {".jpg", ".jpeg", ".png", ".webp", ".bmp", ".tif", ".tiff"}


def matches(pattern, value):
    return isinstance(value, str) and pattern.fullmatch(value) is not None


def git_blob(data):
    return hashlib.sha1(
        b"blob " + str(len(data)).encode("ascii") + b"\0" + data
    ).hexdigest()


def name_key(name):
    decomposed = unicodedata.normalize("NFKD", name).casefold()
    return " ".join(
        "".join(c for c in decomposed if not unicodedata.combining(c)).split()
    )


def github_path(repo, suffix):
    if repo not in REPOS.values():
        raise PublisherError("repository_not_authorized")
    return "/repos/" + repo + suffix


def get(gh, repo, suffix):
    return gh.request("GET", github_path(repo, suffix))


@dataclass(frozen=True)
class Snapshot:
    repo: str
    commit: str
    tree: str

    def check(self, gh):
        if ref_commit(gh, self.repo, "main") != self.commit:
            raise PublisherError("default_branch_changed", defer=True)


def ref_commit(gh, repo, branch):
    ref = get(gh, repo, "/git/ref/heads/" + quote(branch, safe="/"))
    obj = ref["object"]
    if (
        ref["ref"] != "refs/heads/" + branch
        or obj["type"] != "commit"
        or not matches(GIT, obj["sha"])
    ):
        raise PublisherError("invalid_branch_ref")
    return obj["sha"]


def find_branch_head(gh, repo, branch):
    try:
        return ref_commit(gh, repo, branch)
    except PublisherError as error:
        if error.status != 404:
            raise
        return None


def create_branch(gh, repo, branch, head, write):
    try:
        write("/git/refs", {"ref": "refs/heads/" + branch, "sha": head})
    except PublisherError as error:
        if error.defer or error.status not in (409, 422):
            raise
        observed = find_branch_head(gh, repo, branch)
        if observed is None:
            # An absent ref cannot explain a rejected create. Preserve its diagnosis.
            raise
        return observed
    return ref_commit(gh, repo, branch)


def commit_tree(gh, repo, commit):
    obj = get(gh, repo, "/git/commits/" + commit)
    tree = obj["tree"]["sha"]
    if obj["sha"] != commit or not matches(GIT, tree):
        raise PublisherError("invalid_commit_tree")
    return tree


def snapshot(gh, repo):
    meta = get(gh, repo, "")
    if (
        meta["full_name"] != repo
        or meta["default_branch"] != "main"
        or meta.get("archived")
        or meta.get("disabled")
    ):
        raise PublisherError("repository_identity_changed")
    commit = ref_commit(gh, repo, "main")
    return Snapshot(repo, commit, commit_tree(gh, repo, commit))


def tree_entries(gh, repo, sha):
    body = get(gh, repo, "/git/trees/" + sha)
    if (
        body["sha"] != sha
        or body["truncated"] is not False
        or not isinstance(body["tree"], list)
    ):
        raise PublisherError("incomplete_inventory")
    names = set()
    for entry in body["tree"]:
        name = entry["path"]
        if (
            not isinstance(name, str)
            or name in {"", ".", ".."}
            or "/" in name
            or "\\" in name
            or name in names
            or not matches(GIT, entry["sha"])
            or (entry["type"], entry["mode"])
            not in {
                ("tree", "040000"),
                ("blob", "100644"),
                ("blob", "100755"),
                ("blob", "120000"),
                ("commit", "160000"),
            }
        ):
            raise PublisherError("invalid_inventory")
        names.add(name)
    return body["tree"]


@lru_cache(maxsize=2)
def inventory(gh, repo, tree):
    """Collect a complete snapshot using non-recursive, immutable Git trees."""
    pending, entries, visited = [(tree, "")], {}, 0
    while pending:
        sha, prefix = pending.pop()
        visited += 1
        if visited > 10000:
            raise PublisherError("inventory_limit")
        for entry in tree_entries(gh, repo, sha):
            path = prefix + entry["path"]
            entries[path] = (entry["mode"], entry["sha"])
            if len(entries) > 500000:
                raise PublisherError("inventory_limit")
            if entry["type"] == "tree":
                pending.append((entry["sha"], path + "/"))
    return entries


def check_destination(entries, path, *, present=False):
    """Check basename collisions and path aliases, including ancestor paths."""
    name = name_key(PurePosixPath(path).stem)
    parts = path.split("/")
    parents = {"/".join(parts[:index]) for index in range(1, len(parts))}
    path_keys = {
        unicodedata.normalize("NFC", item).casefold() for item in parents | {path}
    }
    for candidate, (mode, _) in entries.items():
        if (candidate in parents and mode == "040000") or (
            present and candidate == path
        ):
            continue
        if unicodedata.normalize("NFC", candidate).casefold() in path_keys or (
            PurePosixPath(candidate).suffix.casefold() in IMAGE_SUFFIXES
            and name_key(PurePosixPath(candidate).stem) == name
        ):
            raise PublisherError("canonical_name_collision")


def read_blob(gh, repo, sha):
    blob = get(gh, repo, "/git/blobs/" + sha)
    if (
        blob["sha"] != sha
        or blob["encoding"] != "base64"
        or type(blob["size"]) is not int
        or not 0 < blob["size"] <= MAX_IMAGE_BYTES
        or not isinstance(blob["content"], str)
        or len(blob["content"]) > MAX_IMAGE_BYTES * 2
    ):
        raise PublisherError("invalid_github_blob")
    try:
        data = base64.b64decode(blob["content"].replace("\n", ""), validate=True)
    except ValueError:
        raise PublisherError("invalid_github_blob") from None
    if len(data) != blob["size"] or git_blob(data) != sha:
        raise PublisherError("invalid_github_blob")
    return data


def receipt(
    repo,
    path,
    pr,
    state,
    *,
    merge_commit=None,
    merged_at=None,
    default_commit=None,
    sha256=None,
):
    return {
        "repository": repo,
        "path": path,
        "pr": pr,
        "state": state,
        "merge_commit": merge_commit,
        "merged_at": merged_at,
        "default_branch": "main" if state == "merged_verified" else None,
        "default_commit": default_commit,
        "sha256": sha256,
    }


def find_pr(gh, repo, branch):
    query = (
        "/pulls?state=all&head="
        + quote("Kometa-Team:" + branch, safe="")
        + "&per_page=100"
    )
    pulls = get(gh, repo, query)
    if not isinstance(pulls, list) or len(pulls) > 1:
        raise PublisherError("ambiguous_pull_request")
    if not pulls:
        return None
    number = pulls[0]["number"]
    if type(number) is not int or number < 1:
        raise PublisherError("invalid_pull_request")
    return get(gh, repo, "/pulls/" + str(number))


def verify_pr(pr, repo, branch, number=None):
    if (
        not isinstance(pr, dict)
        or type(pr.get("number")) is not int
        or pr["number"] < 1
        or (number is not None and pr["number"] != number)
    ):
        raise PublisherError("invalid_pull_request")
    head, base = pr["head"], pr["base"]
    if (
        not matches(GIT, head["sha"])
        or base["ref"] != "main"
        or base["repo"]["full_name"] != repo
        or head["ref"] != branch
        or head["repo"]["full_name"] != repo
    ):
        raise PublisherError("pull_request_identity_changed")


def check_file_set(files, expected, code):
    if (
        not isinstance(files, list)
        or len(files) != len(expected)
        or any(
            not isinstance(item, dict) or item.get("status") != "added"
            for item in files
        )
        or {item.get("filename"): item.get("sha") for item in files} != expected
    ):
        raise PublisherError(code)


def check_file_diff(files, path, sha, code):
    check_file_set(files, {path: sha}, code)


def verify_files_branch(gh, current, branch, head, expected):
    repo = current.repo
    if ref_commit(gh, repo, branch) != head:
        raise PublisherError("publisher_branch_changed", defer=True)
    diff = get(gh, repo, f"/compare/{current.commit}...{head}")
    if (
        diff["total_commits"] != 1
        or len(diff["commits"]) != 1
        or diff["commits"][0]["sha"] != head
    ):
        raise PublisherError("publisher_branch_conflict")
    check_file_set(diff["files"], expected, "publisher_branch_conflict")
    root = commit_tree(gh, repo, head)
    trees = {}

    def entry_at(tree, name):
        if tree not in trees:
            trees[tree] = {item["path"]: item for item in tree_entries(gh, repo, tree)}
        return trees[tree].get(name)

    for path, sha in expected.items():
        tree = root
        *folders, filename = path.split("/")
        for folder in folders:
            entry = entry_at(tree, folder)
            if not entry or entry["type"] != "tree":
                raise PublisherError("publisher_branch_conflict")
            tree = entry["sha"]
        entry = entry_at(tree, filename)
        if not entry or entry["mode"] != "100644" or entry["sha"] != sha:
            raise PublisherError("publisher_branch_conflict")
    if ref_commit(gh, repo, branch) != head:
        raise PublisherError("publisher_branch_changed", defer=True)


def verify_branch(gh, current, branch, head, path, sha):
    verify_files_branch(gh, current, branch, head, {path: sha})


def reconcile_target(gh, current, target, kind, path, publication_id, data):
    repo, old = current.repo, target["receipt"]
    pr = get(gh, repo, "/pulls/" + str(old["pr"]))
    branch = pr["head"]["ref"]
    if not matches(
        re.compile(rf"logscan/{publication_id}/{kind}(?:-r[1-9][0-9]*)?\Z"), branch
    ):
        raise PublisherError("pull_request_identity_changed")
    verify_pr(pr, repo, branch, old["pr"])

    return observe_pr(gh, current, pr, path, data, previous=old)


def observe_pr(gh, current, pr, path, data, *, previous=None):
    repo, number = current.repo, pr["number"]
    branch = pr["head"]["ref"]
    was_verified = previous is not None and previous["state"] == "merged_verified"
    sha = git_blob(data)
    if pr["changed_files"] != 1:
        raise PublisherError("pull_request_content_changed")
    files = get(gh, repo, "/pulls/" + str(number) + "/files?per_page=100")
    check_file_diff(files, path, sha, "pull_request_content_changed")
    if pr["state"] == "open" and pr["merged"] is False and pr["merged_at"] is None:
        if was_verified:
            raise PublisherError("previously_verified_target_changed")
        check_destination(inventory(gh, repo, current.tree), path)
        verify_branch(gh, current, branch, pr["head"]["sha"], path, sha)
        return receipt(repo, path, number, "pr_open")
    if pr["state"] != "closed":
        raise PublisherError("invalid_pull_request_state")
    if pr["merged"] is False and pr["merged_at"] is None:
        if was_verified:
            raise PublisherError("previously_verified_target_changed")
        return receipt(repo, path, number, "pr_closed")
    merge_commit, merged_at = pr["merge_commit_sha"], pr["merged_at"]
    if (
        pr["merged"] is not True
        or not matches(GIT, merge_commit)
        or not matches(MERGE_TIME, merged_at)
    ):
        raise PublisherError("invalid_merge_evidence")
    if was_verified and (merge_commit, merged_at) != (
        previous["merge_commit"],
        previous["merged_at"],
    ):
        raise PublisherError("previously_verified_target_changed")
    if merge_commit != current.commit:
        history = get(gh, repo, f"/compare/{merge_commit}...{current.commit}")
        if (
            history["status"] != "ahead"
            or history["merge_base_commit"]["sha"] != merge_commit
        ):
            raise PublisherError("merge_not_in_default_branch")
    entries = inventory(gh, repo, current.tree)
    check_destination(entries, path, present=True)
    if path not in entries or entries[path][0] != "100644":
        raise PublisherError("published_file_missing")
    digest = hashlib.sha256(read_blob(gh, repo, entries[path][1])).hexdigest()
    if digest != hashlib.sha256(data).hexdigest():
        raise PublisherError("published_file_conflict")
    return receipt(
        repo,
        path,
        number,
        "merged_verified",
        merge_commit=merge_commit,
        merged_at=merged_at,
        default_commit=current.commit,
        sha256=digest,
    )


def inspect_pending(gh, current, publication_id, target, kind, path, data):
    repo = current.repo
    branch = f"logscan/{publication_id}/{kind}"
    old = target["receipt"]
    if old:
        old_pr = get(gh, repo, "/pulls/" + str(old["pr"]))
        old_branch = old_pr["head"]["ref"]
        if not matches(re.compile(rf"{branch}(?:-r[1-9][0-9]*)?\Z"), old_branch):
            raise PublisherError("pull_request_identity_changed")
        verify_pr(old_pr, repo, old_branch, old["pr"])
        if (
            old_pr["state"] != "closed"
            or old_pr["merged"] is not False
            or old_pr["merged_at"] is not None
        ):
            raise PublisherError("closed_pull_request_changed")
        branch += f"-r{old['pr']}"

    pr = find_pr(gh, repo, branch)
    if pr:
        verify_pr(pr, repo, branch)
        return branch, pr["head"]["sha"], observe_pr(gh, current, pr, path, data)

    check_destination(inventory(gh, repo, current.tree), path)
    sha = git_blob(data)
    head = find_branch_head(gh, repo, branch)
    if head:
        verify_branch(gh, current, branch, head, path, sha)
    return branch, head, None


def create_target(gh, check, current, plan, path, data):
    repo = current.repo
    branch, head, existing = plan
    if existing:
        return existing

    def write(suffix, payload):
        check()
        return gh.request("POST", github_path(repo, suffix), payload)

    sha = git_blob(data)
    if not head:
        blob = write(
            "/git/blobs",
            {"content": base64.b64encode(data).decode("ascii"), "encoding": "base64"},
        )
        if blob["sha"] != sha:
            raise PublisherError("github_blob_mismatch")
        new_tree = write(
            "/git/trees",
            {
                "base_tree": current.tree,
                "tree": [{"path": path, "mode": "100644", "type": "blob", "sha": sha}],
            },
        )
        if not matches(GIT, new_tree["sha"]):
            raise PublisherError("invalid_github_tree")
        new_commit = write(
            "/git/commits",
            {
                "message": "Add approved People artwork",
                "tree": new_tree["sha"],
                "parents": [current.commit],
            },
        )
        if not matches(GIT, new_commit["sha"]):
            raise PublisherError("invalid_github_commit")
        head = create_branch(gh, repo, branch, new_commit["sha"], write)
        verify_branch(gh, current, branch, head, path, sha)

    # The draft requires a human review step before a maintainer merges.
    check()
    if ref_commit(gh, repo, branch) != head:
        raise PublisherError("publisher_branch_changed", defer=True)
    try:
        pr = gh.request(
            "POST",
            github_path(repo, "/pulls"),
            {
                "title": "Add approved People artwork",
                "head": branch,
                "base": "main",
                "draft": True,
                "body": "Approved artwork from Logscan. Wait for the PR link to appear in Logscan before marking it ready for review. Review and merge manually.",
            },
        )
    except PublisherError as error:
        if error.status != 422:
            raise
        pr = find_pr(gh, repo, branch)
        if pr is None:
            raise
    verify_pr(pr, repo, branch)
    # The create response can omit fields returned by the individual PR endpoint.
    pr = get(gh, repo, "/pulls/" + str(pr["number"]))
    verify_pr(pr, repo, branch)
    if pr["head"]["sha"] != head:
        raise PublisherError("publisher_branch_changed", defer=True)
    return observe_pr(gh, current, pr, path, data)
