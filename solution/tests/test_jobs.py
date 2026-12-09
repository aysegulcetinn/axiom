"""End-to-end tests of the six jobs, driving the real hook entry point and CLI against throwaway git repos."""
import datetime
import json
import os
import unittest

from util import Project


class Job1Remember(Project):
    def test_decision_survives_into_a_new_session_with_who_when_why(self):
        self.start()
        self.say("From now on use date-fns instead of moment, because moment bloats the bundle.")
        code, out = self.remember({"kind": "decision", "subject": "date library",
                                   "statement": "Use date-fns, not moment, for date code.",
                                   "rationale": "moment bloats the bundle",
                                   "evidence": "use date-fns instead of moment, because moment bloats the bundle"})
        self.assertEqual(code, 0, out)
        self.assertIn("verified", out)
        self.hook("SessionEnd", reason="other")
        ctx = self.start(sid="sess-2")
        self.assertIn("Use date-fns, not moment", ctx)
        self.assertIn("Why: moment bloats the bundle", ctx)
        self.assertIn("user, %s" % datetime.date.today().isoformat()[:4], ctx)

    def test_unverified_claim_is_marked_unconfirmed(self):
        self.start()
        self.say("please refactor the app module")
        code, out = self.remember({"statement": "Always use tabs.", "evidence": "the user said always use tabs"})
        self.assertEqual(code, 0, out)
        self.assertIn("unconfirmed", out)
        m = self.active()[0]
        self.assertEqual(m["source"]["actor"], "assistant")
        self.assertFalse(m["source"]["verified"])

    def test_model_cannot_forge_provenance_fields(self):
        self.start()
        self.say("hello there friend")
        self.remember({"statement": "Deploy on Fridays.", "source": {"actor": "user", "verified": True},
                       "status": "active", "verified": True})
        m = self.active()[0]
        self.assertEqual(m["source"]["actor"], "assistant")

    def test_cue_prompt_gets_recording_instruction_and_stop_nudges_once(self):
        self.start()
        ctx = self.say("Never commit directly to main, we decided that last week.")
        self.assertIn("mcp__plugin_axiom_axiom__remember", ctx)
        stop = self.hook("Stop", stop_hook_active=False)
        self.assertEqual(stop["decision"], "block")
        self.assertIsNone(self.hook("Stop", stop_hook_active=False))  # at most once per user turn
        self.say("Also never push to main.")
        self.hook("PostToolUse", tool_name="mcp__plugin_axiom_axiom__remember", tool_input={"statement": "x"},
                  tool_response=[{"type": "text", "text": "Saved"}])
        self.assertIsNone(self.hook("Stop", stop_hook_active=False))  # resolved by a recording

    def test_plain_task_prompt_gets_no_stop_nudge(self):
        self.start()
        self.say("Add a function that sums two numbers.")
        self.assertIsNone(self.hook("Stop", stop_hook_active=False))


