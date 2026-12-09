"""The MCP server speaks JSON-RPC over stdio and applies the same checks as the CLI."""
import json
import os
import subprocess
import sys

from util import PLUGIN, Project, fake_secrets

SERVER = os.path.join(PLUGIN, "lib", "axiom_mcp.py")


class Mcp(Project):
    def rpc(self, *calls):
        msgs = [{"jsonrpc": "2.0", "id": 0, "method": "initialize", "params": {"protocolVersion": "2025-06-18"}},
                {"jsonrpc": "2.0", "method": "notifications/initialized"}]
        msgs += [{"jsonrpc": "2.0", "id": i + 1, "method": "tools/call", "params": {"name": n, "arguments": a}}
                 for i, (n, a) in enumerate(calls)]
        p = subprocess.run([sys.executable, SERVER], input="\n".join(json.dumps(m) for m in msgs) + "\n",
                           capture_output=True, text=True, env=dict(os.environ, CLAUDE_PROJECT_DIR=self.root), timeout=30)
        out = [json.loads(ln) for ln in p.stdout.splitlines()]
        self.assertEqual(out[0]["result"]["serverInfo"]["name"], "axiom")
        return [(o["result"]["content"][0]["text"], o["result"]["isError"]) for o in out[1:]]

    def test_remember_with_verified_evidence_and_list(self):
        self.start()
        self.say("Never touch the vendor folder, it is generated.")
        (saved, err), (listing, _) = self.rpc(
            ("remember", {"statement": "Do not edit vendor/.", "evidence": "Never touch the vendor folder",
                          "scope": {"paths": ["vendor/**"]}, "enforce": {"action": "deny_path", "level": "prohibition"}}),
            ("list", {}))
        self.assertFalse(err, saved)
        self.assertIn("verified", saved)
        self.assertIn("on (prohibition)", saved)
        self.assertIn("Do not edit vendor/", listing)

    def test_secret_is_rejected_as_error(self):
        self.start()
        (text, err), = self.rpc(("remember", {"statement": "key is %s" % fake_secrets()["anthropic"]}))
        self.assertTrue(err)
        self.assertIn("Nothing was written", text)
        self.assertEqual(self.memories(), [])

    def test_tools_list_names(self):
        p = subprocess.run([sys.executable, SERVER], input=json.dumps({"jsonrpc": "2.0", "id": 1, "method": "tools/list"}) + "\n",
                           capture_output=True, text=True, timeout=30)
        names = [t["name"] for t in json.loads(p.stdout)["result"]["tools"]]
        self.assertEqual(names, ["remember", "revoke", "enforce", "list", "review"])
