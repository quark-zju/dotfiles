import os
import io
import json as json_alias
import shlex
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import xml.etree.ElementTree as element_tree
from pathlib import Path
from unittest import mock

LIB_DIR = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(LIB_DIR))

import ssh_sync  # noqa: E402


class ShortenLinuxArgvTest(unittest.TestCase):
    @unittest.skipUnless(sys.platform.startswith("linux"), "requires Linux /proc")
    def test_replaces_process_arguments(self):
        source = (
            "import ssh_sync;"
            "ssh_sync._shorten_linux_argv('ssh-sync test');"
            "print(open('/proc/self/cmdline', 'rb').read().rstrip(b'\\0'))"
        )
        environment = os.environ.copy()
        environment["PYTHONPATH"] = str(LIB_DIR)

        output = subprocess.check_output(
            [sys.executable, "-c", source], env=environment, text=True
        )

        self.assertEqual(output.strip(), "b'ssh-sync test'")

    def test_worker_title_describes_function_and_peer(self):
        request = {
            "function": {"kind": "call", "name": "collect_status"},
            "peer_name": "laptop",
        }
        with mock.patch.object(ssh_sync, "_shorten_linux_argv") as shorten:
            ssh_sync._shorten_worker_argv(request, "call")

        shorten.assert_called_once_with("ssh-sync call collect_status from laptop")

    def test_worker_title_describes_source(self):
        request = {"function": {"kind": "exec"}}
        with mock.patch.object(ssh_sync, "_shorten_linux_argv") as shorten:
            ssh_sync._shorten_worker_argv(request, "call")

        shorten.assert_called_once_with("ssh-sync call source")


class InstallUploadedSourceTest(unittest.TestCase):
    def test_returns_installed_source_path(self):
        with tempfile.TemporaryDirectory() as root:
            site_packages = os.path.join(root, "site-packages")
            home = os.path.join(root, "home")
            with mock.patch(
                "site.getusersitepackages", return_value=site_packages
            ), mock.patch.dict(os.environ, {"HOME": home}):
                installed = ssh_sync._install_uploaded_source("source\n")

            self.assertEqual(installed, os.path.join(site_packages, "ssh_sync.py"))
            self.assertEqual(Path(installed).read_text(), "source\n")
            self.assertEqual(
                os.path.realpath(os.path.join(home, ".local/bin/ssh_sync.py")),
                installed,
            )


class SessionBootstrapTest(unittest.TestCase):
    def test_checks_install_then_starts_agent_with_short_command(self):
        digest = "00" * 32
        reader = mock.Mock()
        reader.recv.return_value = {"operation": "hello", "agent_digest": digest}
        with mock.patch.object(
            ssh_sync, "_start_transport", side_effect=[(10, 20), (11, 21)]
        ) as start, mock.patch.object(
            ssh_sync, "_stop_transport"
        ) as stop, mock.patch.object(
            ssh_sync, "_read_until", side_effect=[b"", b""]
        ), mock.patch.object(
            ssh_sync, "_read_fd", return_value=b"C"
        ), mock.patch.object(
            ssh_sync, "_write_all"
        ), mock.patch.object(
            ssh_sync, "_FrameReader", return_value=reader
        ), mock.patch.object(
            ssh_sync, "_Multiplexer"
        ), mock.patch.object(
            ssh_sync, "_peer_name", return_value="laptop"
        ):
            session = ssh_sync._Session(
                "remote",
                b"entire agent source",
                digest,
                "et {host} {command}",
                "python3",
                ssh_sync._DEFAULT_MAX_FRAME,
            )
            bootstrap_command = start.call_args_list[0].args[2]
            agent_command = start.call_args_list[1].args[2]
            self.assertEqual(start.call_count, 2)
            self.assertIn(ssh_sync._BOOTSTRAP_SOURCE, bootstrap_command)
            self.assertIn("~/.local/bin/ssh_sync.py _remote_agent", agent_command)
            self.assertNotIn("entire agent source", agent_command)
            stop.assert_called_once_with(10, 20)
            session.close()
            stop.assert_called_with(11, 21)


