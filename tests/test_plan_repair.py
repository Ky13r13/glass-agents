import sys

from agentctl.agent_config import starter_config
from test_agents import BRIEF, RuntimeWorkspace


PLAN = "Inspect the CLI.\nChange old_export.py.\nRun the smoke check."
SOURCE = {"finding": "The exporter is defined here.", "path": "src/export.py", "line": 1}


def blocked(evidence):
    return {"summary": "Inspected the entry point.", "artifacts": [],
            "claims": [{"step": 2, "blocked": "The exporter lives in old_export.py", "evidence": evidence}]}


class PlanRepairTests(RuntimeWorkspace):
    def runtime(self, driver, single=False):
        config = starter_config()
        workflow = config["workflows"]["default"]
        workflow["planner"] = "advisor"
        if single:
            workflow.update(type="single", agent="worker")
        config["tools"] = {"smoke": {"argv": [sys.executable, "-c", "print('ok')"]}}
        workflow["required_checks"] = ["smoke"]
        rt = self.make_runtime(config=config, driver=driver)
        rt.requirements = BRIEF
        return rt

    def test_delegated_blocker_repairs_one_step_before_checks_and_review(self):
        calls = []

        async def driver(rt, actor, prompt, stack, reviewer):
            calls.append(actor)
            if len(stack) > 1:
                return blocked(SOURCE)
            if actor == "advisor":
                if len(calls) == 1:
                    return {"plan": PLAN}
                self.assertFalse(rt.agent_spec(actor)["write_scope"])
                self.assertNotIn("Startup handoff", prompt)
                self.assertNotIn("Current project evidence:", prompt)
                self.assertIn("def export_csv(rows):", prompt)
                self.assertIn("The docs point to the new module.", prompt)
                self.assertIn("CSV export lives in src/export.py.", prompt)
                self.assertIn(BRIEF["acceptance"], prompt)
                self.assertNotIn("Inspect the CLI.", prompt)
                self.assertFalse(rt.state["tool_results"])
                return {"plan": "Change src/export.py."}
            if reviewer:
                self.assertIn("Change src/export.py.", prompt)
                self.assertTrue(rt.state["tool_results"])
                return {"decision": "accept", "feedback": "Smoke check passed."}
            if len(calls) == 2:
                await rt.tool(actor, "write_file", {"path": "partial.py", "content": "# inspected\n"}, stack)
                await rt.tool(actor, "call_agent", {"agent": "advisor", "task":
                    "INPUT: For step 2, locate the exporter\nOUTPUT: File path\nACCEPTANCE: Cite the definition."}, stack)
                result = blocked({"finding": "Export path", "path": "README.md", "line": 2})
                result["claims"][0]["blocked"] = "The docs point to the new module."
                return result
            else:
                self.assertIn("Change src/export.py.", prompt)
                self.assertIn("Inspect partial work", prompt)
                self.assertEqual((rt.root / "partial.py").read_text(), "# inspected\n")
            return {"summary": "Inspected source.", "artifacts": [], "claims": []}

        rt = self.runtime(driver)
        state = self.run_async(rt.run())
        self.assertEqual(state["status"], "accepted", state["error"])
        self.assertEqual(calls, ["advisor", "worker", "advisor", "advisor", "worker", "reviewer"])
        self.assertEqual((rt.loop_folder / "plan.md").read_text(), PLAN.replace("old_export", "src/export"))
        self.assertEqual(state["plan_revisions"][0]["before"], "Change old_export.py.")
        self.assertEqual(len(state["plan_revisions"]), 1)
        self.assertEqual(len(state["history"]), 1)

    def test_mixed_findings_and_distinct_blocked_steps(self):
        async def driver(rt, actor, prompt, stack, reviewer):
            if actor == "advisor":
                active = rt.state.get("active_blocker")
                return {"plan": f"Inspect step {active['step']}." if active else PLAN}
            if rt.state.get("plan_revisions"):
                return {"summary": "Finished.", "artifacts": [], "claims": []}
            result = blocked(SOURCE)
            claim = result["claims"][0]
            result["claims"].extend([SOURCE, {"unverified": "Pending review"}, claim,
                                     dict(claim, step=3, blocked="Wrong check")])
            return result

        rt = self.runtime(driver, single=True)
        state = self.run_async(rt.run_single())
        self.assertEqual([change["line"] for change in state["plan_revisions"]], [2, 3])
        self.assertNotIn("active_blocker", state)
        self.assertNotIn("pending_blockers", state)
        self.assertEqual(state["plan"], "Inspect the CLI.\nInspect step 2.\nInspect step 3.")

    def test_unknown_receipt_blocks_single_run_before_repair_or_checks(self):
        async def driver(rt, actor, prompt, stack, reviewer):
            if actor == "advisor":
                return {"plan": PLAN}
            result = blocked({"check_id": "invented"})
            result["claims"].append(SOURCE)
            return result
        rt = self.runtime(driver, single=True)
        state = self.run_async(rt.run_single())
        self.assertEqual((state["status"], state["agent_calls"], state["tool_results"]), ("blocked", 2, {}))
        self.assertEqual(state["evidence"][0]["status"], "unverified")

    def test_second_citation_for_same_step_must_also_be_current(self):
        async def driver(rt, actor, prompt, stack, reviewer):
            if actor == "advisor":
                return {"plan": PLAN}
            receipt = await rt.tool(actor, "project_smoke", {}, stack)
            await rt.tool(actor, "write_file", {"path": "added.py", "content": "# changed\n"}, stack)
            result = blocked(SOURCE)
            result["claims"].append({"step": 2, "blocked": "Check ran on the old source.",
                                     "evidence": {"check_id": receipt["call_id"]}})
            return result

        rt = self.runtime(driver, single=True)
        rt.config["agents"]["worker"]["project_tools"] = ["smoke"]
        state = self.run_async(rt.run_single())
        self.assertEqual((state["status"], state["agent_calls"]), ("blocked", 2))
        self.assertEqual([r["status"] for r in state["evidence"]], ["source located", "stale"])
        self.assertIn("Check ran on the old source.", state["error"])
        self.assertFalse(state.get("plan_revisions"))
        self.assertEqual(state["plan"], PLAN)

    def test_repeated_blocker_and_clarification_stop_the_run(self):
        for correction, expected_calls in (("Inspect src/export.py.", 4),
                                           ("CLARIFY: Which exporter is required?", 3),
                                           ("Rewrite the CLI.\nDiscard all tests.", 3)):
            with self.subTest(correction=correction):
                async def driver(rt, actor, prompt, stack, reviewer):
                    if actor == "advisor":
                        return {"plan": correction if "active_blocker" in rt.state else PLAN}
                    return blocked(SOURCE)
                rt = self.runtime(driver)
                state = self.run_async(rt.run())
                self.assertEqual(state["status"], "blocked", state["error"])
                self.assertEqual(state["agent_calls"], expected_calls)
                self.assertFalse(state["tool_results"])
                if expected_calls == 3:
                    self.assertEqual((rt.loop_folder / "plan.md").read_text(), PLAN)

    def test_stale_check_receipt_stops_before_replanning(self):
        async def driver(rt, actor, prompt, stack, reviewer):
            if actor == "advisor":
                return {"plan": PLAN}
            receipt = await rt.tool(actor, "project_smoke", {}, stack)
            await rt.tool(actor, "write_file", {"path": "added.py", "content": "# changed\n"}, stack)
            return blocked({"check_id": receipt["call_id"]})
        rt = self.runtime(driver, single=True)
        rt.config["agents"]["worker"]["project_tools"] = ["smoke"]
        state = self.run_async(rt.run_single())
        self.assertEqual((state["status"], state["agent_calls"]), ("blocked", 2))
        self.assertEqual(state["evidence"][0]["status"], "stale")
        self.assertEqual(len(state["tool_results"]), 1)

    def test_repair_uses_existing_call_budget(self):
        async def driver(rt, actor, prompt, stack, reviewer):
            return {"plan": PLAN} if actor == "advisor" else blocked(SOURCE)
        rt = self.runtime(driver)
        rt.workflow["max_agent_calls"] = 2
        state = self.run_async(rt.run())
        self.assertEqual((state["status"], state["agent_calls"]), ("limit_reached", 2))
        self.assertEqual((rt.loop_folder / "plan.md").read_text(), PLAN)
