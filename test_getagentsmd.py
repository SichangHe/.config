#!/usr/bin/env python3
import contextlib
import io
import os
import tempfile
import unittest
from importlib.machinery import SourceFileLoader
from importlib.util import module_from_spec, spec_from_loader
from pathlib import Path


def load_getagentsmd():
    loader = SourceFileLoader(
        "getagentsmd", str(Path(__file__).with_name("getagentsmd"))
    )
    spec = spec_from_loader("getagentsmd", loader)
    assert spec is not None
    module = module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(module)
    module.sleep = lambda seconds: None
    return module


class Response:
    def __init__(self, status_code: int, text: str = ""):
        self.status_code = status_code
        self.text = text


class GetAgentsMdTest(unittest.TestCase):
    def test_success_prints_rendered_output_and_caches_it(self):
        module = load_getagentsmd()
        with tempfile.TemporaryDirectory() as tmp:
            module.CACHE_DIR = Path(tmp)
            module.LOCAL_FILE = Path(tmp) / "none"
            module.load_env_var = {
                "NOTES_DIR": "/notes",
                "AGENTS_WORK_DIR": "/work",
            }.get
            module.get = lambda url, timeout: Response(200, "remote\n")

            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                module.main([])

            expected = (
                "remote\n\nThe top-level working directory of all agents is /work\n"
                "The human's notes are at /notes, for you reference\n"
            )
            self.assertEqual(expected, out.getvalue())
            self.assertEqual("remote\n", (module.CACHE_DIR / "AGENTS.md").read_text())

    def test_failed_fetch_uses_cache_with_report_instruction(self):
        module = load_getagentsmd()
        with tempfile.TemporaryDirectory() as tmp:
            module.CACHE_DIR = Path(tmp)
            module.LOCAL_FILE = Path(tmp) / "none"
            module.load_env_var = lambda name: None
            module.write_cache("cached\n", module.CACHE_DIR / "AGENTS.md")
            module.get = lambda url, timeout: (_ for _ in ()).throw(
                module.RequestException("network down")
            )

            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                module.main([])

            self.assertTrue(out.getvalue().startswith(f"{module.FALLBACK_NOTICE}\nError: "))
            self.assertIn("\ncached\n", out.getvalue())

    def test_http_error_uses_cache_with_report_instruction(self):
        module = load_getagentsmd()
        with tempfile.TemporaryDirectory() as tmp:
            module.CACHE_DIR = Path(tmp)
            module.LOCAL_FILE = Path(tmp) / "none"
            module.load_env_var = lambda name: None
            module.write_cache("cached\n", module.CACHE_DIR / "AGENTS.md")
            module.get = lambda url, timeout: Response(500)

            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                module.main([])

            self.assertTrue(out.getvalue().startswith(f"{module.FALLBACK_NOTICE}\nError: "))
            self.assertIn("\ncached\n", out.getvalue())

    def test_repeated_failures_are_retried_until_the_time_limit(self):
        module = load_getagentsmd()
        now = [0.0]
        module.monotonic = lambda: now[0]

        def sleep(seconds):
            now[0] += seconds

        module.sleep = sleep
        answers = [Response(503), Response(503), Response(503), Response(200, "x")]
        module.get = lambda url, timeout: answers.pop(0)
        self.assertEqual("x", module.fetch("u"))

        def hang(url, timeout):
            now[0] += timeout
            raise module.RequestException("timed out")

        module.get = hang
        now[0] = 0.0
        with self.assertRaises(module.RequestException):
            module.fetch("u")
        self.assertLess(2 * now[0], 30)

    def test_one_failed_fetch_is_retried(self):
        module = load_getagentsmd()
        for first in (Response(503), module.RequestException("reset")):
            with self.subTest(first=first), tempfile.TemporaryDirectory() as tmp:
                module.CACHE_DIR = Path(tmp)
                answers = iter([first, Response(200, "git page\n")])

                def get(url, timeout):
                    answer = next(answers)
                    if isinstance(answer, Exception):
                        raise answer
                    return answer

                module.get = get
                out = io.StringIO()
                with contextlib.redirect_stdout(out):
                    self.assertEqual(0, module.main(["git"]))
                self.assertEqual("git page\n", out.getvalue())

    def test_root_fails_without_remote_or_cache(self):
        module = load_getagentsmd()
        with tempfile.TemporaryDirectory() as tmp:
            module.CACHE_DIR = Path(tmp)
            module.get = lambda url, timeout: (_ for _ in ()).throw(
                module.RequestException("network down")
            )

            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                self.assertEqual(1, module.main([]))

            self.assertIn("Failed to fetch agent instructions", out.getvalue())

    def test_write_cache_rejects_symlink_cache_dir(self):
        module = load_getagentsmd()
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            target = root / "target"
            link = root / "cache-link"
            target.mkdir()
            os.symlink(target, link)
            module.CACHE_DIR = link

            module.write_cache("cached\n", link / "AGENTS.md")

            self.assertFalse((target / "AGENTS.md").exists())

    def test_get_fetches_only_explicit_instruction(self):
        module = load_getagentsmd()
        with tempfile.TemporaryDirectory() as tmp:
            module.CACHE_DIR = Path(tmp)
            cache_file = Path(tmp) / "python_coding.md"
            cache_file.write_text("stale\n", encoding="utf-8")
            cache_file.chmod(0o600)
            requested = []
            module.get = lambda url, timeout: requested.append(url) or Response(
                200, "python choices are optional\n"
            )

            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                self.assertEqual(0, module.main(["python_coding.md"]))

            self.assertEqual(
                [f"{module.INSTRUCTIONS_URL}/python_coding.md"],
                requested,
            )
            self.assertEqual("python choices are optional\n", out.getvalue())
            self.assertEqual("python choices are optional\n", cache_file.read_text())
            self.assertFalse((Path(tmp) / "python.md").exists())

    def test_command_lines_in_a_page_are_followed_by_what_they_print(self):
        pages = {
            "rubber_duck": "$ getagentsmd core.md\n\n$ getagentsmd rubber_duck.md\n",
            "rubber_duck.md": "question it\n",
            "core.md": "the goal\n\n- Git: `getagentsmd get git`\n",
        }
        with tempfile.TemporaryDirectory() as tmp:
            module = load_getagentsmd()
            module.CACHE_DIR = Path(tmp)
            module.LOCAL_FILE = Path(tmp) / "none"
            module.load_env_var = lambda name: None
            module.get = lambda url, timeout: Response(
                200, pages[url.rsplit("/", 1)[1]]
            )

            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                self.assertEqual(0, module.main(["rubber_duck"]))

            self.assertEqual(
                "$ getagentsmd core.md\n\nthe goal\n\n- Git: `getagentsmd get git`\n\n"
                "$ getagentsmd rubber_duck.md\n\nquestion it\n",
                out.getvalue().rstrip("\n") + "\n",
            )

            module.get = lambda url, timeout: Response(
                500 if url.endswith("/core.md") else 200,
                pages[url.rsplit("/", 1)[1]],
            )
            again = io.StringIO()
            with contextlib.redirect_stdout(again):
                self.assertEqual(0, module.main(["rubber_duck"]))
            self.assertEqual(
                f"{module.FALLBACK_NOTICE}\nError: HTTP 500 for {module.INSTRUCTIONS_URL}/core.md\n{out.getvalue()}",
                again.getvalue(),
            )

    def test_only_the_page_that_fails_comes_from_the_cache(self):
        with tempfile.TemporaryDirectory() as tmp:
            module = load_getagentsmd()
            module.CACHE_DIR = Path(tmp)
            module.LOCAL_FILE = Path(tmp) / "none"
            module.load_env_var = lambda name: None
            module.write_cache("old core\n", module.CACHE_DIR / "core.md")
            texts = {
                "manager": "$ getagentsmd core.md\n\n$ getagentsmd agent.md\n",
                "agent.md": "new agent\n",
            }

            def get(url, timeout):
                text = texts.get(url.rsplit("/", 1)[1])
                return Response(503) if text is None else Response(200, text)

            module.get = get
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                self.assertEqual(0, module.main(["manager"]))
            self.assertIn(f"Error: HTTP 503 for {module.INSTRUCTIONS_URL}/core.md\n", out.getvalue())
            self.assertIn("old core", out.getvalue())
            self.assertIn("new agent", out.getvalue())

            del texts["agent.md"]
            (module.CACHE_DIR / "agent.md").unlink()
            with contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(1, module.main(["manager"]))

    def test_name_without_a_combination_prints_the_page(self):
        with tempfile.TemporaryDirectory() as tmp:
            module = load_getagentsmd()
            module.CACHE_DIR = Path(tmp)
            module.get = lambda url, timeout: (
                Response(200, "git page\n") if url.endswith("/git.md") else Response(404)
            )

            for args in (["git"], ["get", "git"], ["git.md"]):
                with self.subTest(args=args):
                    out = io.StringIO()
                    with contextlib.redirect_stdout(out):
                        self.assertEqual(0, module.main(args))
                    self.assertEqual("git page\n", out.getvalue())

    def test_named_instruction_uses_its_cache_after_remote_failure(self):
        module = load_getagentsmd()
        with tempfile.TemporaryDirectory() as tmp:
            module.CACHE_DIR = Path(tmp)
            cache_file = Path(tmp) / "python.md"
            cache_file.write_text("cached python\n", encoding="utf-8")
            cache_file.chmod(0o600)
            module.get = lambda url, timeout: (_ for _ in ()).throw(
                module.RequestException("network down")
            )

            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                self.assertEqual(0, module.main(["python.md"]))

            self.assertEqual(
                f"{module.FALLBACK_NOTICE}\nError: network down\ncached python\n",
                out.getvalue(),
            )

    def test_get_rejects_non_snake_case_names_and_paths_without_fetching(self):
        module = load_getagentsmd()
        module.get = lambda url, timeout: self.fail("invalid names must not be fetched")

        for name in ("python-coding", "coding/python", "Python_coding"):
            with self.subTest(name=name):
                err = io.StringIO()
                with contextlib.redirect_stderr(err):
                    self.assertEqual(2, module.main(["get", name]))
                self.assertEqual(
                    "Usage: getagentsmd [NAME | NAME.md]\n", err.getvalue()
                )

    def test_unknown_option_is_rejected_without_fetching(self):
        module = load_getagentsmd()
        module.get = lambda url, timeout: self.fail("--help must not fetch")

        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            self.assertEqual(2, module.main(["--help"]))

        self.assertEqual(
            "Usage: getagentsmd [NAME | NAME.md]\n", err.getvalue()
        )

    def test_instruction_commands_fail_without_remote_or_cache(self):
        for args in ([], ["get", "coding"]):
            with self.subTest(args=args), tempfile.TemporaryDirectory() as tmp:
                module = load_getagentsmd()
                module.CACHE_DIR = Path(tmp)
                module.get = lambda url, timeout: (_ for _ in ()).throw(
                    module.RequestException("network down")
                )

                out = io.StringIO()
                with contextlib.redirect_stdout(out):
                    self.assertEqual(1, module.main(args))

                self.assertIn("Failed to fetch agent instructions", out.getvalue())


if __name__ == "__main__":
    unittest.main()