class Control:
    def __init__(self):
        self.cancelled = threading.Event()


class ListHostsTest(unittest.TestCase):
    def test_returns_sorted_hosts_and_skips_stale_sockets(self):
        infos = {
            "first.sock": {"ok": True, "host": "zebra"},
            "second.sock": None,
            "third.sock": {"ok": False},
            "fourth.sock": {"ok": True, "host": "alpha"},
        }

        sockets = mock.patch.object(ssh_sync, "_daemon_sockets", return_value=infos)
        command = mock.patch.object(
            ssh_sync,
            "_daemon_command",
            side_effect=lambda address, operation: infos[address],
        )
        with sockets, command as daemon_command:
            self.assertEqual(ssh_sync.list_hosts(), ["alpha", "zebra"])

        self.assertEqual(
            daemon_command.call_args_list,
            [mock.call(address, "info") for address in infos],
        )


class DaemonControlTest(unittest.TestCase):
    def test_command_bounds_socket_connection(self):
        client = mock.Mock()
        client.connect.side_effect = ssh_sync.socket.timeout
        with mock.patch.object(ssh_sync.socket, "socket", return_value=client):
            self.assertIsNone(
                ssh_sync._daemon_command("unresponsive.sock", "info", timeout=0.05)
            )

        client.settimeout.assert_called_once_with(0.05)
        client.close.assert_called_once_with()

    def test_bind_replaces_socket_that_accepts_but_does_not_answer(self):
        with tempfile.TemporaryDirectory() as runtime_dir:
            address = os.path.join(runtime_dir, "control.sock")
            old_server, old_identity = ssh_sync._bind_server(address)
            request_received = threading.Event()
            release = threading.Event()

            def ignore_request():
                client, _ = old_server.accept()
                connection = ssh_sync.Connection(client.detach())
                connection.recv()
                request_received.set()
                release.wait(1)
                connection.close()

            thread = threading.Thread(target=ignore_request, daemon=True)
            thread.start()
            try:
                with mock.patch.object(ssh_sync, "_CONTROL_TIMEOUT", 0.05):
                    new_server, new_identity = ssh_sync._bind_server(address)
                self.assertTrue(request_received.wait(1))
                self.assertNotEqual(new_identity, old_identity)
            finally:
                release.set()
                old_server.close()
                new_server.close()
                thread.join(1)

    def test_connect_waits_for_daemon_to_answer(self):
        endpoint = {
            "ok": True,
            "kind": "outbound",
            "code_hash": "hash",
            "protocol_version": 1,
        }
        connection = mock.Mock()
        with tempfile.TemporaryDirectory() as runtime_dir, mock.patch.object(
            ssh_sync, "_runtime_dir", return_value=runtime_dir
        ), mock.patch.object(
            ssh_sync,
            "_daemon_command",
            side_effect=[None, None, endpoint],
        ) as command, mock.patch.object(
            ssh_sync, "Client", return_value=connection
        ) as client, mock.patch.object(
            ssh_sync.subprocess, "Popen"
        ), mock.patch.object(
            ssh_sync.time, "sleep"
        ):
            address = ssh_sync._socket_path("host")
            result = ssh_sync._connect_daemon("host", "hash", lambda: "transport")

        self.assertEqual(result, (connection, endpoint, "transport"))
        self.assertEqual(command.call_count, 3)
        client.assert_called_once_with(address, family="AF_UNIX")


