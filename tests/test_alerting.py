import copy
import json
import unittest
from urllib.error import HTTPError
from urllib.request import Request, urlopen

from titan.alerting import (ALERT, GEN, PREV, ROLLED, NS, KubeError,
                            Receiver, probe_metrics, receiver_handler, rollback)
from titan.service import Response, serve

G = "a" * 32
TOKEN = "test-only-not-a-real-credential-" + "x" * 16


class FakeKube:
    def __init__(self, conflicts=0):
        self.service = {"metadata": {"resourceVersion": "1", "annotations": {GEN: G, PREV: "blue"}},
                        "spec": {"selector": {"track": "green"}}}
        self.patches = 0
        self.conflicts = conflicts

    def read(self):
        return copy.deepcopy(self.service)

    def patch(self, changes):
        self.assert_patch(changes)
        if self.conflicts:
            self.conflicts -= 1
            raise KubeError(409)
        self.patches += 1
        self.service["metadata"]["resourceVersion"] = str(self.patches + 1)
        self.service["spec"]["selector"]["track"] = "blue"
        self.service["metadata"]["annotations"][ROLLED] = G

    def assert_patch(self, changes):
        assert changes[0] == {"op": "test", "path": "/metadata/resourceVersion",
                              "value": self.service["metadata"]["resourceVersion"]}
        assert changes[1]["value"] == G
        assert changes[3]["value"] == "green"
        assert changes[-1]["value"] == G


def alert(generation=G, status="firing"):
    return {"status": status, "labels": {"alertname": ALERT, "namespace": NS,
            "generation": generation, "revision": "green"}}


class AlertingTests(unittest.TestCase):
    def test_atomic_rollback_and_duplicate_survive_receiver_restart(self):
        kube = FakeKube()
        self.assertEqual(rollback(kube, G, "green"), "rolled_back")
        self.assertEqual(rollback(kube, G, "green"), "duplicate")
        self.assertEqual(kube.patches, 1)

    def test_stale_generation_never_writes(self):
        kube = FakeKube()
        self.assertEqual(rollback(kube, "b" * 32, "green"), "stale")
        self.assertEqual(kube.patches, 0)

    def test_bounded_conflict_retries(self):
        kube = FakeKube(conflicts=2)
        self.assertEqual(rollback(kube, G, "green"), "rolled_back")
        kube = FakeKube(conflicts=3)
        self.assertEqual(rollback(kube, G, "green"), "conflict")
        self.assertEqual(kube.patches, 0)

    def test_probe_emits_failed_active_generation_and_suppresses_old_route(self):
        kube = FakeKube()
        failed = lambda url: Response(503, b'{"revision":"green"}')
        old = lambda url: Response(200, b'{"revision":"blue","id":42}')
        self.assertIn('revision="green",namespace="titan-release"} 0', probe_metrics(kube, failed))
        self.assertNotIn('generation=', probe_metrics(kube, old))
        rollback(kube, G, "green")
        self.assertNotIn('generation=', probe_metrics(kube, failed))

    def test_webhook_auth_resolved_duplicate_and_stale(self):
        kube = FakeKube()
        receiver = Receiver(kube, TOKEN)
        with serve(receiver_handler(receiver)) as url:
            def send(event, token=TOKEN):
                req = Request(url + "/alerts", data=json.dumps({"alerts": [event]}).encode(),
                              headers={"Authorization": "Bearer " + token}, method="POST")
                try:
                    with urlopen(req, timeout=2) as response:
                        return response.status, json.load(response)
                except HTTPError as error:
                    with error:
                        return error.code, json.load(error)
            self.assertEqual(send(alert(), "incorrect")[0], 401)
            self.assertEqual(kube.patches, 0)
            self.assertEqual(send(alert())[1]["outcomes"], ["rolled_back"])
            self.assertEqual(send(alert())[1]["outcomes"], ["duplicate"])
            self.assertEqual(send(alert("b" * 32))[1]["outcomes"], ["stale"])
            self.assertEqual(send(alert(status="resolved"))[1]["outcomes"], ["resolved"])
            self.assertEqual(kube.patches, 1)


if __name__ == "__main__":
    unittest.main()
