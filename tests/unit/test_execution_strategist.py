import importlib.util
import sys
import unittest
from pathlib import Path

REPO = Path(__file__).parents[2]

spec = importlib.util.spec_from_file_location("execution_strategist", str(REPO / "scripts" / "execution-strategist.py"))
execution_strategist = importlib.util.module_from_spec(spec)
spec.loader.exec_module(execution_strategist)


class TestCompilePlan(unittest.TestCase):
    def test_simple_plan(self):
        plan = {
            "id": "plan-001",
            "objective": "test",
            "phases": [
                {
                    "id": "p1",
                    "tasks": [
                        {"id": "T-001", "goal": "first", "files": ["a.py"], "acceptance": ["ok"]},
                        {"id": "T-002", "goal": "second", "files": ["b.py"], "acceptance": ["ok"], "depends_on": ["T-001"]},
                    ],
                }
            ],
        }
        graph, _ = execution_strategist.compile_plan(plan)
        eg = graph["execution_graph"]
        self.assertEqual(len(eg["task_packages"]), 2)
        self.assertEqual(len(eg["waves"]), 2)
        self.assertEqual(eg["waves"][0]["tasks"], ["T-001"])
        self.assertEqual(eg["waves"][1]["tasks"], ["T-002"])

    def test_parallel_detection(self):
        plan = {
            "id": "plan-002",
            "objective": "test",
            "phases": [
                {
                    "tasks": [
                        {"id": "A", "goal": "a", "files": ["x/a.py"], "acceptance": ["ok"]},
                        {"id": "B", "goal": "b", "files": ["y/b.py"], "acceptance": ["ok"]},
                    ],
                }
            ],
        }
        graph, _ = execution_strategist.compile_plan(plan)
        for tp in graph["execution_graph"]["task_packages"]:
            self.assertTrue(tp["parallelism"]["candidate"])

    def test_circular_dependency_raises(self):
        plan = {
            "id": "plan-003",
            "objective": "test",
            "phases": [
                {
                    "tasks": [
                        {"id": "A", "goal": "a", "files": ["a.py"], "acceptance": ["ok"], "depends_on": ["B"]},
                        {"id": "B", "goal": "b", "files": ["b.py"], "acceptance": ["ok"], "depends_on": ["A"]},
                    ],
                }
            ],
        }
        with self.assertRaises(ValueError):
            execution_strategist.compile_plan(plan)


if __name__ == "__main__":
    unittest.main()

class TestCompilePlanValidation(unittest.TestCase):
    def base_plan(self, tasks):
        return {"id": "plan-validation", "objective": "test", "phases": [{"tasks": tasks}]}

    def test_duplicate_task_ids_raise(self):
        plan = self.base_plan([
            {"id": "A", "goal": "one", "files": ["a.py"]},
            {"id": "A", "goal": "two", "files": ["b.py"]},
        ])
        with self.assertRaisesRegex(ValueError, "duplicate task id"):
            execution_strategist.compile_plan(plan)

    def test_unknown_dependency_raises(self):
        plan = self.base_plan([
            {"id": "A", "goal": "one", "files": ["a.py"], "depends_on": ["MISSING"]},
        ])
        with self.assertRaisesRegex(ValueError, "unknown task dependencies"):
            execution_strategist.compile_plan(plan)

    def test_empty_scopes_do_not_overlap(self):
        a = {"scope": {"files": []}}
        b = {"scope": {"files": []}}
        self.assertFalse(execution_strategist.overlaps(a, b))

    def test_different_root_files_do_not_module_overlap(self):
        a = {"scope": {"files": ["a.py"]}}
        b = {"scope": {"files": ["b.py"]}}
        self.assertFalse(execution_strategist.overlaps(a, b))
