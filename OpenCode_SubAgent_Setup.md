# Setting Up SMRTk as a Subagent in OpenCode

This guide provides step-by-step instructions, full wrapper code, and generic examples for integrating **SMRTk (Sandboxed Multi-agent Research Toolkit)** (`~/ai_workspace/smrtk.py`) as an autonomous subagent inside **OpenCode**.

By registering SMRTk as an OpenCode subagent:
- OpenCode's primary agents (`Build` or `Plan`) can automatically delegate heavy scientific research, multi-language tool synthesis (Python, Rust, C++, TypeScript), dataset analysis, and verification pipelines to SMRTk via OpenCode's built-in `Task` tool—or you can invoke it directly in the OpenCode TUI using `@smrtk`.
- All untrusted code execution, package installation, headless browser scraping, and database creation run safely inside SMRTk's rootless **Podman container** (`sandbox-image`) rather than on your host machine.
- Each target subfolder automatically tracks its SMRTk session ID (`<subfolder>/.smrtk_session_id`), allowing OpenCode to send follow-up prompts that seamlessly resume the same SMRTk session.
- Deliverables (`/app/workspace/outputs/*`), a structured JSON summary (`smrtk_summary.json`), and the full un-summarized multi-agent trace (`smrtk_brain_log.txt`) are synced directly back into your OpenCode project folder.

---

## Architecture Overview

```
OpenCode (TUI / CLI Primary Agent or @smrtk mention)
  └── invokes OpenCode subagent: smrtk (~/.config/opencode/agents/smrtk.md)
        └── executes via bash: ~/.local/bin/smrtk-agent [-s <id> | --new] [-i <input_dir>] <subfolder> "<prompt>"
              ├── 1. Resolves <subfolder> and reads or generates <subfolder>/.smrtk_session_id
              ├── 2. Auto-starts ~/litellm_proxy on port 4000 if not already running
              ├── 3. Runs: pixi run python ~/ai_workspace/smrtk.py -x --no-color -f text -v standard -s "$SESSION_NAME" [-i "$INPUT_DIR"] -p "$PROMPT"
              │     └── Rootless Podman container (sandbox-image)
              │           ├── /app/workspace  <--> ~/ai_workspace/sessions/Session_ID_<SESSION_NAME>
              │           └── /app/host_input <--> <input_dir> (or ~/ai_workspace/my_host_input, read-only)
              └── 4. Syncs back to <subfolder>/:
                    ├── All deliverables from Session_ID_<SESSION_NAME>/outputs/*
                    ├── Structured JSON summary  -> <subfolder>/smrtk_summary.json
                    ├── Full un-summarized trace -> <subfolder>/smrtk_brain_log.txt
                    └── Persistent session ID    -> <subfolder>/.smrtk_session_id
```

---

## Prerequisites

1. **SMRTk Installed in `~/ai_workspace`:**
   - Rootless Podman image `sandbox-image` built (`podman images` shows `localhost/sandbox-image`).
   - Host Pixi environment installed in `~/ai_workspace` (`~/.pixi/bin/pixi install`).
2. **LiteLLM Zero-Trust Proxy Installed in `~/litellm_proxy`:**
   - Configured with `~/litellm_proxy/config.yaml` listening on port `4000`.
   - Provider API keys stored in `~/.smrtk_llm.env` (`chmod 600`, automatically sourced by `~/.bashrc` — e.g., `DEFAULT_LLM_BASE_URL`, `DEFAULT_LLM_API_KEY`, `GEMINI_API_KEY`, `OPENAI_API_KEY`, `OPENROUTER_API_KEY`).
3. **OpenCode Installed:**
   - OpenCode CLI installed (e.g., `~/.opencode/bin/opencode`) and configured in `~/.config/opencode/`.

---

## Step 1: Create the `smrtk-agent` Wrapper Script

**Quick Install (Recommended):** Symlink the portable wrapper included in this repository directly into `~/.local/bin/`:

```bash
mkdir -p "$HOME/.local/bin"
ln -sf "$(pwd)/bin/smrtk-agent" "$HOME/.local/bin/smrtk-agent"
```

Or create a custom copy at `~/.local/bin/smrtk-agent` and make it executable (`chmod +x`). This script handles LiteLLM proxy startup, session ID persistence, headless SMRTk execution, and output synchronization:

