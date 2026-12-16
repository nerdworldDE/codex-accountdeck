#!/usr/bin/python3
"""Switch Codex accounts, track quotas and saved resets, and search, rename or resume local conversations in one terminal dashboard."""
from __future__ import annotations

import argparse
import curses
from datetime import datetime, timezone
import importlib
import os
from pathlib import Path
from queue import Empty, Queue
import subprocess
import sys
import threading
import time
import tempfile

from codex_resets import timestamp
from hub_accounts import (AccountService, CommandError, Controller, clean, expires_in,
                          merge_local, redeemable_credits, registry_snapshot, remaining_percent, reset_count,
                          short_time, usable_credits)
from hub_resumer import ResumerView, spinner_frame
from hub_threads import resume_plan
from hub_updates import ReleaseCheck, UpdateError, UpdateStatus, apply_update, release_page

ROOT = Path(__file__).resolve().parent
VERSION = "1.6.1"
UTC = timezone.utc
ENTER = ("\n", "\r", curses.KEY_ENTER)
CLOSE_KEYS = ("\x1b", "\x04", "\x03", "\x11")  # Esc, Ctrl+D, Ctrl+C, Ctrl+Q

# Three terminal rows keep the wordmark independent of terminal font settings.
WORDMARK = (
    "█▀▀ █▀█ █▀▄ █▀▀ ▀▄ ▄▀   █▀█ █▀▀ █▀▀ █▀▄ █▀▀ █▀▀ █ ▄▀",
    "█   █ █ █ █ █▀▀  ▄█▄    █▀█ █   █   █ █ █▀▀ █   █▀▄ ",
    "▀▀▀ ▀▀▀ ▀▀  ▀▀▀ ▀   ▀   ▀ ▀ ▀▀▀ ▀▀▀ ▀▀  ▀▀▀ ▀▀▀ ▀  ▀",
)


def load_renamer(directory):
    directory = Path(directory).expanduser().resolve()
    if not (directory / "codex_renamer.py").is_file():
        raise OSError(f"Renamer not found in {directory}. Use --renamer-dir PATH.")
    sys.path.insert(0, str(directory))
    return importlib.import_module("codex_renamer")


