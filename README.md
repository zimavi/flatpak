# zimavi's Flatpak repository

Two Flatpak remotes, published from this one repository:

| Channel | Remote file | Gets |
|---|---|---|
| stable | `https://flatpak.zimavi.net.ua/zimavi.flatpakrepo` | final releases |
| beta | `https://flatpak.zimavi.net.ua/beta/zimavi.flatpakrepo` | pre-releases, and final releases when no newer pre-release is published |

## Install

```sh
flatpak remote-add --if-not-exists flathub https://dl.flathub.org/repo/flathub.flatpakrepo  # runtimes

# stable
flatpak remote-add --if-not-exists zimavi https://flatpak.zimavi.net.ua/zimavi.flatpakrepo
flatpak install zimavi <app-id>//stable

# beta
flatpak remote-add --if-not-exists zimavi-beta https://flatpak.zimavi.net.ua/beta/zimavi.flatpakrepo
flatpak install zimavi-beta <app-id>//beta
```

x86_64 only.

## Applications

| App | Id | License notes |
|---|---|---|
| [Shirabe](https://github.com/zimavi/Shirabe.Client) | `ua.net.zimavi.Shirabe` | Bundles BASS, which is free for non-commercial use only |

`flatpak remote-ls zimavi` (or `zimavi-beta`) lists what is currently published.

## Layout

| Path | Content | Edited by |
|---|---|---|
| `channels/<channel>.flatpakrepo` | the remote's description and public key, uploaded as is | you |
| `apps/<app-id>/app.json` | the source repository and the name of the release file | you |
| `apps/<app-id>/releases.json` | release history: version, date, URL, sha256 | the `update` workflow |
| `apps/<app-id>/manifest.yml` | the Flatpak manifest, shared by both channels | you |
| `apps/<app-id>/` (other files) | desktop entry, AppStream metainfo, icon | you |
| `scripts/repo.py` | release data, rendering and publishing checks | |

Each channel ships the highest version in `releases.json` that it accepts: stable takes final versions only, beta takes
any.

## Workflows

| Workflow | Runs on | Does |
|---|---|---|
| `update` | request from an app repository, or by hand | records a release and opens a pull request that merges itself |
| `check` | pull requests | tests, validates the metadata and builds what would change |
| `publish` | push to `master`, or by hand | builds what changed, signs it and uploads it, one job per channel |
| `build` | called by `check` and `publish` | builds without any secret |

`publish` compares what it would build with what the remotes already have, so run it by hand to retry a failed upload.

## Common tasks

**Add a release by hand:** run `update` in the Actions tab with the app id and the tag (empty tag: the newest release).
If two update pull requests of one app conflict, close the one left open and run `update` again for its tag.

**Roll back:** add `"withdrawn": true` to the release in `releases.json` through a pull request. The channel goes back to
the highest remaining version, and users receive it as an update. Running `update` again does not undo it.

**Try a manifest change in beta first:** put it in `apps/<app-id>/manifest.beta.yml`. Beta uses that file instead of
`manifest.yml` while it exists. Move it over `manifest.yml` when it is ready.

**Remove an app:** delete its folder. It is unpublished from both channels. A channel is never emptied completely: the
last app cannot be unpublished this way.

**Build locally** (needs flatpak-builder and the SDKs the manifest names):

```sh
python3 scripts/repo.py render out
flatpak-builder --force-clean --default-branch=beta --repo=repo build out/beta/<app-id>/manifest.yml
python3 -m unittest discover -s tests   # tests of the tooling
```

## Adding an app

Create `apps/<app-id>/` with:

- `app.json`: `{"repo": "zimavi/<name>", "asset": "<file name with {version}>"}`. The release needs a tag like
  `v1.2.3` or `v1.2.3-beta.1` and a `SHA256SUMS.txt` listing that file.
- `manifest.yml`, with `- source.json` in its sources. The release archive is unpacked into `release/`.
- `<app-id>.metainfo.xml` containing `<releases/>`, and the other files the manifest installs.

Merge that, then run `update` for the app. Then add it to the [table above](#applications), and have the app repository
trigger updates:

```sh
gh workflow run update.yml -R zimavi/flatpak -f app=<app-id> -f tag=<tag>
```

## Setup

| Environment (limited to `master`) | Name | Kind | Value |
|---|---|---|---|
| `publish` (stable), `publish-beta` | `R2_ACCESS_KEY_ID` | secret | R2 API token, *Object Read & Write*, this bucket only |
| | `R2_SECRET_ACCESS_KEY` | secret | from the same token |
| | `R2_ENDPOINT` | secret | `https://<account id>.r2.cloudflarestorage.com` |
| | `GPG_PRIVATE_KEY` | secret | armored private signing key of that channel, without a passphrase |
| | `R2_BUCKET` | variable | bucket name only; the `beta/` folder comes from the channel's `Url` |
| `update` | `PR_TOKEN` | secret | fine-grained token for this repository: *Contents* and *Pull requests* read and write |

- The repository needs *Allow auto-merge*, and a rule on `master` that requires a pull request and the `check` status.
- An app repository needs a secret `FLATPAK_TOKEN`: a fine-grained token for this repository with only *Actions* read
  and write. It can start and manage workflow runs, but cannot change files.
- The bucket is served at `https://flatpak.zimavi.net.ua`. Do not add a "cache everything" rule for it: clients need a
  fresh `repo/summary`.
- Publishing refuses a destination whose `zimavi.flatpakrepo` does not match the channel's branch and key. For a new,
  empty destination, upload `channels/<channel>.flatpakrepo` there as `zimavi.flatpakrepo` once.

**Back up both signing keys offline.** Without a key, every user of that channel has to remove the remote and add it
again.
