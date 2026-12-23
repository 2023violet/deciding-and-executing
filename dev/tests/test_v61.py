#!/usr/bin/env python3
"""6.1：证据绑定指纹之外的验证文件（de.py），以及审计的历史目录、文本输出与降噪（audit.py）。"""
import json
import os
import subprocess
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from helpers import AUDIT, DE, ENV, call, commit_all, git, init_repo, rmtree, write  # noqa: E402
import test_de  # noqa: E402
from test_de import Base, steps  # noqa: E402

CHECK = "import sys; sys.exit(0)\n"


class TestUncoveredInputs(Base):
    def setUp(self):
        super().setUp()
        write(self.d, ".gitignore", "target/\nnode_modules/\n")
        write(self.d, "target/check.py", CHECK)
        write(self.d, "tools/check.py", CHECK)
        commit_all(self.d)

    def fields(self, argv):
        return {"verify_cmd": None, "verify_argv": argv}

    def run_to_done(self, argv):
        self.ready(st=steps({1: self.fields(argv)}))
        self.assertEqual(self.de("step", "1", "--status", "in_progress")[0], 0)
        code, d = self.de("step", "1", "--status", "done")
        self.assertEqual(code, 0, d)

    def quality(self):
        return self.de("handoff", "--json")[1]["steps"][0]["freshness"]

    def warnings_for(self, argv):
        self.set_card()
        self.set_plan(st=steps({1: self.fields(argv)}))
        return [w for w in self.de("check", "plan")[1]["warnings"] if "代码指纹不覆盖" in w]

    def test_ignored_verifier_change_makes_evidence_stale(self):
        self.run_to_done([sys.executable, "target/check.py"])
        self.assertEqual(self.quality(), "fresh")
        write(self.d, "target/check.py", CHECK + "# 改过\n")
        self.assertEqual(self.quality(), "stale")
        self.assertEqual(self.de("verify", "1")[0], 0)
        self.assertEqual(self.quality(), "fresh")

    def test_deleted_verifier_makes_evidence_stale(self):
        self.run_to_done([sys.executable, "target/check.py"])
        os.remove(os.path.join(self.d, "target/check.py"))
        self.assertEqual(self.quality(), "stale")

    def test_old_evidence_without_record_needs_rerun_only_if_affected(self):
        for script, expected in (("target/check.py", "stale"), ("tools/check.py", "fresh")):
            with self.subTest(script=script):
                self.tearDown()
                self.setUp()
                self.run_to_done([sys.executable, script])
                path = os.path.join(self.d, ".decision", "state.json")
                with open(path, encoding="utf-8") as f:
                    state = json.load(f)
                for ev in state["steps"]["1"]["evidence"]:
                    del ev["uncovered_inputs"]
                with open(path, "w", encoding="utf-8") as f:
                    json.dump(state, f)
                self.assertEqual(self.quality(), expected)

    def test_output_rewritten_by_the_command_is_not_an_input(self):
        write(self.d, "target/report.txt", "old")
        write(self.d, "tools/report.py", "import sys, time\nopen(sys.argv[1], 'w').write(str(time.time_ns()))\n")
        commit_all(self.d)
        self.run_to_done([sys.executable, "tools/report.py", "target/report.txt"])
        write(self.d, "target/report.txt", "别的步骤又写了一次")
        self.assertEqual(self.quality(), "fresh")

    def test_plan_warns_and_tracked_or_dependency_files_do_not(self):
        self.assertTrue(self.warnings_for([sys.executable, "target/check.py"]))
        self.assertTrue(self.warnings_for([sys.executable, "--script=target/check.py"]))
        self.assertFalse(self.warnings_for([sys.executable, "tools/check.py"]))
        write(self.d, "node_modules/x/cli.js", "")
        self.assertFalse(self.warnings_for(["node", "node_modules/x/cli.js"]))

    def test_workspace_and_outside_files_are_uncovered(self):
        write(self.d, ".decision/check.py", CHECK)
        self.assertTrue(self.warnings_for([sys.executable, ".decision/check.py"]))
        outside = tempfile.mkdtemp()
        try:
            write(outside, "check.py", CHECK)
            self.assertTrue(self.warnings_for([sys.executable, os.path.join(outside, "check.py")]))
        finally:
            rmtree(outside, ignore_errors=True)

    def test_verify_cmd_and_gate_preview(self):
        self.set_card()
        self.set_plan(st=steps({1: {"verify_cmd": '"%s" "target/check.py"' % sys.executable}}))
        _, d = self.de("gate", "AB")
        self.assertTrue(any("target/check.py" in w for w in d["preview"]["计划"]["warnings"]), d)

    def test_prove_lists_uncovered_inputs(self):
        _, d = call(DE, self.d, "prove", "--", sys.executable, "target/check.py")
        self.assertEqual(d["uncovered_inputs"], ["target/check.py"])


class TestSyncWithHistory(Base):
    """历史目录里的失效链接：没声明时 sync 拒绝，声明后真正跑完 sync。"""

    full_close = test_de.TestWorkspaceSafety.full_close

    def test_sync_blocked_until_history_declared(self):
        write(self.d, "docs/evidence/old.md", "[x](gone.c)\n")
        self.full_close()
        args = ("sync", "--report", self.p("closeout-report.md"))
        code, d = self.de(*args)
        self.assertEqual(code, 3, d)
        write(self.d, ".closing-out.json", '{"history": ["docs/evidence/*"]}')
        code, d = self.de(*args)
        self.assertEqual(code, 0, d)