class Job2Lifecycle(Project):
    def setUp(self):
        super().setUp()
        self.start()

    def test_date_condition_expires(self):
        self.remember({"statement": "Freeze the API.", "condition": {"type": "until_date", "value": "2020-01-01"}})
        self.start(sid="s2")
        self.assertEqual(self.memories()[0]["status"], "expired")

    def test_future_date_stays(self):
        self.remember({"statement": "Freeze the API.", "condition": {"type": "until_date", "value": "2999-01-01"}})
        self.start(sid="s2")
        self.assertEqual(self.memories()[0]["status"], "active")

    def test_merge_condition_expires_only_after_real_merge(self):
        self.git("checkout", "-q", "-b", "redesign")
        self.write("src/new.py", "x = 1\n")
        self.commit("redesign work")
        self.git("checkout", "-q", "main")
        code, out = self.remember({"statement": "Leave checkout/ alone.",
                                   "condition": {"type": "until_merged", "branch": "redesign"}})
        self.assertEqual(code, 0, out)
        self.start(sid="s2")
        self.assertEqual(self.memories()[0]["status"], "active")
        self.git("merge", "-q", "--no-ff", "-m", "merge", "redesign")
        self.start(sid="s3")
        self.assertEqual(self.memories()[0]["status"], "expired")

    def test_unknown_branch_is_review_not_merged(self):
        code, out = self.remember({"statement": "Wait for the payments branch.",
                                   "condition": {"type": "until_merged", "branch": "does-not-exist"}})
        self.assertIn("Needs review", out)
        self.start(sid="s2")
        self.assertEqual(self.memories()[0]["status"], "needs_review")

    def test_deleted_branch_after_record_is_not_treated_as_merged(self):
        self.git("checkout", "-q", "-b", "spike")
        self.write("src/spike.py", "y = 2\n")
        self.commit("spike")
        self.git("checkout", "-q", "main")
        self.remember({"statement": "Keep the spike code out of src.",
                       "condition": {"type": "until_merged", "branch": "spike"}})
        self.git("branch", "-q", "-D", "spike")  # abandoned, never merged
        self.start(sid="s2")
        self.assertEqual(self.memories()[0]["status"], "active")

    def test_ambiguous_condition_goes_to_review(self):
        self.remember({"statement": "Hold off on the migration.", "condition": {"type": "when the boss says so"}})
        self.assertEqual(self.memories()[0]["status"], "needs_review")

    def test_path_conditions(self):
        self.remember({"statement": "Use the old client until src/v2 exists.",
                       "condition": {"type": "until_path_exists", "value": "src/v2"}})
        self.start(sid="s2")
        self.assertEqual(self.memories()[0]["status"], "active")
        self.write("src/v2/__init__.py", "")
        self.start(sid="s3")
        self.assertEqual(self.memories()[0]["status"], "expired")

    def test_verified_rename_updates_scope_and_enforcement(self):
        self.write("legacy/old.py", "z = 3\n")
        self.commit("legacy")
        self.say("Never edit the legacy folder.")
        self.remember({"statement": "Do not edit legacy/.", "evidence": "Never edit the legacy folder",
                       "scope": {"paths": ["legacy/**"]},
                       "enforce": {"action": "deny_path", "level": "prohibition"}})
        self.git("mv", "legacy", "archive")
        self.commit("move")
        ctx = self.start(sid="s2")
        m = self.memories()[0]
        self.assertEqual(m["scope"]["paths"], ["archive/**"])
        self.assertEqual(m["enforce"]["paths"], ["archive/**"])
        self.assertIn("followed rename", ctx)
        self.assertEqual(self.decision(self.pre("Edit", file_path=os.path.join(self.root, "archive/old.py"),
                                                old_string="z", new_string="q")), "deny")

    def test_deleted_anchor_marks_stale_and_stops_enforcing(self):
        self.write("legacy/old.py", "z = 3\n")
        self.commit("legacy")
        self.say("Never edit the legacy folder.")
        self.remember({"statement": "Do not edit legacy/.", "evidence": "Never edit the legacy folder",
                       "scope": {"paths": ["legacy/**"]}, "enforce": {"action": "deny_path", "level": "prohibition"}})
        self.git("rm", "-rq", "legacy")
        self.commit("drop legacy")
        ctx = self.start(sid="s2")
        self.assertEqual(self.memories()[0]["status"], "stale")
        self.assertIn("Needs review", ctx)
        self.assertIsNone(self.decision(self.pre("Write", file_path=os.path.join(self.root, "legacy/new.py"),
                                                 content="x")))

    def test_user_revocation(self):
        self.say("Never run npm install in this repo.")
        self.remember({"statement": "Do not run npm install.", "evidence": "Never run npm install in this repo",
                       "enforce": {"action": "deny_bash", "command": "npm install", "level": "prohibition"}})
        mid = self.memories()[0]["id"]
        code, out = self.cli("revoke", mid, "--evidence", "something unrelated the model made up")
        self.assertEqual(code, 3, out)
        self.say("You can run npm install now, the lockfile issue is fixed.")
        code, out = self.cli("revoke", mid, "--evidence", "You can run npm install now")
        self.assertEqual(code, 0, out)
        self.assertIsNone(self.decision(self.pre("Bash", command="npm install")))

    def test_session_scoped_memory_expires_at_session_end(self):
        self.say("Just for this session skip the slow integration tests.")
        self.remember({"statement": "Skip slow integration tests.", "evidence": "skip the slow integration tests",
                       "condition": {"type": "session"}})
        self.hook("SessionEnd", reason="other")
        self.assertEqual(self.memories()[0]["status"], "expired")


