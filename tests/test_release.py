import unittest
from contextlib import ExitStack
from titan.demo import drill
from titan.release import ReleaseController, Revision, gateway
from titan.service import get, serve, workload


class ReleaseTests(unittest.TestCase):
    def setUp(self):
        self.stack = ExitStack()
        self.addCleanup(self.stack.close)
        self.blue = Revision("blue", self.stack.enter_context(serve(workload("blue"))))
        self.controller = ReleaseController(self.blue)
        self.stable = self.stack.enter_context(serve(gateway(self.controller)))

    def revision(self, name, mode):
        return Revision(name, self.stack.enter_context(serve(workload(name, mode))))

    def test_preview_rejection_keeps_generation_and_route(self):
        self.assertFalse(self.controller.promote(self.revision("red", "unready")))
        self.assertEqual(self.controller.snapshot(), (self.blue, 0))
        self.assertEqual(get(self.stable + "/api/v1/products/42").data()["revision"], "blue")

    def test_rollback_requires_consecutive_failures_and_resolves(self):
        self.assertTrue(self.controller.promote(self.revision("green", "latent-fault")))
        self.assertEqual(self.controller.observe(self.stable), "unhealthy")
        self.assertEqual(self.controller.observe(self.stable), "unhealthy")
        self.assertEqual(self.controller.counters["rollbacks"], 0)
        self.assertEqual(self.controller.observe(self.stable), "rolled_back")
        self.assertTrue(self.controller.alert_active)
        self.assertEqual(self.controller.observe(self.stable), "healthy")
        self.assertFalse(self.controller.alert_active)
        self.assertEqual(self.controller.counters["rollbacks"], 1)
        self.assertEqual(get(self.stable + "/api/v1/products/42").data()["revision"], "blue")
        self.assertIn(b'titan_active_revision_info{revision="blue"} 1',
                      get(self.stable + "/metrics").body)

    def test_new_release_rejected_during_unresolved_rollback_window(self):
        self.controller.promote(self.revision("green", "healthy"))
        with self.assertRaises(RuntimeError):
            self.controller.promote(self.revision("gold", "healthy"))

    def test_healthy_candidate_can_finalize(self):
        self.controller.promote(self.revision("green", "healthy"))
        self.assertEqual(self.controller.observe(self.stable), "healthy")
        with self.assertRaises(RuntimeError):
            self.controller.finalize()
        self.assertEqual(self.controller.observe(self.stable), "healthy")
        self.assertEqual(self.controller.observe(self.stable), "healthy")
        self.controller.finalize()
        self.assertEqual(self.controller.snapshot()[0].name, "green")
        self.assertEqual(self.controller.counters["rollbacks"], 0)
        self.assertTrue(self.controller.promote(self.revision("gold", "healthy")))

    def test_invalid_threshold(self):
        with self.assertRaises(ValueError):
            ReleaseController(self.blue, threshold=0)

    def test_workload_metrics_are_bounded(self):
        get(self.blue.url + "/api/v1/products/42")
        get(self.blue.url + "/arbitrary-caller-input")
        body = get(self.blue.url + "/metrics").body
        self.assertIn(b'titan_workload_http_requests_total{route="/api/v1/products/42",code="200"} 1', body)
        self.assertIn(b'route="/other",code="404"', body)
        self.assertNotIn(b"arbitrary-caller-input", body)

    def test_unknown_path_is_not_a_proxy(self):
        self.assertEqual(get(self.stable + "/unknown").code, 404)

    def test_end_to_end_drill(self):
        report = drill(interval=0)
        self.assertEqual(report["result"], "PASS")
        self.assertEqual(report["counters"]["rollbacks"], 1)
        self.assertEqual(report["final_revision"], "gold")
        events = [item["event"] for item in report["events"]]
        self.assertLess(events.index("alert_firing"), events.index("rollback"))
        self.assertLess(events.index("rollback"), events.index("alert_resolved"))


if __name__ == "__main__":
    unittest.main()
