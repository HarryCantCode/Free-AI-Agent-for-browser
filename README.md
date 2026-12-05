# Personal Browser AI Agent

A lightweight Python CLI agent that controls Microsoft Edge, Google Chrome, or Chromium live in a visible browser window using Playwright, Gemini Flash (free tier), hard-coded safety guardrails, and SQLite crash recovery.

---

## 1. Set Up Your Own Gemini API Key (Required Before Running the AI)

Your API key stays strictly on your machine and is never hardcoded or committed.

1. **Get a free Gemini API key** from Google AI Studio: <https://aistudio.google.com/apikey>
2. **Create your `.env` file** from the template in PowerShell:
   ```powershell
   Copy-Item .env.example .env
   ```
3. **Open `.env` and type your own key:**
   ```env
   GEMINI_API_KEY=your_actual_key_here
   ```
   *(Alternative: set it per terminal session without creating `.env`: `$env:GEMINI_API_KEY = "your_actual_key_here"`)*
4. **Verify your setup:**
   ```powershell
   .\.venv\Scripts\python.exe main.py --check-config
   ```
   You should see `GEMINI_API_KEY: SET (value hidden)` and your Edge browser path detected.

---

## 2. Quick Start

### One-Click Launch (Recommended)
Double-click **`run_agent.bat`** in the project folder—or run it from PowerShell:
```powershell
.\run_agent.bat
```
It automatically checks if Agent-Ready Edge is already open on port `9222`, launches Edge if it is closed, and starts your interactive `You>` prompt loop right away. You can also pass any flag or one-shot prompt:
```powershell
.\run_agent.bat "Open youtube and play kabisado by 4 of spades"
```

---

### Step A — Test Page Reading First (No API Key Needed)
1. Launch **Agent-Ready Microsoft Edge** so the agent can attach to your open tabs:
   ```powershell
   .\scripts\launch_edge_agent.ps1
   ```
2. Navigate to any page (or log into Gmail / a quiz / YouTube).
3. Run the **Page Distiller** check (Milestone 1):
   ```powershell
   .\.venv\Scripts\python.exe main.py --distill-only
   ```
   Pick your tab and inspect the numbered interactive elements printed in the terminal.

### Step B — Run the AI Agent
**Interactive prompt loop** (attaches to your open browser or launches Edge automatically, auto-selects your active tab, and lets you type prompts freely):
```powershell
.\.venv\Scripts\python.exe main.py
```
At the `You>` prompt, type anything (e.g., `"Go to YouTube and search Python Playwright tutorial"`) and press Enter.
* Type `/tabs` anytime to switch to a different tab.
* Type `/read` anytime to inspect the current tab's distilled DOM (no screenshots).
* Type `/scrape [auto|tables|cards|links] [csv|json|md] [filename]` to scrape the current tab directly into `exports/` (or just ask the AI in natural language to scrape multi-page lists/tables and export to CSV/JSON/Markdown).
* Type `/data [task_id] [limit]` to retrieve and display stored scraped records from SQLite.
* Type `/memory [query]` (or `/recall [query]`) to search or recall saved notes, preferences, tasks, and scraped data from SQLite.
* Type `/trust strict`, `/trust balanced`, or `/trust readonly` to change safety mode.
* Type `/speed fast`, `/speed normal`, or `/speed careful` to change execution speed.
* Type `/reload` after editing `.env` to reload settings without restarting the browser.
* Type `/quit` to exit, or press **`ESC`** *(asks `[y/n]`)* or **`Ctrl+C`** during a task to stop cleanly without losing progress.

**One-shot prompt** (executes immediately and exits):
```powershell
.\.venv\Scripts\python.exe main.py "Go to YouTube and search Python Playwright tutorial"
```

---

## 3. Useful Options & Trust Modes

| Command / Flag | Purpose |
| :--- | :--- |
| `--trust balanced` | Default. Executes navigation, searching, and routine clicks/forms automatically; still pauses on `Send`, `Post`, `Delete`, `Pay`, passwords, and CAPTCHAs. |
| `--trust strict` | Asks `[y/n]` before new tabs, leaving the domain, or state-changing buttons (`Submit`, `Send`, `Post`, `Delete`). |
| `--trust readonly` | Safe read-only browsing (great for testing Facebook). Blocks typing, dropdown edits, and state-changing clicks. |
| `--speed fast\|normal\|careful` | Execution speed profile (`fast` is default with 1.0s pacing and adaptive 429 slowdown; `careful` uses 5.0s pacing). |
| `--pick-tab` | Show a numbered tab picker on startup instead of auto-selecting your active tab. |
| `--browser edge\|chrome\|chromium` | Choose which Chromium browser to launch when no browser is attached (default: `edge`). |
| `--resume` / `--resume <ID>` | Resume the latest (or specific) paused/cancelled task from SQLite. |
| `--tasks` | List recent tasks and their statuses. |
| `--show-data [TASK_ID]` | Retrieve and display stored scraped items from SQLite (latest dataset or specific task ID). |
| `--recall [QUERY]` | Recall saved notes, preferences, tasks, and scraped items from SQLite without opening the browser. |
| `--set-pref KEY=VALUE` | Save a personal preference (e.g. `--set-pref email_signoff="Best, Alex"`). |

---

## 4. Running Tests

```powershell
.\.venv\Scripts\python.exe -m pytest -v
```

*(Note: If you ever want to use Playwright's standalone Chromium instead of Microsoft Edge, run `.\.venv\Scripts\playwright.exe install chromium`.)*
