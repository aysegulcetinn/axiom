"""Test helpers: throwaway git projects, and running the real hook and CLI entry points as subprocesses."""
import json
import os
import random
import shutil
import string
import subprocess
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
PLUGIN = os.path.dirname(HERE)
HOOK = os.path.join(PLUGIN, "lib", "axiom_hook.py")
CLI = os.path.join(PLUGIN, "bin", "axiom")
sys.path.insert(0, os.path.join(PLUGIN, "lib"))


def rand(n, alphabet=string.ascii_letters + string.digits):
    rng = random.Random(n * 7919)
    return "".join(rng.choice(alphabet) for _ in range(n))


def fake_secrets():
    """Synthetic credentials, built at runtime so no literal secret-shaped value sits in the repository."""
    mixed = "Ab3" + rand(29)
    return {
        "anthropic": "sk-" + "ant-" + rand(32),
        "github": "gh" + "p_" + rand(36),
        "aws": "AK" + "IA" + rand(16, string.ascii_uppercase + string.digits),
        "slack": "xo" + "xb-" + rand(24),
        "jwt": "ey" + "J" + rand(20) + ".ey" + "J" + rand(20) + "." + rand(16),
        "pem": "-----" + "BEGIN RSA PRIVATE KEY" + "-----",
        "url": "postgres" + "://admin:" + rand(10) + "@db.internal/app",
        "env": "DB_" + "PASSWORD=" + rand(14),
        "env_random": "SERVICE_KEY_VALUE=" + mixed,
        "phrase": "the pass" + "word is hunter2",
        "bearer": "Bear" + "er " + rand(30),
        "high_entropy": mixed,
    }


class Project(unittest.TestCase):
    """Base class: each test gets a fresh git repo and helpers to fire hooks and call the CLI."""

    def setUp(self):
        self.root = os.path.realpath(tempfile.mkdtemp(prefix="axiom-test-"))
        self.git("init", "-q", "-b", "main")
        self.write("README.md", "# demo\n")
        self.write("src/app.py", "print('hi')\n")
        self.commit("init")
        self.sid = "sess-1"
        self.turn = 0

    def tearDown(self):
        shutil.rmtree(self.root, ignore_errors=True)

    # ---- repo -------------------------------------------------------------------------------------------
    def git(self, *args, check=True):
        return subprocess.run(["git", "-C", self.root, "-c", "user.email=t@example.invalid", "-c", "user.name=t"]
                              + list(args), capture_output=True, text=True, check=check).stdout

    def write(self, rel, text):
        p = os.path.join(self.root, rel)
        os.makedirs(os.path.dirname(p), exist_ok=True)
        with open(p, "w") as fh:
            fh.write(text)

    def commit(self, msg):
        self.git("add", "-A")
        self.git("commit", "-qm", msg)

    # ---- plugin -----------------------------------------------------------------------------------------
    def env(self):
        e = dict(os.environ, CLAUDE_PROJECT_DIR=self.root, CLAUDE_PLUGIN_ROOT=PLUGIN, AXIOM_DEBUG="1")
        return e

    def hook(self, event, **payload):
        data = dict(payload, hook_event_name=event, session_id=payload.get("session_id", self.sid),
                    cwd=payload.get("cwd", self.root))
        p = subprocess.run([sys.executable, HOOK], input=json.dumps(data), capture_output=True, text=True,
                           env=self.env(), timeout=30)
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertEqual(p.stderr, "", p.stderr)
        return json.loads(p.stdout) if p.stdout.strip() else None

    def ctx(self, out):
        return ((out or {}).get("hookSpecificOutput") or {}).get("additionalContext", "")

    def start(self, source="startup", sid=None):
        if sid:
            self.sid = sid
        return self.ctx(self.hook("SessionStart", source=source))

    def say(self, prompt):
        self.turn += 1
        return self.ctx(self.hook("UserPromptSubmit", prompt=prompt, prompt_id="%s-p%d" % (self.sid, self.turn)))

    def pre(self, tool, cwd=None, **tool_input):
        return self.hook("PreToolUse", tool_name=tool, tool_input=tool_input, tool_use_id="t1", cwd=cwd or self.root)

    def decision(self, out):
        return ((out or {}).get("hookSpecificOutput") or {}).get("permissionDecision")

    def cli(self, *args, stdin=None, cwd=None):
        env = {k: v for k, v in os.environ.items() if not k.startswith("CLAUDE_")}
        p = subprocess.run([sys.executable, CLI] + list(args), input=stdin, capture_output=True, text=True,
                           cwd=cwd or self.root, env=env, timeout=30)
        return p.returncode, p.stdout + p.stderr

    def remember(self, rec):
        return self.cli("remember", stdin=json.dumps(rec))

    def store_path(self, name="memory.json"):
        return os.path.join(self.root, ".claude", "axiom", name)

    def memories(self):
        try:
            with open(self.store_path()) as fh:
                return json.load(fh)["memories"]
        except OSError:
            return []

    def active(self):
        return [m for m in self.memories() if m["status"] == "active"]

    def all_store_text(self):
        out = ""
        d = os.path.join(self.root, ".claude", "axiom")
        for base, _, files in os.walk(d):
            for f in files:
                with open(os.path.join(base, f), errors="replace") as fh:
                    out += fh.read()
        return out
