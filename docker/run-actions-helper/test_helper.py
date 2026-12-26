"""No Docker daemon, TCP listener, external network or real credentials."""

from http.client import HTTPMessage
from io import BytesIO
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

import actions
import engine
import helper


TOKEN = b"x" * 40
SELF_ID = "a" * 64
TARGET = "b" * 64
COMMAND = {"operation": "restart", "target": "sample", "run_id": "automation-1000-1",
           "phase": "before", "action_id": "change-1", "expires_at": 1030}


def payload(**changes):
    return json.dumps({**COMMAND, **changes}).encode()


class Protocol(unittest.TestCase):
    def setUp(self):
        self.controller = Mock()
        self.controller.handle.return_value = "pending"
        self.headers = HTTPMessage()
        self.headers["Content-Type"] = "application/json"
        self.headers["Content-Length"] = str(len(payload()))
        self.headers["Authorization"] = "Bearer " + TOKEN.decode()

    def post(self, path="/v1/action", body=None, token=TOKEN):
        with patch.object(helper, "_read", return_value=token), patch.object(helper.time, "time", return_value=1000):
            return helper.action(path, self.headers, body or BytesIO(payload()), self.controller)

    def test_exact_endpoint(self):
        self.assertEqual(self.post(), (200, "pending"))
        self.controller.handle.assert_called_once_with(COMMAND)
        for path in ("/", "/v1/action?alias=x", "//v1/action", "/v1/action/"):
            self.assertEqual(self.post(path)[0], 404)

    def test_bad_authorization_never_reads_the_body(self):
        stream = BytesIO(payload())
        self.headers.replace_header("Authorization", "Bearer " + ("y" * 40))
        self.assertEqual(self.post(body=stream), (401, "failed"))
        self.assertEqual(stream.tell(), 0)
        self.headers["Authorization"] = "Bearer " + TOKEN.decode()
        self.assertEqual(self.post()[0], 401)
        self.controller.handle.assert_not_called()

    def test_missing_short_or_invalid_secret_fails_closed(self):
        for token in (b"", b"@", b"x" * 31, b"x" * 4097, b"x" * 40 + b"\nextra"):
            self.assertEqual(self.post(token=token)[0], 503)
        self.controller.handle.assert_not_called()
        self.assertEqual(self.post(token=TOKEN + b"\n"), (200, "pending"))

    def test_ambiguous_request_framing_is_rejected(self):
        for field in ("Content-Length", "Content-Type", "Content-Encoding", "Transfer-Encoding", "Origin"):
            with self.subTest(field=field):
                self.headers[field] = "unexpected"
                self.assertEqual(self.post()[0], 400)
                self.setUp()
        self.headers.replace_header("Content-Length", "2049")
        self.assertEqual(self.post()[0], 400)
        self.headers.replace_header("Content-Length", str(len(payload())))
        self.assertEqual(self.post(body=BytesIO(payload()[:-1]))[0], 400)

    def test_exact_fields_and_time_window(self):
        for invalid in (
            {"operation": "start"}, {"action_id": "../x"}, {"phase": "main"}, {"run_id": "old"},
            {"expires_at": True}, {"expires_at": 1000}, {"expires_at": 1916}, {"expires_at": "1001"},
            {"target": "a" * 65}, {"target": None}, {"target": "-a"}, {"extra": "denied"},
        ):
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                actions.parse(payload(**invalid), 1000)
        for raw in (b"", b"[]", b"{}", b'{"operation":"health",' + payload()[1:]):
            with self.assertRaises(ValueError):
                actions.parse(raw, 1000)
        self.assertEqual(actions.parse(payload(expires_at=1915), 1000)["target"], "sample")

    def test_targets_are_a_one_to_one_mapping(self):
        for raw in (b'{"alpha":"same","beta":"same"}', b'{"a":"first","a":"second"}',
                    b'{"a":"../name"}', b'{"a":"name?x=y"}', b'{"a":1}', b'{"":"name"}', b'[]'):
            with self.assertRaises(ValueError):
                actions.targets(raw)
        self.assertEqual(actions.targets(b'{"alpha":"sample_1"}'), {"alpha": "sample_1"})

    def test_http_handler_only_returns_state_with_no_raw_error_details(self):
        request = Mock()
        raw = payload()
        request.makefile.return_value = BytesIO(
            b"POST /v1/action HTTP/1.1\r\nHost: test\r\nAuthorization: Bearer " + TOKEN +
            b"\r\nContent-Type: application/json\r\nContent-Length: " + str(len(raw)).encode() + b"\r\n\r\n" + raw
        )
        with patch.object(helper, "_read", return_value=TOKEN), patch.object(helper.time, "time", return_value=1000):
            helper.Handler(request, ("test", 0), Mock(controller=self.controller))
        response = b"".join(call.args[0] for call in request.sendall.call_args_list)
        self.assertIn(b"200 OK", response)
        self.assertNotIn(TOKEN, response)
        self.assertEqual(json.loads(response.split(b"\r\n\r\n", 1)[1]), {"state": "pending"})