class ExecCommandTest(unittest.TestCase):
    def test_uses_first_running_host_by_default(self):
        args = ssh_sync._command_parser().parse_args(["exec", "result = 42"])
        with mock.patch.object(
            ssh_sync, "list_hosts", return_value=["first", "second"]
        ), mock.patch.object(ssh_sync, "call_remote", return_value=None) as call:
            ssh_sync._exec_main(args)

        call.assert_called_once_with("first", "result = 42", call_timeout=None)

    def test_treats_simple_command_name_as_shell(self):
        args = ssh_sync._command_parser().parse_args(
            ["exec", "--host", "remote", "hostname"]
        )
        process = mock.MagicMock()
        process.forward_stdio.return_value = 7
        opened = mock.MagicMock()
        opened.__enter__.return_value = process
        with mock.patch.object(
            ssh_sync, "open_process", return_value=opened
        ) as open_process:
            returncode = ssh_sync._exec_main(args)

        open_process.assert_called_once_with(
            "remote", ["sh", "-c", "hostname"], call_timeout=None
        )
        process.forward_stdio.assert_called_once_with(
            sys.stdin.buffer, sys.stdout.buffer, sys.stderr.buffer
        )
        self.assertEqual(returncode, 7)

    def test_parses_other_source_without_whitespace_as_python(self):
        args = ssh_sync._command_parser().parse_args(
            ["exec", "--host", "remote", "foo-bar"]
        )
        with mock.patch.object(ssh_sync, "call_remote", return_value=None) as call:
            ssh_sync._exec_main(args)

        call.assert_called_once_with("remote", "foo-bar", call_timeout=None)


class RsyncCommandTest(unittest.TestCase):
    def test_resolves_host_selectors(self):
        hosts = ["first", "a@dev", "a@dev-long", "b@dev-long"]
        self.assertEqual(ssh_sync._rsync_host("", hosts), "first")
        self.assertEqual(ssh_sync._rsync_host("dev", hosts), "a@dev")
        self.assertEqual(ssh_sync._rsync_host("a@long", hosts), "a@dev-long")
        with self.assertRaisesRegex(ValueError, "ambiguous host"):
            ssh_sync._rsync_host("long", hosts)
        with self.assertRaisesRegex(ValueError, "no running"):
            ssh_sync._rsync_host("missing", hosts)

    def test_mirrors_tilde_and_preserves_remote_expansion(self):
        with mock.patch.dict(
            os.environ, HOME="/local-home", RSYNC_RSH="ssh"
        ), mock.patch.object(
            ssh_sync, "list_hosts", return_value=["user@dev"],
        ), mock.patch.object(
            ssh_sync.subprocess, "run", return_value=mock.Mock(returncode=7)
        ) as run:
            self.assertEqual(ssh_sync._rsync_main(["-av", "~/a.py"]), 7)
            run.assert_called_once_with(
                ["rsync", "-av", "--", "/local-home/a.py", "user@dev:~/a.py"]
            )
            run.reset_mock()
            self.assertEqual(ssh_sync._rsync_main(["dev:~/a.py"]), 7)
            run.assert_called_once_with(
                ["rsync", "--", "user@dev:~/a.py", "/local-home/a.py"]
            )

    def test_prints_shell_quoted_options_and_multiple_paths(self):
        with mock.patch.dict(os.environ, RSYNC_RSH=""), mock.patch.object(
            ssh_sync, "list_hosts", return_value=["user@dev"]
        ), mock.patch.object(ssh_sync.subprocess, "run") as run, mock.patch.object(
            sys, "stdout", new_callable=io.StringIO
        ) as stdout:
            status = ssh_sync._rsync_main(
                ["--print-command", "-a", "--exclude", "*.tmp", "--", "a b", "c/", ":dst/"]
            )

        self.assertEqual(status, 0)
        argv = shlex.split(stdout.getvalue())
        self.assertEqual(argv[:2], ["rsync", "-e"])
        self.assertEqual(
            shlex.split(argv[2]), [sys.executable, ssh_sync.__file__, "_rsync_rsh"]
        )
        self.assertEqual(
            argv[3:], ["-a", "--exclude", "*.tmp", "--", "a b", "c/", "user@dev:dst/"]
        )
        run.assert_not_called()

    def test_remote_shell_forwards_rsync_command_and_status(self):
        with mock.patch.object(ssh_sync, "open_process") as open_process:
            process = open_process.return_value.__enter__.return_value
            process.forward_stdio.return_value = 23
            status = ssh_sync._rsync_rsh(
                ["-l", "user", "dev", "rsync", "--server", ".", r"~/a\ b"]
            )

        open_process.assert_called_once_with(
            "user@dev", ["sh", "-c", r"cd && rsync --server . ~/a\ b"]
        )
        process.forward_stdio.assert_called_once_with(
            sys.stdin.buffer, sys.stdout.buffer, sys.stderr.buffer
        )
        self.assertEqual(status, 23)

    def test_rejects_invalid_directions_and_implicit_relative_paths(self):
        cases = [
            ("local",),
            (":relative",),
            ("local", "other"),
            (":remote", ":other"),
            (":remote", "local", "destination"),
        ]
        with mock.patch.object(ssh_sync, "list_hosts") as list_hosts:
            for paths in cases:
                with self.subTest(paths=paths), self.assertRaises(ValueError):
                    ssh_sync._rsync_main(paths)
        list_hosts.assert_not_called()


