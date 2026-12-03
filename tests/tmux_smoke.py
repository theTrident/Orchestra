"""Exercise the actual terminal in a private tmux server with a fictional task."""
import json
import os
import re
import shutil
import subprocess
import tempfile
import time
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]


def wait_for(check, message):
    deadline = time.monotonic() + 20
    while time.monotonic() < deadline:
        result = check()
        if result:
            return result
        time.sleep(0.08)
    raise RuntimeError(message)


def main():
    if not shutil.which("tmux"):
        raise SystemExit("tmux is required")
    with tempfile.TemporaryDirectory(prefix="orchestra-pane-") as tmp:
        folder = Path(tmp)
        state_dir = folder / "records"
        fixture = folder / "codex-fixture"
        shutil.copyfile(ROOT / "tests/fixtures/codex_wait.py", fixture)
        fixture.chmod(0o700)
        env = os.environ.copy()
        env.update(ORCHESTRA_HOME=str(state_dir), ORCHESTRA_CODEX_BIN=str(fixture), PYTHONDONTWRITEBYTECODE="1",
                   PATH=str(ROOT) + os.pathsep + env["PATH"])
        env.pop("TMUX", None)
        env.pop("NO_COLOR", None)
        command = ["tmux", "-f", "/dev/null", "-S", str(folder / "private.sock")]

        def tmux(*args, check=True):
            return subprocess.run([*command, *args], env=env, cwd=folder, text=True,
                                  capture_output=True, check=check, timeout=10)

        def snapshot(phase, goal_count=1):
            for path in state_dir.glob("*/state.json"):
                record = json.loads(path.read_text())
                if record["phase"] == phase and len(record["goals"]) == goal_count:
                    return record
            return None

        def enter(pane, line):
            tmux("send-keys", "-t", pane, "-l", line)
            tmux("send-keys", "-t", pane, "Enter")

        def capture(pane, *flags):
            return tmux("capture-pane", "-p", *flags, "-t", pane).stdout

        def visible(pane, text):
            try:
                wait_for(lambda: text in capture(pane), text)
            except RuntimeError:
                size = tmux("display-message", "-p", "-t", pane, "#{pane_width} x #{pane_height}").stdout.strip()
                raise RuntimeError(f"Missing {text!r} in {size} pane\n{capture(pane)}") from None

        def wait_size(pane, columns, rows):
            # tmux applies the new layout before the child receives its new terminal size.
            tty = tmux("display-message", "-p", "-t", pane, "#{pane_tty}").stdout.strip()
            fd = os.open(tty, os.O_RDONLY | os.O_NOCTTY)
            try:
                wait_for(lambda: os.get_terminal_size(fd) == (columns, rows), "The terminal size did not settle")
            finally:
                os.close(fd)

        try:
            pane = tmux("new-session", "-d", "-P", "-F", "#{pane_id}", "-s", "virtual", "-x", "112", "-y", "40",
                        "bash", "--noprofile", "--norc").stdout.strip()
            enter(pane, "orchestra")
            visible(pane, "Task for the lead")
            enter(pane, "/demo")
            waiting = wait_for(lambda: snapshot("waiting"), "The terminal did not reach the decision step")
            visible(pane, "Your decision")
            visible(pane, "Team activity")
            visible(pane, "T3  analysis  from T1, T2")
            visible(pane, "Answer")
            assert tmux("list-panes", "-t", "virtual", "-F", "#{pane_id}").stdout.count("\n") == 1
            other = tmux("split-window", "-d", "-h", "-P", "-F", "#{pane_id}", "-t", pane, "-c", str(folder),
                         "bash", "--noprofile", "--norc").stdout.strip()
            enter(other, "orchestra status")
            visible(other, waiting["id"])
            visible(other, "Awaiting your decision")
            enter(pane, "/quit")
            visible(pane, "Saved. Continue with orchestra resume.")
            tmux("resize-window", "-t", "virtual", "-x", "112", "-y", "14")
            tmux("resize-pane", "-t", other, "-x", "40")
            wait_size(other, 40, 14)
            enter(other, "orchestra resume")
            visible(other, "Your decision")
            visible(other, "1. Budget first")
            visible(other, "2. Capacity first")
            visible(other, "Lead suggests")
            visible(other, "Answer")
            enter(other, "2")
            done = wait_for(lambda: snapshot("done"), "The run did not finish after the answer")
            assert waiting["id"] == done["id"]
            assert done["workers"] == waiting["workers"] and len(done["workers"]) == 3
            assert done["questions"][0]["answer"] == "Capacity first"
            assert "Orange" in done["result"] and "140" in done["result"]
            visible(other, "Lead conclusion")
            visible(other, "Guest count")
            enter(other, "/quit")
            visible(other, "Saved. Continue with orchestra resume.")
            tmux("kill-pane", "-t", other)
            tmux("resize-window", "-t", "virtual", "-y", "40")
            enter(pane, "orchestra resume")
            visible(pane, "Guest count")
            enter(pane, "125")
            second = wait_for(lambda: snapshot("done", 2), "The saved team did not finish its next assignment")
            visible(pane, "T7  analysis  from T5, T6")
            assert (second["lead"], second["workers"]) == (done["lead"], done["workers"])
            assert second["tasks"][-1]["inputs"] == [t["id"] for t in second["tasks"][-3:-1]]
            assert "25 seats" in second["result"] and "15 spare seats" in second["result"]
            enter(pane, "/quit")
            visible(pane, "Saved. Continue with orchestra resume.")
            enter(pane, "orchestra")
            visible(pane, "Task for the lead")
            enter(pane, "/workers 2")
            visible(pane, "Team size set to 2")
            enter(pane, "Inspect two fictional deliveries")
            wait_for(lambda: (folder / "waiting").is_file(), "The slow worker did not start")
            run_path = next(p for p in state_dir.glob("*/state.json") if json.loads(p.read_text())["backend"] == "codex")

            def elapsed():
                screen = capture(pane)
                matches = re.findall(r"^(\d+:\d{2})", screen, re.M)
                assert len(matches) <= 1, "Elapsed updates must occupy a single line"
                if matches:
                    assert re.search(r"^\d+:\d{2}(?:  1 worker active)?\nLead [›>]", screen, re.M), (
                        "The elapsed status must be directly above the lead prompt\n" + screen)
                return matches[0] if matches else None

            first = wait_for(elapsed, "The waiting worker did not show elapsed time")
            tmux("resize-window", "-t", "virtual", "-x", "40", "-y", "24")
            wait_for(lambda: elapsed() not in (None, first), "The elapsed line stopped after resizing")
            tmux("send-keys", "-t", pane, "-l", "Use the café")
            visible(pane, "Lead › Use the café")
            styled = next(line for line in capture(pane, "-e").splitlines() if "Use the café" in line)
            assert re.search(r"\x1b\[(?:\d+;)*7(?:;\d+)*m", styled.partition("Lead")[0]), "Missing input highlight"
            tmux("resize-window", "-t", "virtual", "-x", "18")
            wait_for(lambda: re.search(r"^\d+:\d{2}\nLead [›>]", capture(pane), re.M), "The narrow prompt did not redraw")
            assert elapsed()
            tmux("resize-window", "-t", "virtual", "-x", "40")
            visible(pane, "Lead › Use the café")
            enter(pane, " receipt")
            wait_for(lambda: any(m["reviewed"] for m in json.loads(run_path.read_text()).get("operator_messages", [])),
                     "The live lead did not review the message while its worker was busy")
            current = json.loads(run_path.read_text())
            assert current["operator_messages"][0]["text"] == "Use the café receipt"
            assert current["team_size"] == 2 and current["tasks"][1]["inputs"] == ["T1"]
            enter(pane, "/next Verify the next order")
            wait_for(lambda: json.loads(run_path.read_text()).get("queued_tasks"), "The next order was not saved")
            enter(pane, "/status")
            visible(pane, "1 queued")
            main_window = tmux("display-message", "-p", "-t", pane, "#{window_id}").stdout.strip()
            def viewer():
                current_pane = tmux("display-message", "-p", "-t", "virtual", "#{pane_id}").stdout.strip()
                return current_pane if current_pane != pane else None
            enter(pane, "/worker T2")
            watch_pane = wait_for(viewer, "The worker window did not open")
            visible(watch_pane, "Worker slow")
            visible(watch_pane, "printf fixture-count")
            watch_window = tmux("display-message", "-p", "-t", watch_pane, "#{window_id}").stdout.strip()
            marker = tmux("show-option", "-wqv", "-t", watch_window, "@orchestra_worker").stdout.strip()
            assert marker == current["id"] + "/slow/T2"
            tmux("select-window", "-t", main_window)
            enter(pane, "/worker T2")
            assert wait_for(viewer, "The task window was not reselected") == watch_pane
            tmux("select-window", "-t", main_window)
            enter(pane, "/worker slow")
            name_pane = wait_for(viewer, "The worker view did not open")
            assert name_pane != watch_pane
            visible(name_pane, "All tasks")
            name_window = tmux("display-message", "-p", "-t", name_pane, "#{window_id}").stdout.strip()
            # A worker-following window created by the previous launcher is still reusable.
            tmux("set-option", "-wu", "-t", name_window, "@orchestra_worker")
            tmux("set-option", "-w", "-t", name_window, "@codex_work_worker", current["id"] + "/slow")
            tmux("select-window", "-t", main_window)
            enter(pane, "/worker slow")
            assert wait_for(viewer, "The legacy worker window was not reselected") == name_pane
            tmux("send-keys", "-t", name_pane, "q")
            wait_for(lambda: len(tmux("list-windows", "-t", "virtual").stdout.splitlines()) == 2, "The name view did not close")
            tmux("send-keys", "-t", pane, "-l", "Review lot Z")
            visible(pane, "Review lot Z")
            (folder / "release").touch()
            visible(watch_pane, "Delivery  slow")
            tmux("send-keys", "-t", watch_pane, "q")
            wait_for(lambda: len(tmux("list-windows", "-t", "virtual").stdout.splitlines()) == 1, "The viewer did not close")
            visible(pane, "Queued order verified")
            visible(pane, "Next task")
            visible(pane, "/lead Review lot Z")
            assert elapsed() is None, "The elapsed line remained at the next input prompt"
            assert json.loads(run_path.read_text())["goals"][-1] == "Verify the next order"
            tmux("send-keys", "-t", pane, "C-u")
            enter(pane, "/quit")
            visible(pane, "Saved. Continue with orchestra resume.")
            print("PASS tmux: live steering, fixed team size, a queued order, worker window reuse, and a verified revision.")
        finally:
            tmux("kill-server", check=False)


if __name__ == "__main__":
    main()