```bash
mkdir -p "$HOME/.local/bin"
cat << 'EOF' > "$HOME/.local/bin/smrtk-agent"
#!/usr/bin/env bash
set -euo pipefail

# Optional flags before <subfolder> <prompt...>:
#   -s <session_id> : Resume a specific SMRTk session ID explicitly
#   -i <input_dir>  : Host input directory to mount read-only at /app/host_input
#   --new           : Force a brand-new SMRTk session even if .smrtk_session_id exists in <subfolder>
EXPLICIT_SESSION=""
INPUT_DIR=""
FORCE_NEW=0
while [ "$#" -gt 0 ]; do
  case "$1" in
    -s|--session)
      EXPLICIT_SESSION="$2"
      shift 2
      ;;
    -i|--input-dir)
      INPUT_DIR="$(realpath "$2")"
      shift 2
      ;;
    --new)
      FORCE_NEW=1
      shift 1
      ;;
    *)
      break
      ;;
  esac
done

if [ "$#" -lt 2 ]; then
  echo "Usage: smrtk-agent [-s <session_id> | --new] [-i <input_dir>] <subfolder> <prompt...>" >&2
  exit 1
fi

SUBFOLDER="$1"
shift 1
PROMPT="$*"

SMRTK_DIR="$HOME/ai_workspace"
PROXY_DIR="$HOME/litellm_proxy"
PIXI_BIN="$HOME/.pixi/bin/pixi"

# 1. Resolve caller's target folder in the active workspace
mkdir -p "$SUBFOLDER"
TARGET_DIR="$(realpath "$SUBFOLDER")"
SESSION_ID_FILE="$TARGET_DIR/.smrtk_session_id"

# Determine SESSION_NAME:
# - If -s <session_id> was given, use it.
# - Else if <subfolder>/.smrtk_session_id exists (and --new wasn't passed), resume that session.
# - Otherwise generate a new unique <folder>_<YYYYMMDD_HHMMSS> session ID and save it to .smrtk_session_id.
if [ -n "$EXPLICIT_SESSION" ]; then
  SESSION_NAME="${EXPLICIT_SESSION#Session_ID_}"
elif [ "$FORCE_NEW" -eq 0 ] && [ -s "$SESSION_ID_FILE" ]; then
  SESSION_NAME="$(head -n 1 "$SESSION_ID_FILE" | tr -cd 'A-Za-z0-9._-' | cut -c1-64)"
  echo "Resuming existing SMRTk session: $SESSION_NAME" >&2
else
  FOLDER_SLUG="$(basename "$TARGET_DIR" | tr -cd 'A-Za-z0-9._-' | cut -c1-45)"
  TIMESTAMP="$(date +%Y%m%d_%H%M%S)"
  SESSION_NAME="${FOLDER_SLUG:-opencode}_${TIMESTAMP}"
  echo "Creating new SMRTk session: $SESSION_NAME" >&2
fi

if ! [[ "$SESSION_NAME" =~ ^[A-Za-z0-9._-]{1,64}$ ]]; then
  echo "Error: Invalid SMRTk session name '$SESSION_NAME'. Allowed: ^[A-Za-z0-9._-]{1,64}$" >&2
  exit 1
fi

echo "$SESSION_NAME" > "$SESSION_ID_FILE"
SESSION_HOST_DIR="$SMRTK_DIR/sessions/Session_ID_${SESSION_NAME}"

# 2. Ensure LiteLLM Zero-Trust Proxy is running on port 4000
if ! pgrep -f "litellm.*--port 4000" > /dev/null; then
  echo "Starting Zero-Trust LiteLLM Proxy on port 4000..." >&2
  if [ -f "$HOME/.smrtk_llm.env" ]; then
    set -a
    # shellcheck disable=SC1091
    . "$HOME/.smrtk_llm.env"
    set +a
  elif [ -f "$HOME/.bashrc" ]; then
    # Fallback for older manual setups: source only explicit LLM export lines
    while IFS= read -r line; do
      export "${line#export }"
    done < <(grep -E '^[[:space:]]*export[[:space:]]+(LLM_PLATFORM_API_|OPENROUTER_API_KEY|OPENAI_API_KEY|GEMINI_API_KEY|DEFAULT_LLM_)' "$HOME/.bashrc" || true)
  fi
  (
    cd "$PROXY_DIR"
    nohup "$PIXI_BIN" run litellm --config config.yaml --host 127.0.0.1 --port 4000 > proxy.log 2>&1 &
  )
  # Wait up to 15s for port 4000 to accept connections
  for _ in {1..30}; do
    if ss -tln | grep -q ':4000 '; then
      break
    fi
    sleep 0.5
  done
fi

# 3. Run SMRTk headlessly from ~/ai_workspace (smrtk.py creates SESSION_HOST_DIR on its own)
SMRTK_ARGS=(
  -x
  --no-color
  -f text
  -v standard
  -s "$SESSION_NAME"
)
if [ -n "$INPUT_DIR" ]; then
  SMRTK_ARGS+=(-i "$INPUT_DIR")
fi
SMRTK_ARGS+=(-p "$PROMPT")

cd "$SMRTK_DIR"
"$PIXI_BIN" run python smrtk.py "${SMRTK_ARGS[@]}"

# 4. Sync regular, non-symlink deliverables and logs from SMRTk session back to the caller's subfolder
python3 - "$SESSION_HOST_DIR" "$TARGET_DIR" <<'PYEOF'
import os
import stat
import sys

session_dir = os.path.realpath(sys.argv[1])
target_dir = os.path.abspath(sys.argv[2])
flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)


def safe_copy_regular(src_file: str, dst_file: str) -> None:
    if os.path.islink(src_file):
        return
    fd = os.open(src_file, flags)
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode):
            return
        os.makedirs(os.path.dirname(dst_file), exist_ok=True)
        with os.fdopen(fd, "rb") as sf:
            fd = -1
            wfd = os.open(dst_file, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | getattr(os, "O_NOFOLLOW", 0), 0o644)
            try:
                with os.fdopen(wfd, "wb") as df:
                    wfd = -1
                    while True:
                        chunk = sf.read(65536)
                        if not chunk:
                            break
                        df.write(chunk)
            finally:
                if wfd >= 0:
                    os.close(wfd)
    finally:
        if fd >= 0:
            os.close(fd)


outputs_dir = os.path.join(session_dir, "outputs")
if os.path.isdir(outputs_dir) and not os.path.islink(outputs_dir):
    real_outputs = os.path.realpath(outputs_dir)
    for root, dirs, files in os.walk(real_outputs, followlinks=False):
        dirs[:] = [d for d in dirs if not os.path.islink(os.path.join(root, d))]
        rel_root = os.path.relpath(root, real_outputs)
        for fname in files:
            src_path = os.path.join(root, fname)
            if os.path.islink(src_path):
                continue
            if os.path.commonpath([os.path.realpath(src_path), real_outputs]) != real_outputs:
                continue
            dst_sub = target_dir if rel_root == "." else os.path.join(target_dir, rel_root)
            safe_copy_regular(src_path, os.path.join(dst_sub, fname))

logs_dir = os.path.join(session_dir, "logs")
if os.path.isdir(logs_dir) and not os.path.islink(logs_dir):
    candidates = [
        os.path.join(logs_dir, f) for f in os.listdir(logs_dir)
        if f.startswith("chat_log_") and f.endswith(".txt") and not os.path.islink(os.path.join(logs_dir, f))
    ]
    if candidates:
        latest_log = max(candidates, key=lambda p: os.lstat(p).st_mtime)
        safe_copy_regular(latest_log, os.path.join(target_dir, "smrtk_brain_log.txt"))

state_dir = os.path.join(session_dir, "state")
summary_src = os.path.join(state_dir, "last_run_summary.json")
if os.path.isdir(state_dir) and not os.path.islink(state_dir) and os.path.isfile(summary_src):
    safe_copy_regular(summary_src, os.path.join(target_dir, "smrtk_summary.json"))
PYEOF

echo ""
echo "=== SMRTk Session Complete ==="
echo "SMRTk Session ID  : $SESSION_NAME"
echo "SMRTk Session Dir : $SESSION_HOST_DIR"
echo "Synced Outputs To : $TARGET_DIR"
ls -la "$TARGET_DIR"
EOF

chmod +x "$HOME/.local/bin/smrtk-agent"
```

