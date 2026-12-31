#!/usr/bin/env python3
# (authored by agents unless marked 🧑) Run: python3 test_command_limits.py
import concurrent.futures
import importlib.machinery
import importlib.util
import json
import os
import re
import signal
import subprocess
import tempfile
import time
import unittest

PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "bin", "command-limits")
loader = importlib.machinery.SourceFileLoader("command_limits", PATH)
limits = importlib.util.module_from_spec(importlib.util.spec_from_loader("command_limits", loader))
import sys

sys.dont_write_bytecode = True
loader.exec_module(limits)


def run(command, **options):
    return subprocess.run([PATH, "run", command], capture_output=True, text=True, **options)


def hook(event):
    done = subprocess.run([PATH, "hook"], input=json.dumps(event), capture_output=True, text=True)
    assert done.returncode == 0, done
    return json.loads(done.stdout)["hookSpecificOutput"] if done.stdout else None


def pre(command):
    return hook({"hook_event_name": "PreToolUse", "tool_name": "Bash", "tool_input": {"command": command}})


def post(command, stdout, **more):
    response = {"stdout": stdout, "stderr": "", "interrupted": False, **more}
    event = {"hook_event_name": "PostToolUse", "tool_name": "Bash", "tool_input": {"command": command}, "tool_response": response}
    return hook(event)


class Run(unittest.TestCase):
    def test_short_output_and_status_pass_through(self):
        done = run("echo a; echo b >&2; exit 3")
        self.assertEqual((done.stdout, done.returncode), ("a\nb\n", 3))
        self.assertEqual(run("cat", input="hi").stdout, "hi")
        self.assertEqual(run("kill -9 $$").returncode, 137)

    def test_long_output_is_cut_and_saved(self):
        done = run("seq 1 5000")
        self.assertLess(len(done.stdout), 9300)
        self.assertTrue(done.stdout.startswith("1\n2\n") and done.stdout.endswith("4999\n5000\n"))
        path = re.search(r"whole output: (\S+)", done.stdout)[1]
        with open(path) as file:
            self.assertEqual(file.read(), "".join(f"{i}\n" for i in range(1, 5001)))
        self.assertEqual(os.stat(path).st_mode & 0o777, 0o600)
        os.unlink(path)

    def test_output_just_within_the_limit_is_whole(self):
        self.assertEqual(run("printf %09000d 0").stdout, "0" * 9000)

    def test_instruction_pages_are_whole(self):
        self.assertEqual(len(run("printf %020000d 0 # getagentsmd").stdout), 20000)

    def test_background_children_do_not_hold_the_command(self):
        start = time.monotonic()
        self.assertEqual(run("sleep 5 & echo x").stdout, "x\n")
        self.assertLess(time.monotonic() - start, 3)

    def in_1_s(self, command, **env):
        script = f"import sys; sys.argv=['x','run',sys.argv[1]]; g={{'__name__':'m','__file__':{PATH!r}}}; exec(open({PATH!r}).read(), g); g['LIMIT_S']=1; g['main']()"
        done = subprocess.run(["python3", "-c", script, command], capture_output=True, text=True, env={**os.environ, **env})
        self.assertEqual(done.returncode, 124, done)
        self.assertIn("begun", done.stdout)
        self.assertIn("stopped after 1 s", done.stdout)
        self.assertNotIn("never", done.stdout)

    def test_stopped_with_all_it_started(self):
        with tempfile.TemporaryDirectory() as folder:
            self.in_1_s(f"echo begun; (sleep 3; touch {folder}/late); echo never")
            time.sleep(2.5)
            self.assertEqual(os.listdir(folder), [])

    def test_a_child_that_ignores_the_signal_is_killed(self):
        with tempfile.TemporaryDirectory() as folder:
            self.in_1_s(f"echo begun; bash -c 'trap \"\" TERM; echo $$ > {folder}/pid; while :; do sleep 0.2; done' & wait; echo never")
            time.sleep(0.5)
            with open(f"{folder}/pid") as file:
                state = subprocess.run(["ps", "-o", "stat=", "-p", file.read().strip()], capture_output=True, text=True).stdout
            self.assertIn(state.strip()[:1], ("", "Z"))  # gone, or dead and not yet collected: under an agent's runner nobody collects it

    def survives(self, what, command):
        """Whether COMMAND goes on after the process group of the wrapper got the signal WHAT."""
        with tempfile.TemporaryDirectory() as folder:
            wrapper = subprocess.Popen([PATH, "run", command.replace("PIDFILE", f"{folder}/pid")], start_new_session=True, stdout=subprocess.DEVNULL)
            deadline = time.monotonic() + 20
            while not os.path.exists(f"{folder}/pid") or not os.path.getsize(f"{folder}/pid"):
                if time.monotonic() > deadline:
                    os.killpg(wrapper.pid, signal.SIGKILL)
                    self.fail(f"never began: {command}")
                time.sleep(0.05)
            os.killpg(wrapper.pid, what)
            wrapper.wait()
            time.sleep(3.5)
            with open(f"{folder}/pid") as file:
                pid = file.read().strip()
        state = subprocess.run(["ps", "-o", "stat=", "-p", pid], capture_output=True, text=True).stdout.strip()
        if alive := state[:1] not in ("", "Z"):
            os.kill(int(pid), signal.SIGKILL)
        return alive

    def test_the_command_ends_with_the_wrapper(self):
        own_group = "timeout 60 bash -c 'echo $$ > PIDFILE; exec sleep 50'"
        deaf = "timeout 60 bash -c 'trap \"\" TERM; echo $$ > PIDFILE; while :; do sleep 0.2; done'"
        unmarked = deaf.replace("bash", "env -i bash", 1)  # as Apple's programs look on macOS
        # Python, since macOS has no `setsid` program
        daemon = "python3 -c 'import os; os.fork() and os._exit(0); os.setsid(); open(\"PIDFILE\", \"w\").write(str(os.getpid())); os.execvp(\"sleep\", [\"sleep\", \"50\"])' & sleep 50"
        cases = [(signal.SIGTERM, own_group), (signal.SIGKILL, own_group), (signal.SIGKILL, deaf), (signal.SIGKILL, unmarked), (signal.SIGKILL, daemon)]
        with concurrent.futures.ThreadPoolExecutor() as pool:
            self.assertEqual(list(pool.map(lambda case: self.survives(*case), cases)), [False, False, False, False, True])

    def test_a_background_child_outlives_a_command_that_ended(self):
        pid = run("sleep 50 >/dev/null 2>&1 & echo $!").stdout.strip()
        time.sleep(1)
        os.kill(int(pid), signal.SIGKILL)  # fails if it is gone

    def test_the_time_limit_holds_where_no_file_can_be_written(self):
        with tempfile.NamedTemporaryFile() as file:  # a folder below a file cannot exist
            broken = "import tempfile; tempfile.gettempdir = lambda: " + repr(file.name)
            with tempfile.TemporaryDirectory() as site:
                with open(f"{site}/sitecustomize.py", "w") as custom:
                    custom.write(broken)
                self.in_1_s("echo begun; sleep 9; echo never", PYTHONPATH=site)
                self.assertEqual(run("exit 4", env={**os.environ, "PYTHONPATH": site}).returncode, 4)


