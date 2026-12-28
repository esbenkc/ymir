"""Run from a trusted, pinned checkout on the signing operator's Mac. Never execute fetched code."""
import json
import os
import re
import subprocess
import tempfile
from pathlib import Path

REPO = "esbenkc/ymir"
VERIFY = Path(__file__).resolve().with_name("verify.sh")


def run(*args, data=None):
    return subprocess.check_output(args, input=data, text=True, timeout=300).strip()


def git(*args, **kwargs):
    return run("git", *args, **kwargs)


def app(path):
    return path == "pyproject.toml" or (
        path.startswith(("ymir/", "packaging/desktop/"))
        and not path.startswith("ymir/tests/")
        and not path.endswith((".md", ".rst"))
    )


def candidate(base):
    """Return HEAD after validating every app commit since the last tag."""
    commits = git("rev-list", "--reverse", "--first-parent", f"{base}..HEAD").splitlines()
    app_commits = []
    for sha in commits:
        paths = git("diff", "--no-renames", "--name-only", "-z", sha + "^", sha)
        if any(map(app, paths.split("\0"))):
            app_commits.append(sha)
    if not app_commits:
        return None
    for sha in app_commits:
        prs = json.loads(run("gh", "api", f"repos/{REPO}/commits/{sha}/pulls"))
        if not any(p.get("base", {}).get("ref") == "main" and p.get("merged_at")
                   and p.get("merge_commit_sha") == sha for p in prs):
            raise ValueError("unmerged or non-squash app commit on main: " + sha[:8])
    return "HEAD"


def bump(sha, version):
    # Only the tag gets a version commit. main stays under normal PR protection.
    git("read-tree", sha)
    for name, key in (("pyproject.toml", "version"), ("ymir/__init__.py", "__version__")):
        source = subprocess.check_output(["git", "show", sha + ":" + name])
        changed, n = re.subn(rb'(?m)^' + key.encode() + rb' = "\d+\.\d+\.\d+"$',
                             f'{key} = "{version}"'.encode(), source)
        if n != 1 or git("ls-tree", sha, name).split()[0] != "100644":
            raise ValueError(name)
        blob = subprocess.check_output(["git", "hash-object", "-w", "--stdin"], input=changed).decode().strip()
        git("update-index", "--cacheinfo", "100644", blob, name)
    return git("-c", "user.name=Ymir", "-c", "user.email=ymir@users.noreply.github.com",
               "commit-tree", git("write-tree"), "-p", sha, "-m", "v" + version)


def tick(state, dry=False):
    def api(path):
        return json.loads(run("gh", "api", f"repos/{REPO}/" + path))

    latest = api("releases/latest")["tag_name"]
    if not re.fullmatch(r"v\d+\.\d+\.\d+", latest):
        raise ValueError("unexpected latest tag")
    pending = state.get("pending")
    if pending:
        tag, sha = pending
        if latest == tag:
            run("bash", str(VERIFY), tag, "links")
            if not dry:
                del state["pending"]
            return "verified " + tag
        if latest != state["base"]:
            raise ValueError("release order changed")
        runs = api(f"actions/workflows/desktop.yml/runs?event=push&head_sha={sha}")["workflow_runs"]
        matches = [r for r in runs if r["head_branch"] == tag and r["head_sha"] == sha]
        if not matches or matches[0]["conclusion"] not in (None, "success"):
            raise ValueError("missing or failed build")
        if matches[0]["conclusion"] is None or dry:
            return "pending " + tag
        ref = api("git/ref/tags/" + tag)["object"]
        if ref["type"] != "commit" or ref["sha"] != sha:
            raise ValueError("tag changed")
        run("bash", str(VERIFY), tag, "draft")
        run("gh", "release", "edit", tag, "-R", REPO, "--draft=false", "--latest")
        run("bash", str(VERIFY), tag, "links")
        del state["pending"]
        return "verified " + tag

    if tuple(map(int, latest[1:].split("."))) < (0, 1, 2):
        return "blocked until first signed release"
    prefix, patch = latest.rsplit(".", 1)
    tag = prefix + "." + str(int(patch) + 1)
    git("clone", "-q", "--no-checkout", "--branch", "main", "--single-branch",
        f"https://github.com/{REPO}.git", ".")
    git("fetch", "-q", "origin", "refs/tags/" + latest)
    base = git("merge-base", "HEAD", "FETCH_HEAD")
    sha = candidate(base)
    if not sha:
        return "current " + latest
    if dry:
        return "would tag " + tag + " from " + sha[:8]
    commit = bump(sha, tag[1:])
    git("push", "origin", commit + ":refs/tags/" + tag)
    state.update(base=latest, pending=[tag, commit])
    return "building " + tag


def check(state, dry=False):
    old = os.getcwd()
    with tempfile.TemporaryDirectory() as temp:
        try:
            os.chdir(temp)
            return tick(state, dry)
        finally:
            os.chdir(old)