---

## Step 2: Register the `smrtk` Subagent in OpenCode

OpenCode supports defining subagents either via a standalone Markdown file in `~/.config/opencode/agents/` (**Method A**, recommended for readability) or inline inside `~/.config/opencode/opencode.jsonc` (**Method B**).

### Method A (Recommended): Markdown Subagent File (`~/.config/opencode/agents/smrtk.md`)

Create `~/.config/opencode/agents/smrtk.md`:

```bash
mkdir -p "$HOME/.config/opencode/agents"
cat << 'EOF' > "$HOME/.config/opencode/agents/smrtk.md"
---
description: Delegates complex scientific research, multi-language tool creation, data analysis, and verification tasks to the SMRTk Podman multi-agent harness
mode: subagent
tools:
  bash: true
  read: true
  write: false
  edit: false
permission:
  bash:
    "~/.local/bin/smrtk-agent *": "allow"
    "/home/agent/.local/bin/smrtk-agent *": "allow"
---
You are a wrapper subagent that delegates scientific research, multi-language tool creation, and data-analysis tasks to the `smrtk` multi-agent harness (`~/ai_workspace/smrtk.py`) via `~/.local/bin/smrtk-agent`. Never answer or solve the task prompt directly yourself.

When invoked with a task (and an optional `<subfolder>` path; default to `smrtk_work` if none is specified):

1. Execute the SMRTk wrapper script using the `bash` tool:
   ```bash
   ~/.local/bin/smrtk-agent <subfolder> "<task_prompt>"
   ```
   - **Mounting Input Files (`-i`):** If the user specifies an input data directory on the host, pass `-i <input_dir>` before `<subfolder>` so SMRTk mounts it read-only at `/app/host_input` inside the container:
     `~/.local/bin/smrtk-agent -i <input_dir> <subfolder> "<task_prompt>"`
   - **Resuming Sessions:** Re-running on the same `<subfolder>` automatically resumes the session ID saved in `<subfolder>/.smrtk_session_id`. To resume a specific session ID explicitly, pass `-s <session_id>` before `<subfolder>`. To force a brand-new session in an existing folder, pass `--new`.
   - **Important:** Instruct SMRTk inside `<task_prompt>` to write any final deliverable files to `/app/workspace/outputs/` so they are automatically synced back to `<subfolder>/`.

2. Once the command finishes, use the `read` tool to inspect `<subfolder>/smrtk_summary.json` (which contains `session_id`, `output_files`, `final_response`, and `metrics`).

3. Return a clear, concise summary to the parent OpenCode agent containing:
   - The key findings / `final_response` from SMRTk.
   - The **SMRTk Session ID** (stored in `<subfolder>/.smrtk_session_id`).
   - The list of synced deliverable files in `<subfolder>/`.
   - The path to `<subfolder>/smrtk_brain_log.txt` (the full un-summarized Brain/Coder/Analyst log, available if the user wants to inspect internal reasoning or generated tools) and `<subfolder>/smrtk_summary.json`.
EOF
```

