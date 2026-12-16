from agentctl.common import read_text
from agentctl.context import build_packet
from agentctl.plan_repair import PLAN_SCHEMA
from agentctl.task_contract import PLAN_RESULT, PROSE_STYLE
from test_agents import RuntimeWorkspace


class OutputStyle(RuntimeWorkspace):
    def test_direct_packets_keep_user_preferences_and_verification_requirements(self):
        goal = "INPUT: Inspect CSV export.\nOUTPUT: Reply in one paragraph."
        for backend in ("codex", "codex-local", "opencode", "local"):
            with self.subTest(backend=backend):
                folder = self.root / ".agentctl" / backend
                manifest = build_packet(self.root, self.cfg, goal, folder, backend)
                packet = read_text(folder / "PACKET.md")
                self.assertEqual(packet.count(PROSE_STYLE), 1)
                self.assertIn("Requested deliverable: Reply in one paragraph.", packet)
                self.assertIn("Respect user and project style requests", packet)
                self.assertIn("actual verification commands/results", packet)
                self.assertLessEqual(manifest["estimated_total_known_tokens"], manifest["budget"])

    def test_structured_peer_contract_stays_exact(self):
        folder = self.root / ".agentctl" / "peer"
        role = 'Return only {"turn":{"final":{"summary":"ok","artifacts":[]}}}.'
        build_packet(self.root, self.cfg, "Inspect CSV", folder, "local", managed_contract=role)
        packet = read_text(folder / "PACKET.md")
        self.assertIn(role, packet)
        self.assertNotIn(PROSE_STYLE, packet)

    def test_shared_startup_keeps_worker_style_out_of_plans_and_reviews(self):
        prompts = {}

        async def capture(runtime, actor, prompt, stack, reviewer):
            prompts[actor] = prompt
            if reviewer:
                return {"decision": "accept", "feedback": "Fixture review."}
            if actor == "advisor":
                return {"plan": "Inspect src/export.py"}
            return {"summary": "Fixture result.", "artifacts": []}

        runtime = self.make_runtime(driver=capture)
        build_packet(self.root, self.cfg, runtime.goal, runtime.folder, "claude-sdk")
        runtime.context = read_text(runtime.folder / "PACKET.md")
        self.run_async(runtime.call_agent("advisor", "Plan", planning=True, schema=PLAN_SCHEMA))
        self.run_async(runtime.call_agent("worker", "Build"))
        self.run_async(runtime.call_agent("reviewer", "Review", reviewer=True))
        self.assertEqual(prompts["worker"].count(PROSE_STYLE), 1)
        self.assertIn(PLAN_RESULT, prompts["advisor"])
        self.assertNotIn(PROSE_STYLE, prompts["advisor"])
        self.assertNotIn(PROSE_STYLE, prompts["reviewer"])