class Masking(unittest.TestCase):
    """With a store of made-up secrets, in a home folder of its own."""

    SECRET = os.path.expanduser(os.environ.get("SECRET_PROGRAM", "~/.local/bin/secret"))

    def setUp(self):
        if not os.path.exists(self.SECRET):
            self.skipTest("no `secret` here")
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.home = folder.name
        os.makedirs(f"{self.home}/.local/bin")
        os.symlink(self.SECRET, f"{self.home}/.local/bin/secret")
        self.env = {k: v for k, v in os.environ.items() if k != "SECRET_STORE_DIR"} | {"HOME": self.home}
        for name, value in [("short", "abcd-1234-efgh"), ("long", "L" + "0123456789" * 30 + "R")]:
            subprocess.run([self.SECRET, "set", name], input=value, text=True, env=self.env, check=True, capture_output=True)

    def out(self, command, **options):
        return subprocess.run([PATH, "run", command], capture_output=True, env=self.env, **options)

    def test_warns_when_secret_is_missing(self):
        os.unlink(f"{self.home}/.local/bin/secret")
        self.assertIn(b"NOT masked", self.out("echo hi").stdout)

    def test_masked_with_status(self):
        done = self.out("echo a abcd-1234-efgh b; exit 3")
        self.assertEqual((done.stdout, done.returncode), (b"a [secret short] b\n", 3))

    def test_cut_output_of_claude_is_masked(self):
        value = "L" + "0123456789" * 30 + "R"
        event = {"hook_event_name": "PostToolUse", "tool_name": "Bash", "tool_input": {"command": "ls"}}
        for place in [0, 7850, 9000, 18850]:
            text = "." * place + value + "\ud83d" + "." * 12000
            event["tool_response"] = {"stdout": text, "stderr": "abcd-1234-efgh", "interrupted": False}
            done = subprocess.run([PATH, "hook"], input=json.dumps(event), capture_output=True, text=True, env=self.env)
            new = json.loads(done.stdout)["hookSpecificOutput"]["updatedToolOutput"]
            self.assertEqual(new["stderr"], "[secret short]")
            self.assertNotRegex(new["stdout"], r"\d{12}")
            path = re.search(r"whole output: (\S+)", new["stdout"])[1]
            with open(path) as file:
                self.assertIn("[secret long]", file.read())
            os.unlink(path)

    def test_a_value_that_comes_in_2_pieces(self):
        done = self.out("printf 'x abcd-12'; sleep 0.6; printf '34-efgh y'; sleep 0.6; echo; echo abcd-12")
        self.assertEqual(done.stdout, b"x [secret short] y\nabcd-12\n")

    def test_output_comes_while_the_command_runs(self):
        child = subprocess.Popen([PATH, "run", "printf %01000d 7; sleep 4"], stdout=subprocess.PIPE, env=self.env)
        start = time.monotonic()
        self.assertTrue(child.stdout.read(500))
        self.assertLess(time.monotonic() - start, 3)
        child.communicate()

    def test_values_at_every_place_around_the_cuts(self):
        value = "L" + "0123456789" * 30 + "R"
        script = "import sys; n=int(sys.argv[1]); v=sys.argv[2]; sys.stdout.write('.'*n+v+'.'*(20000-n-len(v)))"
        for place in [0, 7600, 7698, 7699, 7999, 8000, 18600, 18698, 18699, 18999, 19000, 20000 - len(value)]:
            done = self.out(f"python3 -c \"{script}\" {place} {value}")
            self.assertNotRegex(done.stdout.decode(), r"\d{12}", place)
            self.assertLess(len(done.stdout), 9300)
            if place < 8000 or place >= 19000:
                self.assertIn(b"[secret long]", done.stdout, place)

    def test_binary_output(self):
        done = self.out(r"printf '\377\000\376abcd-1234-efgh\200\n'")
        self.assertEqual(done.stdout, b"\xff\x00\xfe[secret short]\x80\n")

    def test_no_store_and_no_program(self):
        for path in ["secrets.json", "../../bin/secret"]:
            os.unlink(f"{self.home}/.local/state/secret_store/{path}")
            self.assertEqual(self.out("echo abcd-1234-efgh").stdout, b"abcd-1234-efgh\n")

    def test_a_broken_or_slow_store_passes_output_with_a_warning(self):
        os.unlink(f"{self.home}/.local/state/secret_store/key.txt")
        done = self.out("echo hello; exit 5")
        self.assertRegex(done.stdout, rb"\A\[secrets in this output are NOT masked: [^\n]*\]\nhello\n\Z")
        self.assertEqual(done.returncode, 5)
        with open(f"{self.home}/.local/bin/sops", "w") as sops:
            sops.write("#!/bin/sh\nexec sleep 30\n")
        os.chmod(f"{self.home}/.local/bin/sops", 0o755)
        start = time.monotonic()
        self.assertIn(b"NOT masked: TimeoutExpired", self.out("echo hello").stdout)
        self.assertLess(time.monotonic() - start, 6)


