#!/usr/bin/env python3
"""The data side of the repository, called by the workflows.

repo.py add <app-id> [tag]            record a release in apps/<app-id>/releases.json (default: the newest release)
repo.py render <dir>                  validate apps/ and write the build folders <dir>/<channel>/<app-id>/
repo.py plan <dir>                    render, then print the builds the published remotes do not have yet (JSON)
repo.py guard <channel> <bucket>      refuse a destination or signing key that is not this channel's
repo.py prune <channel> <dir> < refs  print the published refs to delete
repo.py own <app-id> <channel> < refs print the refs of a build that may be published
"""
import argparse
import base64
import datetime
import hashlib
import json
import re
import shutil
import subprocess
import sys
from pathlib import Path
from urllib.parse import urlparse

ROOT = Path(__file__).resolve().parent.parent
CHANNELS = ("stable", "beta")
VERSION = r"[0-9]+\.[0-9]+\.[0-9]+(?:-[0-9A-Za-z]+(?:\.[0-9A-Za-z]+)*)?"
APP_ID = r"[A-Za-z][A-Za-z0-9_]*(?:\.[A-Za-z0-9_-]+)+"
SHA256 = r"[0-9a-f]{64}"


def die(message):
    raise SystemExit(f"repo.py: {message}")


def run(*command, input=None):
    result = subprocess.run(command, input=input, capture_output=True)
    if result.returncode:
        die(f"{' '.join(command)} failed: {result.stderr.decode(errors='replace').strip()}")
    return result.stdout.decode()


def matches(pattern, value):
    return isinstance(value, str) and re.fullmatch(pattern, value) is not None


def version_key(version):
    """Semantic version order: 1.0.0-beta.3 < 1.0.0-beta.10 < 1.0.0."""
    core, _, pre = version.partition("-")
    parts = [(0, int(p), "") if p.isdigit() else (1, 0, p) for p in pre.split(".")] if pre else []
    return [int(n) for n in core.split(".")], not pre, parts


def load(root, app):
    """Returns (app.json, releases.json) of an app, validated."""
    folder = root / "apps" / app
    if not matches(APP_ID, app) or not (folder / "app.json").is_file():
        die(f"no such app: {app}")
    config = json.loads((folder / "app.json").read_text(encoding="utf-8"))
    if not matches(r"zimavi/[A-Za-z0-9_-][A-Za-z0-9._-]*", config.get("repo")):
        die(f"{app}: 'repo' in app.json must be zimavi/<name>")
    if not matches(r"[A-Za-z0-9._-]*\{version\}[A-Za-z0-9._-]*", config.get("asset")):
        die(f"{app}: 'asset' in app.json must be a file name containing {{version}}")

    path = folder / "releases.json"
    releases = json.loads(path.read_text(encoding="utf-8")) if path.is_file() else []
    downloads = f"https://github.com/{config['repo']}/releases/download/"
    seen = set()
    for release in releases:
        version, url = release.get("version"), release.get("url")
        where = f"{app} {version}"
        if set(release) - {"withdrawn"} != {"version", "date", "url", "sha256"}:
            die(f"{where}: a release has version, date, url, sha256 and optionally withdrawn")
        if not matches(VERSION, version) or version in seen:
            die(f"{where}: bad or repeated version")
        seen.add(version)
        try:
            datetime.date.fromisoformat(release["date"])
        except (TypeError, ValueError):
            die(f"{where}: bad date")
        if not matches(re.escape(downloads) + r"[A-Za-z0-9._/-]+", url) or ".." in url:
            die(f"{where}: url must be a file under {downloads}")
        if not matches(SHA256, release["sha256"]):
            die(f"{where}: bad sha256")
        if not isinstance(release.get("withdrawn", False), bool):
            die(f"{where}: withdrawn must be true or false")
    return config, releases


