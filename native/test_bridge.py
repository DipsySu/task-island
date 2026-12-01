import http.client
import json
import threading
import unittest
import uuid
from unittest.mock import patch
from http.server import ThreadingHTTPServer

from bridge import Handler, State, bind_hosts


class BridgeTest(unittest.TestCase):
    def setUp(self):
        self.thread_id = str(uuid.uuid4())
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.state = State({"tokens": {"local": "local-test", "air": "air-test"}})
        self.server.state = self.state
        self.task_data = {"schema": 1, "tasks": [{"id": self.thread_id}]}
        self.state.snapshot = lambda: self.task_data
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)

    def request(self, method, path, headers=None, body=None):
        connection = http.client.HTTPConnection(*self.server.server_address, timeout=2)
        try:
            connection.request(method, path, body=body, headers=headers or {})
            reply = connection.getresponse()
            return reply.status, json.loads(reply.read())
        finally:
            connection.close()

    def test_credential_scope_and_local_source(self):
        self.assertEqual(self.request("POST", "/v1/pair")[0], 403)
        self.assertEqual(self.request("GET", "/v1/state")[0], 401)
        self.assertEqual(self.request("GET", "/v1/state", {"Authorization": "Bearer air-test"})[0], 401)
        auth = {"Authorization": "Bearer local-test"}
        self.assertEqual(self.request("GET", "/v1/state", auth), (200, self.task_data))
        for bad in ({"Origin": "null"}, {"Host": "another-host"}):
            self.assertEqual(self.request("GET", "/v1/state", {**auth, **bad})[0], 403)
        self.state.snapshot = lambda: None
        self.assertEqual(self.request("GET", "/v1/state", auth)[0], 503)

    def test_fresh_source_binds_only_loopback(self):
        self.assertEqual(bind_hosts(self.state.config), ["127.0.0.1"])
        self.assertIsNone(self.state.peer("192.0.2.1"))

    def test_paired_source_adds_only_its_tailnet_address(self):
        pair = {"sourceIP": "100.64.0.1", "airIP": "100.64.0.2"}
        self.assertEqual(bind_hosts(pair), ["127.0.0.1", "100.64.0.1"])
        with self.assertRaises(ValueError):
            bind_hosts({**pair, "sourceIP": "0.0.0.0"})

    def test_pairing_requires_current_air_identity(self):
        self.state.peer = lambda _: None
        self.assertEqual(self.request("POST", "/v1/pair")[0], 403)
        self.state.peer = lambda _: "air"
        status, data = self.request("POST", "/v1/pair")
        self.assertEqual(status, 200)
        self.assertEqual(data["token"], "air-test")

    def test_child_row_opens_owning_chat(self):
        owner = str(uuid.uuid4())
        self.task_data["tasks"][0]["openThreadId"] = owner
        with patch("bridge.subprocess.run") as launch:
            status, _ = self.request("POST", "/v1/open", {"Authorization": "Bearer local-test"},
                                     json.dumps({"id": self.thread_id}))
            self.assertEqual(status, 200)
            self.assertEqual(launch.call_args.args[0][-1], "codex://threads/" + owner)

    def test_only_known_thread_can_be_opened(self):
        auth = {"Authorization": "Bearer local-test"}
        with patch("bridge.subprocess.run") as launch:
            for value, expected in (("not a UUID", 400), (str(uuid.uuid4()), 404), (self.thread_id, 200)):
                status, _ = self.request("POST", "/v1/open", auth, json.dumps({"id": value}))
                self.assertEqual(status, expected)
            launch.assert_called_once()
            self.assertEqual(launch.call_args.args[0][-1], "codex://threads/" + self.thread_id)


if __name__ == "__main__":
    unittest.main()