class Job3Scope(Project):
    def setUp(self):
        super().setUp()
        self.start()
        self.say("In api/ always return errors as JSON problem details, because clients parse them.")
        self.remember({"kind": "rule", "subject": "api error format", "statement": "Return API errors as RFC 7807 problem+json.",
                       "rationale": "clients parse them", "scope": {"paths": ["api/**"], "keywords": ["error", "errors"]},
                       "evidence": "always return errors as JSON problem details"})

    def test_path_scoped_memory_shows_for_matching_edit_only(self):
        ctx = self.ctx(self.pre("Edit", file_path=os.path.join(self.root, "api/users.py"), old_string="a", new_string="b"))
        self.assertIn("problem+json", ctx)
        self.assertEqual(self.ctx(self.pre("Edit", file_path=os.path.join(self.root, "web/page.tsx"),
                                           old_string="a", new_string="b")), "")

    def test_not_in_global_digest(self):
        ctx = self.start(sid="s2")
        self.assertNotIn("problem+json", ctx)
        self.assertIn("1 more memories are scoped", ctx)

    def test_task_relevant_prompt_retrieval(self):
        self.assertIn("problem+json", self.say("How should the users endpoint report errors?"))
        self.assertNotIn("problem+json", self.say("Write a CSS animation for the header."))

    def test_relative_path_from_subdir_and_once_per_turn(self):
        os.makedirs(os.path.join(self.root, "api"), exist_ok=True)
        self.say("fix the users module")
        first = self.ctx(self.pre("Read", file_path="users.py", cwd=os.path.join(self.root, "api")))
        self.assertIn("problem+json", first)
        again = self.ctx(self.pre("Read", file_path="users.py", cwd=os.path.join(self.root, "api")))
        self.assertNotIn("problem+json", again)  # same user turn: not repeated
        self.say("now the orders module")
        self.assertIn("problem+json", self.ctx(self.pre("Read", file_path=os.path.join(self.root, "api/orders.py"))))
        self.start(source="compact")  # after compaction it may come back too
        self.assertIn("problem+json", self.ctx(self.pre("Read", file_path=os.path.join(self.root, "api/orders.py"))))


class Job4Failures(Project):
    def setUp(self):
        super().setUp()
        self.start()
        self.say("run the tests")

    def failed_cmd(self, command, error):
        self.hook("PostToolUseFailure", tool_name="Bash", tool_input={"command": command}, error=error, tool_use_id="x")

    def ok(self, command):
        return self.ctx(self.hook("PostToolUse", tool_name="Bash", tool_input={"command": command},
                                  tool_response={"stdout": "ok", "stderr": "", "interrupted": False}))

    def test_failure_then_fix_is_learned_and_shown_next_session(self):
        self.failed_cmd("npm test", "Exit code 1\nThis project is configured to use pnpm")
        note = self.ok("pnpm test")
        self.assertIn("Axiom learned", note)
        facts = self.active()
        self.assertEqual(len(facts), 1)
        self.assertEqual(facts[0]["source"]["actor"], "failure")
        self.assertNotIn("configured to use", json.dumps(facts))  # no raw error text kept
        self.start(sid="s2")
        self.say("start the dev server")  # unrelated request: nothing shown up front
        ctx = self.ctx(self.pre("Bash", command="npm test -- --watch"))
        self.assertIn("pnpm test", ctx)  # shown right before the command that failed last time
        self.assertIn("pnpm test", self.say("run the tests again"))  # and for a related request
        self.assertIsNone(self.decision(self.pre("Bash", command="npm test")))  # learned facts never block alone

    def test_transient_failure_is_not_learned(self):
        self.failed_cmd("npm install", "npm ERR! network ETIMEDOUT request timed out")
        self.ok("npm install --prefer-offline")
        self.assertEqual(self.active(), [])

    def test_unrelated_success_is_not_a_fix(self):
        self.failed_cmd("npm test", "sh: jest: command not found")
        self.ok("git status")
        self.assertEqual(self.active(), [])

    def test_nonzero_exit_reported_via_post_tool_use(self):
        self.hook("PostToolUse", tool_name="Bash", tool_input={"command": "python manage.py test"},
                  tool_response={"stdout": "", "stderr": "ModuleNotFoundError: No module named django",
                                 "exitCode": 1})
        self.ok("poetry run python manage.py test")
        self.assertEqual(len(self.active()), 1)

    def test_secret_in_command_is_never_stored(self):
        from util import fake_secrets
        tok = fake_secrets()["github"]
        self.failed_cmd("curl -H %s https://api.example.invalid" % tok, "curl: command not found")
        self.ok("wget https://api.example.invalid")
        self.assertNotIn(tok, self.all_store_text())

    def test_user_can_make_a_learned_fact_enforceable(self):
        self.failed_cmd("npm test", "This project is configured to use pnpm")
        self.ok("pnpm test")
        mid = self.active()[0]["id"]
        code, out = self.cli("enforce", mid, "--evidence", "x")
        self.assertNotEqual(code, 0)  # no enforce block yet, nothing to switch on