def inspection(identifier=TARGET, name="/sample-server", labels=None):
    return {
        "Id": identifier, "Name": name,
        "Config": {"Labels": {engine.ALLOW_LABEL: "sample"} if labels is None else labels},
        "State": {"Status": "running", "Running": True, "StartedAt": "2026-01-03T02:03:00.123456789Z",
                  "Health": {"Status": "healthy"}},
    }


class EngineBoundary(unittest.TestCase):
    def setUp(self):
        self.inspect = patch.object(engine, "_inspect")
        self.inspect_result = self.inspect.start()
        self.addCleanup(self.inspect.stop)
        self.inspect_result.return_value = inspection(SELF_ID, "/helper", {engine.HELPER_LABEL: "true"})
        self.client = engine.Engine(SELF_ID[:12])

    def test_only_exact_label_and_name_allow_a_non_helper_target(self):
        for data in (inspection(SELF_ID), inspection("short"), inspection(labels={}),
                     inspection(labels={engine.ALLOW_LABEL: "different"}),
                     inspection(labels={engine.ALLOW_LABEL: "sample", engine.HELPER_LABEL: "true"}),
                     inspection(name="/other")):
            self.inspect_result.return_value = data
            with self.assertRaises(engine.Denied):
                self.client.inspect("sample-server", "sample")

    def test_self_identification_is_mandatory(self):
        self.inspect_result.return_value = inspection(SELF_ID)
        for hostname in ("custom", SELF_ID[:12], TARGET[:12]):
            with self.assertRaises(engine.Denied):
                engine.Engine(hostname)

    def test_health_is_reported_only_for_running_containers_with_health_checks(self):
        value = inspection()
        self.inspect_result.return_value = value
        for state in ("healthy", "starting", "unhealthy"):
            value["State"]["Health"]["Status"] = state
            self.assertEqual(self.client.inspect("sample-server", "sample").health, state)
        del value["State"]["Health"]
        self.assertEqual(self.client.inspect("sample-server", "sample").health, "missing")
        value["State"]["Paused"] = True
        self.assertFalse(self.client.inspect("sample-server", "sample").running)

    def test_restart_addresses_only_the_immutable_id_on_a_fixed_path(self):
        with patch.object(engine, "LocalConnection") as factory:
            conn = factory.return_value
            for value in (SELF_ID, "sample-server", "bad/path"):
                with self.assertRaises(engine.Denied):
                    self.client.restart(value)
            factory.assert_not_called()
            for status, result in ((204, "succeeded"), (404, "failed"), (500, "unknown")):
                conn.getresponse.return_value.status = status
                self.assertEqual(self.client.restart(TARGET), result)
                conn.request.assert_called_with("POST", f"/v1.44/containers/{TARGET}/restart?t=10", body=b"")
            self.assertEqual(conn.request.call_count, 3)