def values(count):
    import sys

    print("stdout text")
    print("stderr text", file=sys.stderr)
    for value in range(count):
        yield {"value": value, "bytes": bytes([value])}
    return "finished"


def slow_values():
    import time

    yield "first"
    time.sleep(60)


def stdlib_basename(path):
    return os.path.basename(path)


def stdlib_globals(path):
    return (
        stdlib_basename(path),
        json_alias.dumps({"value": 1}),
        element_tree.fromstring("<root/>").tag,
    )


def stdlib_values():
    yield stdlib_globals("/a/b")
    return sys.version_info.major


def named_global():
    return os


class FunctionGlobalsTest(unittest.TestCase):
    def run_function(self, function, *args):
        request = {
            "request_id": "test",
            "function": ssh_sync._function_spec(function),
            "args": args,
            "kwargs": {},
            "timeout": 5,
        }
        response = ssh_sync._run_worker(
            request, [sys.executable, ssh_sync.__file__, "_remote_worker"]
        )
        self.assertTrue(response["ok"], response)
        return response["value"]

    def test_reimports_stdlib_globals_aliases_and_submodules(self):
        self.assertEqual(
            self.run_function(stdlib_globals, "/a/b"),
            ("b", '{"value": 1}', "root"),
        )

    def test_stdlib_name_with_ordinary_value_is_captured(self):
        with mock.patch.dict(globals(), {"os": "ordinary value"}):
            self.assertEqual(self.run_function(named_global), "ordinary value")

    def test_rejects_non_stdlib_module_and_imported_class(self):
        for value in (ssh_sync, Path):
            with self.subTest(value=value):
                with mock.patch.dict(globals(), {"os": value}):
                    with self.assertRaisesRegex(TypeError, "non-builtin globals: os"):
                        ssh_sync._function_spec(named_global)

    def test_undefined_stdlib_name_is_rejected(self):
        with mock.patch.dict(globals()):
            del globals()["os"]
            with self.assertRaisesRegex(TypeError, "non-builtin globals: os"):
                ssh_sync._function_spec(named_global)


class IteratorWorkerTest(unittest.TestCase):
    def request(self, function, *args, timeout=5):
        return {
            "request_id": "test",
            "function": ssh_sync._function_spec(function),
            "args": args,
            "kwargs": {},
            "timeout": timeout,
            "max_frame": ssh_sync._DEFAULT_MAX_FRAME,
        }

    def run_iterator(self, request, control=None):
        if control is None:
            control = Control()
        worker = [sys.executable, ssh_sync.__file__, "_remote_iterator"]
        return ssh_sync._run_iterator(request, worker, control)

    def test_yields_values_and_captures_output(self):
        responses = list(self.run_iterator(self.request(values, 3)))

        self.assertEqual(
            [response["value"] for response in responses[:-1]],
            [
                {"value": 0, "bytes": b"\0"},
                {"value": 1, "bytes": b"\1"},
                {"value": 2, "bytes": b"\2"},
            ],
        )
        self.assertEqual(responses[-1]["stream_event"], "end")
        self.assertTrue(responses[-1]["ok"])
        self.assertEqual(responses[-1]["value"], "finished")
        self.assertEqual(responses[-1]["stdout"], b"stdout text\n")
        self.assertEqual(responses[-1]["stderr"], b"stderr text\n")

    def test_reimports_stdlib_globals_in_iterator(self):
        responses = list(self.run_iterator(self.request(stdlib_values)))

        self.assertEqual(responses[0]["value"], ("b", '{"value": 1}', "root"))
        self.assertTrue(responses[-1]["ok"], responses[-1])
        self.assertEqual(responses[-1]["value"], sys.version_info.major)

    def test_cancel_terminates_worker(self):
        control = Control()
        responses = self.run_iterator(self.request(slow_values), control)

        self.assertEqual(next(responses)["value"], "first")
        control.cancelled.set()
        final = next(responses)
        self.assertEqual(final["stream_event"], "end")
        self.assertTrue(final["cancelled"])
        with self.assertRaises(StopIteration):
            next(responses)