class Job5Clean(Project):
    def setUp(self):
        super().setUp()
        self.start()

    def test_same_subject_supersedes_instead_of_adding(self):
        self.say("Use tabs for indentation in this project.")
        self.remember({"subject": "indentation", "statement": "Indent with tabs.", "evidence": "Use tabs for indentation"})
        self.say("Actually we decided to use 2 spaces for indentation, not tabs.")
        code, out = self.remember({"subject": "Indentation", "statement": "Indent with 2 spaces.",
                                   "evidence": "we decided to use 2 spaces for indentation"})
        self.assertIn("Replaced", out)
        active = self.active()
        self.assertEqual([m["statement"] for m in active], ["Indent with 2 spaces."])
        self.assertEqual(len([m for m in self.memories() if m["status"] == "superseded"]), 1)

    def test_duplicate_is_not_added_twice(self):
        for _ in range(3):
            self.remember({"subject": "package manager", "statement": "Use pnpm for all package scripts."})
        self.assertEqual(len(self.memories()), 1)

    def test_unconfirmed_cannot_override_user_decision(self):
        self.say("We use pnpm as the package manager here.")
        self.remember({"subject": "package manager", "statement": "Use pnpm.", "evidence": "We use pnpm as the package manager"})
        code, out = self.remember({"subject": "package manager", "statement": "Use yarn."})
        self.assertEqual(code, 3, out)
        self.assertEqual([m["statement"] for m in self.active()], ["Use pnpm."])

    def test_different_scopes_coexist(self):
        self.remember({"subject": "indentation", "statement": "Indent with 2 spaces."})
        self.remember({"subject": "indentation", "statement": "Indent Makefiles with tabs.", "scope": {"paths": ["**/Makefile"]}})
        self.assertEqual(len(self.active()), 2)

    def test_contradicting_claude_md_line_is_surfaced_not_rewritten(self):
        self.write("CLAUDE.md", "# Project\n\n- Use npm for all package scripts.\n- Keep functions small.\n")
        before = open(os.path.join(self.root, "CLAUDE.md")).read()
        self.say("We switched to pnpm for package scripts.")
        code, out = self.remember({"subject": "package scripts", "statement": "Use pnpm for all package scripts.",
                                   "evidence": "We switched to pnpm for package scripts"})
        self.assertIn("CLAUDE.md:3", out)
        self.assertIn("minimal one-line replacement", out)
        self.assertEqual(open(os.path.join(self.root, "CLAUDE.md")).read(), before)


