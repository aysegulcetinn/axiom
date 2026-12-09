"""Secret gate, storage permissions, git exclusion and project isolation."""
import json
import os
import shutil
import stat
import tempfile
import unittest

from util import Project, fake_secrets

from axiom import secretgate


class SecretGate(unittest.TestCase):
    def test_every_synthetic_secret_is_caught(self):
        for name, value in fake_secrets().items():
            self.assertTrue(secretgate.scan_text("note: %s" % value), name)

    def test_ordinary_project_text_passes(self):
        for text in ("Use pnpm instead of npm for package scripts.", "Never edit legacy/**; it is being rewritten.",
                     "Return API errors as RFC 7807 problem+json.", "The API token is stored in the vault.",
                     "Never log the password field.", "commit 3f2c1a9e8b7d6c5f4e3a2b1c0d9e8f7a6b5c4d3e",
                     "src/components/UserProfileCard.tsx", "Run make test before pushing."):
            self.assertEqual(secretgate.scan_text(text), [], text)

    def test_nested_keys_and_values_are_scanned(self):
        s = fake_secrets()["anthropic"]
        self.assertTrue(secretgate.scan_obj({"scope": {"keywords": ["x", s]}}))
        self.assertTrue(secretgate.scan_obj({s: 1}))


class Storage(Project):
    def test_secret_in_any_field_is_rejected_and_nothing_written(self):
        self.start()
        before = sorted(os.listdir(os.path.dirname(self.store_path())))
        for field, value in fake_secrets().items():
            for rec in ({"statement": "Remember %s" % value}, {"statement": "ok", "rationale": value},
                        {"statement": "ok", "subject": value}):
                code, out = self.remember(rec)
                self.assertEqual(code, 2, (field, out))
                self.assertIn("Nothing was written", out)
        self.assertEqual(self.memories(), [])
        self.assertEqual(sorted(os.listdir(os.path.dirname(self.store_path()))), before)  # no temp files left

    def test_prompt_with_secret_leaves_no_trace(self):
        self.start()
        secret = fake_secrets()["env"]
        ctx = self.say("Remember that %s for the staging database, never change it." % secret)
        self.assertIn("stored nothing", ctx)
        self.assertNotIn(secret, self.all_store_text())
        self.assertNotIn("staging database", self.all_store_text())
        code, out = self.remember({"statement": "staging db", "evidence": "Remember that %s" % secret})
        self.assertEqual(code, 2)

    def test_raw_prompts_are_not_stored(self):
        self.start()
        self.say("Our internal codename for the billing rewrite is bluebird and we never ship it on Fridays.")
        self.assertNotIn("bluebird", self.all_store_text())

    def test_permissions_and_git_exclude(self):
        self.start()
        self.say("We decided to use pnpm.")
        self.remember({"statement": "Use pnpm."})
        d = os.path.dirname(self.store_path())
        self.assertEqual(stat.S_IMODE(os.stat(d).st_mode), 0o700)
        for f in ("memory.json", "evidence.json", ".key", "audit.jsonl"):
            self.assertEqual(stat.S_IMODE(os.stat(os.path.join(d, f)).st_mode), 0o600, f)
        self.assertIn("/.claude/axiom/", open(os.path.join(self.root, ".git", "info", "exclude")).read())
        self.assertNotIn(".claude/axiom", self.git("status", "--porcelain", "--untracked-files=all"))
        self.assertFalse(os.path.exists(os.path.join(self.root, ".gitignore")))

    def test_audit_log_holds_no_content(self):
        self.start()
        self.say("Never touch the vendor folder.")
        self.remember({"statement": "Do not edit vendor/ ever.", "evidence": "Never touch the vendor folder",
                       "scope": {"paths": ["vendor/**"]}, "enforce": {"action": "deny_path", "level": "prohibition"}})
        audit = open(self.store_path("audit.jsonl")).read()
        self.assertNotIn("vendor", audit)
        for ln in audit.splitlines():
            self.assertLessEqual(set(json.loads(ln)), {"at", "event", "id", "verified", "violations", "cls", "change"})

    def test_paths_outside_project_are_refused(self):
        self.start()
        for bad in ("../other/**", "/etc/passwd", "~/secrets"):
            code, out = self.remember({"statement": "x rule", "scope": {"paths": [bad]}})
            self.assertEqual(code, 2, bad)

    def test_hook_fails_open_on_garbage(self):
        import subprocess, sys
        from util import HOOK
        p = subprocess.run([sys.executable, HOOK], input="not json", capture_output=True, text=True,
                           env=dict(os.environ, CLAUDE_PROJECT_DIR=self.root))
        self.assertEqual(p.returncode, 0)
        self.assertEqual(p.stdout, "")


class Isolation(Project):
    def test_memories_do_not_cross_projects(self):
        self.start()
        self.say("We decided to use pnpm in this project.")
        self.remember({"statement": "Use pnpm.", "evidence": "We decided to use pnpm"})
        other = os.path.realpath(tempfile.mkdtemp(prefix="axiom-other-"))
        try:
            import subprocess
            subprocess.run(["git", "init", "-q", other], check=True)
            mine = self.root
            self.root = other
            self.assertNotIn("Use pnpm", self.start(sid="other"))
            code, out = self.cli("list")
            self.assertIn("No memories", out)
            self.root = mine
            self.assertIn("Use pnpm", self.start(sid="back"))
        finally:
            shutil.rmtree(other, ignore_errors=True)

    def test_subfolder_uses_the_repo_store(self):
        self.start()
        self.remember({"statement": "Use pnpm."})
        os.makedirs(os.path.join(self.root, "src", "deep"), exist_ok=True)
        code, out = self.cli("list", cwd=os.path.join(self.root, "src", "deep"))
        self.assertIn("Use pnpm", out)


if __name__ == "__main__":
    unittest.main()
