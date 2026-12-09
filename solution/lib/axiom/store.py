"""Project identification and secure, atomic, locked JSON storage under <project>/.claude/axiom/."""
import contextlib
import fcntl
import json
import os
import re
import secrets
import subprocess

from .secretgate import SecretRejected, scan_obj

STORE_REL = os.path.join(".claude", "axiom")
EXCLUDE_LINE = "/.claude/axiom/"
MAX_AUDIT_BYTES = 256 * 1024


def run_git(cwd, args, timeout=3):
    """Run git read-only; return stdout or None. Never raises."""
    try:
        p = subprocess.run(["git", "-C", cwd] + list(args), capture_output=True, text=True, timeout=timeout,
                           stdin=subprocess.DEVNULL)
    except (OSError, subprocess.SubprocessError):
        return None
    return p.stdout if p.returncode == 0 else None


def find_root(start=None):
    """The project root: the git top level of the start folder, else the nearest folder that already has a store."""
    start = os.path.realpath(start or os.environ.get("CLAUDE_PROJECT_DIR") or os.getcwd())
    top = run_git(start, ["rev-parse", "--show-toplevel"])
    if top and top.strip():
        return os.path.realpath(top.strip())
    cur = start
    while True:
        if os.path.isdir(os.path.join(cur, STORE_REL)):
            return cur
        parent = os.path.dirname(cur)
        if parent == cur:
            return start
        cur = parent


def safe_name(value, default="unknown"):
    value = re.sub(r"[^A-Za-z0-9_-]", "", str(value or ""))[:80]
    return value or default


class Store:
    def __init__(self, root):
        self.root = os.path.realpath(root)
        self.dir = os.path.join(self.root, STORE_REL)

    # ---- setup -------------------------------------------------------------------------------------------
    def exists(self):
        return os.path.isdir(self.dir)

    def ensure(self):
        os.makedirs(os.path.join(self.dir, "sessions"), mode=0o700, exist_ok=True)
        for d in (self.dir, os.path.join(self.dir, "sessions")):
            os.chmod(d, 0o700)
        self._exclude_from_git()

    def _exclude_from_git(self):
        """Keep the store out of git with the repository-local .git/info/exclude (never touches .gitignore)."""
        rel = run_git(self.root, ["rev-parse", "--git-path", "info/exclude"])
        if not rel or not rel.strip():
            return
        path = rel.strip()
        if not os.path.isabs(path):
            path = os.path.join(self.root, path)
        try:
            current = open(path, encoding="utf-8").read() if os.path.exists(path) else ""
            if EXCLUDE_LINE in current.splitlines():
                return
            os.makedirs(os.path.dirname(path), exist_ok=True)
            with open(path, "a", encoding="utf-8") as fh:
                if current and not current.endswith("\n"):
                    fh.write("\n")
                fh.write("# Axiom project memory (local, private)\n%s\n" % EXCLUDE_LINE)
        except OSError:
            pass

    # ---- locking -----------------------------------------------------------------------------------------
    @contextlib.contextmanager
    def lock(self):
        self.ensure()
        fd = os.open(os.path.join(self.dir, ".lock"), os.O_RDWR | os.O_CREAT, 0o600)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX)
            yield
        finally:
            fcntl.flock(fd, fcntl.LOCK_UN)
            os.close(fd)

    # ---- files -------------------------------------------------------------------------------------------
    def path(self, name):
        return os.path.join(self.dir, name)

    def read_json(self, name, default):
        try:
            with open(self.path(name), encoding="utf-8") as fh:
                return json.load(fh)
        except (OSError, ValueError):
            return default

    def write_json(self, name, obj):
        """Validate first (secret gate), then write atomically with 0600. Nothing touches disk on rejection."""
        reasons = scan_obj(obj)
        if reasons:
            raise SecretRejected(reasons)
        data = json.dumps(obj, ensure_ascii=False, indent=1, sort_keys=True)
        self.ensure()
        final = self.path(name)
        os.makedirs(os.path.dirname(final), mode=0o700, exist_ok=True)
        tmp = os.path.join(os.path.dirname(final), ".tmp-%d-%s" % (os.getpid(), secrets.token_hex(4)))
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                fh.write(data)
                fh.flush()
                os.fsync(fh.fileno())
            os.replace(tmp, final)
        except BaseException:
            with contextlib.suppress(OSError):
                os.unlink(tmp)
            raise
        os.chmod(final, 0o600)

    def remove(self, name):
        with contextlib.suppress(OSError):
            os.unlink(self.path(name))

    def key(self):
        """Per-project random key for hashing evidence. Created once, 0600, never leaves the store."""
        p = self.path(".key")
        try:
            with open(p, encoding="utf-8") as fh:
                k = fh.read().strip()
                if len(k) == 64:
                    return k
        except OSError:
            pass
        self.ensure()
        k = secrets.token_hex(32)
        fd = os.open(p, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w") as fh:
            fh.write(k)
        return k

    def audit(self, event, **fields):
        """Append-only audit log of what Axiom did: event names, ids and counts only, never content."""
        allowed = {k: v for k, v in fields.items() if isinstance(v, (int, float, bool)) or
                   (isinstance(v, str) and re.match(r"^[A-Za-z0-9_.:\-]{0,64}$", v))}
        from .textutil import now_iso
        line = dict(allowed, at=now_iso(), event=safe_name(event))
        if scan_obj(line):
            return
        p = self.path("audit.jsonl")
        try:
            if os.path.exists(p) and os.path.getsize(p) > MAX_AUDIT_BYTES:
                with open(p, encoding="utf-8") as fh:
                    keep = fh.readlines()[-500:]
                self.write_text("audit.jsonl", "".join(keep))
            fd = os.open(p, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
            with os.fdopen(fd, "a", encoding="utf-8") as fh:
                fh.write(json.dumps(line, sort_keys=True) + "\n")
        except OSError:
            pass

    def write_text(self, name, text):
        tmp = self.path(".tmp-%d-%s" % (os.getpid(), secrets.token_hex(4)))
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(text)
        os.replace(tmp, self.path(name))
