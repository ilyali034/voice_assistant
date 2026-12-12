import unittest

from core.runtime import (
    CapabilityAnalyzer,
    HardwareSnapshot,
    HardwareTier,
    RuntimeMode,
    RuntimePlan,
    RuntimeSelector,
)


class RuntimePlanTests(unittest.TestCase):
    def test_actions_plan_disables_optional_inference_and_docker(self):
        plan = RuntimePlan.for_mode(RuntimeMode.ACTIONS)

        self.assertTrue(plan.actions_enabled)
        self.assertIsNone(plan.llm_provider)
        self.assertFalse(plan.voice_enabled)
        self.assertFalse(plan.local_inference_enabled)
        self.assertFalse(plan.docker_enabled)

    def test_docker_is_rejected_outside_server_mode(self):
        with self.assertRaises(ValueError):
            RuntimePlan.for_mode(RuntimeMode.ACTIONS, docker_enabled=True)

    def test_actions_mode_rejects_semantic_search(self):
        with self.assertRaises(ValueError):
            RuntimePlan.for_mode(RuntimeMode.ACTIONS, semantic_search_enabled=True)

    def test_low_resource_device_recommends_actions(self):
        hardware = HardwareSnapshot(
            os_name="windows",
            architecture="amd64",
            cpu_logical_cores=2,
            ram_total_mb=4096,
            ram_available_mb=2048,
            disk_free_mb=50_000,
        )
        assessment = CapabilityAnalyzer().assess(hardware)
        recommendation = RuntimeSelector().recommend(assessment)

        self.assertEqual(assessment.tier, HardwareTier.LOW)
        self.assertFalse(assessment.local_llm_recommended)
        self.assertEqual(recommendation.mode, RuntimeMode.ACTIONS)
        self.assertIn(RuntimeMode.CLOUD, recommendation.alternatives)

    def test_capable_device_can_recommend_local_runtime(self):
        hardware = HardwareSnapshot(
            os_name="windows",
            architecture="amd64",
            cpu_logical_cores=12,
            ram_total_mb=32 * 1024,
            ram_available_mb=20 * 1024,
            disk_free_mb=200_000,
            gpu_name="Example GPU",
            gpu_vram_mb=8 * 1024,
        )
        assessment = CapabilityAnalyzer().assess(hardware)
        recommendation = RuntimeSelector().recommend(assessment)

        self.assertTrue(assessment.local_llm_recommended)
        self.assertTrue(assessment.hybrid_recommended)
        self.assertEqual(recommendation.mode, RuntimeMode.HYBRID)

    def test_named_low_resource_profile_disables_optional_capabilities(self):
        plan = RuntimePlan.low_resource()

        self.assertEqual(plan.mode, RuntimeMode.ACTIONS)
        self.assertTrue(plan.actions_enabled)
        self.assertTrue(plan.voice_enabled)
        self.assertFalse(plan.semantic_search_enabled)
        self.assertFalse(plan.local_inference_enabled)
        self.assertFalse(plan.docker_enabled)


if __name__ == "__main__":
    unittest.main()
