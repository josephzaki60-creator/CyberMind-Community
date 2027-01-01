import tempfile
import unittest
from pathlib import Path

from cm_task_graph import (
    complete_task,
    create_graph,
    fail_task,
    get_graph,
    interrupt_running,
    ready_tasks,
    start_task,
)


class TaskGraphTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db = str(Path(self.tmp.name) / "test.db")
        self.tasks = [
            {"task_id": "plan", "title": "Plan", "role_id": "planner"},
            {"task_id": "research", "title": "Research", "role_id": "researcher", "depends_on": ["plan"]},
            {"task_id": "verify", "title": "Verify", "role_id": "verifier", "depends_on": ["research"]},
        ]

    def tearDown(self): self.tmp.cleanup()

    def test_dependency_order_and_completion(self):
        graph = create_graph(self.tasks, db_path=self.db)
        gid = graph["graph_id"]
        self.assertEqual([x["task_id"] for x in ready_tasks(gid, db_path=self.db)], ["plan"])
        with self.assertRaises(PermissionError): start_task(gid, "research", db_path=self.db)
        start_task(gid, "plan", db_path=self.db)
        with self.assertRaises(PermissionError): start_task(gid, "research", db_path=self.db)
        complete_task(gid, "plan", "Plan approved", db_path=self.db)
        self.assertEqual([x["task_id"] for x in ready_tasks(gid, db_path=self.db)], ["research"])
        start_task(gid, "research", db_path=self.db)
        complete_task(gid, "research", "Sources reviewed", db_path=self.db)
        start_task(gid, "verify", db_path=self.db)
        result = complete_task(gid, "verify", "Checks passed", db_path=self.db)
        self.assertEqual(result["status"], "completed")

    def test_cycle_rejected(self):
        bad = [{"task_id":"a","title":"A","depends_on":["b"]},
               {"task_id":"b","title":"B","depends_on":["a"]}]
        with self.assertRaisesRegex(ValueError, "cycle"):
            create_graph(bad, db_path=self.db)

    def test_disconnected_cycle_rejected_before_persistence(self):
        bad = [{"task_id":"root","title":"Root"},
               {"task_id":"a","title":"A","depends_on":["b"]},
               {"task_id":"b","title":"B","depends_on":["c"]},
               {"task_id":"c","title":"C","depends_on":["a"]}]
        with self.assertRaisesRegex(ValueError, "task dependency cycle detected"):
            create_graph(bad, db_path=self.db)
        self.assertFalse(Path(self.db).exists())

    def test_maximum_chain_canonical_digest_order_unchanged(self):
        from cm_task_graph import _canonical_tasks, _digest
        tasks = [{"task_id":f"t{i:03}","title":f"T{i}",
                  "depends_on":[f"t{i-1:03}"] if i else []} for i in range(100)]
        forward = _canonical_tasks(tasks)
        reverse = _canonical_tasks(list(reversed(tasks)))
        self.assertEqual(forward, reverse)
        self.assertEqual(_digest(forward), _digest(reverse))

    def test_unknown_role_and_dependency_rejected(self):
        with self.assertRaises(ValueError):
            create_graph([{"task_id":"a","title":"A","role_id":"root"}], db_path=self.db)
        with self.assertRaisesRegex(ValueError, "unknown task"):
            create_graph([{"task_id":"a","title":"A","depends_on":["missing"]}], db_path=self.db)

    def test_parallelism_is_one(self):
        independent = [{"task_id": "one", "title": "One"},
                       {"task_id": "two", "title": "Two"}]
        gid = create_graph(independent, db_path=self.db)["graph_id"]
        start_task(gid, "one", db_path=self.db)
        with self.assertRaisesRegex(PermissionError, "parallel"):
            start_task(gid, "two", db_path=self.db)

    def test_interrupted_needs_explicit_retry(self):
        gid = create_graph(self.tasks, db_path=self.db)["graph_id"]
        start_task(gid, "plan", db_path=self.db)
        interrupted = interrupt_running(gid, db_path=self.db)
        self.assertEqual(interrupted["tasks"][0]["status"], "interrupted")
        with self.assertRaises(PermissionError): start_task(gid, "plan", db_path=self.db)
        retried = start_task(gid, "plan", retry_interrupted=True, db_path=self.db)
        self.assertEqual(retried["tasks"][0]["attempts"], 2)

    def test_only_running_can_complete_or_fail(self):
        gid = create_graph(self.tasks, db_path=self.db)["graph_id"]
        with self.assertRaises(PermissionError): complete_task(gid, "plan", "done", db_path=self.db)
        start_task(gid, "plan", db_path=self.db)
        failed = fail_task(gid, "plan", "blocked", db_path=self.db)
        self.assertEqual(failed["status"], "paused")

    def test_digest_detects_definition_tampering(self):
        gid = create_graph(self.tasks, db_path=self.db)["graph_id"]
        from cm_db import connect
        with connect(self.db) as conn:
            conn.execute("UPDATE task_graph_nodes SET title='tampered' WHERE graph_id=? AND task_id='plan'", (gid,))
        with self.assertRaisesRegex(RuntimeError, "integrity"):
            get_graph(gid, db_path=self.db)

if __name__ == "__main__": unittest.main()