def add(root, app, tag=None):
    config, releases = load(root, app)
    source = config["repo"]
    if not tag:
        newest = json.loads(run("gh", "release", "list", "--repo", source, "--exclude-drafts", "--limit", "1",
                                "--json", "tagName"))
        if not newest:
            die(f"{source} has no releases")
        tag = newest[0]["tagName"]
    if not matches("v" + VERSION, tag):
        die(f"bad tag: {tag}")
    version = tag[1:]
    asset = config["asset"].replace("{version}", version)

    info = json.loads(run("gh", "release", "view", tag, "--repo", source, "--json", "publishedAt,isDraft"))
    if info["isDraft"]:
        die(f"{tag} is a draft")
    sums = run("gh", "release", "download", tag, "--repo", source, "--pattern", "SHA256SUMS.txt", "--output", "-")
    hashes = [line.split()[0] for line in sums.splitlines() if line.split()[1:] == [asset]]
    if len(hashes) != 1 or not matches(SHA256, hashes[0]):
        die(f"SHA256SUMS.txt of {tag} has no single hash for {asset}")

    known = next((r for r in releases if r["version"] == version), None)
    if known:
        # A replaced release file needs a person to look at it. A withdrawn release stays withdrawn.
        if known["sha256"] != hashes[0]:
            die(f"{version} is already recorded with another sha256")
        print(f"repo.py: {app} {version} is already recorded", file=sys.stderr)
        return version

    releases.append({"version": version, "date": info["publishedAt"][:10],
                     "url": f"https://github.com/{source}/releases/download/{tag}/{asset}", "sha256": hashes[0]})
    releases.sort(key=lambda r: version_key(r["version"]), reverse=True)
    write(root / "apps" / app / "releases.json", json.dumps(releases, indent=2) + "\n")
    return version


def write(path, text):
    path.write_text(text, encoding="utf-8", newline="\n")


def published(releases, channel):
    """The releases a channel shows, newest first. The first one is what it ships."""
    shown = [r for r in releases if not r.get("withdrawn") and (channel == "beta" or "-" not in r["version"])]
    return sorted(shown, key=lambda r: version_key(r["version"]), reverse=True)


def release_xml(repo, release):
    version = release["version"]
    kind = ' type="development"' if "-" in version else ""
    shown = version.replace("-", "~", 1)  # AppStream sorts "1.0.0-beta" after 1.0.0, "1.0.0~beta" before it
    return (f'    <release version="{shown}" date="{release["date"]}"{kind}>\n'
            f'      <url type="details">https://github.com/{repo}/releases/tag/v{version}</url>\n'
            f'    </release>\n')


def render(root, out):
    folders = sorted(p for p in (root / "apps").iterdir() if p.is_dir())
    apps = [(folder, *load(root, folder.name)) for folder in folders]
    for channel in CHANNELS:
        shutil.rmtree(out / channel, ignore_errors=True)
        (out / channel).mkdir(parents=True)
        for folder, config, releases in apps:
            shown = published(releases, channel)
            if not shown:
                continue
            app = folder.name
            target = out / channel / app
            shutil.copytree(folder, target, ignore=shutil.ignore_patterns("app.json", "releases.json", "manifest*.yml"))

            override = folder / f"manifest.{channel}.yml"
            manifest = override if override.is_file() else folder / "manifest.yml"
            if not manifest.is_file() or "- source.json" not in manifest.read_text(encoding="utf-8"):
                die(f"{app}: {manifest.name} must exist and list '- source.json' in its sources")
            shutil.copyfile(manifest, target / "manifest.yml")

            source = {"type": "archive", "url": shown[0]["url"], "sha256": shown[0]["sha256"], "dest": "release"}
            write(target / "source.json", json.dumps(source, indent=2) + "\n")

            metainfo = target / f"{app}.metainfo.xml"
            text = metainfo.read_text(encoding="utf-8") if metainfo.is_file() else ""
            if text.count("<releases/>") != 1 or text.count("<component ") != 1:
                die(f"{app}: {metainfo.name} needs one <component ...> and one <releases/>")
            history = "".join(release_xml(config["repo"], r) for r in shown)
            text = text.replace("<releases/>", f"<releases>\n{history}  </releases>")
            if channel == "stable":  # software centres prefer this one when both remotes are added
                text = text.replace("<component ", '<component priority="1" ')
            write(metainfo, text)


def digest(folder):
    total = hashlib.sha256()
    for path in sorted(folder.rglob("*"), key=lambda p: p.relative_to(folder).as_posix()):
        if path.is_file():
            content = hashlib.sha256(path.read_bytes()).hexdigest()
            total.update(f"{content}  {path.relative_to(folder).as_posix()}\n".encode())
    return total.hexdigest()


