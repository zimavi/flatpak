import base64
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))
import repo  # noqa: E402

APP = "org.example.App"
SHA = "a" * 64


def release(version, **extra):
    url = f"https://github.com/zimavi/App/releases/download/v{version}/app-{version}.tar.gz"
    return {"version": version, "date": "2026-01-01", "url": url, "sha256": SHA, **extra}


class Case(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.out = self.root / "out"
        self.folder = self.root / "apps" / APP
        self.folder.mkdir(parents=True)
        self.file("app.json", json.dumps({"repo": "zimavi/App", "asset": "app-{version}.tar.gz"}))
        self.file("manifest.yml", "sources:\n  - source.json\n")
        self.file(f"{APP}.metainfo.xml", '<component type="desktop-application">\n  <releases/>\n</component>\n')
        self.releases(release("1.0.0"), release("1.1.0-beta.1"))

    def file(self, name, text):
        (self.folder / name).write_text(text, encoding="utf-8")

    def releases(self, *entries):
        self.file("releases.json", json.dumps(list(entries)))

    def read(self, channel, name):
        return (self.out / channel / APP / name).read_text(encoding="utf-8")


class Versions(Case):
    def test_order(self):
        ordered = ["0.9.0", "1.0.0-beta.3", "1.0.0-beta.10", "1.0.0-rc.1", "1.0.0", "1.0.1-beta.1", "1.0.10"]
        self.assertEqual(sorted(reversed(ordered), key=repo.version_key), ordered)

    def test_channels(self):
        entries = [release("1.0.0"), release("1.1.0-beta.1"), release("1.0.1")]
        self.assertEqual([r["version"] for r in repo.published(entries, "stable")], ["1.0.1", "1.0.0"])
        self.assertEqual(repo.published(entries, "beta")[0]["version"], "1.1.0-beta.1")
        self.assertEqual(repo.published(entries + [release("1.1.0")], "beta")[0]["version"], "1.1.0")

    def test_withdrawn(self):
        entries = [release("1.0.0"), release("1.0.1", withdrawn=True)]
        for channel in repo.CHANNELS:
            self.assertEqual([r["version"] for r in repo.published(entries, channel)], ["1.0.0"])


class Add(Case):
    def gh(self, sha=SHA, draft=False, asset="app-2.0.0.tar.gz"):
        def run(*command, input=None):
            if command[2] == "list":
                return '[{"tagName": "v2.0.0"}]'
            if command[2] == "view":
                return json.dumps({"publishedAt": "2026-02-02T10:00:00Z", "isDraft": draft})
            return f"{'b' * 64}  other.zip\n{sha}  {asset}\n"
        return mock.patch.object(repo, "run", run)

    def stored(self):
        return json.loads((self.folder / "releases.json").read_text(encoding="utf-8"))

    def test_newest_release_is_recorded_first(self):
        with self.gh():
            self.assertEqual(repo.add(self.root, APP), "2.0.0")
        self.assertEqual(self.stored()[0], release("2.0.0", date="2026-02-02"))
        self.assertEqual(len(self.stored()), 3)

    def test_rerun_changes_nothing_and_keeps_withdrawn(self):
        self.releases(release("2.0.0", withdrawn=True))
        with self.gh():
            repo.add(self.root, APP, "v2.0.0")
        self.assertEqual(self.stored(), [release("2.0.0", withdrawn=True)])

    def test_refusals(self):
        before = self.stored()
        cases = [("v2.0.0", {"draft": True}), ("v2.0.0", {"asset": "wrong.tar.gz"}), ("v2.0.0", {"sha": "abc"}),
                 ("2.0.0", {}), ("v2.0.0;rm", {})]
        for tag, options in cases:
            with self.subTest(tag=tag, **options), self.gh(**options), self.assertRaises(SystemExit):
                repo.add(self.root, APP, tag)
        for app in ("org.example.Missing", "../apps/" + APP):
            with self.subTest(app=app), self.gh(), self.assertRaises(SystemExit):
                repo.add(self.root, app, "v2.0.0")
        self.assertEqual(self.stored(), before)

    def test_replaced_file_is_refused(self):
        self.releases(release("2.0.0"))
        with self.gh(sha="c" * 64), self.assertRaises(SystemExit):
            repo.add(self.root, APP, "v2.0.0")

    def test_bad_data(self):
        for bad in ({"url": "https://example.com/a.tar.gz"},
                    {"url": "https://github.com/zimavi/App/releases/download/../../x"},
                    {"sha256": "abc"}, {"date": "yesterday"}, {"version": "1.0"}, {"withdrawn": "yes"}, {"note": 1}):
            with self.subTest(bad=bad), self.assertRaises(SystemExit):
                self.releases({**release("1.0.0"), **bad})
                repo.load(self.root, APP)
        with self.assertRaises(SystemExit):
            self.releases(release("1.0.0"), release("1.0.0"))
            repo.load(self.root, APP)


class Render(Case):
    def test_each_channel_gets_its_release(self):
        repo.render(self.root, self.out)
        self.assertIn("v1.0.0/", json.loads(self.read("stable", "source.json"))["url"])
        self.assertIn("v1.1.0-beta.1/", json.loads(self.read("beta", "source.json"))["url"])
        stable, beta = (self.read(c, f"{APP}.metainfo.xml") for c in repo.CHANNELS)
        self.assertIn('priority="1"', stable)
        self.assertNotIn("priority", beta)
        self.assertNotIn("beta", stable)
        self.assertLess(beta.index('version="1.1.0~beta.1"'), beta.index('version="1.0.0"'))
        self.assertFalse((self.out / "stable" / APP / "releases.json").exists())

    def test_a_pre_release_leaves_stable_untouched(self):
        repo.render(self.root, self.out)
        before = {c: repo.digest(self.out / c / APP) for c in repo.CHANNELS}
        self.releases(release("1.0.0"), release("1.1.0-beta.1"), release("1.1.0-beta.2"))
        repo.render(self.root, self.out)
        self.assertEqual(repo.digest(self.out / "stable" / APP), before["stable"])
        self.assertNotEqual(repo.digest(self.out / "beta" / APP), before["beta"])

    def test_beta_manifest_override(self):
        self.file("manifest.beta.yml", "# beta\nsources:\n  - source.json\n")
        repo.render(self.root, self.out)
        self.assertIn("# beta", self.read("beta", "manifest.yml"))
        self.assertNotIn("# beta", self.read("stable", "manifest.yml"))

    def test_app_without_a_final_release_is_beta_only(self):
        self.releases(release("1.0.0-beta.1"))
        repo.render(self.root, self.out)
        self.assertFalse((self.out / "stable" / APP).exists())
        self.assertTrue((self.out / "beta" / APP).exists())

    def test_manifest_must_use_the_generated_source(self):
        self.file("manifest.yml", "sources: []\n")
        with self.assertRaises(SystemExit):
            repo.render(self.root, self.out)


class Plan(Case):
    def plan(self, listing, subject=lambda ref: ""):
        def run(*command, input=None):
            if command[1] == "remote-ls":
                return listing
            if command[1] == "remote-info":
                return subject(command[-1])
            return ""
        with mock.patch.object(repo, "run", run):
            return repo.plan(self.root, self.out)

    def test_builds_only_what_is_not_published(self):
        self.assertEqual([b["channel"] for b in self.plan("")], ["stable", "beta"])
        current = repo.digest(self.out / "stable" / APP)
        builds = self.plan(f"{APP}\tstable\n{APP}\tbeta\n", lambda ref: f"Subject: manifest:{current}")
        self.assertEqual([b["channel"] for b in builds], ["beta"])


class Guard(Case):
    def setUp(self):
        super().setUp()
        (self.root / "channels").mkdir()
        self.key = base64.b64encode(b"public").decode()
        self.text = {c: f"[Flatpak Repo]\nUrl=https://example.org/{p}repo/\nDefaultBranch={c}\nGPGKey={self.key}\n"
                     for c, p in (("stable", ""), ("beta", "beta/"))}
        for channel, text in self.text.items():
            (self.root / "channels" / f"{channel}.flatpakrepo").write_text(text, encoding="utf-8")

    def guard(self, channel, remote, bucket="r2:bucket", secret=True):
        def run(*command, input=None):
            if command[0] == "rclone":
                return remote
            if "--show-keys" in command:
                return "pub:-:\nfpr:::::::::ABCDEF:\n"
            if not secret:
                repo.die("no secret key")
            return ""
        with mock.patch.object(repo, "run", run):
            return repo.guard(self.root, channel, bucket)

    def test_destination_comes_from_the_committed_url(self):
        self.assertEqual(self.guard("stable", self.text["stable"]), ("r2:bucket", "ABCDEF"))
        self.assertEqual(self.guard("beta", self.text["beta"]), ("r2:bucket/beta", "ABCDEF"))

    def test_refusals(self):
        other_key = self.text["beta"].replace(self.key, "b3RoZXI=")
        for options in ({"remote": self.text["stable"]}, {"remote": ""}, {"remote": other_key},
                        {"remote": self.text["beta"], "bucket": "r2:"},
                        {"remote": self.text["beta"], "secret": False}):
            with self.subTest(**options), self.assertRaises(SystemExit):
                self.guard("beta", **options)


class Refs(Case):
    def test_prune(self):
        repo.render(self.root, self.out)
        kept = [f"app/{APP}/x86_64/stable", f"runtime/{APP}.Locale/x86_64/stable", "appstream/x86_64"]
        gone = [f"app/{APP}/x86_64/beta", "app/org.example.Gone/x86_64/stable",
                "runtime/org.example.Gone.Locale/x86_64/stable"]
        self.assertEqual(repo.prune(self.root, "stable", self.out, kept + gone), gone)

    def test_never_prunes_everything(self):
        self.releases()
        repo.render(self.root, self.out)
        with self.assertRaises(SystemExit):
            repo.prune(self.root, "stable", self.out, [f"app/{APP}/x86_64/stable"])

    def test_own(self):
        mine = [f"app/{APP}/x86_64/beta", f"runtime/{APP}.Locale/x86_64/beta"]
        others = [f"app/{APP}/x86_64/stable", f"app/{APP}2/x86_64/beta", "app/org.example.Other/x86_64/beta",
                  "appstream/x86_64"]
        self.assertEqual(repo.own(APP, "beta", mine + others), mine)
        with self.assertRaises(SystemExit):
            repo.own(APP, "beta", others)


if __name__ == "__main__":
    unittest.main()