class Recovery(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory(dir=Path(__file__).parent)
        self.addCleanup(folder.cleanup)
        self.path = Path(folder.name) / "receipts.sqlite3"
        self.docker = Mock()
        self.container = engine.Container(TARGET, True, 900, "healthy")
        self.docker.inspect.return_value = self.container
        self.docker.restart.return_value = "succeeded"
        self.mapping = {"sample": "sample-server"}
        self.time = 1000
        self.queue = []
        self.restart_helper()

    def restart_helper(self):
        self.queue.clear()
        self.receipts = actions.Receipts(self.path)
        self.service = actions.Controller(self.docker, self.receipts, lambda: self.mapping,
                                          lambda *args: self.queue.append(args), lambda: self.time)

    def perform(self, **changes):
        return self.service.handle({**COMMAND, **changes})

    def work(self):
        fn, *args = self.queue.pop()
        fn(*args)

    def test_repeated_delivery_and_different_action_ids_do_not_repeat_target(self):
        self.assertEqual(self.perform(operation="receipt"), "missing")
        self.assertEqual(self.perform(), "pending")
        self.assertEqual(self.perform(action_id="different"), "failed")
        self.assertEqual(self.perform(), "pending")
        self.assertEqual(self.perform(operation="receipt"), "pending")
        self.work()
        self.restart_helper()
        self.assertEqual(self.perform(), "succeeded")
        self.assertEqual(self.perform(operation="receipt"), "succeeded")
        self.assertEqual(self.perform(action_id="different"), "failed")
        self.mapping = {"new": "sample-server"}
        self.assertEqual(self.perform(action_id="different", target="new"), "failed")
        self.assertEqual(self.perform(target="new"), "failed")
        self.docker.restart.assert_called_once_with(TARGET)
        self.assertEqual(self.queue, [])

    def test_run_and_phase_have_separate_receipts_and_health_has_no_side_effects(self):
        self.assertEqual(self.perform(operation="health"), "healthy")
        self.assertEqual(self.perform(operation="receipt"), "missing")
        self.perform()
        self.work()
        self.assertEqual(self.perform(phase="after"), "pending")
        self.work()
        self.assertEqual(self.perform(run_id="automation-1010-2"), "pending")
        self.work()
        self.assertEqual(self.docker.restart.call_count, 3)

    def test_after_a_crash_before_dispatch_a_pending_request_is_not_resumed(self):
        self.perform()
        self.restart_helper()
        self.assertEqual(self.perform(), "failed")
        self.assertFalse(self.queue)
        self.docker.restart.assert_not_called()

    def test_crash_after_dispatch_can_reconcile_only_same_id_with_a_new_start(self):
        self.perform()
        self.receipts.mark_issued(COMMAND, 1000)
        self.restart_helper()
        for container in (self.container, engine.Container(TARGET, False, 1003, "unhealthy"),
                          engine.Container(TARGET, True, 2000, "healthy"),
                          engine.Container("c" * 64, True, 1003, "healthy")):
            self.docker.inspect.return_value = container
            self.assertEqual(self.perform(operation="receipt"), "unknown")
        self.docker.inspect.return_value = engine.Container(TARGET, True, 1002, "starting")
        self.assertEqual(self.perform(operation="receipt"), "succeeded")
        self.restart_helper()
        self.assertEqual(self.perform(), "succeeded")
        self.docker.restart.assert_not_called()

    def test_timeout_never_reissues_a_request_even_after_restart(self):
        self.docker.restart.side_effect = TimeoutError("private")
        self.perform()
        self.work()
        self.assertEqual(self.perform(), "unknown")
        self.restart_helper()
        self.assertEqual(self.perform(), "unknown")
        self.docker.restart.assert_called_once()

    def test_rechecks_time_after_writing_the_durable_marker(self):
        self.assertEqual(self.perform(), "pending")
        original = self.receipts.mark_issued

        def delayed(*args):
            original(*args)
            self.time = 1100

        with patch.object(self.receipts, "mark_issued", side_effect=delayed):
            self.work()
        self.assertEqual(self.perform(operation="receipt", expires_at=1200), "failed")
        self.docker.restart.assert_not_called()

    def test_rechecks_identity_and_marks_a_replacement_as_failed(self):
        self.assertEqual(self.perform(), "pending")
        self.docker.inspect.return_value = engine.Container("c" * 64, True, 1001, "healthy")
        self.work()
        self.assertEqual(self.perform(), "failed")
        self.docker.restart.assert_not_called()

    def test_mapping_revocation_expiry_and_stopped_targets(self):
        self.assertEqual(self.perform(target="other"), "failed")
        self.assertEqual(self.perform(expires_at=999), "failed")
        self.docker.inspect.return_value = engine.Container(TARGET, False, 900, "unhealthy")
        self.assertEqual(self.perform(), "failed")
        self.docker.inspect.return_value = self.container
        self.assertEqual(self.perform(), "pending")
        self.mapping.clear()
        self.work()
        self.docker.restart.assert_not_called()

    def test_no_dispatch_during_storage_failure(self):
        with patch.object(self.receipts, "reserve", side_effect=OSError("private")):
            self.assertEqual(self.perform(), "unknown")
        self.assertEqual(self.queue, [])
        self.docker.restart.assert_not_called()


if __name__ == "__main__":
    unittest.main()