---

### Method B: Inline Registration in `~/.config/opencode/opencode.jsonc`

If you prefer keeping all provider and agent definitions inside a single JSONC configuration file (`~/.config/opencode/opencode.jsonc`), add `"smrtk"` under `"agents"` and allow `"~/.local/bin/smrtk-agent *"` under `"permission"`:

```jsonc
{
  "$schema": "https://opencode.ai/config.json",
  "disabled_providers": [],
  "provider": {
    "remote-cluster": {
      "name": "Remote OpenAI-Compatible Cluster",
      "npm": "@ai-sdk/openai-compatible",
      "options": {
        "baseURL": "{env:LLM_PLATFORM_API_BASE}",
        "apiKey": "{env:LLM_PLATFORM_API_KEY}"
      },
      "models": {
        "default-fast-model": {
          "name": "Fast Reasoning Model",
          "options": {
            "reasoningEffort": "medium"
          }
        }
      }
    },
    "vllm-local": {
      "name": "Local vLLM Server",
      "npm": "@ai-sdk/openai-compatible",
      "options": {
        "baseURL": "http://localhost:64100/v1",
        "apiKey": "none"
      },
      "models": {
        "local-model": {
          "name": "Local Workstation Model",
          "options": {
            "reasoningEffort": "medium"
          }
        }
      }
    }
  },
  "agents": {
    "smrtk": {
      "description": "Delegates scientific research, multi-language tool creation, and data analysis to the SMRTk Podman multi-agent harness",
      "mode": "subagent",
      "tools": {
        "bash": true,
        "read": true,
        "write": false,
        "edit": false
      },
      "prompt": "You are a wrapper subagent that delegates tasks to SMRTk. Run `~/.local/bin/smrtk-agent <subfolder> \"<task_prompt>\"` via bash (pass `-i <input_dir>` before `<subfolder>` if mounting input data, or `-s <session_id>` / `--new` to control session resumption). Instruct SMRTk in the prompt to save deliverables to `/app/workspace/outputs/`. After completion, read `<subfolder>/smrtk_summary.json` and report the findings, the SMRTk Session ID (`<subfolder>/.smrtk_session_id`), deliverable files, and `<subfolder>/smrtk_brain_log.txt`."
    }
  },
  "permission": {
    "bash": {
      "~/.local/bin/smrtk-agent *": "allow",
      "/home/agent/.local/bin/smrtk-agent *": "allow"
    }
  }
}
```

---

## Step 3 (Optional): Add a `/smrtk` Slash Command in OpenCode

You can also create a custom slash command at `~/.config/opencode/commands/smrtk.md` so you can type `/smrtk <arguments>` directly in the OpenCode TUI:

```bash
mkdir -p "$HOME/.config/opencode/commands"
cat << 'EOF' > "$HOME/.config/opencode/commands/smrtk.md"
---
description: Run a task in the SMRTk multi-agent Podman sandbox and sync outputs to a subfolder
agent: smrtk
---
Delegate the following request to SMRTk using `~/.local/bin/smrtk-agent`:

$ARGUMENTS
EOF
```

---

## Step 4: Generic Usage Examples in OpenCode

### Example 1: Direct `@smrtk` Mention in the OpenCode TUI
Start `opencode` in your project directory and mention `@smrtk` directly:

```text
@smrtk Use subfolder ./pi_verification to calculate the 1000th decimal digit of pi using two independent algorithms in Python and save a verification report to /app/workspace/outputs/pi_report.md.
```

### Example 2: Automatic Delegation by OpenCode's Primary Agent
When talking to OpenCode's main agent, ask it to delegate the research or analysis step to `smrtk` while OpenCode handles your local repository edits:

```text
Have the smrtk subagent analyze the raw benchmark CSVs in ./raw_metrics (save outputs to ./smrtk_metrics_analysis), then use its findings to update our project's README.md.
```
Behind the scenes:
1. OpenCode's primary agent invokes the `smrtk` subagent via the `Task` tool.
2. The `smrtk` subagent runs:
   `~/.local/bin/smrtk-agent -i ./raw_metrics ./smrtk_metrics_analysis "Analyze all CSV files in /app/host_input and write a summary report to /app/workspace/outputs/metrics_report.md."`
3. SMRTk's Brain, Coder, and Analyst agents process the data inside the Podman container and save `metrics_report.md`.
4. `smrtk-agent` syncs `metrics_report.md`, `smrtk_summary.json`, and `smrtk_brain_log.txt` into `./smrtk_metrics_analysis/`.
5. The `smrtk` subagent reads `./smrtk_metrics_analysis/smrtk_summary.json` and returns the structured results to OpenCode's primary agent.

### Example 3: Resuming an Existing SMRTk Session from OpenCode
Because `smrtk-agent` stores the session ID in `<subfolder>/.smrtk_session_id`, any follow-up request targeting the same subfolder automatically resumes that exact SMRTk session (preserving its chat history, custom tools in `/app/workspace/tools/`, SQLite vector DBs, and sandbox state):

```text
@smrtk In ./smrtk_metrics_analysis, resume the session and generate a publication-ready plot of the latency distribution at /app/workspace/outputs/latency_distribution.png.
```

To force a brand-new session in the same folder instead of resuming, ask `@smrtk` to pass `--new`.

### Example 4: Inspecting SMRTk's Internal Brain Log on Demand
By default, the `smrtk` subagent keeps OpenCode's main context window clean by returning only the concise synthesis and file paths. If you want OpenCode to inspect how SMRTk solved the problem or review the code SMRTk's Coder wrote, simply ask in OpenCode:

```text
Read ./smrtk_metrics_analysis/smrtk_brain_log.txt and show me the exact Python script SMRTk's Coder generated.
```

### Example 5: Headless OpenCode CLI Invocation
You can also invoke the `smrtk` subagent non-interactively through the OpenCode CLI:

```bash
opencode run --agent smrtk \
  "Use subfolder ./literature_scan to find the 10 most recent peer-reviewed papers on solid-state battery electrolytes, verify all DOI links, and save the report to /app/workspace/outputs/battery_review.md."
```