class TestAuditV61(unittest.TestCase):
    def setUp(self):
        self.d = os.path.realpath(tempfile.mkdtemp())
        init_repo(self.d)

    def tearDown(self):
        rmtree(self.d, ignore_errors=True)

    def found(self, check, *args):
        commit_all(self.d)
        self.code, self.data = call(AUDIT, self.d, *args)
        return [f for f in self.data["findings"] if f["check"] == check]

    def test_declared_history_downgrades_dead_links_and_reports_it(self):
        write(self.d, "docs/evidence/a/old.md", "[x](gone.c)\n")
        self.assertIn(".closing-out.json", self.found("dead-links")[0]["suggestion"])
        self.assertEqual(self.code, 1)
        write(self.d, ".closing-out.json", '{"history": ["docs/evidence/*"]}')
        self.assertEqual([f["severity"] for f in self.found("dead-links")], ["info"])
        self.assertEqual(self.code, 0)
        self.assertEqual(self.data["history"], {"patterns": ["docs/evidence/*"], "dead_links": 1})

    def test_rules_and_root_readme_are_never_history(self):
        for f in ("README.md", "AGENTS.md", "docs/a.md"):
            write(self.d, f, "[x](gone.c)\n")
        write(self.d, ".closing-out.json", '{"history": ["*"]}')
        self.assertEqual({f["file"]: f["severity"] for f in self.found("dead-links")},
                         {"README.md": "error", "AGENTS.md": "error", "docs/a.md": "info"})

    def test_configured_exclude_skips_templates_but_not_rules(self):
        for f in ("pkg/README.md", "AGENTS.md", "README.md"):
            write(self.d, f, "[x](gone.c)\n")
        write(self.d, ".closing-out.json", '{"exclude": ["pkg/*", "*.md"]}')
        self.assertEqual([f["file"] for f in self.found("dead-links")], ["AGENTS.md", "README.md"])
        self.assertEqual(self.data["inventory"]["excluded_patterns"], ["pkg/*", "*.md"])

    def test_bad_config_is_an_error(self):
        for text in ("{", "[]", '{"history": "docs/*"}', '{"history": [""]}', '{"exclude": 1}'):
            with self.subTest(text=text):
                write(self.d, ".closing-out.json", text)
                self.assertEqual(self.found("config")[0]["severity"], "error")

    def test_deleted_paths_in_docs(self):
        write(self.d, "src/gone.c", "int a;\n")
        write(self.d, "docs/a.md", "见 `src/gone.c:12`、`src/gone.c`，示例 `src/never.c`。\n\n不再使用 `src/gone.c`。\n")
        write(self.d, ".tool/notes.md", "`src/gone.c`\n")
        self.assertEqual(self.found("doc-paths"), [])
        git(self.d, "rm", "-q", "src/gone.c")
        hits = self.found("doc-paths")
        self.assertEqual([(f["file"], f["line"], f["severity"]) for f in hits], [("docs/a.md", 1, "warn")])
        self.assertIn("1 个", hits[0]["message"])
        self.assertNotIn("never", hits[0]["message"])

    def test_prohibited_paths_in_rules_are_not_warnings(self):
        write(self.d, "ui/05_HIGH/a.txt", "x")
        write(self.d, "AGENTS.md", "# R\n\n- 代码在 `lib/`\n- 产物在 `05_HIGH/`\n\n## 8. Rules\n\nDo not:\n\n"
              "- restore `old/`,\n  `older/` code\n\n入口在 `moved/`\n")
        got = {f["message"].split("：")[-1]: f["severity"] for f in self.found("rule-refs")}
        self.assertEqual(got, {"lib/": "warn", "old/": "info", "older/": "info", "moved/": "warn"})

    def test_duplicates_grouped_by_files(self):
        lines = "".join("这是第 %d 句足够长的重复内容，用来确认同一组文件只合并成一条发现，不逐句刷屏，也不丢数量。\n" % i for i in range(5))
        write(self.d, "docs/a.md", lines)
        write(self.d, "docs/b.md", lines)
        hits = self.found("duplicate-lines")
        self.assertEqual(len(hits), 1)
        self.assertIn("5 句", hits[0]["message"])

    def test_text_format(self):
        write(self.d, "README.md", "[x](gone.c)\n")
        commit_all(self.d)
        r = subprocess.run([sys.executable, AUDIT, "--format", "text"], cwd=self.d, capture_output=True, env=ENV, timeout=60)
        text = r.stdout.decode("utf-8")
        self.assertEqual(r.returncode, 1)
        self.assertTrue(text.startswith("静态审计完成：error 1"), text)
        self.assertIn("[error] dead-links README.md:1", text)
        self.assertEqual(r.stderr, b"")

    def test_merged_redirect_is_valid_utf8_json(self):
        """> out.json 2>&1，且系统默认编码不是 UTF-8 时，也能直接解析。"""
        write(self.d, "README.md", "[x](\U0001f600.md)\n")
        commit_all(self.d)
        env = {k: v for k, v in ENV.items() if k not in ("PYTHONIOENCODING", "PYTHONUTF8")}
        fd, path = tempfile.mkstemp()
        try:
            with os.fdopen(fd, "wb") as f:
                subprocess.run([sys.executable, AUDIT], cwd=self.d, stdout=f, stderr=subprocess.STDOUT, env=env, timeout=60)
            with open(path, encoding="utf-8") as f:
                self.assertEqual(json.load(f)["summary"]["error"], 1)
        finally:
            os.remove(path)

    def test_separate_stderr_still_has_summary(self):
        commit_all(self.d)
        r = subprocess.run([sys.executable, AUDIT], cwd=self.d, capture_output=True, env=ENV, timeout=60)
        self.assertIn("静态审计完成", r.stderr.decode("utf-8"))


if __name__ == "__main__":
    unittest.main()
