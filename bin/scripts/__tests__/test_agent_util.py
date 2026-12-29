import importlib.machinery
import importlib.util
import io
import socket
import tempfile
import unittest
from pathlib import Path
from unittest import mock

SCRIPT = Path(__file__).parents[1] / "agent-util"
LOADER = importlib.machinery.SourceFileLoader("agent_util", str(SCRIPT))
SPEC = importlib.util.spec_from_loader(LOADER.name, LOADER)
assert SPEC is not None
agent_util = importlib.util.module_from_spec(SPEC)
LOADER.exec_module(agent_util)


def agent(session_id, *, working=False, suspended=False):
    return {
        "session_id": session_id,
        "working": working,
        "suspended": suspended,
    }


class FakeAppServerClient:
    threads_by_socket = {}
    items_by_socket = {}
    turns_by_socket = {}
    notifications_by_socket = {}
    rate_limits_by_socket = {}
    rate_limit_errors_by_socket = {}
    requests = []
    instances = []

    def __init__(self, socket_path):
        self.socket_path = socket_path
        FakeAppServerClient.instances.append(self)

    def __enter__(self):
        return self

    def __exit__(self, *_args):
        pass

    def set_timeout(self, _timeout):
        pass

    def request(self, method, params):
        self.requests.append((self.socket_path, method, params))
        if method == "thread/list":
            return {
                "data": self.threads_by_socket[self.socket_path],
                "nextCursor": None,
            }
        if method == "thread/resume":
            return {"thread": {"id": params["threadId"]}}
        if method == "thread/items/list":
            return self.items_by_socket[self.socket_path].pop(0)
        if method == "thread/turns/list":
            return self.turns_by_socket[self.socket_path].pop(0)
        if method == "turn/start":
            return {"turn": {"id": "turn-id", "status": "inProgress"}}
        if method == "account/rateLimits/read":
            error = self.rate_limit_errors_by_socket.get(self.socket_path)
            if error is not None:
                raise error
            return self.rate_limits_by_socket.get(self.socket_path)
        raise AssertionError(method)

    def next_notification(self):
        return self.notifications_by_socket[self.socket_path].pop(0)


class StateTest(unittest.TestCase):
    def test_suspended_takes_precedence_over_working(self):
        self.assertEqual(
            agent_util.state(agent("one", working=True, suspended=True)),
            "suspended",
        )

    def test_non_working_session_is_idle(self):
        self.assertEqual(agent_util.state(agent("one")), "idle")


class WebSocketFrameTest(unittest.TestCase):
    def setUp(self):
        self.client_socket, self.server_socket = socket.socketpair()
        self.addCleanup(self.client_socket.close)
        self.addCleanup(self.server_socket.close)
        self.client = agent_util.AppServerClient.__new__(agent_util.AppServerClient)
        self.client.socket = self.client_socket
        self.client.buffer = b""

    def test_writes_masked_text_frame(self):
        self.client._write_frame(0x1, b"hello")

        frame = self.server_socket.recv(1024)
        self.assertEqual(frame[0], 0x81)
        self.assertEqual(frame[1], 0x80 | 5)
        mask = frame[2:6]
        payload = bytes(
            value ^ mask[index % 4] for index, value in enumerate(frame[6:])
        )
        self.assertEqual(payload, b"hello")

    def test_reads_unmasked_text_frame(self):
        payload = b"x" * 130
        self.server_socket.sendall(
            b"\x81\x7e" + len(payload).to_bytes(2, "big") + payload
        )

        self.assertEqual(self.client._read_text(), payload.decode())


class ResolveSessionTest(unittest.TestCase):
    def test_accepts_unique_prefix(self):
        expected = agent("abcdef")
        self.assertIs(agent_util.resolve_session([expected], "abc"), expected)

    def test_prefers_exact_match(self):
        expected = agent("abc")
        self.assertIs(
            agent_util.resolve_session([expected, agent("abcdef")], "abc"),
            expected,
        )

    def test_rejects_ambiguous_prefix(self):
        with self.assertRaisesRegex(ValueError, "ambiguous"):
            agent_util.resolve_session([agent("abc1"), agent("abc2")], "abc")

    def test_rejects_unknown_session(self):
        with self.assertRaisesRegex(ValueError, "no current session"):
            agent_util.resolve_session([], "abc")


def quota_limits(used_percent, duration_mins, resets_at=1000):
    return {
        "rateLimitsByLimitId": {
            "codex": {
                "primary": {
                    "usedPercent": used_percent,
                    "windowDurationMins": duration_mins,
                    "resetsAt": resets_at,
                }
            }
        }
    }