class ProcessWorkerTest(unittest.TestCase):
    def test_streams_stdin_stdout_stderr_and_exit_status(self):
        control = ssh_sync._IncomingStream()
        request = {
            "argv": [
                sys.executable,
                "-c",
                "import sys; data = sys.stdin.buffer.read(); "
                "sys.stdout.buffer.write(data.upper()); "
                "sys.stderr.buffer.write(b'notice')",
            ],
            "cwd": None,
            "env": None,
            "timeout": 5,
        }
        control.deliver({"operation": "stream_input", "data": b"hello"})
        control.deliver({"operation": "stream_eof"})

        responses = list(ssh_sync._run_process(request, control))

        stdout = b"".join(
            event["data"] for event in responses if event["stream_event"] == "stdout"
        )
        stderr = b"".join(
            event["data"] for event in responses if event["stream_event"] == "stderr"
        )
        self.assertEqual(stdout, b"HELLO")
        self.assertEqual(stderr, b"notice")
        self.assertEqual(
            responses[-1], {"stream_event": "end", "ok": True, "returncode": 0}
        )

    def test_cancel_terminates_process(self):
        control = ssh_sync._IncomingStream()
        request = {
            "argv": [
                sys.executable,
                "-u",
                "-c",
                "import os,time; print(os.getpid()); time.sleep(60)",
            ],
            "cwd": None,
            "env": None,
            "timeout": 5,
        }
        responses = ssh_sync._run_process(request, control)
        pid = int(next(responses)["data"])

        control.cancelled.set()
        final = next(responses)

        self.assertTrue(final["cancelled"])
        with self.assertRaises(StopIteration):
            next(responses)
        with self.assertRaises(ProcessLookupError):
            os.kill(pid, 0)

    def test_timeout_terminates_process(self):
        control = ssh_sync._IncomingStream()
        request = {
            "argv": [sys.executable, "-c", "import time; time.sleep(60)"],
            "cwd": None,
            "env": None,
            "timeout": 0.05,
        }

        responses = list(ssh_sync._run_process(request, control))

        self.assertTrue(responses[-1]["timeout"])


