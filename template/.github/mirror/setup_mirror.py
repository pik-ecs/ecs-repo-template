# /// script
# requires-python = ">=3.11"
# dependencies = []
# ///
"""Set up this project's read-only mirror between GitHub and PIK GitLab.

The primary host and both repository paths are read from mirror.json next to this
script, which Copier renders from the project's answers. Run from anywhere inside the
project after the first commit:

    uv run .github/mirror/setup_mirror.py [--create] [--https]

The primary repository must be public. If it does not exist, the script offers to
create it as a public repository (--create answers yes without asking), adds it as the
'origin' remote, and pushes the current branch and all tags at the end.

Tokens are read from $GITHUB_TOKEN or $GH_TOKEN and from $GITLAB_TOKEN, falling back to
the GitHub CLI (gh) and the GitLab CLI (glab) where those are installed.
"""

import argparse
import contextlib
import functools
import json
import os
import re
import shutil
import subprocess
import sys
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass
from http import HTTPStatus
from pathlib import Path
from typing import NoReturn

GITLAB_DOMAIN = "gitlab.pik-potsdam.de"
USER_AGENT = "ecs-repo-template setup_mirror.py"

GITHUB_AUTH_HELP = """\
No GitHub token found. Either:
  - set GITHUB_TOKEN to a personal access token allowed to create and administer
    repositories in the target organisation, or
  - install the GitHub CLI (https://cli.github.com/) and run `gh auth login`."""

GITLAB_AUTH_HELP = f"""\
No GitLab token found. Either:
  - set GITLAB_TOKEN to a personal access token with the 'api' scope, created at
    https://{GITLAB_DOMAIN}/-/user_settings/personal_access_tokens, or
  - install the GitLab CLI and run `glab auth login --hostname {GITLAB_DOMAIN}`."""

FIND_GITHUB_REPO = """
query($owner: String!, $name: String!) {
  repository(owner: $owner, name: $name) { visibility isEmpty }
}
"""
FIND_GITHUB_OWNER = """
query($login: String!) { repositoryOwner(login: $login) { id } }
"""
CREATE_GITHUB_REPO = """
mutation($input: CreateRepositoryInput!) {
  createRepository(input: $input) { repository { url } }
}
"""


@dataclass(frozen=True)
class Repository:
    """A repository on GitHub or PIK GitLab."""

    host: str
    path: str

    @property
    def domain(self) -> str:
        """Return the host's domain name."""
        return "github.com" if self.host == "github" else GITLAB_DOMAIN

    @property
    def web_url(self) -> str:
        """Return the repository's web address."""
        return f"https://{self.domain}/{self.path}"

    def remote_url(self, *, https: bool) -> str:
        """Return the address git pushes to, over SSH unless https is set."""
        if https:
            return f"{self.web_url}.git"
        return f"git@{self.domain}:{self.path}.git"

    def matches(self, url: str) -> bool:
        """Check whether a git remote address points at this repository."""
        pattern = rf"{re.escape(self.domain)}[:/]{re.escape(self.path)}(?:\.git)?/?$"
        return re.search(pattern, url, re.IGNORECASE) is not None


@dataclass(frozen=True)
class RepositoryState:
    """What the host reports about an existing repository."""

    public: bool
    empty: bool


def fail(message: str) -> NoReturn:
    """Print a fatal error message and exit."""
    print(message)
    sys.exit(1)


def git(*args: str, check: bool = True) -> subprocess.CompletedProcess[str]:
    """Run git and return the completed process."""
    result = subprocess.run(["git", *args], capture_output=True, text=True, check=False)
    if check and result.returncode != 0:
        fail(f"git {' '.join(args)} failed:\n{result.stderr.strip()}")
    return result


def token_from_cli(command: list[str]) -> str | None:
    """Return the token a CLI prints, or None if it is not installed or logged in."""
    if not shutil.which(command[0]):
        return None
    result = subprocess.run(command, capture_output=True, text=True, check=False)
    token = result.stdout.strip()
    return token if result.returncode == 0 and token else None