class HubApp:
    def __init__(self, args, renamer):
        self.args, self.renamer = args, renamer
        self.demo = bool(getattr(args, "demo", False))
        self.home = args.codex_home.expanduser().resolve()
        self.accounts = []
        self.index = self.offset = 0
        self.focus = "threads" if getattr(args, "resumer", False) or args.renamer else "accounts"
        self.messages = Queue()
        self.generation = 0
        self.loading = set()
        self.last_refresh = 0.0
        self.status = "Loading accounts…"
        self.error = False
        self.action = False
        self.action_thread = None
        self.reset_account = None
        self.reset_choices = []
        self.reset_choice = 0
        self.confirm_reset = None
        self.menu_choice = None
        self.daemon = "checking"
        self.daemon_epoch = 0
        self.status_until = 0.0
        self.closing = threading.Event()
        self.release_check = ReleaseCheck(self.home)
        self.update_status = UpdateStatus()
        self.update_checking = False
        if self.demo:
            from hub_demo import demo_client
            self.client = demo_client(renamer, args.codex_bin, self.home)
        else:
            self.client = renamer.AppServer(args.codex_bin, self.home)
        self.threads = renamer.RenamerApp(self.client, args.limit)
        self.resumer = ResumerView(self.home, renamer, str(getattr(args, "directory", "") or ""))
        emit = lambda text: self.messages.put(("progress", text))
        if self.demo:
            from hub_demo import DemoAccountService, DemoController
            self.service = DemoAccountService(self.home)
            self.controller = DemoController(self.home, emit)
        else:
            self.service = AccountService(self.home)
            self.controller = Controller(self.home, args.codex_bin, args.auth_bin, emit)
        self.styles = {}
        self.screen = None

    def style(self, name):
        return self.styles.get(name, 0)

    def put(self, y, x, text, style=0, width=None, screen=None):
        screen = self.screen if screen is None else screen
        self.renamer.RenamerApp.put(screen, y, x, clean(text), style, width)

    def line(self, y, x, text, width, style=0):
        # Preserve spaces in aligned tables and progress bars.
        height, columns = self.screen.getmaxyx()
        if 0 <= y < height and 0 <= x < columns - 1:
            try:
                self.screen.addstr(y, x, self.renamer.clip(text, min(width, columns - x - 1)), style)
            except curses.error:
                pass

    def selected_key(self):
        return self.accounts[self.index]["account_key"] if self.accounts else None

    def reload_local(self):
        key = self.selected_key()
        self.accounts = merge_local(registry_snapshot(self.home), self.accounts)
        self.index = next((i for i, a in enumerate(self.accounts) if a["account_key"] == key),
                          min(self.index, max(0, len(self.accounts) - 1)))
        if key is None:
            self.index = next((i for i, a in enumerate(self.accounts) if a["active"]), 0)
        if key != self.selected_key() or (self.accounts and not self.accounts[self.index]["active"]):
            self.menu_choice = self.reset_account = self.confirm_reset = None
        # Only login labels affect the cached Threads view.
        identity = lambda a: (a["account_key"], a.get("alias"), a.get("email"))
        if list(map(identity, self.accounts)) != list(map(identity, self.resumer.accounts)):
            if self.resumer.loaded:
                self.resumer.refresh(self.accounts, reload=False)
            else:
                self.resumer.accounts = list(self.accounts)

    def refresh(self):
        if self.loading or self.action:
            return
        self.last_refresh = time.monotonic()
        try:
            self.reload_local()
        except (OSError, ValueError, TypeError, KeyError):
            self.status, self.error = "Cannot read Codex-Auth registry · check --codex-home", True
            return
        if not self.accounts:
            self.status, self.error = "No accounts yet · Enter to log in", False
            return
        if self.args.offline:
            self.status, self.error = "Offline · saved limits only", False
            return
        self.generation += 1
        generation = self.generation
        self.status, self.error = "", False
        for account in self.accounts:
            for section in ("usage", "resets"):
                self.loading.add((account["account_key"], section))
                def fetch(account=dict(account), section=section):
                    try:
                        update = self.service.fetch(account, section)
                    except Exception:
                        update = {"account_key": account["account_key"], section + "_error": "Refresh failed",
                                  section + "_live": False}
                    if not self.closing.is_set():
                        self.messages.put(("account", generation, section, update))
                threading.Thread(target=fetch, daemon=True, name="codex-hub-refresh").start()

    def check_daemon(self):
        epoch = self.daemon_epoch
        def work():
            try:
                state = self.controller.daemon_status()
            except CommandError:
                state = "not connected"
            if not self.closing.is_set():
                self.messages.put(("daemon", state, epoch))
        threading.Thread(target=work, daemon=True, name="codex-hub-status").start()

    def check_updates(self):
        if self.update_checking or self.demo or self.args.offline:
            return
        if getattr(self.args, "no_update_check", False):
            return
        self.update_checking = True

        def work():
            result = self.release_check.check()
            if not self.closing.is_set():
                self.messages.put(("update_check", result))

        threading.Thread(target=work, daemon=True, name="accountdeck-update-check").start()

    def start_action(self, account=None):
        if self.action:
            return
        if self.threads.pending:
            self.status, self.error = "Wait for the current thread operation to finish.", True
            return
        if self.args.offline:
            self.status, self.error = "Offline mode · restart without --offline to switch accounts", True
            return
        # Close a protocol fallback connection before restarting its daemon.
        self.client.close()
        self.action, self.error = True, False
        self.daemon_epoch += 1
        self.generation += 1
        self.loading.clear()
        self.status = "Switching account…" if account else "Login successful · restarting background service…"

        def work():
            try:
                if account:
                    message = self.controller.switch(account)
                else:
                    self.controller.restart()
                    message = "Login successful · background service restarted"
                self.messages.put(("action", message, False))
            except CommandError as error:
                prefix = "" if account else "Login successful. "
                self.messages.put(("action", prefix + str(error), True))
            except Exception:
                self.messages.put(("action", "Operation failed · check Codex-Auth and the daemon", True))
        self.action_thread = threading.Thread(target=work, name="codex-hub-switch")
        self.action_thread.start()

    def open_reset_picker(self):
        if self.action:
            return
        if self.args.offline:
            self.status, self.error = "Offline mode · reset redemption needs a connection", True
            return
        if not self.accounts:
            self.status, self.error = "No account selected", True
            return
        account = self.accounts[self.index]
        choices = redeemable_credits(account)
        if not choices:
            message = "No saved resets can be redeemed" if account.get("resets_live") else "Reset details unavailable · waiting for refresh"
            self.status, self.error = message, True
            return
        self.reset_account, self.reset_choices, self.reset_choice = dict(account), choices, 0

    def redeem_reset(self, account, credit):
        if self.action or self.args.offline:
            return
        self.action, self.error = True, False
        self.generation += 1  # Quota reads made before redemption cannot replace the refreshed data.
        self.loading.clear()
        self.status = "Redeeming saved reset…"
        label = clean(account.get("alias") or account.get("email") or "selected account")

        def work():
            try:
                self.service.redeem(account, credit["id"])
                message = f"Reset redeemed for {label}" + (" (demo)" if self.demo else "")
                failed = False
            except CommandError as error:
                message, failed = str(error), True
            except Exception:
                message, failed = "Reset outcome unknown · check refreshed balances before retrying", True
            self.messages.put(("redeem", account["account_key"], credit["id"], message, failed))

        self.action_thread = threading.Thread(target=work, name="accountdeck-redeem")
        self.action_thread.start()

    def login(self, device_auth=False):
        if self.action:
            return
        if self.threads.pending:
            self.status, self.error = "Wait for the current thread operation to finish.", True
            return
        if self.args.offline:
            self.status, self.error = "Offline mode · restart without --offline to log in", True
            return
        if self.demo:
            self.controller.login(device_auth)
            self.generation += 1
            self.loading.clear()
            self.refresh()
            self.index = next((i for i, account in enumerate(self.accounts) if account.get("active")), 0)
            self.status, self.error = "Demo login added · fictional account, no browser or network", False
            self.status_until = time.monotonic() + 12
            return
        self.client.close()
        self.action = True
        self.daemon_epoch += 1
        # Discard responses fetched with the old login, including delayed 401s.
        self.generation += 1
        self.loading.clear()
        success, error = False, None
        curses.def_prog_mode()
        try:
            self.threads.set_cursor(1)
            curses.endwin()
            mode = "device code" if device_auth else "browser"
            print(f"\nCodex AccountDeck · {mode} login\n"
                  "Choose the account to add or renew in your browser.\n", flush=True)
            try:
                success = self.controller.login(device_auth)
            except CommandError as failure:
                error = str(failure)
        finally:
            curses.reset_prog_mode()
            self.screen.keypad(True)
            self.screen.timeout(80)
            curses.flushinp()
            self.screen.clearok(True)
            self.threads.set_cursor(0)
            self.action = False
        self.focus = "accounts"
        if success:
            self.start_action()
        else:
            self.refresh()
            self.status, self.error = error or "Login cancelled · accounts reloaded", bool(error)
            self.status_until = time.monotonic() + 12
            self.check_daemon()

    def finish_messages(self):
        while True:
            try:
                message = self.messages.get_nowait()
            except Empty:
                break
            kind = message[0]
            if kind == "account":
                _, generation, section, update = message
                if generation != self.generation:
                    continue
                self.loading.discard((update["account_key"], section))
                for account in self.accounts:
                    if account["account_key"] == update["account_key"]:
                        account.update(update)
                        break
            elif kind == "progress":
                self.status = message[1]
            elif kind == "daemon":
                if message[2] == self.daemon_epoch:
                    self.daemon = message[1]
            elif kind == "update_check":
                self.update_checking = False
                self.update_status = message[1]
            elif kind == "redeem":
                _, key, credit_id, status, error = message
                self.action = False
                for account in self.accounts:
                    if account["account_key"] == key:
                        account.update(usage_live=False, resets_live=False)
                        if not error:
                            account["credits"] = [credit for credit in account.get("credits") or [] if credit.get("id") != credit_id]
                        break
                self.refresh()
                self.status, self.error, self.status_until = status, error, time.monotonic() + 12
            elif kind == "action":
                self.action = False
                # Refresh even on failure. The switch can succeed before a failed restart.
                self.refresh()
                self.index = next((i for i, a in enumerate(self.accounts) if a["active"]), self.index)
                self.status, self.error = message[1:]
                self.status_until = time.monotonic() + 8
                self.check_daemon()

    def resume_selected(self):
        if self.action or self.threads.pending or self.resumer.pending:
            self.resumer.status, self.resumer.error = "Wait for the current operation to finish", True
            return
        try:
            plan = resume_plan(self.resumer.selected, self.accounts, self.args.codex_bin, self.args.offline)
        except (CommandError, OSError, ValueError, TypeError, KeyError) as error:
            self.resumer.status, self.resumer.error = clean(error), True
            return
        self.client.close()
        self.action = True
        self.daemon_epoch += 1
        self.generation += 1
        self.loading.clear()
        result, failed = "Returned from Codex", False
        curses.def_prog_mode()
        try:
            self.threads.set_cursor(1)
            curses.endwin()
            print("\nCodex AccountDeck · Resume: " + clean(self.resumer.selected.title), flush=True)
            if plan.archived:
                restored = self.controller.run([self.args.codex_bin, "unarchive", "--", self.resumer.selected.id])
                if restored.returncode:
                    raise CommandError("Could not restore the archived thread")
            if self.demo:
                print("\nDEMO CONVERSATION · simulated resume\n")
                print(self.resumer.store.content(self.resumer.selected, threading.Event()))
                input("\nPress Enter to return to AccountDeck · no model or external process is used. ")
                result, code = "Returned from demo conversation", 0
            else:
                with subprocess.Popen(plan.command, cwd=plan.cwd,
                                      env={**os.environ, "CODEX_HOME": str(self.home)}) as process:
                    try:
                        code = process.wait()
                    except KeyboardInterrupt:
                        try:
                            process.terminate()
                        except ProcessLookupError:
                            pass
                        try:
                            process.wait(timeout=3)
                        except subprocess.TimeoutExpired:
                            process.kill()
                            process.wait()
                        code = 130
            if code not in (0, 130):
                result, failed = f"Codex exited with status {code}", True
        except KeyboardInterrupt:
            result = "Resume cancelled"
        except (CommandError, OSError, EOFError) as error:
            result, failed = clean(error), True
        finally:
            curses.reset_prog_mode()
            self.screen.keypad(True)
            self.screen.timeout(80)
            curses.flushinp()
            self.screen.clearok(True)
            self.threads.set_cursor(0)
            self.action = False
        # Drain background messages before publishing the foreground result.
        self.finish_messages()
        self.refresh()
        self.resumer.refresh(self.accounts)
        self.status, self.error = result, failed
        self.status_until = time.monotonic() + 8
        self.check_daemon()

    def rename_selected(self):
        if self.action or self.threads.pending or self.resumer.pending:
            self.resumer.status, self.resumer.error = "Wait for the current operation to finish", True
            return
        if not self.resumer.selected:
            self.resumer.status, self.resumer.error = "Select a thread to rename", True
            return
        self.threads.target = self.resumer.selected
        self.threads.mode, self.threads.editor = "rename", self.renamer.LineEditor()
        self.threads.error = False

    def finish_thread_actions(self):
        pending = self.threads.pending
        self.threads.finish_pending()
        if pending and self.threads.pending is None:
            self.status = self.threads.status if self.threads.error else "Renamed: " + self.threads.pending_name
            self.error, self.status_until = self.threads.error, time.monotonic() + 8
            if not self.threads.error:
                self.resumer.refresh(self.accounts)

    def init_colors(self):
        try:
            curses.start_color()
            curses.use_default_colors()
        except curses.error:
            pass
        palette = {"accent": (125, 211, 252), "text": (226, 232, 240), "muted": (148, 163, 184),
                   "border": (71, 85, 105), "green": (134, 239, 172), "amber": (253, 186, 116),
                   "red": (252, 129, 129), "purple": (196, 181, 253)}
        for name, rgb in palette.items():
            self.styles[name] = self.threads.colors.attribute(rgb)
        self.threads.accent, self.threads.failure = self.style("accent"), self.style("red")
        self.threads.background = self.renamer.RenamerApp.terminal_background()

        # TerminalColors allocates low pairs for text and thread colors.
        # Reuse their foregrounds on a single dark teal background.
        bg = self.threads.colors.attribute((16, 57, 64))
        for index, name in enumerate(palette):
            attr = curses.A_REVERSE
            if bg and getattr(curses, "COLOR_PAIRS", 0) >= 256:
                try:
                    background = curses.pair_content(curses.pair_number(bg))[0]
                    foreground = curses.pair_content(curses.pair_number(self.style(name)))[0]
                    curses.init_pair(255 - index, foreground, background)
                    attr = curses.color_pair(255 - index)
                except curses.error:
                    pass
            self.styles["active_" + name] = attr

    def split(self):
        _, width = self.screen.getmaxyx()
        return min(66, max(36, width * 44 // 100))

    def version_label(self):
        status = self.update_status
        if status.available(VERSION):
            return f"Update available · v{status.latest}", "amber"
        if self.demo or self.args.offline or getattr(self.args, "no_update_check", False):
            return "Updates off", "muted"
        if self.update_checking:
            return "Checking updates…", "muted"
        if status.failed or not status.latest:
            return "Update check unavailable", "amber"
        return "Up to date", "green"

    def draw_chrome(self):
        height, width = self.screen.getmaxyx()
        if width >= 108:
            for y, row in enumerate(WORDMARK):
                self.line(y, 2, row, len(row), self.style("accent") | curses.A_BOLD)
            logo_end = 2 + len(WORDMARK[0])
        else:
            title = "C O D E X   A C C D E C K" if width >= 80 else "CODEX ACCDECK"
            self.line(1, 2, title, len(title), self.style("accent") | curses.A_BOLD)
            logo_end = 2 + len(title)
        gap = (width - logo_end - 23 - 25 - 2) // 2
        server_x = logo_end + gap
        version_x = width - 27
        state = "DEMO · FICTIONAL DATA" if self.demo else "● Server online" if self.daemon == "running" else "○ Server " + self.daemon
        self.line(0, server_x, state, 23, self.style("green" if self.daemon == "running" else "muted"))
        live = [a for a in self.accounts if a.get("usage_live")]
        checked = max(filter(None, (timestamp(a.get("usage_at")) for a in live or self.accounts)), default=None)
        label = "Limits checked" if live else "Limits saved"
        stamp = checked.astimezone().strftime("%H:%M") if checked else "—"
        self.line(1, server_x, f"{label} {stamp}" + ("  " + spinner_frame() if self.loading else ""), 23, self.style("text"))
        update, color = self.version_label()
        self.line(0, version_x, f"Version v{VERSION}", 25, self.style("text") | curses.A_BOLD)
        self.line(1, version_x, update, 25, self.style(color))
        self.line(3, 1, "─" * (width - 2), width - 2, self.style("border"))
        divider = self.split()
        for y in range(4, height - 1):
            self.line(y, divider, "│", 1, self.style("border"))

        message, error = "", False
        if self.action or time.monotonic() < self.status_until:
            message, error = self.status, self.error
        elif self.threads.pending:
            message = "Saving thread name…"
        elif self.focus == "threads":
            message, error = self.resumer.status, self.resumer.error
            if self.resumer.index_status and not error:
                message += " · " + self.resumer.index_status
        elif self.error:
            message, error = self.status, True
        elif self.accounts:
            account = self.accounts[self.index]
            message = account.get("usage_error") or account.get("resets_error") or ""
            error = bool(message)
        self.line(height - 1, 2, clean(message), width - 4, self.style("red" if error else "muted"))

    def window_values(self, account, field):
        window = account.get("usage", {}).get(field)
        percent = remaining_percent(window)
        expiry = timestamp(window.get("resets_at")) if isinstance(window, dict) else None
        seconds = (expiry - datetime.now(UTC)).total_seconds() if expiry else None
        return percent, seconds

    def bar(self, y, x, width, title, percent, seconds, style):
        label_width = 7
        time_width = 10
        bar_width = max(3, width - label_width - time_width - 6)
        filled = 0 if percent is None else round(bar_width * percent / 100)
        color = "muted" if percent is None else "red" if percent <= 10 else "amber" if percent <= 30 else "green"
        self.line(y, x, title, label_width, style("muted"))
        self.line(y, x + label_width, "━" * bar_width, bar_width, style("border"))
        if filled:
            self.line(y, x + label_width, "━" * filled, filled, style(color) | curses.A_BOLD)
        percent_text = " --%" if percent is None else f"{percent:3.0f}%"
        self.line(y, x + label_width + bar_width + 1, percent_text, 4, style(color))
        self.line(y, x + width - time_width, "↻ " + short_time(seconds), time_width, style("muted"))

    def reset_color(self, seconds):
        return "purple" if seconds is None else "red" if seconds <= 86400 else "amber" if seconds <= self.args.warning_days * 86400 else "green"

    def draw_accounts(self):
        height, _ = self.screen.getmaxyx()
        width = self.split() - 2
        focused = self.focus == "accounts"
        heading = self.style("accent" if focused else "muted") | curses.A_BOLD
        title = f"{len(self.accounts)} ACCOUNTS"
        self.line(4, 2, title, len(title), heading)
        if not self.accounts:
            self.line(6, 2, self.status, width - 2, self.style("muted"))
            return
        counts = [reset_count(a) for a in self.accounts]
        total = sum(c or 0 for c in counts)
        summary = f"{total}{'+' if None in counts else ''} SAVED RESETS"
        self.line(4, width - len(summary), summary, len(summary), self.style("muted"))
        available = height - 6
        stride = 5 if available >= len(self.accounts) * 5 - 1 else 4
        page = max(1, (available + stride - 4) // stride)
        if page < len(self.accounts):
            self.line(4, len(title) + 3, f"{self.index + 1}/{len(self.accounts)}",
                      width - len(summary) - len(title) - 4, self.style("muted"))
        self.offset = max(0, min(self.offset, self.index, len(self.accounts) - page), self.index - page + 1)
        for pos, account in enumerate(self.accounts[self.offset:self.offset + page]):
            y = 5 + pos * stride
            selected = focused and self.offset + pos == self.index
            active = account["active"]

            def style(name):
                return self.styles.get("active_" + name, curses.A_REVERSE) if active else self.style(name)

            for row in range(y, y + 4):
                if active:
                    self.line(row, 1, " " * width, width, style("text"))
                self.line(row, 1, "┃" if selected else "│", 1, style("accent" if selected else "border"))
            name = clean(account.get("alias") or account.get("email") or "Unknown account")
            error = account.get("usage_error") or account.get("resets_error")
            live = account.get("usage_live") and account.get("resets_live")
            state = "" if live else "CACHED"
            if active:
                state = "● ACTIVE"
            if error:
                state = "! " + state
            self.line(y, 2, "›" if selected else " ", 1, style("accent") | curses.A_BOLD)
            self.line(y, 3, name, width - len(state) - 4, style("text") | curses.A_BOLD)
            self.line(y, width - len(state), state, len(state), style("amber" if error else "green" if active else "muted"))
            for row, field, label in ((y + 1, "primary", "5h"), (y + 2, "secondary", "Weekly")):
                self.bar(row, 3, width - 4, label, *self.window_values(account, field), style)
            count = counts[self.offset + pos]
            label = "Resets " + ("…" if count is None else str(count))
            self.line(y + 3, 3, label, len(label), style("muted"))
            credits = usable_credits(account)
            if credits:
                seconds = expires_in(credits[0])
                self.line(y + 3, 5 + len(label), "↺ next " + short_time(seconds),
                          width - len(label) - 5, style(self.reset_color(seconds)))

    def draw_account_menu(self):
        account = self.accounts[self.index] if self.accounts else None
        title = clean(account.get("alias") or account.get("email")) if account else "Add account"
        window, columns, put = self.resumer.modal_window(self.screen, 12, title, self.style)
        if account:
            put(window, 2, 2, clean(account.get("email") or "Active account"), self.style("muted"), columns - 5)
            credits = usable_credits(account)
            count = reset_count(account)
            detail = "Saved resets · " + ("unknown" if count is None else str(count))
            if credits:
                detail += "   " + "   ".join("↺ " + short_time(expires_in(c)) for c in credits)
            put(window, 3, 2, detail, self.style("text"), columns - 5)
        options = ["Login · browser", "Login · device code"]
        if account:
            options.append("Redeem saved reset")
        for i, label in enumerate(options):
            selected = self.menu_choice == i
            attr = self.style("accent") | curses.A_REVERSE if selected else self.style("text")
            put(window, 5 + i, 2, ("› " if selected else "  ") + label, attr, columns - 5)
        if self.error:
            put(window, 9, 2, self.status, self.style("amber"), columns - 5)
        window.noutrefresh()

    def draw_editor(self):
        app = self.threads
        window, columns, put = self.resumer.modal_window(self.screen, 9, "Rename thread", self.style)
        put(window, 2, 2, "Current: " + app.target.title, self.style("muted"), columns - 5)
        text, cursor = app.editor.viewport(columns - 9)
        put(window, 4, 2, "> " + self.renamer.fit(text, columns - 8), self.style("accent") | curses.A_REVERSE, columns - 5)
        put(window, 6, 2, "Enter Save", self.style("muted"), columns - 5)
        if app.error:
            put(window, 7, 2, app.status, self.style("red"))
        window.move(4, 4 + cursor)
        window.noutrefresh()

    def draw_reset_picker(self):
        height, _ = self.screen.getmaxyx()
        count = min(height - 2, len(self.reset_choices) + 7)
        window, columns, put = self.resumer.modal_window(self.screen, count, "Redeem saved reset", self.style)
        label = clean(self.reset_account.get("alias") or self.reset_account.get("email") or "Selected account")
        put(window, 2, 2, "Account: " + label, self.style("text"), columns - 5)
        put(window, 3, 2, "This spends one saved reset immediately.", self.style("amber"), columns - 5)
        capacity = count - 7
        start = min(max(0, self.reset_choice - capacity + 1), len(self.reset_choices) - capacity)
        for i, credit in enumerate(self.reset_choices[start:start + capacity], start):
            selected = i == self.reset_choice
            expiry = timestamp(credit.get("expires_at"))
            expiry_label = expiry.astimezone().strftime("%d %b %H:%M") if expiry else "Unknown expiry"
            prefix = "› " if selected else "  "
            title = clean(credit.get("title") or "Saved reset")
            attr = self.style(self.reset_color(expires_in(credit))) | (curses.A_REVERSE if selected else 0)
            width = columns - 5
            text = self.renamer.fit(prefix + title, width - len(expiry_label) - 3)
            put(window, 4 + i - start, 2, text + "   " + expiry_label, attr, width)
        if self.confirm_reset is None:
            put(window, count - 2, 2, "Enter to review", self.style("muted"), columns - 5)
        else:
            for i, label in enumerate((" Cancel ", " Redeem now ")):
                attr = self.style("amber") | (curses.A_REVERSE if i == self.confirm_reset else 0)
                put(window, count - 2, 2 + i * 11, label, attr, len(label))
        window.noutrefresh()

    def draw(self):
        self.screen.erase()
        height, width = self.screen.getmaxyx()
        if width < 76 or height < 18:
            self.threads.set_cursor(0)
            self.put(0, 0, "Resize terminal to at least 76 × 18.")
            self.screen.refresh()
            return
        focused = self.focus == "threads"
        editing = focused and (self.threads.mode or self.resumer.mode in ("", "directory"))
        self.threads.set_cursor(int(bool(editing)))
        self.draw_chrome()
        self.draw_accounts()
        self.resumer.draw(self.screen, self.line, self.style, self.threads.thread_style, self.split() + 2, focused)
        if focused and not self.resumer.mode and not self.threads.mode:
            self.resumer.place_cursor(self.screen, self.split() + 2)
        self.screen.noutrefresh()
        if self.reset_account is not None:
            self.draw_reset_picker()
        elif self.menu_choice is not None:
            self.draw_account_menu()
        elif self.threads.mode:
            self.draw_editor()
        elif self.resumer.mode:
            self.resumer.draw_modal(self.screen, self.style)
        curses.doupdate()

    def handle_reset_key(self, key):
        if key == "\x1b":
            self.reset_account, self.confirm_reset = None, None
        elif self.confirm_reset is not None:
            if key in (curses.KEY_LEFT, curses.KEY_RIGHT):
                self.confirm_reset = int(key == curses.KEY_RIGHT)
            elif key in ENTER:
                confirm = self.confirm_reset
                self.confirm_reset = None
                if confirm:
                    account, credit = self.reset_account, self.reset_choices[self.reset_choice]
                    self.reset_account = self.menu_choice = None
                    self.redeem_reset(account, credit)
        elif key == curses.KEY_UP:
            self.reset_choice = max(0, self.reset_choice - 1)
        elif key == curses.KEY_DOWN:
            self.reset_choice = min(len(self.reset_choices) - 1, self.reset_choice + 1)
        elif key in ENTER:
            self.confirm_reset = 0

    def handle_key(self, key):
        if key in CLOSE_KEYS:
            key = "\x1b"
        elif key == "\x06":  # Ctrl+F
            self.menu_choice = self.reset_account = self.confirm_reset = None
            if self.threads.mode:
                self.threads.handle_key("\x1b", 1)
            while self.resumer.mode:
                self.resumer.handle_key("\x1b")
            self.focus = "threads"
            self.status_until = 0.0
            return True
        if isinstance(key, str) and not key.isprintable() and key not in ("\n", "\r", "\x1b", "\x7f", "\b"):
            return True
        if self.reset_account is not None:
            self.handle_reset_key(key)
        elif self.menu_choice is not None:
            if key == "\x1b":
                self.menu_choice = None
            elif key == curses.KEY_UP:
                self.menu_choice = max(0, self.menu_choice - 1)
            elif key == curses.KEY_DOWN:
                self.menu_choice = min(2 if self.accounts else 1, self.menu_choice + 1)
            elif key in ENTER:
                if self.menu_choice == 2:
                    self.open_reset_picker()
                else:
                    device = self.menu_choice == 1
                    self.menu_choice = None
                    self.login(device_auth=device)
        elif self.threads.mode:
            self.threads.handle_key(key, 1)
        elif self.resumer.mode:
            if self.resumer.handle_key(key) == "rename":
                self.rename_selected()
        elif key == "\x1b":
            if not self.action and not self.threads.pending:
                return False
            self.status = "Finishing the current operation…"
        elif key == curses.KEY_LEFT:
            self.focus = "accounts"
        elif self.focus == "threads" or (isinstance(key, str) and key.isprintable()):
            self.focus = "threads"
            self.status_until = 0.0
            if self.resumer.handle_key(key) == "resume":
                self.resume_selected()
        elif key == curses.KEY_RIGHT:
            self.focus = "threads"
        elif key == curses.KEY_UP:
            self.index = max(0, self.index - 1)
        elif key == curses.KEY_DOWN:
            self.index = min(max(0, len(self.accounts) - 1), self.index + 1)
        elif key in ENTER and not self.action:
            if not self.accounts or self.accounts[self.index]["active"]:
                self.menu_choice = 0
            else:
                self.start_action(dict(self.accounts[self.index]))
        return True

    def run(self, screen):
        self.screen = screen
        screen.keypad(True)
        screen.timeout(80)
        curses.set_escdelay(25)
        self.init_colors()
        self.refresh()
        self.check_daemon()
        self.resumer.refresh(self.accounts)
        self.check_updates()
        # Keep Ctrl+C in the dashboard. endwin restores normal input for login and resume.
        curses.raw()
        try:
            while True:
                self.finish_messages()
                self.finish_thread_actions()
                self.resumer.finish_pending()
                if not self.action and not self.loading and time.monotonic() - self.last_refresh >= self.args.interval:
                    self.refresh()
                    self.check_daemon()
                    self.check_updates()
                if not self.resumer.indexing and time.monotonic() - self.resumer.last_index >= self.args.interval:
                    self.resumer.refresh(self.accounts)
                self.draw()
                screen.timeout(25 if self.focus == "threads" and self.resumer.pending else 80)
                try:
                    key = screen.get_wch()
                except curses.error:
                    continue
                if key == curses.KEY_RESIZE:
                    continue
                height, width = screen.getmaxyx()
                if (width < 76 or height < 18) and key not in CLOSE_KEYS:
                    continue
                if not self.handle_key(key):
                    break
        finally:
            curses.noraw()
            self.threads.colors.restore()

    def close(self):
        self.closing.set()
        # Mutations run to completion; network refresh workers can be abandoned.
        if self.action_thread and self.action_thread.is_alive():
            self.action_thread.join()
        self.threads.close()
        self.resumer.close()


def main(argv=None):
    parser = argparse.ArgumentParser(prog="codex-accountdeck", description=__doc__)
    parser.add_argument("--codex-home", type=Path, default=Path(os.environ.get("CODEX_HOME") or Path.home() / ".codex"))
    parser.add_argument("--codex-bin", default="codex")
    parser.add_argument("--auth-bin", default="codex-auth")
    parser.add_argument("--renamer-dir", type=Path, default=Path(os.environ.get("CODEX_RENAMER_DIR") or ROOT),
                        help="Use a different renamer implementation (default: bundled)")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--renamer", action="store_true", help="Focus the Threads pane (alias for --threads)")
    mode.add_argument("--threads", "--resumer", dest="resumer", action="store_true", help="Focus the Threads pane for search and resume")
    mode.add_argument("--check-update", action="store_true", help="Check the latest stable release and print the result")
    mode.add_argument("--update", action="store_true", help="Install the latest stable release through your installer")
    parser.add_argument("--directory", type=Path, help="Threads: filter this directory and its subfolders")
    parser.add_argument("--demo", action="store_true", help="Screenshot/demo mode with disposable fictional accounts and threads; no network or external commands")
    parser.add_argument("--offline", action="store_true", help="Show saved limits and use the local thread index")
    parser.add_argument("--no-update-check", action="store_true", help="Skip the automatic version check")
    parser.add_argument("--interval", type=int, default=180, help="Refresh accounts and the thread index every N seconds (minimum 30)")
    parser.add_argument("--warning-days", type=int, default=7)
    parser.add_argument("--limit", type=int, default=200, help="Legacy option; the Threads pane always loads all local threads")
    parser.add_argument("--version", action="version", version=f"codex-accountdeck {VERSION}")
    args = parser.parse_args(argv)
    if args.interval < 30 or args.warning_days < 1 or args.limit < 1:
        parser.error("interval must be >=30, warning-days and limit must be positive")
    if args.check_update or args.update:
        if args.demo or args.offline:
            parser.error("Update commands require a network connection and are unavailable in demo or offline mode")
        return update_from_terminal(args)
    if not sys.stdin.isatty() or not sys.stdout.isatty():
        parser.error("Open Codex AccountDeck in an interactive terminal")
    app, demo_directory = None, None
    original_directory = Path.cwd()
    try:
        if args.demo:
            from hub_demo import create_demo
            demo_directory = tempfile.TemporaryDirectory(prefix="codex-accountdeck-demo-")
            args.codex_home = Path(demo_directory.name)
            args.renamer_dir = ROOT
            create_demo(args.codex_home)
            # Relative fictional project paths stay short and contain no real username.
            os.chdir(args.codex_home)
        renamer = load_renamer(args.renamer_dir)
        renamer.configure_locale()
        app = HubApp(args, renamer)
        curses.wrapper(app.run)
    except KeyboardInterrupt:
        return 130
    except (OSError, curses.error) as error:
        print("Codex AccountDeck: " + clean(error), file=sys.stderr)
        return 1
    finally:
        if app:
            app.close()
        if demo_directory:
            os.chdir(original_directory)
            demo_directory.cleanup()
    return 0


def update_from_terminal(args):
    try:
        status = ReleaseCheck(args.codex_home.expanduser()).check(force=True)
        if status.failed:
            raise UpdateError("Could not check GitHub. Try again later.")
        print(f"Installed v{VERSION} · latest stable v{status.latest}", flush=True)
        if not status.available(VERSION):
            print("AccountDeck is up to date.")
        elif args.update:
            apply_update(ROOT, status.latest)
        else:
            print(f"Update available. Run codex-accountdeck --update or see {release_page(status.latest)}")
        return 0
    except UpdateError as error:
        print(f"Codex AccountDeck: {error}", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        return 130


if __name__ == "__main__":
    raise SystemExit(main())