def plan(root, out):
    render(root, out)
    builds = []
    for channel in CHANNELS:
        remote = f"plan-{channel}"
        run("flatpak", "remote-add", "--user", "--if-not-exists", remote,
            str(root / "channels" / f"{channel}.flatpakrepo"))
        # Fails when the remote is unreachable: that must not look like "everything is new".
        listing = run("flatpak", "remote-ls", "--user", "--app", "--columns=application,branch", remote)
        existing = {tuple(line.split()) for line in listing.splitlines()}
        for folder in sorted((out / channel).iterdir()):
            app, wanted = folder.name, digest(folder)
            if (app, channel) in existing:
                info = run("flatpak", "remote-info", "--user", remote, f"app/{app}/x86_64/{channel}")
                if f"manifest:{wanted}" in info:
                    print(f"repo.py: {app}//{channel} is up to date", file=sys.stderr)
                    continue
            builds.append({"channel": channel, "app": app, "hash": wanted})
    return builds


def settings(text):
    return dict(line.split("=", 1) for line in text.splitlines() if "=" in line)


def guard(root, channel, bucket):
    """Returns (rclone destination, signing key fingerprint), or refuses."""
    local = settings((root / "channels" / f"{channel}.flatpakrepo").read_text(encoding="utf-8"))
    if not bucket or bucket.endswith(":"):  # "r2:" alone means an unset bucket name
        die(f"no bucket in destination '{bucket}'")
    path = urlparse(local["Url"]).path.strip("/").split("/")
    if path[-1] != "repo":
        die(f"Url of channel {channel} must end in /repo/")
    dest = "/".join([bucket.rstrip("/"), *path[:-1]])

    remote = settings(run("rclone", "cat", f"{dest}/zimavi.flatpakrepo"))
    for name in ("DefaultBranch", "GPGKey"):
        if remote.get(name) != local[name]:
            die(f"{dest} is not the {channel} repository ({name} differs or the file is missing), not publishing")

    shown = run("gpg", "--batch", "--with-colons", "--show-keys", input=base64.b64decode(local["GPGKey"]))
    fingerprint = next((line.split(":")[9] for line in shown.splitlines() if line.startswith("fpr:")), None)
    if not fingerprint:
        die(f"GPGKey of channel {channel} is not a key")
    run("gpg", "--batch", "--list-secret-keys", fingerprint)  # fails when the imported key is another channel's
    return dest, fingerprint


def prune(root, channel, out, refs):
    keep = {p.name for p in (out / channel).iterdir()}
    # A removed or withdrawn app is unpublished. Never all of them: nothing at all means something is wrong.
    if not keep:
        die(f"nothing to publish in {channel}, not unpublishing everything")
    removed = []
    for ref in refs:
        parts = ref.split("/")
        if parts[0] not in ("app", "runtime"):
            continue
        name, branch = parts[1], parts[3]
        # <app-id>.Locale and other extensions belong to the app's folder.
        while "." in name and not (root / "apps" / name).is_dir():
            name = name.rsplit(".", 1)[0]
        if branch != channel or name not in keep:
            removed.append(ref)
    return removed


def own(app, channel, refs):
    """A build may only publish its own app and extensions, on its own branch."""
    result = []
    for ref in refs:
        parts = ref.split("/")
        if (len(parts) == 4 and parts[0] in ("app", "runtime") and parts[3] == channel
                and (parts[1] == app or parts[1].startswith(app + "."))):
            result.append(ref)
    if f"app/{app}/x86_64/{channel}" not in result:
        die(f"the build has no app/{app}/x86_64/{channel}")
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    commands = parser.add_subparsers(dest="command", required=True)
    command = commands.add_parser("add")
    command.add_argument("app")
    command.add_argument("tag", nargs="?")
    for name in ("render", "plan"):
        commands.add_parser(name).add_argument("out", type=Path)
    command = commands.add_parser("guard")
    command.add_argument("channel", choices=CHANNELS)
    command.add_argument("bucket")
    command = commands.add_parser("prune")
    command.add_argument("channel", choices=CHANNELS)
    command.add_argument("out", type=Path)
    command = commands.add_parser("own")
    command.add_argument("app")
    command.add_argument("channel", choices=CHANNELS)
    args = parser.parse_args()

    # stdout is read by the workflows; messages go to stderr.
    if args.command == "add":
        print(f"version={add(ROOT, args.app, args.tag)}")
    elif args.command == "render":
        render(ROOT, args.out)
    elif args.command == "plan":
        print(json.dumps(plan(ROOT, args.out), separators=(",", ":")))
    elif args.command == "guard":
        dest, key = guard(ROOT, args.channel, args.bucket)
        print(f"dest={dest}\nkey={key}")
    elif args.command == "prune":
        print("\n".join(prune(ROOT, args.channel, args.out, sys.stdin.read().split())))
    else:
        print("\n".join(own(args.app, args.channel, sys.stdin.read().split())))


if __name__ == "__main__":
    main()