@functools.cache
def github_token() -> str:
    """Find a GitHub token in the environment or the GitHub CLI."""
    token = (
        os.environ.get("GITHUB_TOKEN")
        or os.environ.get("GH_TOKEN")
        or token_from_cli(["gh", "auth", "token"])
    )
    return token or fail(GITHUB_AUTH_HELP)


@functools.cache
def gitlab_token() -> str:
    """Find a PIK GitLab token in the environment or the GitLab CLI."""
    token = os.environ.get("GITLAB_TOKEN") or token_from_cli(
        ["glab", "config", "get", "token", "--host", GITLAB_DOMAIN]
    )
    return token or fail(GITLAB_AUTH_HELP)


def send(request: urllib.request.Request, host: str) -> dict | list | None:
    """Send an API request; return the decoded JSON, or None for a 404."""
    try:
        with urllib.request.urlopen(request) as response:  # noqa: S310 (https URLs only)
            body = response.read()
    except urllib.error.HTTPError as error:
        if error.code == HTTPStatus.NOT_FOUND:
            return None
        detail = error.reason
        with contextlib.suppress(json.JSONDecodeError, OSError):
            content = json.load(error)
            detail = content.get("message") or content.get("error") or detail
        fail(f"{host} returned HTTP {error.code} for {request.full_url}: {detail}")
    return json.loads(body) if body else {}


def github_graphql(query: str, variables: dict) -> dict:
    """Send one GraphQL query to GitHub and return the 'data' field."""
    request = urllib.request.Request(
        "https://api.github.com/graphql",
        data=json.dumps({"query": query, "variables": variables}).encode(),
        headers={
            "Authorization": f"Bearer {github_token()}",
            "Content-Type": "application/json",
            "User-Agent": USER_AGENT,
        },
    )
    result = send(request, "GitHub")
    if not isinstance(result, dict):
        fail("GitHub returned an unexpected GraphQL response.")
    errors = [e for e in result.get("errors", []) if e.get("type") != "NOT_FOUND"]
    if errors:
        fail(f"GitHub rejected the request: {errors[0]['message']}")
    return result["data"]


def gitlab_api(method: str, endpoint: str, data: dict | None = None) -> dict | None:
    """Call the PIK GitLab REST API; return the decoded JSON, or None for a 404."""
    request = urllib.request.Request(
        f"https://{GITLAB_DOMAIN}/api/v4/{endpoint}",
        data=json.dumps(data).encode() if data is not None else None,
        method=method,
        headers={"PRIVATE-TOKEN": gitlab_token(), "Content-Type": "application/json"},
    )
    result = send(request, "GitLab")
    if result is not None and not isinstance(result, dict):
        fail(f"GitLab returned an unexpected response for {endpoint}.")
    return result


def encoded(path: str) -> str:
    """URL-encode a GitLab path for use as an id in API endpoints."""
    return urllib.parse.quote(path, safe="")


def lookup(repo: Repository) -> RepositoryState | None:
    """Return the state of a repository, or None if it does not exist."""
    if repo.host == "github":
        owner, name = repo.path.split("/", 1)
        found = github_graphql(FIND_GITHUB_REPO, {"owner": owner, "name": name})
        if found["repository"] is None:
            return None
        return RepositoryState(
            public=found["repository"]["visibility"] == "PUBLIC",
            empty=found["repository"]["isEmpty"],
        )
    project = gitlab_api("GET", f"projects/{encoded(repo.path)}")
    if project is None:
        return None
    return RepositoryState(
        public=project["visibility"] == "public", empty=project["empty_repo"]
    )