class Limit(unittest.TestCase):
    def test_a_time_limit_in_the_command_extends_it(self):
        for command, extra in [
            ("make", 0),
            ("timeout 20m make", 1200),
            ("cd x && timeout -k 5 1.5h make", 5400),
            ("timeout --signal=KILL 90 a; timeout_tee_head 30s b", 120),
            ("curl --timeout 5000", 5000),
            ("rg timeout src", 0),
        ]:
            self.assertEqual(limits.limit_s(command), 120 + extra, command)


class Hook(unittest.TestCase):
    def test_codex_command_is_wrapped_once(self):
        command = "echo 'it'\"'\"'s' \"$HOME\"\necho 2"
        new = pre(command)["updatedInput"]["command"]
        done = subprocess.run(["bash", "-lc", new], capture_output=True, text=True)
        self.assertEqual(done.stdout, f"it's {os.environ['HOME']}\n2\n")
        self.assertIsNone(pre(new))

    def test_patches_and_other_tools_are_left_alone(self):
        self.assertIsNone(pre("apply_patch <<'EOF'\n*** Begin Patch\nEOF"))
        self.assertIsNotNone(pre("sleep 300 # apply_patch"))
        self.assertIsNone(hook({"hook_event_name": "PreToolUse", "tool_name": "Read", "tool_input": {}}))

    def test_claude_output(self):
        self.assertIsNone(post("ls", "x" * 9000))
        self.assertIsNone(post("getagentsmd manager", "x" * 20000))
        self.assertIsNone(post("ls", "x" * 20000, persistedOutputPath="/x"))
        new = post("ls", "é" * 20000)["updatedToolOutput"]
        self.assertIs(new["interrupted"], False)
        self.assertIn("11000 characters omitted", new["stdout"])
        path = re.search(r"whole output: (\S+)", new["stdout"])[1]
        with open(path) as file:
            self.assertEqual(file.read(), "é" * 20000)
        os.unlink(path)

    def test_a_broken_event_disturbs_nothing(self):
        done = subprocess.run([PATH, "hook"], input="{", capture_output=True, text=True)
        self.assertEqual((done.returncode, done.stdout), (0, ""))


if __name__ == "__main__":
    unittest.main()