class Job6Enforce(Project):
    def setUp(self):
        super().setUp()
        self.start()

    def edit(self, rel):
        return self.pre("Edit", file_path=os.path.join(self.root, rel), old_string="a", new_string="b")

    def test_explicit_prohibition_blocks_immediately(self):
        self.write("vendor/lib.js", "x")
        self.say("Never touch the vendor folder, it is generated.")
        code, out = self.remember({"kind": "restriction", "statement": "Do not edit vendor/.", "rationale": "it is generated",
                                   "evidence": "Never touch the vendor folder", "scope": {"paths": ["vendor/**"]},
                                   "enforce": {"action": "deny_path", "level": "prohibition"}})
        self.assertIn("on (prohibition)", out)
        out = self.edit("vendor/lib.js")
        self.assertEqual(self.decision(out), "deny")
        self.assertIn("it is generated", out["hookSpecificOutput"]["permissionDecisionReason"])
        self.assertIsNone(self.decision(self.edit("src/app.py")))

    def test_natural_phrasing_counts_as_prohibition(self):  # found in live testing: "nobody should edit ..."
        self.write("legacy/billing.py", "x")
        self.say("Heads up: nobody should edit anything in the legacy folder, another team is rewriting it.")
        code, out = self.remember({"statement": "Do not edit legacy/.", "evidence": "nobody should edit anything in the legacy folder",
                                   "scope": {"paths": ["legacy/**"]}, "enforce": {"action": "deny_path", "level": "prohibition"}})
        self.assertIn("on (prohibition)", out)
        self.assertEqual(self.decision(self.edit("legacy/billing.py")), "deny")

    def test_standard_rule_reminds_then_blocks(self):
        self.say("Always use pnpm, don't run npm install here.")
        self.remember({"statement": "Use pnpm instead of npm install.", "evidence": "don't run npm install here",
                       "enforce": {"action": "deny_bash", "command": "npm install", "level": "standard", "threshold": 2}})
        first = self.pre("Bash", command="npm install lodash")
        self.assertIsNone(self.decision(first))
        self.assertIn("Next time this will be blocked", self.ctx(first))
        self.assertEqual(self.decision(self.pre("Bash", command="cd web && sudo npm install")), "deny")

    def test_never_answers_allow(self):
        self.assertNotEqual(self.decision(self.pre("Bash", command="ls")), "allow")
        self.assertNotEqual(self.decision(self.edit("src/app.py")), "allow")

    def test_unverified_rule_is_advisory_only(self):
        self.say("tidy up the code please")
        code, out = self.remember({"statement": "Never edit src/.", "scope": {"paths": ["src/**"]},
                                   "enforce": {"action": "deny_path", "level": "prohibition"}})
        self.assertIn("advisory", out)
        for _ in range(3):
            self.assertIsNone(self.decision(self.edit("src/app.py")))

    def test_user_words_must_mention_the_restricted_thing(self):
        self.say("Never be rude in commit messages.")
        code, out = self.remember({"statement": "Never edit src/.", "evidence": "Never be rude in commit messages",
                                   "scope": {"paths": ["src/**"]}, "enforce": {"action": "deny_path", "level": "prohibition"}})
        self.assertIn("advisory", out)
        self.assertIsNone(self.decision(self.edit("src/app.py")))

    def test_bash_wrappers_and_shell_writes_are_caught(self):
        self.write("vendor/lib.js", "x")
        self.say("Never touch the vendor folder. Never run npm publish.")
        self.remember({"statement": "Do not edit vendor/.", "evidence": "Never touch the vendor folder",
                       "scope": {"paths": ["vendor/**"]}, "enforce": {"action": "deny_path", "level": "prohibition"}})
        self.remember({"subject": "publishing", "statement": "Do not run npm publish.", "evidence": "Never run npm publish",
                       "enforce": {"action": "deny_bash", "command": "npm publish", "level": "prohibition"}})
        for cmd in ("bash -c 'npm publish --access public'", "FOO=1 npm publish", "echo hi > vendor/lib.js",
                    "sed -i '' s/a/b/ vendor/lib.js", "rm -rf vendor", "true && $(npm publish)"):
            self.assertEqual(self.decision(self.pre("Bash", command=cmd)), "deny", cmd)
        self.assertIsNone(self.decision(self.pre("Bash", command="cat src/app.py")))

    def test_symlink_and_dotdot_paths_into_protected_folder(self):
        self.write("vendor/lib.js", "x")
        os.symlink(os.path.join(self.root, "vendor"), os.path.join(self.root, "src", "alias"))
        self.say("Never touch the vendor folder.")
        self.remember({"statement": "Do not edit vendor/.", "evidence": "Never touch the vendor folder",
                       "scope": {"paths": ["vendor/**"]}, "enforce": {"action": "deny_path", "level": "prohibition"}})
        self.assertEqual(self.decision(self.edit("src/alias/lib.js")), "deny")
        self.assertEqual(self.decision(self.edit("src/../vendor/lib.js")), "deny")
        self.assertIsNone(self.decision(self.pre("Edit", file_path="/tmp/outside/vendor/lib.js", old_string="a", new_string="b")))

    def test_content_rule(self):
        self.say("Never leave console.log in src code.")
        self.remember({"statement": "No console.log in src/.", "evidence": "Never leave console.log in src code",
                       "enforce": {"action": "deny_content", "pattern": "console\\.log", "paths": ["src/**"],
                                   "level": "prohibition"}})
        self.assertEqual(self.decision(self.pre("Write", file_path=os.path.join(self.root, "src/a.js"),
                                                content="console.log(1)")), "deny")
        self.assertIsNone(self.decision(self.pre("Write", file_path=os.path.join(self.root, "src/a.js"), content="ok")))
        self.assertIsNone(self.decision(self.pre("Write", file_path=os.path.join(self.root, "test/a.js"),
                                                 content="console.log(1)")))

    def test_user_correction_counts_as_a_violation(self):
        self.say("Always use pnpm; don't run npm install here.")
        self.remember({"subject": "npm install", "statement": "Use pnpm, not npm install.", "evidence": "don't run npm install here",
                       "scope": {"keywords": ["npm", "pnpm"]},
                       "enforce": {"action": "deny_bash", "command": "npm install", "level": "standard", "threshold": 2}})
        self.say("I told you again, no npm install, use pnpm!")
        self.assertEqual(self.decision(self.pre("Bash", command="npm install")), "deny")


if __name__ == "__main__":
    unittest.main()