def create_public(repo: Repository, description: str) -> None:
    """Create an empty public repository."""
    namespace, name = repo.path.rsplit("/", 1)
    if repo.host == "github":
        owner = github_graphql(FIND_GITHUB_OWNER, {"login": namespace})
        if owner["repositoryOwner"] is None:
            fail(f"GitHub has no user or organisation '{namespace}'.")
        repository_input = {
            "name": name,
            "ownerId": owner["repositoryOwner"]["id"],
            "visibility": "PUBLIC",
            "description": description,
        }
        github_graphql(CREATE_GITHUB_REPO, {"input": repository_input})
        return
    group = gitlab_api("GET", f"namespaces/{encoded(namespace)}")
    if group is None:
        fail(f"PIK GitLab has no group or user '{namespace}' your token can see.")
    gitlab_api(
        "POST",
        "projects",
        {
            "name": name,
            "path": name,
            "namespace_id": group["id"],
            "visibility": "public",
            "description": description,
        },
    )


def confirm(question: str, *, assume_yes: bool) -> bool:
    """Ask a yes/no question; a closed input counts as no."""
    if assume_yes:
        return True
    try:
        return input(f"{question} [y/N] ").strip().lower() in {"y", "yes"}
    except EOFError:
        print()
        return False


def origin_url() -> str | None:
    """Return the address of the 'origin' remote, or None if there is none."""
    result = git("remote", "get-url", "origin", check=False)
    return result.stdout.strip() if result.returncode == 0 else None


def check_origin(primary: Repository) -> None:
    """Stop if 'origin' exists and points somewhere other than the primary."""
    url = origin_url()
    if url is not None and not primary.matches(url):
        fail(
            f"The 'origin' remote points at {url}, not at {primary.web_url}. "
            "Change the remote, or change the answer with "
            f"`copier update -d {primary.host}_repo=<owner/name>`."
        )


def ensure_primary(
    primary: Repository, description: str, *, create: bool, https: bool
) -> bool:
    """Check or create the primary and set 'origin'; return whether it needs a push."""
    check_origin(primary)
    state = lookup(primary)
    if state is None:
        if git("rev-parse", "--verify", "HEAD", check=False).returncode != 0:
            fail("The project has no commits yet. Commit first, then run this again.")
        question = (
            f"{primary.web_url} does not exist. Create it as a public repository?"
        )
        if not confirm(question, assume_yes=create):
            fail("Stopped without creating the primary repository.")
        create_public(primary, description)
        print(f"Created {primary.web_url}")
        state = RepositoryState(public=True, empty=True)
    elif not state.public:
        fail(
            f"{primary.web_url} is not public. "
            "Mirroring is limited to public repositories for now."
        )
    else:
        print(f"Primary {primary.web_url} exists and is public.")
    if origin_url() is None:
        git("remote", "add", "origin", primary.remote_url(https=https))
        print(f"Added remote 'origin' -> {primary.remote_url(https=https)}")
    return state.empty


def push_to_origin() -> None:
    """Push the current branch and all tags to 'origin'."""
    branch = git("symbolic-ref", "--quiet", "--short", "HEAD", check=False)
    if branch.returncode != 0:
        fail("HEAD is detached; check out a branch and run this again.")
    git("push", "--set-upstream", "origin", branch.stdout.strip())
    git("push", "origin", "--tags")
    print(f"Pushed {branch.stdout.strip()} and all tags to origin.")


def main() -> int:
    """Check or create the primary repository, then push to it if it is empty."""
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument(
        "--create",
        action="store_true",
        help="create the primary repository without asking if it does not exist",
    )
    parser.add_argument(
        "--https",
        action="store_true",
        help="use an HTTPS address for a new 'origin' remote (default: SSH)",
    )
    args = parser.parse_args()

    config = json.loads((Path(__file__).parent / "mirror.json").read_text())
    clone_host = "gitlab" if config["primary_host"] == "github" else "github"
    primary = Repository(
        config["primary_host"], config[f"{config['primary_host']}_repo"]
    )
    print(f"Primary: {primary.web_url}")
    print(f"Mirror:  {Repository(clone_host, config[f'{clone_host}_repo']).web_url}")

    needs_push = ensure_primary(
        primary, config["description"], create=args.create, https=args.https
    )
    if needs_push:
        push_to_origin()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
