import io
import json
import os
import tempfile
import unittest
from contextlib import redirect_stdout
from unittest.mock import patch

from orchestra_core.cli import main
from orchestra_core.terminal import Terminal, cells, preview


class Screen(io.StringIO):
    encoding = "utf-8"


class TerminalLayout(unittest.TestCase):
    def setUp(self):
        self.env = patch.dict(os.environ, {"TERM": "xterm-256color", "COLUMNS": "40", "LINES": "12"})
        self.env.start()
        self.addCleanup(self.env.stop)
        os.environ.pop("NO_COLOR", None)
        self.screen = Screen()

    def test_decision_fits_a_split_pane_in_colorless_modes(self):
        question = dict(id="Q2", text="Which supplier should receive the second order?",
                        options=["Keep the lower price", "Use the earlier delivery date"],
                        recommendation="Use the earlier delivery if the exhibition opens on Friday.")
        state = dict(phase="waiting", questions=[question])
        for setting in ({"NO_COLOR": "1"}, {"TERM": "dumb"}):
            with self.subTest(setting=setting), patch.dict(os.environ, setting):
                screen = Screen()
                view = Terminal(screen)
                prompt = view.next_prompt(state)
                body = screen.getvalue()
                self.assertIn("Your decision  Q2", body)
                self.assertIn("2. Use the earlier delivery date", body)
                self.assertIn("Lead suggests", body)
                self.assertIn("Number or text   /quit to leave", body)
                self.assertIn("Answer", prompt)
                self.assertNotIn("\x1b", body + prompt)
                self.assertTrue(all(cells(line) <= 39 for line in body.splitlines()))
                self.assertLessEqual(len((body + prompt).strip().splitlines()), 12)

    def test_previews_fit_display_cells_and_leave_words_intact(self):
        self.assertEqual(preview("Compare both venues for the exhibition", 20, "..."), "Compare both...")
        wide = chr(0x1F680)
        clipped = preview(wide * 18, 13, "...")
        self.assertEqual(clipped, wide * 5 + "...")
        self.assertEqual(cells("e" + chr(0x301)), 1)
        self.assertEqual(preview("1", 0, "..."), "")

    def test_result_preserves_commands_and_indentation_at_any_width(self):
        result = "Build and test\n\n```sh\n  cmake --build build --target check --parallel 4\n```\n\nRead the output."
        for width in ("32", "92"):
            with self.subTest(width=width), patch.dict(os.environ, {"COLUMNS": width}):
                screen = Screen()
                view = Terminal(screen)
                view.conclusion(result)
                self.assertIn("Lead conclusion", screen.getvalue())
                self.assertTrue(screen.getvalue().endswith(result + "\n"))

    def test_elapsed_line_is_transient_and_stops_at_a_prompt_or_exception(self):
        view = Terminal(self.screen)
        work = dict(kind="work", actor="build", task="T1", inputs=[])
        with self.assertRaisesRegex(ValueError, "test exit"):
            with view.working():
                with patch("orchestra_core.terminal.time.monotonic", return_value=100):
                    view.report(work)
                with patch("orchestra_core.terminal.time.monotonic", return_value=102):
                    view.tick(100)
                self.assertNotIn("00:02", self.screen.getvalue())
                with patch("orchestra_core.terminal.time.monotonic", return_value=165):
                    view.tick(100)
                self.assertIn("01:05  1 worker active", self.screen.getvalue())
                view.report(dict(kind="ask", text="Choose an option"))
                self.assertEqual(view.footer_width, 0)
                before = self.screen.getvalue()
                view.tick(100)
                self.assertEqual(self.screen.getvalue(), before)
                with patch("orchestra_core.terminal.time.monotonic", return_value=200):
                    view.report(work)
                with patch("orchestra_core.terminal.time.monotonic", return_value=210):
                    view.tick(200)
                raise ValueError("test exit")
        self.assertEqual(view.footer_width, 0)
        self.assertTrue(self.screen.getvalue().endswith("\r\x1b[K"))

    def test_batch_and_json_remain_plain_even_in_a_terminal(self):
        view = Terminal(self.screen)
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, {"ORCHESTRA_HOME": tmp}), \
                patch("orchestra_core.cli.Terminal.current", return_value=view), patch("sys.stdin.isatty", return_value=True):
            batch, status = io.StringIO(), io.StringIO()
            with redirect_stdout(batch):
                self.assertEqual(main(["demo", "--batch"]), 0)
            with redirect_stdout(status):
                self.assertEqual(main(["status", "--json"]), 0)
            self.assertEqual(json.loads(status.getvalue())["phase"], "waiting")
            self.assertIn("[work] T1 -> Teal", batch.getvalue())
            self.assertNotIn("\x1b", batch.getvalue() + status.getvalue())
            self.assertEqual(self.screen.getvalue(), "")

    def test_live_prompt_on_a_plain_tty_starts_below_the_status(self):
        master, slave = os.openpty()
        with os.fdopen(master, "rb", buffering=0) as output, os.fdopen(slave, "w", encoding="utf-8") as tty, \
                patch("sys.stdin", tty), patch("sys.stdout", tty), patch.dict(os.environ, {"TMUX": "", "TMUX_PANE": ""}):
            view = Terminal.current()
            with view.working(object()):
                view.report({"kind": "lead"})
                started = view.last_update
                with patch("orchestra_core.terminal.time.monotonic", return_value=started + 5):
                    view.tick(started)
            os.set_blocking(master, False)
            status = view.ink("00:05  Lead is working", "36")
            prompt = view.ink("Lead", "1;7") + view.ink(" › ", "1;36")
            self.assertIn(status + "\r\n" + prompt, output.read().decode())
