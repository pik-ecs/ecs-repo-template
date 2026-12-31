# Mirroring between GitHub and PIK GitLab

We keep public projects on both GitHub and PIK GitLab.
GitHub is easier for people outside PIK to contribute to, but PIK GitLab is run by our own IT colleagues on our own infrastructure.
Putting things on GitHub makes our work more discoverable from the outside world, whereas PIK GitLab may make our work easier to find for our PIK colleagues.

To avoid conflicting versions of software, we designate

- One of the two as the **primary** remote, where all work happens;
- And the other as a **read-only mirror**, which is updated automatically.

The README contains a note explaining which is the primary source, and the repo template helps to ensure that mirroring works automatically, and that nothing can be accidentally pushed to the read-only mirror instead of the primary version.

This currently only works for public projects.

## Choosing the primary

When running copier, the template asks four questions:

- `mirror`: whether to mirror the project at all (default: yes). Answer no for private projects.
- `primary_host`: which host is the primary (default: GitHub).
- `github_repo` and `gitlab_repo`: where the project is on each host.

## Setting up the mirror

The setup script needs access to both hosts.
The easiest way is to install their command line tools, [`gh`](https://cli.github.com/) and [`glab`](https://docs.gitlab.com/cli/), and log in once:

```
gh auth login
glab auth login --hostname gitlab.pik-potsdam.de
```

Alternatively, create a token for [GitHub](https://github.com/settings/tokens/new?scopes=repo,workflow&description=mirror-setup) (scopes `repo` and `workflow`) and for [GitLab](https://gitlab.pik-potsdam.de/-/user_settings/personal_access_tokens?name=mirror-setup&scopes=api) (scope `api`), and set them as the environment variables `GITHUB_TOKEN` and `GITLAB_TOKEN` in the terminal where you run the script.
The [GitHub](https://docs.github.com/en/authentication/keeping-your-account-and-data-secure/managing-your-personal-access-tokens) and [GitLab](https://gitlab.pik-potsdam.de/help/user/profile/personal_access_tokens.md) documentation explain how tokens work.

After your first commit, run

```
uv run .github/mirror/setup_mirror.py
```

The script

1. checks that the primary exists and is public, or offers to create it,
2. creates the mirror, marks it as a mirror, and switches off its issues and wiki,
3. sets up the sync,
4. makes the mirror read-only, and
5. pushes your first commit if the primary is still empty.

If the mirror exists and has commits that are not in the primary, the script stops, because the sync would delete them.

Use `--create` to create the primary without being asked, and `--ssh` if you connect to git over SSH.
Without `--ssh`, the script sets up `origin` with an HTTPS address, so you don't need an SSH key.
If your project already has an `origin` remote, the script keeps it.

The script logs in to git for the first push only.
For your own pushes over HTTPS, run `gh auth setup-git` once (GitHub only), or enter a token when git asks for your password.

## What is mirrored

| | GitHub is the primary | GitLab is the primary |
|---|---|---|
| Synced by | the GitHub workflow `mirror-to-gitlab.yml` | a GitLab push mirror |
| Branches | `main` only | all branches |
| Tags | new tags | all tags |
| Delay | about a minute | up to five minutes |

Data tracked with DVC is not mirrored, only the `.dvc` files that point to it.

When GitHub is the primary:

- A tag you delete on GitHub stays on GitLab until you delete it there too, on the project's *Tags* page.
- A tag you move to another commit makes the workflow fail, because the mirror keeps the old one. `main` is still synced.
- If your default branch is not called `main`, change the branch name at the top of the workflow.

## Who can push to the mirror

On a GitHub mirror, nobody can push, including the owners of the repository.
Only deploy keys can, so don't add other deploy keys with write access.

On a GitLab mirror, **the person who ran the setup script can still push**.
The sync uses a deploy key, and GitLab gives the person who created a deploy key the same access as the key.
If you push to the mirror by accident, the next sync overwrites `main`, but any other branches or tags you pushed stay until you delete them.

Repository admins can remove the protection on either host, so it only guards against mistakes.

## When the sync stops working

Run the setup script again.
It checks and repairs every step, and for a GitHub primary it also replaces the deploy key.

You need to do this when the person who set up a GitLab mirror leaves the project or PIK, because GitLab then rejects their deploy key.
The script then creates a new key that belongs to whoever runs it.

To see what went wrong, look at the workflow runs under *Actions* on GitHub, or at *Settings > Repository > Mirroring repositories* on GitLab.

## Projects that already exist

`copier update` asks the new questions when you update an older project.
With `--defaults` it does not ask, and turns mirroring on, so add `-d mirror=false` for private projects.
If you answer yes to `mirror`, commit the update and run the setup script.
Until you do, the README describes a mirror that does not exist, and the GitHub workflow fails on every push to `main`.

To start mirroring a project later, for example when it becomes public, run

```
uvx copier update --trust -d mirror=true
```
