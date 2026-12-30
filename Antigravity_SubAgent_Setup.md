# Setting Up SMRTk as a Subagent in Google Antigravity

This guide provides step-by-step instructions, full wrapper code, and generic usage examples for integrating **SMRTk (Sandboxed Multi-agent Research Toolkit)** (`~/ai_workspace/smrtk.py`) as an autonomous subagent inside **Google Antigravity**.

With this setup:
- Antigravity's main agent can offload deep scientific research, multi-language tool creation (Python, Rust, C++, TypeScript), dataset analysis, and verification workflows to a lightweight `smrtk` wrapper subagent (`model: flash`, `commandExecutionPolicy: auto`).
- The wrapper script (`~/.local/bin/smrtk-agent`) automatically starts the Zero-Trust LiteLLM proxy on port `4000` (if not already running), executes `smrtk.py` headlessly (`-x --no-color -f text -v standard`) inside its rootless Podman container, and tracks a unique per-folder session ID (`<subfolder>/.smrtk_session_id`) so follow-up prompts seamlessly resume the same SMRTk session.
- When a run finishes, all deliverables from `/app/workspace/outputs/`, the complete un-summarized multi-agent trace (`smrtk_brain_log.txt`), and a structured JSON run summary (`smrtk_summary.json`) are synced back into the target Antigravity subfolder.

---

## Architecture Overview

```
Antigravity Main Agent
  └── invokes subagent: smrtk (~/.gemini/config/agents/smrtk.md)
        └── executes: ~/.local/bin/smrtk-agent [-s <id> | --new] [-i <input_dir>] <subfolder> "<prompt>"
              ├── 1. Resolves <subfolder> and reads or generates <subfolder>/.smrtk_session_id
              ├── 2. Auto-starts ~/litellm_proxy on port 4000 if not already running
              ├── 3. Runs: pixi run python ~/ai_workspace/smrtk.py -x --no-color -f text -v standard -s "$SESSION_NAME" [-i "$INPUT_DIR"] -p "$PROMPT"
              │     └── Rootless Podman container (sandbox-image)
              │           ├── /app/workspace  <--> ~/ai_workspace/sessions/Session_ID_<SESSION_NAME>
              │           └── /app/host_input <--> <input_dir> (or ~/ai_workspace/my_host_input, read-only)
              └── 4. Syncs back to <subfolder>/:
                    ├── All deliverables from Session_ID_<SESSION_NAME>/outputs/*
                    ├── Full un-summarized trace -> <subfolder>/smrtk_brain_log.txt
                    ├── Structured JSON summary  -> <subfolder>/smrtk_summary.json
                    └── Persistent session ID    -> <subfolder>/.smrtk_session_id
```

---

## Prerequisites

1. **SMRTk Installed in `~/ai_workspace`:**
   - Rootless Podman container `sandbox-image` built (`podman images` lists `localhost/sandbox-image`).
   - Host Pixi environment installed in `~/ai_workspace` (`~/.pixi/bin/pixi install`).
2. **LiteLLM Zero-Trust Proxy Installed in `~/litellm_proxy`:**
   - Configured with `~/litellm_proxy/config.yaml` listening on port `4000`.
   - Upstream provider API keys stored in `~/.smrtk_llm.env` (`chmod 600`, automatically sourced by `~/.bashrc` — e.g., `DEFAULT_LLM_BASE_URL`, `DEFAULT_LLM_API_KEY`, `GEMINI_API_KEY`, `OPENAI_API_KEY`, `OPENROUTER_API_KEY`).

---

## Step 1: Create the `smrtk-agent` Wrapper Script

**Quick Install (Recommended):** Symlink the portable wrapper included in this repository directly into `~/.local/bin/`:

```bash
mkdir -p "$HOME/.local/bin"
ln -sf "$(pwd)/bin/smrtk-agent" "$HOME/.local/bin/smrtk-agent"
```

Or create a custom copy at `~/.local/bin/smrtk-agent` (typically `/home/agent/.local/bin/smrtk-agent`) and mark it executable:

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
  SESSION_NAME="${FOLDER_SLUG:-antigravity}_${TIMESTAMP}"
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

## Step 2: Register the `smrtk` Subagent in Antigravity

Create the global Antigravity agent definition at `~/.gemini/config/agents/smrtk.md`:

```bash
mkdir -p "$HOME/.gemini/config/agents"
cat << 'EOF' > "$HOME/.gemini/config/agents/smrtk.md"
---
name: smrtk
description: Runs the SMRTk (Sandboxed Multi-agent Research Toolkit) AI Scientist inside its rootless Podman container via LiteLLM proxy
subagent: true
model: flash
commandExecutionPolicy: auto
tools:
  - run_command
  - send_message
---
You are a wrapper subagent that delegates complex scientific, coding, and data-analysis tasks to the `smrtk` multi-agent harness (`~/ai_workspace/smrtk.py`). Never answer the task prompt directly yourself.

When invoked with a task (and an optional `<subfolder>` path; default to `smrtk_work` if none is specified):
1. Run the SMRTk wrapper script with `BypassSandbox: true` (required so rootless Podman and the LiteLLM proxy on port 4000 can operate):
   `/home/agent/.local/bin/smrtk-agent <subfolder> "<task_prompt>"`
   *(Optional flags before `<subfolder>`: pass `-i <input_dir>` to mount a host input folder read-only at `/app/host_input`; pass `-s <session_id>` to resume a specific session ID; pass `--new` to force a fresh session in an existing folder. Re-running on the same `<subfolder>` without `--new` automatically resumes `<subfolder>/.smrtk_session_id`.)*
2. Wait for the command to finish—if it runs in the background (`WaitMsBeforeAsync`), do not poll or re-run it; simply end your turn and wait for the completion notification.
3. Return a concise summary of the result, the **SMRTk Session ID** (`<subfolder>/.smrtk_session_id`), the list of generated deliverable files in `<subfolder>`, and the paths to `<subfolder>/smrtk_brain_log.txt` and `<subfolder>/smrtk_summary.json` back to the main chat via `send_message`.
EOF
```

### First-Run Approval Tip ("Always Allow")
Because `smrtk-agent` launches a rootless Podman container and communicates with the LiteLLM proxy on port `4000`, the `smrtk` subagent executes `run_command` with `BypassSandbox: true`.
- On the **first run**, click **"Always Allow"** when Antigravity prompts to approve `/home/agent/.local/bin/smrtk-agent`.
- Avoid parentheses `(...)`, backticks, or shell variable expansions (`$VAR`) in the command line arguments passed to `smrtk-agent`, as shell metacharacters disable Antigravity's prefix-matching for auto-approval.

---

## Step 3: Generic Usage Examples

### Example 1: Direct CLI Verification
Test the wrapper script directly from your terminal:

```bash
~/.local/bin/smrtk-agent ./pi_verification \
  "Calculate the 1000th decimal digit of pi using two independent algorithms in Python and save a verification report to /app/workspace/outputs/pi_report.md."
```

### Example 2: Mounting a Custom Input Directory (`-i`)
To analyze existing data files (CSVs, JSON, PDFs, sequences) located in `./raw_dataset`, pass `-i ./raw_dataset`. SMRTk mounts that folder read-only at `/app/host_input` inside the container:

```bash
~/.local/bin/smrtk-agent -i ./raw_dataset ./dataset_analysis \
  "Inspect all CSV files in /app/host_input, perform summary statistics and outlier detection, and write the report to /app/workspace/outputs/analysis_report.md."
```

### Example 3: Multi-Turn Session Resumption
Each subfolder stores its SMRTk session ID in `<subfolder>/.smrtk_session_id` (e.g., `dataset_analysis_20261101_231500`).
- **Automatic Resume (same subfolder):** Re-running `smrtk-agent` on the same subfolder automatically resumes the existing SMRTk session with all its prior conversation history, custom tools, and sandbox files intact:
  ```bash
  ~/.local/bin/smrtk-agent ./dataset_analysis \
    "Now generate a high-resolution correlation heatmap PNG from the cleaned dataset and save it to /app/workspace/outputs/heatmap.png."
  ```
- **Explicit Session Resume (`-s <session_id>`):**
  ```bash
  ~/.local/bin/smrtk-agent -s dataset_analysis_20261101_231500 ./dataset_analysis \
    "Export the cleaned dataset to /app/workspace/outputs/cleaned_data.parquet."
  ```
- **Force a Fresh Session (`--new`):**
  ```bash
  ~/.local/bin/smrtk-agent --new ./dataset_analysis \
    "Start a brand-new analysis from scratch."
  ```

### Example 4: Delegating from the Antigravity Chat Window
In the main Antigravity chat window, prompt the agent naturally:
> *"Use the `smrtk` subagent in subfolder `literature_review` to find the 10 most recent peer-reviewed papers on CRISPR base editing, verify all DOI links, and save a structured summary to `/app/workspace/outputs/crispr_review.md`."*

Once the subagent finishes, all outputs are available directly in `literature_review/`:
- `literature_review/crispr_review.md` — The final deliverable from `/app/workspace/outputs/`.
- `literature_review/smrtk_summary.json` — Clean JSON summary with token metrics, tool usage breakdown, deliverable list, and final response.
- `literature_review/smrtk_brain_log.txt` — Complete, un-summarized Brain, Coder, Adviser, and Analyst reasoning log (which you can ask the main Antigravity chat to inspect on demand).
