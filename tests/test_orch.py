import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ORCH = str(Path(__file__).resolve().parents[1] / "scripts" / "orch.py")


class Board(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.mkdtemp()
        self.env = dict(os.environ, ORCH_DIR=str(Path(self.d) / "b"))

    def run_orch(self, *args, ok=True, stdin=None):
        r = subprocess.run([sys.executable, ORCH, *args], capture_output=True, text=True, env=self.env, cwd=self.d, input=stdin)
        if ok:
            self.assertEqual(r.returncode, 0, r.stderr + r.stdout)
        return r

    def board(self):
        return json.loads((Path(self.d) / "b" / "board.json").read_text())

    def report(self, status="done", spawn=None, summary="ok"):
        body = {"status": status, "summary": summary, "files": ["a.py"], "spawn": spawn or []}
        return "text\n```orch-report\n" + json.dumps(body) + "\n```\n"

    def test_dependencies_gate_ready_and_parallel_limit(self):
        self.run_orch("init", "g", "--max-parallel", "2")
        for i in range(3):
            self.run_orch("add", "--title", f"t{i}", "--role", "orch-explorer")
        self.run_orch("add", "--title", "after", "--role", "orch-reviewer", "--depends", "1,2,3")
        out = self.run_orch("ready", "--json").stdout
        self.assertEqual([t["id"] for t in json.loads(out)], [1, 2])  # slot limit, dependant not ready
        self.run_orch("start", "1")
        self.assertEqual([t["id"] for t in json.loads(self.run_orch("ready", "--json").stdout)], [2])

    def test_done_files_spawned_children_one_level_deeper(self):
        self.run_orch("init", "g")
        self.run_orch("add", "--title", "big", "--role", "orch-lead")
        self.run_orch("start", "1")
        rep = self.report(spawn=[{"title": "c1", "role": "orch-explorer", "prompt": "p"}, {"title": "c2", "role": "orch-tester", "prompt": "q"}])
        r = self.run_orch("done", "1", "--report", "-", stdin=rep)
        self.assertIn("[2, 3]", r.stdout)
        kids = [t for t in self.board()["tasks"] if t["parent"] == 1]
        self.assertEqual([k["depth"] for k in kids], [1, 1])

    def test_depth_and_total_limits_reject_spawn_but_not_the_report(self):
        self.run_orch("init", "g", "--max-depth", "1", "--max-tasks", "3")
        self.run_orch("add", "--title", "l0", "--role", "orch-lead")
        self.run_orch("start", "1")
        self.run_orch("done", "1", "--report", "-", stdin=self.report(spawn=[{"title": "l1", "role": "orch-lead", "prompt": "x"}]))
        self.run_orch("start", "2")
        r = self.run_orch("done", "2", "--report", "-", stdin=self.report(spawn=[{"title": "l2", "role": "orch-explorer", "prompt": "x"}]))
        self.assertIn("derinlik sınırı", r.stdout)
        self.assertEqual(self.board()["tasks"][1]["status"], "done")
        self.assertEqual(len(self.board()["tasks"]), 2)

    def test_unknown_role_and_bad_dependency_are_rejected(self):
        self.run_orch("init", "g")
        self.assertNotEqual(self.run_orch("add", "--title", "x", "--role", "hacker", ok=False).returncode, 0)
        self.assertNotEqual(self.run_orch("add", "--title", "x", "--role", "orch-explorer", "--depends", "9", ok=False).returncode, 0)

    def test_report_without_block_marks_failed_and_blocks_dependants(self):
        self.run_orch("init", "g")
        self.run_orch("add", "--title", "a", "--role", "orch-implementer")
        self.run_orch("add", "--title", "b", "--role", "orch-tester", "--depends", "1")
        self.run_orch("start", "1")
        r = self.run_orch("done", "1", "--report", "-", stdin="no block here", ok=False)
        self.assertNotEqual(r.returncode, 0)
        st = {t["id"]: t["status"] for t in self.board()["tasks"]}
        self.assertEqual(st, {1: "failed", 2: "blocked"})

    def test_retry_limit_and_unblocking(self):
        self.run_orch("init", "g")
        self.run_orch("add", "--title", "a", "--role", "orch-implementer")
        self.run_orch("add", "--title", "b", "--role", "orch-tester", "--depends", "1")
        for _ in range(2):
            self.run_orch("start", "1")
            self.run_orch("fail", "1", "--reason", "boom")
            self.run_orch("retry", "1")
        self.assertEqual({t["id"]: t["status"] for t in self.board()["tasks"]}, {1: "pending", 2: "pending"})
        self.run_orch("start", "1")
        self.run_orch("fail", "1", "--reason", "boom")
        self.assertNotEqual(self.run_orch("retry", "1", ok=False).returncode, 0)

    def test_failed_status_report_keeps_failed_and_cannot_start_twice(self):
        self.run_orch("init", "g")
        self.run_orch("add", "--title", "a", "--role", "orch-implementer")
        self.run_orch("start", "1")
        self.assertNotEqual(self.run_orch("start", "1", ok=False).returncode, 0)
        self.run_orch("done", "1", "--report", "-", stdin=self.report(status="failed"))
        self.assertEqual(self.board()["tasks"][0]["status"], "failed")

    def test_concurrent_adds_do_not_lose_tasks(self):
        self.run_orch("init", "g", "--max-tasks", "40")
        procs = [subprocess.Popen([sys.executable, ORCH, "add", "--title", f"t{i}", "--role", "orch-explorer"], env=self.env, cwd=self.d, stdout=subprocess.DEVNULL) for i in range(12)]
        for p in procs:
            p.wait()
        ids = sorted(t["id"] for t in self.board()["tasks"])
        self.assertEqual(ids, list(range(1, 13)))

    def test_token_budget_blocks_new_tasks_and_ready(self):
        self.run_orch("init", "g", "--max-tokens", "1000")
        self.run_orch("add", "--title", "a", "--role", "orch-explorer")
        self.run_orch("start", "1")
        self.run_orch("done", "1", "--report", "-", "--tokens", "1200", stdin=self.report())
        self.assertEqual(self.board()["tokens_used"], 1200)
        r = self.run_orch("add", "--title", "b", "--role", "orch-explorer", ok=False)
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("token bütçesi", r.stderr + r.stdout)
        self.assertIn("token bütçesi doldu", self.run_orch("ready").stdout)

    def test_file_claims_conflict_unless_ordered(self):
        self.run_orch("init", "g")
        self.run_orch("add", "--title", "a", "--role", "orch-implementer", "--owns", "app/api")
        bad = self.run_orch("add", "--title", "b", "--role", "orch-implementer", "--owns", "app/api/x.py", ok=False)
        self.assertNotEqual(bad.returncode, 0)
        self.assertIn("dosya çakışması", bad.stderr + bad.stdout)
        self.run_orch("add", "--title", "c", "--role", "orch-implementer", "--owns", "app/other.py")
        self.run_orch("add", "--title", "d", "--role", "orch-implementer", "--owns", "app/api/x.py", "--depends", "1")
        self.assertEqual(len(self.board()["tasks"]), 3)

    def test_finished_tasks_release_their_files_and_spawn_claims_are_checked(self):
        self.run_orch("init", "g")
        self.run_orch("add", "--title", "a", "--role", "orch-implementer", "--owns", "f.py")
        self.run_orch("add", "--title", "lead", "--role", "orch-lead")
        self.run_orch("start", "2")
        rep = self.report(spawn=[{"title": "x", "role": "orch-implementer", "prompt": "p", "owns": ["f.py"]}])
        r = self.run_orch("done", "2", "--report", "-", stdin=rep)
        self.assertIn("dosya çakışması", r.stdout)
        self.run_orch("start", "1")
        self.run_orch("done", "1", "--report", "-", stdin=self.report())
        self.run_orch("add", "--title", "again", "--role", "orch-implementer", "--owns", "f.py")  # released

    def test_live_start_is_refused_below_the_measured_depth_but_master_waves_are_not(self):
        self.run_orch("init", "g", "--max-depth", "3", "--live-depth", "2")
        self.run_orch("add", "--title", "d0", "--role", "orch-lead")
        self.run_orch("add", "--title", "d1", "--role", "orch-lead", "--parent", "1", "--live")
        self.run_orch("add", "--title", "d2", "--role", "orch-lead", "--parent", "2", "--live")
        r = self.run_orch("add", "--title", "d3", "--role", "orch-explorer", "--parent", "3", "--live", ok=False)
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("canlı başlatma sınırı", r.stderr + r.stdout)
        # the master may still file it for the next wave (it dispatches it itself)
        self.run_orch("add", "--title", "d3", "--role", "orch-explorer", "--parent", "3")
        self.assertEqual(self.board()["tasks"][-1]["depth"], 3)

    def test_tokens_can_be_added_after_done_and_master_holds_no_slot(self):
        self.run_orch("init", "g", "--max-parallel", "1", "--max-tokens", "100")
        self.run_orch("add", "--title", "m", "--role", "orch-master")
        self.run_orch("add", "--title", "w1", "--role", "orch-explorer")
        self.run_orch("add", "--title", "w2", "--role", "orch-explorer")
        self.run_orch("start", "1")
        self.assertEqual([t["id"] for t in json.loads(self.run_orch("ready", "--json").stdout)], [2])  # master did not take the only slot
        self.run_orch("start", "2")
        self.run_orch("done", "2", "--report", "-", stdin=self.report())
        self.run_orch("tokens", "2", "--add", "150")  # task already done: still accepted
        self.assertEqual(self.board()["tokens_used"], 150)
        self.assertIn("token bütçesi doldu", self.run_orch("ready").stdout)

    def test_status_tree_report_run(self):
        self.run_orch("init", "goal x")
        self.run_orch("add", "--title", "a", "--role", "orch-lead")
        for c in ("status", "tree", "report", "stale"):
            self.run_orch(c)


if __name__ == "__main__":
    unittest.main()