class ServerConcurrencyTest(unittest.TestCase):
    class Stream:
        def __init__(self):
            self.closed = threading.Event()

        def receive(self, timeout=None):
            self.closed.wait(timeout)
            return None

        def send(self, _operation, **_values):
            pass

        def close(self, cancel=False):
            self.closed.set()

    class Multiplexer:
        def __init__(self):
            self.closed = threading.Event()
            self.call_started = threading.Event()
            self.release_call = threading.Event()
            self.opened = threading.Event()
            self.stream = ServerConcurrencyTest.Stream()

        def request(self, _request, _deadline):
            self.call_started.set()
            if not self.release_call.wait(2):
                raise TimeoutError("test call was not released")
            return {"ok": True}

        def open_stream(self, _request):
            self.opened.set()
            return self.stream

    def test_peer_answers_control_request_while_call_is_blocked(self):
        with tempfile.TemporaryDirectory() as runtime_dir:
            with mock.patch.object(ssh_sync, "_runtime_dir", return_value=runtime_dir):
                peer_name = "test-peer"
                server, socket_identity = ssh_sync._bind_server(
                    ssh_sync._socket_path(peer_name)
                )
                multiplexer = self.Multiplexer()
                server_thread = threading.Thread(
                    target=ssh_sync._serve_peer,
                    args=(server, socket_identity, peer_name, "test-hash", multiplexer),
                    daemon=True,
                )
                server_thread.start()

                call = ssh_sync.Client(
                    ssh_sync._socket_path(peer_name), family="AF_UNIX"
                )
                call.send(
                    {
                        "operation": "call",
                        "host": peer_name,
                        "request_id": "call",
                        "function": {},
                        "args": (),
                        "kwargs": {},
                        "timeout": None,
                    }
                )
                self.assertTrue(multiplexer.call_started.wait(1))

                control = ssh_sync.Client(
                    ssh_sync._socket_path(peer_name), family="AF_UNIX"
                )
                control.send({"operation": "info"})
                self.assertTrue(control.poll(1))
                self.assertTrue(control.recv()["ok"])
                control.close()

                multiplexer.release_call.set()
                self.assertTrue(call.recv()["ok"])
                call.close()

                stream = ssh_sync.Client(
                    ssh_sync._socket_path(peer_name), family="AF_UNIX"
                )
                stream.send(
                    {
                        "operation": "process",
                        "host": peer_name,
                        "request_id": "stream",
                        "argv": ["true"],
                        "cwd": None,
                        "env": None,
                        "timeout": None,
                    }
                )
                self.assertTrue(multiplexer.opened.wait(1))

                control = ssh_sync.Client(
                    ssh_sync._socket_path(peer_name), family="AF_UNIX"
                )
                control.send({"operation": "info"})
                self.assertTrue(control.poll(1))
                self.assertTrue(control.recv()["ok"])
                control.close()

                stream.send({"operation": "stream_cancel"})
                stream.close()
                self.assertTrue(multiplexer.stream.closed.wait(1))

                control = ssh_sync.Client(
                    ssh_sync._socket_path(peer_name), family="AF_UNIX"
                )
                control.send({"operation": "stop"})
                self.assertTrue(control.recv()["ok"])
                control.close()
                server_thread.join(2)
                self.assertFalse(server_thread.is_alive())

    def test_daemon_answers_info_while_session_startup_is_blocked(self):
        session_started = threading.Event()
        release_session = threading.Event()
        errors = []

        class Session:
            def __init__(
                self,
                _host,
                _agent_source,
                digest,
                transport_command,
                remote_python,
                max_frame,
                _deadline,
            ):
                self.digest = digest
                self.transport_command = transport_command
                self.remote_python = remote_python
                self.max_frame = max_frame
                session_started.set()
                release_session.wait()

            def call(self, _request, _worker_timeout, _response_deadline):
                return {"ok": True}

            def close(self):
                pass

        with tempfile.TemporaryDirectory() as runtime_dir:
            host = "test-host"
            address = os.path.join(
                runtime_dir, "control", ssh_sync._host_key(host) + ".sock"
            )

            def drive_clients():
                try:
                    deadline = time.monotonic() + 2
                    while not os.path.exists(address):
                        if time.monotonic() >= deadline:
                            raise TimeoutError("daemon socket was not created")
                        time.sleep(0.01)
                    call = ssh_sync.Client(address, family="AF_UNIX")
                    call.send(
                        {
                            "operation": "call",
                            "host": host,
                            "request_id": "call",
                            "function": {},
                            "args": (),
                            "kwargs": {},
                            "agent_source": b"source",
                            "agent_digest": "digest",
                            "transport_command": "transport",
                            "remote_python": "python",
                            "max_frame": 65536,
                            "timeout": None,
                        }
                    )
                    if not session_started.wait(1):
                        raise TimeoutError("session startup did not begin")

                    info = ssh_sync.Client(address, family="AF_UNIX")
                    info.send({"operation": "info"})
                    if not info.poll(1):
                        raise TimeoutError("daemon did not answer info")
                    if not info.recv()["ok"]:
                        raise AssertionError("daemon info failed")
                    info.close()

                    release_session.set()
                    if not call.recv()["ok"]:
                        raise AssertionError("daemon call failed")
                    call.close()

                    stop = ssh_sync.Client(address, family="AF_UNIX")
                    stop.send({"operation": "stop"})
                    if not stop.recv()["ok"]:
                        raise AssertionError("daemon stop failed")
                    stop.close()
                except BaseException as error:
                    errors.append(error)
                    release_session.set()

            client_thread = threading.Thread(target=drive_clients, daemon=True)
            client_thread.start()
            with mock.patch.object(
                ssh_sync, "_runtime_dir", return_value=runtime_dir
            ), mock.patch.object(ssh_sync, "_Session", Session), mock.patch(
                "signal.signal"
            ), mock.patch(
                "signal.setitimer"
            ):
                ssh_sync._run_daemon(host, "test-hash")
            client_thread.join(2)

        self.assertFalse(client_thread.is_alive())
        self.assertEqual(errors, [])


