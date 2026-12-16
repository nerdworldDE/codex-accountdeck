"""The public --demo entry point is usable in an 80x24 screenshot terminal."""
from contextlib import closing
import fcntl
import os
from pathlib import Path
import pty
import select
import signal
import sqlite3
import struct
import subprocess
import sys
import tempfile
import termios
import time
import unittest

from test_hub import PROJECT
from tests.terminal_helpers import wait_for_exit


class DemoTerminalTests(unittest.TestCase):
    def test_demo_keyboard_journey_does_not_use_the_supplied_real_home_or_binaries(self):
        with tempfile.TemporaryDirectory(prefix="accountdeck-demo-pty-") as tmp:
            root = Path(tmp)
            scratch = root / "scratch"
            scratch.mkdir()
            sentinel = root / "auth.json"
            sentinel.write_text("REAL-HOME-SENTINEL")
            master, slave = pty.openpty()
            fcntl.ioctl(slave, termios.TIOCSWINSZ, struct.pack("HHHH", 24, 80, 0, 0))
            process = subprocess.Popen([sys.executable, str(PROJECT / "codex_hub.py"), "--demo",
                                        "--codex-home", str(root), "--codex-bin", "/no-real-codex",
                                        "--auth-bin", "/no-real-auth"], stdin=slave, stdout=slave, stderr=slave,
                                       cwd=PROJECT, env={**os.environ, "TERM": "xterm-256color",
                                                        "LC_ALL": "C.UTF-8", "TMPDIR": str(scratch)},
                                       start_new_session=True)
            os.close(slave)
            transcript = bytearray()
            def wait_until(predicate, timeout=6):
                deadline = time.monotonic() + timeout
                while time.monotonic() < deadline:
                    if select.select([master], [], [], .04)[0]:
                        try:
                            transcript.extend(os.read(master, 65536))
                        except OSError:
                            break
                    if predicate():
                        return
                    if process.poll() is not None:
                        break
                self.fail("Demo terminal timed out:\n" + transcript[-5000:].decode(errors="replace"))
            def wait_for(text):
                wait_until(lambda: text.encode() in transcript)
            try:
                wait_for("DEMO")
                wait_for("4 ACCOUNTS")
                wait_for("Limits checked")
                def indexed_before_opening_threads():
                    index = list(scratch.glob("*/accountdeck/thread-search.sqlite"))
                    if not index:
                        return False
                    try:
                        with closing(sqlite3.connect(index[0].as_uri() + "?mode=ro", uri=True)) as db:
                            return db.execute("SELECT count(*) FROM search_terms").fetchone()[0] == 9
                    except sqlite3.Error:
                        return False
                wait_until(indexed_before_opening_threads)
                os.write(master, b"\x1bOA\x1bOA\r")  # Work -> Personal, activate it.
                wait_for("Personal is active")
                os.write(master, b"\r\x1bOB\x1bOB\r")
                wait_for("Account: Personal")
                os.write(master, b"\r")
                wait_for("Redeem now")
                os.write(master, b"\x1b")
                time.sleep(.10)
                self.assertNotIn(b"Reset redeemed", transcript)
                os.write(master, b"\r\r\x1bOC\r")
                wait_for("Reset redeemed for Personal")
                os.write(master, b"\x06")  # Search directly from Accounts
                wait_for("Build a thread resumer")
                wait_for("RUN")
                opened_at = len(transcript)
                frames = [glyph.encode() for glyph in "⠋⠙⠹⠸⠼⠴⠦⠧⠇⠏"]
                wait_until(lambda: sum(frame in transcript[opened_at:] for frame in frames) >= 2)
                os.write(master, b"shutter")  # Typing starts a live full-text search
                wait_for("1 matches / 9")
                os.write(master, b"\r")
                wait_for("DEMO CONVERSATION")
                wait_for("Use the shutter for NUC calibration")
                os.write(master, b"\r")
                wait_for("Returned from demo conversation")
                os.write(master, b"\x1bOD")
                wait_for("4 ACCOUNTS")
                os.write(master, b"\r\r")
                wait_for("Demo login added")
                wait_for("Guest")  # curses may update only the digit in the existing account count
                os.write(master, b"\x1bOC")
                cleared_at = len(transcript)
                os.write(master, b"\x7f" * len("shutter"))
                wait_until(lambda: b"8 matches / 9" in transcript[cleared_at:])
                os.write(master, b"\x1bOC\x1bOB\r")  # Thread options, Rename
                wait_for("Rename thread")
                os.write(master, b"Screenshot example\r")
                def renamed():
                    homes = list(scratch.glob("codex-accountdeck-demo-*"))
                    if not homes:
                        return False
                    connection = sqlite3.connect(homes[0] / "state_5.sqlite")
                    try:
                        return bool(connection.execute("SELECT 1 FROM threads WHERE name='Screenshot example'").fetchone())
                    finally:
                        connection.close()
                wait_until(renamed)
                wait_for("Renamed: Screenshot example")
                os.write(master, b"\x11")  # Ctrl+Q
                wait_for_exit(process, master)
                self.assertEqual(process.returncode, 0)
                self.assertNotIn(b"Traceback", transcript)
                self.assertNotIn(b"REAL-HOME-SENTINEL", transcript)
                self.assertEqual(sentinel.read_text(), "REAL-HOME-SENTINEL")
                self.assertEqual(list(scratch.glob("codex-accountdeck-demo-*")), [])
            finally:
                if process.poll() is None:
                    os.killpg(process.pid, signal.SIGTERM)
                    wait_for_exit(process, master)
                os.close(master)


if __name__ == "__main__":
    unittest.main()
