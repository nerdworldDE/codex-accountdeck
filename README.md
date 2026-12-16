<div align="center">

# 🃏 Codex AccountDeck

Manage Codex accounts and resume local conversations side by side in your terminal.

![Python 3.10+](https://img.shields.io/badge/Python-3.10%2B-3776AB?style=flat-square&logo=python&logoColor=white)
![macOS / Linux / WSL](https://img.shields.io/badge/macOS_%2F_Linux_%2F_WSL-supported-7dd3fc?style=flat-square)
![No Python runtime dependencies](https://img.shields.io/badge/runtime_dependencies-zero-86efac?style=flat-square)
[![MIT license](https://img.shields.io/badge/license-MIT-c4b5fd?style=flat-square)](LICENSE)

</div>

![Codex AccountDeck demo showing four accounts with remaining quotas and saved resets beside eight local threads](docs/screenshots/dashboard.png)

*Try this dashboard with `codex-accountdeck --demo`. All accounts and conversations shown here are fictional.*

## ✨ What you can do

- **Switch accounts.** Select an account on the left and press **Enter**. The background marks your active login, even when you move the selection elsewhere.
- **Check remaining capacity.** Each account shows its five-hour and weekly limits, when they renew and when the next saved reset expires. Open the active account to sign in or redeem a reset.
- **Find a conversation.** Search titles, your messages and Codex replies across local accounts. The latest activity appears first. Opening a thread leaves its timestamp unchanged.
- **Resume or rename a thread.** Press **Enter** on the right to continue in the original project directory with the current login. Use **Filters & more** to rename a thread or narrow the list.

Four accounts fit in an **80 × 24** terminal. AccountDeck refreshes limits, server status and the local thread index in the background.

## 🧭 Missing threads after switching accounts?

[Codex CLI 0.168.0](https://github.com/openai/codex/releases/tag/rust-v0.168.0) introduced account-based filtering for new local conversations. A thread can disappear from the native history picker after a switch and still be on your machine.

AccountDeck searches the local history across logins and [resumes the selected thread by ID](https://github.com/openai/codex/blob/rust-v0.169.0/codex-rs/app-server/README.md#local-history-by-account). It keeps your current login and leaves Codex’s history settings unchanged. [Read more about thread visibility](docs/thread-visibility.md).

## 🚀 Quick start

You need **Python 3.10+ with `curses`**, the [Codex CLI](https://github.com/openai/codex), and [Codex-Auth](https://github.com/Loongphy/codex-auth) on your `PATH`. Tested on Linux/WSL and macOS, including automated terminal tests. The thread renamer is bundled.

Existing Homebrew users can update with `brew update` followed by `brew upgrade nerdworldDE/tap/codex-accountdeck`.

### Homebrew

```bash
brew install nerdworldDE/tap/codex-accountdeck
codex-accountdeck
```

Homebrew installs a compatible Python automatically. You still need Codex CLI and Codex-Auth.

### npm · directly from GitHub

```bash
npm install -g --allow-git=root git+https://github.com/nerdworldDE/codex-accountdeck.git
codex-accountdeck
```

This installs the bundled Python application, with no Node runtime dependencies or install scripts. Python 3.10+ with `curses` must already be available as `python3`. Use the GitHub URL above to install with npm.

### Python · pipx / uv

```bash
pipx install git+https://github.com/nerdworldDE/codex-accountdeck.git
# Or: uv tool install git+https://github.com/nerdworldDE/codex-accountdeck.git
codex-accountdeck
```

<details>
<summary>Run directly from source, without installing a Python package</summary>

```bash
git clone https://github.com/nerdworldDE/codex-accountdeck.git
cd codex-accountdeck
./codex-accountdeck
```

No sibling projects are needed. From this checkout, `pipx install .` / `uv tool install .` also works. `python3 install_hub.py` installs a launcher in `~/.local/bin`; keep the checkout in place and ensure that directory is on your `PATH`.

</details>

If the Codex command-line tools are not installed yet:

```bash
npm install -g @openai/codex @loongphy/codex-auth
```

No accounts yet? Press **Enter** in Accounts and choose browser or device-code login. After login, AccountDeck restarts the background service and refreshes the dashboard automatically.

## 🎭 Try the demo

```bash
codex-accountdeck --demo             # Four fictional accounts and simulated quotas
codex-accountdeck --demo --threads   # Search, resume and rename nine example conversations
```

The **DEMO · FICTIONAL DATA** badge stays visible. Work, Personal, Studio and Lab have different quotas, reset counts and expiry colors. The example conversations cover multiple projects and subfolders, with one archived conversation for the status filter.

Switching accounts, spending a reset, signing in and restarting the service are simulated. Choose Login from the active account to add another fictional account. Try typing `shutter` in Threads to find a match inside the thermal camera conversation. Press **Enter** to read the conversation and **Enter** again to return.

Demo mode always uses a fresh temporary data directory, even when `CODEX_HOME` or `--codex-home` points at your real installation. It reads no real accounts or conversations, sends no usage requests, and starts no Codex/Auth subprocesses. Data and view changes disappear when the demo exits. No installed Codex CLI or Codex-Auth is needed for the demo.

## ⌨️ Using the dashboard

| Key | Accounts | Threads |
| :--- | :--- | :--- |
| **↑ / ↓** | Select an account | Select a thread |
| **→** | Move to Threads | Open Filters & more |
| **←** | Stay in Accounts | Return to Accounts |
| **Enter** | Activate the selection or open the active account's menu | Resume the selected thread |
| **Esc** | Close the current menu or exit the dashboard | Close the current menu or exit the dashboard |

Activating an account restarts the Codex daemon in the background. Press **Enter** again on the active account to see login details, sign in with a browser or device code, or redeem a reset. During external login, **Ctrl+C** cancels the login and returns to the dashboard.

### Redeem a saved reset

Open the active account's menu and choose **Redeem saved reset**. Select a credit by title and expiry, then press **Enter** to review. The confirmation starts on **Cancel**. Move right to **Redeem now** and press **Enter** to spend the credit. AccountDeck verifies the credit before redemption and refreshes the balances afterwards.

🟢 More than 7 days left · 🟠 Within 7 days · 🔴 Within 1 day

### Find and resume a conversation

The **RUN** column shows a spinner while Codex is working. AccountDeck checks visible threads once a second and ignores unfinished turns after 24 hours without activity. Activity and title are visible by default. Activity comes from recorded turns, messages and tool actions. Opening a conversation leaves its position unchanged. A dash means no action timestamp is available. Directories stay hidden in the list and preview.

1. Start typing in either pane to search Threads. The default search covers titles, your messages and Codex replies. Commands, tool output, file changes and metadata are excluded unless quoted in a message. Search and filter results show the latest activity first. For equal timestamps, matches in titles take priority, followed by your messages and Codex replies. Quote an exact phrase or use Backspace to edit the query.
2. From Threads, press **→** to open **Filters & more**. Choose **Filters** to narrow results by directory, status, login, source or side chats. Type to narrow choices or enter a custom path. Directory filters include subfolders. Choose **Apply** to use the filters together, **Reset** to restore defaults or **Esc** to discard changes. Subagents and side chats are hidden initially. Resume their parent conversation.
3. The same menu lets you rename the selected thread, switch between conversation search and **Titles & paths**, choose columns, sort and reverse the order. Under **Visible columns**, use **Enter** to toggle a column, **← / →** to scroll columns and **Esc** to finish. Column and sort choices survive restarts. Your chosen sort applies to the unfiltered list.
4. Press **Enter** on a thread to run `codex --cd <original-directory> resume -- <thread-id>` with the **current login**. Resume keeps the account and daemon unchanged. An archived thread is restored first. Exiting Codex returns to AccountDeck.

At startup, AccountDeck checks all local threads in the background, including archived ones. Typing filters titles immediately and searches indexed messages as the background scan progresses. Older indexes that included tool output are rebuilt automatically. The index survives restarts in `$CODEX_HOME/accountdeck/thread-search.sqlite`. Refreshes reuse unchanged transcripts. On SQLite builds without FTS5 trigram support, full text search scans the cached text.

The cache contains conversation text and stays local with private file permissions. Thread discovery and search run locally. Older installations without a metadata database are discovered recursively from their rollout directories.

The original login does not need to be saved. If the project directory no longer exists, Threads shows a clear error. Offline mode allows local renaming and resuming active threads; archive restoration requires leaving offline mode.

## ⬆️ Updates

The header shows the installed version and whether a newer stable GitHub release is available. AccountDeck checks in the background and caches successful results for 24 hours. Use `--no-update-check` to skip automatic checks. Offline and demo modes skip version checks entirely.

```bash
codex-accountdeck --check-update
codex-accountdeck --update
```

`--update` delegates installation to Homebrew, global npm, pip in an ordinary virtual environment, or Git for a clean checkout on `main` from the official repository. Git updates to the published release tag. For pipx and uv tool installations, the command prints the corresponding installer command. Relaunch AccountDeck after installing.

## ⚙️ A few useful options

```bash
codex-accountdeck --threads          # Focus the Threads pane
codex-accountdeck --threads --directory ~/projects/luna  # Include subfolders
codex-accountdeck --offline          # Saved quotas; no account/daemon actions
codex-accountdeck --warning-days 10  # Warn earlier about expiring resets
codex-accountdeck --interval 60      # Refresh every minute
codex-accountdeck --help             # All options
```

`--renamer` and `--resumer` remain aliases for focusing Threads. `CODEX_HOME` and `--codex-home` select the Codex data directory. Refresh defaults to **3 minutes**. Offline mode still allows local thread renaming.

Optional source-checkout shortcuts: `python3 install_hub.py --shortcuts` adds `sw`/`ws`/`sww` for Accounts and `cr`/`cn` for Threads. It backs up `~/.profile` first. Reload with `. ~/.profile`. Normal installation leaves your shell configuration alone.

## 🔐 Local by design

AccountDeck reads your local Codex-Auth account registry. Usage and confirmed reset requests send the selected account's access token directly to ChatGPT. Redirects are blocked. Account switching and login are delegated to Codex-Auth. Thread renaming uses local metadata, with a local app-server fallback.

**No model calls, telemetry, or token logging.** The version check queries the public GitHub release metadata without account data or credentials. Redeeming a reset requires confirmation in Accounts. An exclamation mark flags a failed refresh. Select the affected account to see the error. ChatGPT's usage/reset endpoints are internal and can change.

## 🛠️ Development

```bash
python3 -m unittest discover -v
```

Tests use fictional accounts and temporary thread databases, including complete keyboard and login journeys in a pseudoterminal. See [development notes](docs/development.md) for builds and [legacy reset tools](docs/legacy-resets.md) for the original desktop/one-shot utilities.

---

Made for people who have more Codex accounts than spare attention. 💛

[MIT](LICENSE) · Independent community project, not affiliated with OpenAI. Thanks to [Codex-Auth](https://github.com/Loongphy/codex-auth) for account management.