class QuotaWaitTargetTest(unittest.TestCase):
    def test_waits_one_minute_after_five_hour_reset(self):
        self.assertEqual(
            agent_util.quota_wait_target(quota_limits(100, 300)),
            (1060.0, ("5-hour",)),
        )

    def test_waits_for_weekly_reset(self):
        self.assertEqual(
            agent_util.quota_wait_target(quota_limits(100, 10080)),
            (1060.0, ("weekly",)),
        )

    def test_does_not_wait_below_full_usage(self):
        self.assertIsNone(agent_util.quota_wait_target(quota_limits(99, 300)))

    def test_uses_latest_reset_when_both_windows_are_exhausted(self):
        limits = {
            "rateLimits": {
                "primary": {
                    "usedPercent": 100,
                    "windowDurationMins": 300,
                    "resetsAt": 1000,
                },
                "secondary": {
                    "usedPercent": 100,
                    "windowDurationMins": 10080,
                    "resetsAt": 5000,
                },
            }
        }

        self.assertEqual(
            agent_util.quota_wait_target(limits),
            (5060.0, ("5-hour", "weekly")),
        )

    def test_prefers_modern_rate_limit_shape(self):
        limits = {
            "rateLimits": {
                "primary": {
                    "usedPercent": 100,
                    "windowDurationMins": 300,
                    "resetsAt": 1000,
                }
            },
            "rateLimitsByLimitId": {
                "codex": {
                    "primary": {
                        "usedPercent": 0,
                        "windowDurationMins": 300,
                        "resetsAt": 1000,
                    }
                }
            },
        }

        self.assertIsNone(agent_util.quota_wait_target(limits))

    def test_unrecognized_or_incomplete_quota_is_unlimited(self):
        for limits in (
            None,
            {},
            {"rateLimits": "unknown"},
            {"rateLimits": {"primary": {"usedPercent": 100}}},
            {
                "rateLimits": {
                    "primary": {
                        "usedPercent": 100,
                        "windowDurationMins": 300,
                    }
                }
            },
            {
                "rateLimits": {
                    "primary": {
                        "usedPercent": "100",
                        "windowDurationMins": 300,
                        "resetsAt": 1000,
                    }
                }
            },
        ):
            with self.subTest(limits=limits):
                self.assertIsNone(agent_util.quota_wait_target(limits))


class WaitForSessionTest(unittest.TestCase):
    def test_waits_until_session_is_idle(self):
        snapshots = iter(
            [
                [agent("abcdef", working=True)],
                [agent("abcdef", working=True)],
                [agent("abcdef")],
            ]
        )
        sleeps = []

        session_id, result = agent_util.wait_for_session(
            "abc", 0.25, lambda: next(snapshots), sleeps.append
        )

        self.assertEqual(session_id, "abcdef")
        self.assertEqual(agent_util.state(result), "idle")
        self.assertEqual(sleeps, [0.25, 0.25])

    def test_returns_when_session_exits(self):
        snapshots = iter([[agent("abcdef", working=True)], []])

        session_id, result = agent_util.wait_for_session(
            "abcdef", 1, lambda: next(snapshots), lambda _interval: None
        )

        self.assertEqual(session_id, "abcdef")
        self.assertIsNone(result)

    def test_returns_immediately_if_session_is_already_idle(self):
        calls = 0

        def list_agents():
            nonlocal calls
            calls += 1
            return [agent("abcdef")]

        _session_id, result = agent_util.wait_for_session(
            "abcdef", 1, list_agents, lambda _interval: self.fail("slept")
        )

        self.assertEqual(agent_util.state(result), "idle")
        self.assertEqual(calls, 1)


class SendMessageTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.socket_dir = Path(self.tmp.name)
        self.first_socket = self.socket_dir / "1.sock"
        self.second_socket = self.socket_dir / "2.sock"
        self.first_socket.touch()
        self.second_socket.touch()
        FakeAppServerClient.requests = []
        FakeAppServerClient.items_by_socket = {}
        FakeAppServerClient.turns_by_socket = {}
        FakeAppServerClient.notifications_by_socket = {}
        FakeAppServerClient.rate_limits_by_socket = {}
        FakeAppServerClient.rate_limit_errors_by_socket = {}
        FakeAppServerClient.instances = []
        FakeAppServerClient.threads_by_socket = {
            self.first_socket: [
                {"id": "old-session", "status": {"type": "notLoaded"}},
                {"id": "abcdef-123", "status": {"type": "idle"}},
            ],
            self.second_socket: [
                {"id": "second-session", "status": {"type": "active"}},
            ],
        }

    def test_sends_turn_to_matching_loaded_session(self):
        session_id, summary = agent_util.send_message(
            "abcdef",
            "hello there",
            socket_dir=self.socket_dir,
            client_factory=FakeAppServerClient,
        )

        self.assertEqual(session_id, "abcdef-123")
        self.assertIsNone(summary)
        self.assertIn(
            (
                self.first_socket,
                "turn/start",
                {
                    "threadId": "abcdef-123",
                    "input": [{"type": "text", "text": "hello there"}],
                },
            ),
            FakeAppServerClient.requests,
        )

    def test_reuses_the_quota_connection_for_sending(self):
        agent_util.send_message(
            "abcdef",
            "hello",
            socket_dir=self.socket_dir,
            client_factory=FakeAppServerClient,
        )

        connections = [
            client
            for client in FakeAppServerClient.instances
            if client.socket_path == self.first_socket
        ]
        self.assertEqual(len(connections), 2)

    def test_does_not_match_session_not_loaded_by_app_server(self):
        with self.assertRaisesRegex(ValueError, "no current session"):
            agent_util.send_message(
                "old-session",
                "hello",
                socket_dir=self.socket_dir,
                client_factory=FakeAppServerClient,
            )

    def test_waits_for_matching_turn_and_returns_final_message(self):
        FakeAppServerClient.notifications_by_socket[self.first_socket] = [
            {
                "method": "item/completed",
                "params": {
                    "threadId": "abcdef-123",
                    "turnId": "turn-id",
                    "item": {
                        "type": "agentMessage",
                        "text": "still working",
                        "phase": "commentary",
                    },
                },
            },
            {
                "method": "item/completed",
                "params": {
                    "threadId": "abcdef-123",
                    "turnId": "turn-id",
                    "item": {
                        "type": "mcpToolCall",
                        "server": "large MCP output",
                    },
                },
            },
            {
                "method": "turn/completed",
                "params": {
                    "threadId": "another-session",
                    "turn": {"id": "turn-id", "status": "completed", "items": []},
                },
            },
            {
                "method": "turn/completed",
                "params": {
                    "threadId": "abcdef-123",
                    "turn": {
                        "id": "turn-id",
                        "status": "completed",
                        "items": [
                            {
                                "type": "agentMessage",
                                "text": "still working",
                                "phase": "commentary",
                            },
                            {
                                "type": "agentMessage",
                                "text": "final answer",
                                "phase": "final_answer",
                            },
                        ],
                    },
                },
            },
        ]
        intermediate = []

        session_id, summary = agent_util.send_message(
            "abcdef",
            "hello",
            wait=True,
            on_intermediate=intermediate.append,
            socket_dir=self.socket_dir,
            client_factory=FakeAppServerClient,
        )

        self.assertEqual(session_id, "abcdef-123")
        self.assertEqual(intermediate, ["still working"])
        self.assertEqual(summary, "final answer")

    def test_wait_returns_when_turn_is_interrupted_without_a_summary(self):
        FakeAppServerClient.notifications_by_socket[self.first_socket] = [
            {
                "method": "turn/completed",
                "params": {
                    "threadId": "abcdef-123",
                    "turn": {
                        "id": "turn-id",
                        "status": "interrupted",
                        "items": [],
                    },
                },
            }
        ]

        session_id, summary = agent_util.send_message(
            "abcdef",
            "hello",
            wait=True,
            socket_dir=self.socket_dir,
            client_factory=FakeAppServerClient,
        )

        self.assertEqual(session_id, "abcdef-123")
        self.assertEqual(summary, "")

    def test_waits_for_quota_reset_before_sending(self):
        FakeAppServerClient.rate_limits_by_socket[self.first_socket] = quota_limits(
            100, 300, resets_at=1000
        )
        sleeps = []
        waits = []

        session_id, _summary = agent_util.send_message(
            "abcdef",
            "hello",
            socket_dir=self.socket_dir,
            client_factory=FakeAppServerClient,
            on_quota_wait=lambda send_at, windows: waits.append((send_at, windows)),
            sleep=sleeps.append,
            now=lambda: 100,
        )

        self.assertEqual(session_id, "abcdef-123")
        self.assertEqual(waits, [(1060.0, ("5-hour",))])
        self.assertEqual(sleeps, [960.0])
        connections = [
            client
            for client in FakeAppServerClient.instances
            if client.socket_path == self.first_socket
        ]
        self.assertEqual(len(connections), 3)
        self.assertIn(
            (
                self.first_socket,
                "turn/start",
                {
                    "threadId": "abcdef-123",
                    "input": [{"type": "text", "text": "hello"}],
                },
            ),
            FakeAppServerClient.requests,
        )

    def test_sends_immediately_when_quota_cannot_be_read(self):
        FakeAppServerClient.rate_limit_errors_by_socket[self.first_socket] = OSError(
            "no response"
        )
        waits = []

        session_id, _summary = agent_util.send_message(
            "abcdef",
            "hello",
            socket_dir=self.socket_dir,
            client_factory=FakeAppServerClient,
            on_quota_wait=lambda *_args: waits.append(True),
            sleep=lambda _delay: self.fail("slept"),
            now=lambda: 100,
        )

        self.assertEqual(session_id, "abcdef-123")
        self.assertEqual(waits, [])

    def test_sends_immediately_when_quota_format_is_unrecognized(self):
        FakeAppServerClient.rate_limits_by_socket[self.first_socket] = {
            "unexpected": "shape"
        }
        waits = []

        session_id, _summary = agent_util.send_message(
            "abcdef",
            "hello",
            socket_dir=self.socket_dir,
            client_factory=FakeAppServerClient,
            on_quota_wait=lambda *_args: waits.append(True),
            sleep=lambda _delay: self.fail("slept"),
            now=lambda: 100,
        )

        self.assertEqual(session_id, "abcdef-123")
        self.assertEqual(waits, [])


class TailMessagesTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.socket_dir = Path(self.tmp.name)
        self.socket_path = self.socket_dir / "1.sock"
        self.socket_path.touch()
        FakeAppServerClient.requests = []
        FakeAppServerClient.threads_by_socket = {
            self.socket_path: [
                {"id": "abcdef-123", "status": {"type": "idle"}},
            ]
        }
        FakeAppServerClient.items_by_socket = {
            self.socket_path: [
                {
                    "data": [
                        {
                            "turnId": "new-turn",
                            "item": {
                                "type": "agentMessage",
                                "text": "new final",
                                "phase": "final_answer",
                            },
                        },
                        {
                            "turnId": "new-turn",
                            "item": {"type": "mcpToolCall", "result": "large"},
                        },
                        {
                            "turnId": "new-turn",
                            "item": {
                                "type": "agentMessage",
                                "text": "working",
                                "phase": "commentary",
                            },
                        },
                    ],
                    "nextCursor": "older",
                },
                {
                    "data": [
                        {
                            "turnId": "new-turn",
                            "item": {
                                "type": "userMessage",
                                "content": [
                                    {"type": "text", "text": "new request"},
                                    {"type": "image", "url": "large"},
                                ],
                            },
                        },
                        {
                            "turnId": "old-turn",
                            "item": {
                                "type": "agentMessage",
                                "text": "old final",
                                "phase": None,
                            },
                        },
                    ],
                    "nextCursor": None,
                },
            ]
        }
        FakeAppServerClient.turns_by_socket = {
            self.socket_path: [
                {
                    "data": [
                        {
                            "id": "new-turn",
                            "startedAt": 200,
                            "completedAt": 210,
                        },
                        {
                            "id": "old-turn",
                            "startedAt": 100,
                            "completedAt": 110,
                        },
                    ],
                    "nextCursor": None,
                }
            ]
        }

    def test_returns_recent_messages_in_chronological_order(self):
        session_id, messages = agent_util.tail_messages(
            "abcdef",
            4,
            socket_dir=self.socket_dir,
            client_factory=FakeAppServerClient,
        )

        self.assertEqual(session_id, "abcdef-123")
        self.assertEqual(
            messages,
            [
                ("final", "old final", 110),
                ("user", "new request", 200),
                ("commentary", "working", None),
                ("final", "new final", 210),
            ],
        )

    def test_filters_message_types(self):
        _session_id, messages = agent_util.tail_messages(
            "abcdef",
            2,
            frozenset(("final",)),
            socket_dir=self.socket_dir,
            client_factory=FakeAppServerClient,
        )

        self.assertEqual(
            messages,
            [("final", "old final", 110), ("final", "new final", 210)],
        )

    def test_filters_since_including_commentary_by_turn_time(self):
        _session_id, messages = agent_util.tail_messages(
            "abcdef",
            4,
            socket_dir=self.socket_dir,
            client_factory=FakeAppServerClient,
            since=200,
        )

        self.assertEqual(
            messages,
            [
                ("user", "new request", 200),
                ("commentary", "working", None),
                ("final", "new final", 210),
            ],
        )


class WaitForAppServerSessionTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.socket_path = Path(self.tmp.name) / "1.sock"
        self.socket_path.touch()
        FakeAppServerClient.requests = []
        FakeAppServerClient.turns_by_socket = {
            self.socket_path: [
                {
                    "data": [{"id": "turn-id", "status": "inProgress", "items": []}],
                    "nextCursor": None,
                }
            ]
        }
        FakeAppServerClient.notifications_by_socket = {
            self.socket_path: [
                {
                    "method": "item/completed",
                    "params": {
                        "threadId": "abcdef-123",
                        "turnId": "turn-id",
                        "item": {
                            "type": "agentMessage",
                            "text": "working",
                            "phase": "commentary",
                        },
                    },
                },
                {
                    "method": "turn/completed",
                    "params": {
                        "threadId": "abcdef-123",
                        "turn": {
                            "id": "turn-id",
                            "status": "completed",
                            "items": [
                                {
                                    "type": "agentMessage",
                                    "text": "done",
                                    "phase": "final_answer",
                                }
                            ],
                        },
                    },
                },
            ]
        }

    def test_streams_active_turn_and_returns_final_message(self):
        intermediate = []

        session_id, summary = agent_util.wait_for_app_server_session(
            {
                "session_id": "abcdef-123",
                "app_server_socket": self.socket_path,
            },
            intermediate.append,
            FakeAppServerClient,
        )

        self.assertEqual(session_id, "abcdef-123")
        self.assertEqual(intermediate, ["working"])
        self.assertEqual(summary, "done")
        self.assertIn(
            (
                self.socket_path,
                "thread/turns/list",
                {
                    "threadId": "abcdef-123",
                    "limit": 1,
                    "sortDirection": "desc",
                    "itemsView": "summary",
                },
            ),
            FakeAppServerClient.requests,
        )


class MessageTextTest(unittest.TestCase):
    def test_joins_command_line_words(self):
        self.assertEqual(agent_util.message_text(["hello", "there"]), "hello there")

    def test_reads_entire_message_from_stdin(self):
        self.assertEqual(
            agent_util.message_text([], io.StringIO("first line\nsecond line\n")),
            "first line\nsecond line\n",
        )

    def test_rejects_empty_stdin(self):
        with self.assertRaisesRegex(ValueError, "arguments or stdin"):
            agent_util.message_text([], io.StringIO("\n"))


class SendCommandTest(unittest.TestCase):
    def test_announces_quota_wait_on_stderr(self):
        def fake_send(_session, _message, _wait, on_intermediate, on_quota_wait):
            on_quota_wait(1000, ("5-hour",))
            return "abcdef", None

        stderr = io.StringIO()
        with (
            mock.patch.object(agent_util, "send_message", fake_send),
            mock.patch.object(
                agent_util.sys, "argv", ["agent-util", "send", "abc", "hello"]
            ),
            mock.patch.object(agent_util.sys, "stderr", stderr),
            mock.patch.object(agent_util.sys, "stdout", io.StringIO()),
        ):
            self.assertEqual(agent_util.main(), 0)

        self.assertIn("5-hour usage exhausted", stderr.getvalue())
        self.assertIn("auto-waiting until", stderr.getvalue())
        self.assertIn("to send message", stderr.getvalue())


class ParseArgsTest(unittest.TestCase):
    def test_timestamps_are_enabled_by_default(self):
        for argv in (
            ["agent-util", "tail", "abc"],
            ["agent-util", "send", "abc", "hello"],
            ["agent-util", "wait", "abc"],
        ):
            with self.subTest(argv=argv), mock.patch.object(
                agent_util.sys, "argv", argv
            ):
                self.assertTrue(agent_util.parse_args().timestamp)

    def test_no_timestamp_disables_timestamps(self):
        for argv in (
            ["agent-util", "tail", "abc", "--no-timestamp"],
            ["agent-util", "send", "abc", "hello", "--no-timestamp"],
            ["agent-util", "wait", "abc", "--no-timestamp"],
        ):
            with self.subTest(argv=argv), mock.patch.object(
                agent_util.sys, "argv", argv
            ):
                self.assertFalse(agent_util.parse_args().timestamp)

    def test_since_accepts_displayed_local_timestamp(self):
        argv = ["agent-util", "tail", "abc", "--since", "[2026-09-21 17:44:30]"]
        with mock.patch.object(agent_util.sys, "argv", argv):
            args = agent_util.parse_args()

        self.assertEqual(
            agent_util.local_timestamp(args.since),
            "2026-09-21 17:44:30",
        )


if __name__ == "__main__":
    unittest.main()