class RemoteProcessTest(unittest.TestCase):
    class Connection:
        def __init__(self, responses):
            self.responses = iter(responses)
            self.sent = []
            self.closed = False

        def send(self, value):
            self.sent.append(value)

        def poll(self, _timeout=None):
            return True

        def recv(self):
            return next(self.responses)

        def close(self):
            self.closed = True

    def test_chunks_input_and_iterates_output(self):
        connection = self.Connection(
            [
                {"stream_event": "stdout", "data": b"output"},
                {"stream_event": "end", "ok": True, "returncode": 7},
            ]
        )
        process = ssh_sync.RemoteProcess(connection, timeout=None)

        process.send(b"x" * (ssh_sync._STREAM_CHUNK_SIZE + 1))
        process.close_stdin()
        events = list(process)

        self.assertEqual(
            [(event.stream, event.data) for event in events], [("stdout", b"output")]
        )
        self.assertEqual(process.returncode, 7)
        self.assertEqual(
            [len(message["data"]) for message in connection.sent[:-1]],
            [ssh_sync._STREAM_CHUNK_SIZE, 1],
        )
        self.assertEqual(connection.sent[-1], {"operation": "stream_eof"})
        self.assertTrue(connection.closed)

    def test_communicate(self):
        connection = self.Connection(
            [
                {"stream_event": "stderr", "data": b"warning"},
                {"stream_event": "stdout", "data": b"result"},
                {"stream_event": "end", "ok": True, "returncode": 0},
            ]
        )
        process = ssh_sync.RemoteProcess(connection, timeout=None)

        stdout, stderr = process.communicate(b"input")

        self.assertEqual(stdout, b"result")
        self.assertEqual(stderr, b"warning")
        self.assertEqual(process.returncode, 0)
        self.assertEqual(
            connection.sent,
            [
                {"operation": "stream_input", "data": b"input"},
                {"operation": "stream_eof"},
            ],
        )

    def test_forward_stdio_closes_unpollable_stdin(self):
        connection = self.Connection(
            [
                {"stream_event": "stdout", "data": b"result"},
                {"stream_event": "end", "ok": True, "returncode": 0},
            ]
        )
        connection.fileno = mock.Mock(return_value=10)
        process = ssh_sync.RemoteProcess(connection, timeout=None)
        stdin = mock.Mock()
        stdin.fileno.side_effect = PermissionError(1, "Operation not permitted")
        selector = mock.MagicMock()
        selector.select.return_value = [(mock.Mock(data="remote"), None)]

        with mock.patch("selectors.DefaultSelector", return_value=selector):
            stdout = io.BytesIO()
            returncode = process.forward_stdio(stdin, stdout, io.BytesIO())

        self.assertEqual(returncode, 0)
        self.assertEqual(stdout.getvalue(), b"result")
        self.assertEqual(connection.sent, [{"operation": "stream_eof"}])


if __name__ == "__main__":
    unittest.main()
