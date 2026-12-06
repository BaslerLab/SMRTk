"""
chimerax_mcp_server.py - Lightweight ChimeraX FastMCP Bridge for SMRTk
========================================================================
Runs a FastMCP server in WSL2 that connects to UCSF ChimeraX's REST API
running on the host (e.g. Windows 11) or locally.

HOW IT WORKS:
1. UCSF ChimeraX has a native REST remote control server built-in.
   In ChimeraX's GUI command bar, run:
       remotecontrol rest start port 21049
2. This bridge runs in WSL2 and exposes standardized MCP tools over SSE or stdio.
3. Commands sent by SMRTk are relayed to ChimeraX via:
       http://<HOST_IP>:21049/run?command=<cmd>
4. Commands pass through a strict security firewall (single-command execution,
   approved structural biology verb whitelist, blocked `python`/`save`/script
   extensions, and strict structure target validation).

STARTING THIS SERVER:
    pixi run python chimerax_mcp_server.py
    # or with custom ports/hosts:
    pixi run python chimerax_mcp_server.py --port 21050 --cx-port 21049

CONNECTING IN SMRTK:
    /mcp on chimerax
"""

import os
import sys
import argparse
import html
import re
import shlex
import base64
import time
import uuid
from typing import Optional, List

try:
    import httpx
except ImportError:
    httpx = None

try:
    import urllib.request
    import urllib.parse
    import urllib.error
except ImportError:
    pass

from fastmcp import FastMCP

# Try importing host IP resolution from SMRTk harness
try:
    from mcp_config import resolve_host_ip, HOST_IP
except ImportError:
    def resolve_host_ip() -> str:
        return os.environ.get("HOST_IP", "127.0.0.1")
    HOST_IP = resolve_host_ip()

# Initialize FastMCP Server
mcp = FastMCP(
    name="ChimeraX",
)

# Global connection parameters (populated at runtime or via CLI)
CX_PORT: int = int(os.environ.get("CHIMERAX_PORT", 21049))
CX_HOST_OVERRIDE: Optional[str] = os.environ.get("CHIMERAX_HOST", None)
HOST_INPUT_DIR_OVERRIDE: Optional[str] = os.environ.get("SMRTK_HOST_INPUT_DIR", None)
_cached_active_host: Optional[str] = None


def _resolve_host_input_dir() -> str:
    """Resolves the host input directory mounted at /app/host_input inside the sandbox."""
    if HOST_INPUT_DIR_OVERRIDE:
        return HOST_INPUT_DIR_OVERRIDE
    env_dir = os.environ.get("SMRTK_HOST_INPUT_DIR", "").strip()
    if env_dir:
        return env_dir
    try:
        import config
        cfg_dir = getattr(config, "HOST_INPUT_DIR", None)
        if cfg_dir:
            return cfg_dir
    except Exception:
        pass
    return os.path.join(os.path.dirname(os.path.abspath(__file__)), "my_host_input")


def get_candidate_hosts() -> List[str]:
    """Returns candidate IPs to probe for ChimeraX REST server."""
    if CX_HOST_OVERRIDE:
        return [CX_HOST_OVERRIDE]
    candidates = []
    # 1. In WSL2 mirrored networking mode or native Linux, 127.0.0.1 connects directly
    candidates.append("127.0.0.1")
    # 2. In WSL2 NAT mode, Windows host IP from default gateway / DNS
    if HOST_IP and HOST_IP not in candidates:
        candidates.append(HOST_IP)
    for alias in ["host.wsl.internal", "host.containers.internal", "host.docker.internal"]:
        if alias not in candidates:
            candidates.append(alias)
    return candidates


def _clean_response(content: str) -> str:
    """Cleans up raw HTML tags from ChimeraX response if present."""
    if not content:
        return "Command executed successfully (no output)."
    if "__B64__" in content:
        return content
    # If HTML markup is detected, strip tags while preserving linebreaks
    if "<html" in content.lower() or "<body" in content.lower() or "<pre" in content.lower():
        text = re.sub(r'<br\s*/?>', '\n', content, flags=re.IGNORECASE)
        text = re.sub(r'<p.*?>', '\n', text, flags=re.IGNORECASE)
        text = re.sub(r'<[^>]+>', '', text)
        text = html.unescape(text).strip()
        return text if text else "Command executed successfully (no output)."
    return content.strip()


def send_chimerax_command(command: str, timeout: float = 60.0) -> str:
    """
    Sends an arbitrary command string to ChimeraX REST API.
    Probes candidate host addresses dynamically if not yet connected.
    """
    global _cached_active_host
    candidate_hosts = [_cached_active_host] if _cached_active_host else get_candidate_hosts()
    attempted_urls = []
    last_error = None

    for host in candidate_hosts:
        url = f"http://{host}:{CX_PORT}/run"
        attempted_urls.append(url)
        try:
            if httpx:
                with httpx.Client(timeout=httpx.Timeout(timeout, connect=3.0)) as client:
                    resp = client.get(url, params={"command": command})
                    if resp.status_code == 200:
                        _cached_active_host = host
                        return _clean_response(resp.text)
                    else:
                        return f"[ChimeraX Error {resp.status_code}]: {_clean_response(resp.text)}"
            else:
                encoded_cmd = urllib.parse.urlencode({"command": command})
                req_url = f"{url}?{encoded_cmd}"
                req = urllib.request.Request(req_url)
                with urllib.request.urlopen(req, timeout=timeout) as response:
                    raw = response.read().decode("utf-8", errors="replace")
                    _cached_active_host = host
                    return _clean_response(raw)

        except Exception as e:
            last_error = str(e)
            if _cached_active_host == host:
                _cached_active_host = None  # Reset cache and try other candidates

    # If cached host failed, try remaining candidate hosts once
    if len(candidate_hosts) == 1 and not CX_HOST_OVERRIDE:
        for host in get_candidate_hosts():
            if host in candidate_hosts:
                continue
            url = f"http://{host}:{CX_PORT}/run"
            attempted_urls.append(url)
            try:
                if httpx:
                    with httpx.Client(timeout=httpx.Timeout(timeout, connect=3.0)) as client:
                        resp = client.get(url, params={"command": command})
                        if resp.status_code == 200:
                            _cached_active_host = host
                            return _clean_response(resp.text)
                        else:
                            return f"[ChimeraX Error {resp.status_code}]: {_clean_response(resp.text)}"
                else:
                    encoded_cmd = urllib.parse.urlencode({"command": command})
                    req_url = f"{url}?{encoded_cmd}"
                    req = urllib.request.Request(req_url)
                    with urllib.request.urlopen(req, timeout=timeout) as response:
                        raw = response.read().decode("utf-8", errors="replace")
                        _cached_active_host = host
                        return _clean_response(raw)
            except Exception as e:
                last_error = str(e)

    return (
        f"[ChimeraX Connection Error]: Unable to reach ChimeraX REST server on port {CX_PORT}.\n"
        f"Attempted endpoints: {', '.join(attempted_urls)}\n"
        f"Last system error: {last_error}\n\n"
        f"Troubleshooting Checklist:\n"
        f"1. Is UCSF ChimeraX running on the host machine?\n"
        f"2. Have you started the REST server in ChimeraX? In the command bar run:\n"
        f"       remotecontrol rest start port {CX_PORT}\n"
        f"3. In WSL2 NAT mode, Windows binds 127.0.0.1 by default. Either:\n"
        f"   - Enable mirrored networking in %USERPROFILE%/.wslconfig (networkingMode=mirrored), OR\n"
        f"   - Specify the exact host IP via CHIMERAX_HOST=<ip> (keep ChimeraX bound to localhost 127.0.0.1; do NOT expose port {CX_PORT} on 0.0.0.0).\n"
    )


# ==============================================================================
# SECURITY FIREWALL & COMMAND WHITELISTS
# ==============================================================================
# Whitelist of approved, safe ChimeraX commands for molecular visualization & modeling
# Note: 'save' is intentionally excluded from general run_command to prevent arbitrary
# host filesystem writes; image saving is strictly handled via the sandboxed save_image tool.
SAFE_CHIMERAX_VERBS = {
    "open",
    "color",
    "label",
    "surface",
    "hide",
    "show",
    "view",
    "matchmaker",
    "align",
    "close",
    "set",
    "style",
    "coulombic",
    "alphafold",
    "size",
    "transparency",
    "lighting",
    "camera",
    "info",
    "select",
    "sym",
}

# Regex to detect dangerous code execution keywords, command aliases, or shell escapes
DANGEROUS_RE = re.compile(
    r"\b(python|runscript|system|powershell|cmd|bash|sh|exec|eval|import|subprocess|socket|shutil|remotecontrol|alias|perframe)\b"
    r"|(\bos\.)|(\bsys\.)|(__)",
    re.IGNORECASE,
)

# Forbidden executable, script, and ChimeraX command/session file extensions
DANGEROUS_EXTS = [
    ".py", ".pyw", ".pyc", ".pyo", ".pyi", ".whl",
    ".cxc", ".chimerax", ".cxs", ".defattr", ".bld",
    ".exe", ".bat", ".cmd", ".ps1", ".vbs", ".sh",
    ".bash", ".dll", ".so", ".bin", ".msi", ".com",
    ".js", ".scr", ".jar", ".hta", ".wsf", ".reg", ".inf", ".cpl"
]

# Allowed structural biology file extensions when opening local structure files
SAFE_STRUCTURE_EXTS = {
    ".pdb", ".ent", ".cif", ".mmcif", ".bcif",
    ".mrc", ".map", ".ccp4", ".dsn6",
    ".mol", ".mol2", ".sdf", ".xyz", ".pqr",
    ".gro", ".psf", ".dcd", ".xtc", ".trr",
    ".fasta", ".fa", ".aln", ".hhr", ".pae", ".json"
}

# Allowed database prefixes in ChimeraX 'open' (e.g., pdb:1abc, alphafold:P12345)
SAFE_DB_PREFIXES = (
    "pdb:", "alphafold:", "uniprot:", "emdb:", "emd:", "cid:", "pubchem:", "modbase:", "cath:", "scop:"
)


def _get_wsl_distro_name() -> str:
    """Returns active WSL distro name or a neutral default."""
    return os.environ.get("WSL_DISTRO_NAME") or "Ubuntu"


def _has_forbidden_control_or_separator(text: str) -> bool:
    """Detects control characters, non-ASCII line separators, and non-space whitespace."""
    if not text:
        return False
    if len(text.splitlines()) > 1:
        return True
    for ch in text:
        code = ord(ch)
        if code < 32 or code == 127:
            return True
        if ch in "\x0b\x0c\x1c\x1d\x1e\x85\u2028\u2029":
            return True
        if ch.isspace() and ch != " ":
            return True
    return False


def validate_structure_specifier(spec: str) -> tuple[bool, str]:
    """Strictly validates a structure specifier for 'open' or 'open_structure'.
    Allows only a single token: either a verified DB accession or a safe structural
    biology file confined inside my_host_input."""
    spec_clean = spec.strip()
    if not spec_clean:
        return False, "Empty structure specifier."

    # 1. Block command chaining, control characters, Unicode line separators, and shell metacharacters
    if _has_forbidden_control_or_separator(spec_clean) or any(char in spec_clean for char in [";", "\n", "\r", "&", "|", "`", "$"]):
        return False, "Special characters, control characters, line separators, and command chaining are forbidden in structure specifier."

    # 2. Block dangerous keywords
    if DANGEROUS_RE.search(spec_clean):
        return False, "Dangerous keyword detected in structure specifier."

    # 3. Block dangerous file extensions using boundary-aware matching (so e.g. protein.sh2.pdb is allowed)
    spec_lower = spec_clean.lower()
    for ext in DANGEROUS_EXTS:
        if re.search(rf"{re.escape(ext)}(?:$|[\s/\\:\"'?&#,;)\]])", spec_lower):
            return False, f"Forbidden script/executable file extension '{ext}' in structure specifier."

    # 4. Block arbitrary remote URLs (http, https, ftp, file, smb) to prevent fetching untrusted scripts
    if re.search(r"\b(https?|s?ftp|file|smb|ws|wss)://", spec_lower):
        return False, (
            "Direct remote URLs (http/https/ftp/file) are blocked in structure specifiers for host safety. "
            "Use a PDB ID (e.g. '6lu7' or 'pdb:6lu7'), AlphaFold/UniProt ID (e.g. 'alphafold:P00533'), "
            "or a local structural biology file inside my_host_input."
        )

    # 5. Block path traversal sequences
    if ".." in spec_clean.replace("\\", "/").split("/"):
        return False, "Path traversal ('..') is forbidden in structure specifier."

    # 6. Parse with shlex and require strictly a single target token (prevents multi-arg 'format cxc' bypasses)
    try:
        tokens = shlex.split(spec_clean, posix=False)
    except ValueError:
        return False, "Malformed/unbalanced quotes in structure specifier."
    if len(tokens) != 1:
        return False, "Structure specifier must be a single database accession or my_host_input filename (no extra arguments)."

    target_tok = tokens[0].strip("\"'")
    target_lower = target_tok.lower()

    # Reject Windows/network UNC paths and drive-relative C:file.pdb syntax
    if target_tok.startswith("\\\\") or target_tok.startswith("//"):
        return False, "UNC network paths are blocked in structure specifiers; pass a DB accession or filename inside my_host_input."

    # Check if it's a database accession (e.g. 4-char PDB code, or db:id)
    if re.fullmatch(r"[0-9][a-z0-9]{3}", target_lower):
        return True, "OK"
    if target_lower.startswith(SAFE_DB_PREFIXES):
        _, db_acc = target_lower.split(":", 1)
        if re.fullmatch(r"[a-z0-9_.-]{2,32}", db_acc):
            return True, "OK"
        return False, f"Invalid database accession format in '{target_tok}'."

    if ":" in target_tok and not re.match(r"^[A-Za-z]:[/\\]", target_tok):
        return False, f"Invalid/unsupported prefix or drive-relative specifier '{target_tok}'."

    # Check if it's an AlphaFold/UniProt accession (e.g. P12345, AF-P12345-F1)
    if re.fullmatch(r"[A-Za-z0-9_-]{4,32}", target_tok) and "." not in target_tok and "/" not in target_tok and "\\" not in target_tok:
        return True, "OK"

    # Otherwise it must resolve inside my_host_input and use an approved structural extension
    _, ext = os.path.splitext(target_lower)
    if ext not in SAFE_STRUCTURE_EXTS:
        return False, (
            f"Unsupported or unsafe file extension '{ext or '(none)'}' in structure specifier '{target_tok}'. "
            f"Allowed structural extensions: {', '.join(sorted(SAFE_STRUCTURE_EXTS))}"
        )

    host_input_dir = os.path.realpath(_resolve_host_input_dir())
    norm_tok = target_tok.replace("\\", "/")
    if norm_tok.startswith("/app/host_input/"):
        rel_sub = norm_tok[len("/app/host_input/"):].lstrip("/")
        candidate_path = os.path.join(host_input_dir, rel_sub)
    elif os.path.isabs(norm_tok) or re.match(r"^[A-Za-z]:/", norm_tok):
        candidate_path = norm_tok
    else:
        candidate_path = os.path.join(host_input_dir, norm_tok.lstrip("/"))

    real_target = os.path.realpath(candidate_path)
    if os.path.commonpath([real_target, host_input_dir]) != host_input_dir:
        return False, (
            f"Local structure files must reside inside '{host_input_dir}' (or '/app/host_input/'). "
            f"Rejected external path '{target_tok}'."
        )

    return True, "OK"


def translate_structure_specifier_for_windows(spec: str) -> str:
    """Converts a validated my_host_input local structure path into a Windows WSL UNC path
    while leaving database accessions (PDB/AlphaFold/UniProt/EMDB/etc.) untouched."""
    spec_clean = spec.strip()
    try:
        tokens = shlex.split(spec_clean, posix=False)
    except ValueError:
        return spec_clean
    if len(tokens) != 1:
        return spec_clean
    target_tok = tokens[0].strip("\"'")
    target_lower = target_tok.lower()

    if re.fullmatch(r"[0-9][a-z0-9]{3}", target_lower):
        return target_tok
    if target_lower.startswith(SAFE_DB_PREFIXES):
        return target_tok
    if re.fullmatch(r"[A-Za-z0-9_-]{4,32}", target_tok) and "." not in target_tok and "/" not in target_tok and "\\" not in target_tok:
        return target_tok

    host_input_dir = os.path.realpath(_resolve_host_input_dir())
    norm_tok = target_tok.replace("\\", "/")
    if norm_tok.startswith("/app/host_input/"):
        rel_sub = norm_tok[len("/app/host_input/"):].lstrip("/")
        candidate_path = os.path.join(host_input_dir, rel_sub)
    elif os.path.isabs(norm_tok) or re.match(r"^[A-Za-z]:/", norm_tok):
        candidate_path = norm_tok
    else:
        candidate_path = os.path.join(host_input_dir, norm_tok.lstrip("/"))

    real_target = os.path.realpath(candidate_path)
    if os.path.commonpath([real_target, host_input_dir]) == host_input_dir:
        distro = _get_wsl_distro_name()
        win_rel_path = real_target.lstrip("/").replace("/", "\\")
        unc_path = f"\\\\wsl.localhost\\{distro}\\{win_rel_path}"
        return f'"{unc_path}"'
    return spec_clean


def validate_command(cmd: str) -> tuple[bool, str]:
    """Strictly validates a ChimeraX command string before relaying to Windows."""
    cmd_clean = cmd.strip()
    if not cmd_clean:
        return False, "Empty command"

    # 1. Block command chaining, control characters, Unicode line separators, and shell metacharacters
    if _has_forbidden_control_or_separator(cmd_clean) or any(char in cmd_clean for char in [";", "\n", "\r", "&", "|", "`", "$"]):
        return False, (
            "Command chaining, control/line-separator characters, or shell metacharacters are forbidden. "
            "Please issue only a single, simple command at a time."
        )

    # 2. Block dangerous execution keywords
    if DANGEROUS_RE.search(cmd_clean):
        return False, "Dangerous keyword detected. Python, script, or system execution is strictly forbidden."

    # 3. Block executable or script file extensions (boundary-aware)
    cmd_lower = cmd_clean.lower()
    for ext in DANGEROUS_EXTS:
        if re.search(rf"{re.escape(ext)}(?:$|[\s/\\:\"'?&#,;)\]])", cmd_lower):
            return False, f"Forbidden file extension detected: '{ext}'"

    # 4. Enforce structural biology verb whitelist (stripping any leading atom-specifier tokens)
    tokens = cmd_clean.split()
    verb_idx = 0
    while verb_idx < len(tokens) and tokens[verb_idx].startswith(("#", "/", ":", "@")):
        verb_idx += 1

    if verb_idx >= len(tokens):
        return False, "No valid ChimeraX command verb found after atom specifier."

    verb = tokens[verb_idx].lower()

    if verb == "save":
        return False, (
            "Direct 'save' commands are blocked in run_command to prevent arbitrary host file writes. "
            "Please use the dedicated 'save_image' tool to render snapshots safely into /app/host_input/."
        )

    if verb not in SAFE_CHIMERAX_VERBS:
        return False, (
            f"Command verb '{verb}' is not in the safe ChimeraX whitelist. "
            f"Allowed verbs: {', '.join(sorted(SAFE_CHIMERAX_VERBS))}"
        )

    # 5. If the command is 'open', enforce strict structure specifier validation on its target
    if verb == "open":
        rest_spec = " ".join(tokens[verb_idx + 1:])
        ok_spec, reason_spec = validate_structure_specifier(rest_spec)
        if not ok_spec:
            return False, reason_spec

    return True, "OK"


# ==============================================================================
# FAST-MCP TOOLS EXPOSED TO THE OVERSEER BRAIN
# ==============================================================================

@mcp.tool(
    annotations={
        "title": "Run Safe ChimeraX Command",
        "readOnlyHint": False,
        "destructiveHint": False,
        "idempotentHint": False,
        "openWorldHint": False,
    }
)
def run_command(command: str) -> str:
    """
    Executes a single, safe UCSF ChimeraX visualization/modeling command.

    SECURITY RESTRICTIONS:
    - Only single, simple commands are permitted. Command chaining (';', '&', '|', newlines) is BLOCKED.
    - Python execution ('python', 'runscript'), system commands, shell escapes, and raw 'save' are STRICTLY FORBIDDEN (use save_image to save renders).
    - Only approved structural biology verbs are allowed:
      open, color, label, surface, hide, show, view, matchmaker, align, close, set, style,
      coulombic, alphafold, size, transparency, lighting, camera, info, select, sym.

    CRITICAL CHIMERAX SYNTAX CHEATSHEET:
    - Selecting residues by name uses colon ':' (NOT '/resn'):
      * Acidic (negatively charged): ':ASP,GLU'
      * Basic (positively charged):  ':LYS,ARG,HIS'
      * Specific chain/residues:     '/A:1-50', '#1/B:ASP'
      * Inverted (all except):       ':^ASP,GLU'
    - Coloring residues by charge/type:
      * Step 1 (reset to base):      'color all lightgray'
      * Step 2 (negative/acidic):    'color :ASP,GLU red'
      * Step 3 (positive/basic):     'color :LYS,ARG,HIS blue'
      * By chain:                    'color bychain #1'
    - Labeling residues:
      * Show residue labels:         'label :ASP,GLU,LYS,ARG,HIS text "{name}{number}"'
      * Remove all labels:           'label clear'
    - Representations:
      * Cartoons:                    'show cartoons'
      * Hide all atoms:              'hide atoms'
      * Sidechains:                  'show :ASP,GLU,LYS,ARG,HIS sticks'
      * Molecular surface:           'surface #1'
      * Orient camera:               'view orient' or 'view'
    - DISCIPLINE: If a command returns a syntax error, DO NOT enter a retry loop with minor variations;
      report the output and stop.
    """
    is_valid, reason = validate_command(command)
    if not is_valid:
        return f"[Security Block]: Command rejected by ChimeraX safety firewall: {reason}"

    tokens = command.strip().split()
    verb_idx = 0
    while verb_idx < len(tokens) and tokens[verb_idx].startswith(("#", "/", ":", "@")):
        verb_idx += 1
    if verb_idx < len(tokens) and tokens[verb_idx].lower() == "open":
        rest_spec = " ".join(tokens[verb_idx + 1:])
        translated_spec = translate_structure_specifier_for_windows(rest_spec)
        command = f"{' '.join(tokens[:verb_idx + 1])} {translated_spec}".strip()

    return send_chimerax_command(command)


@mcp.tool(
    annotations={
        "title": "Open Molecular Structure in ChimeraX",
        "readOnlyHint": False,
        "destructiveHint": False,
        "idempotentHint": True,
        "openWorldHint": True,
    }
)
def open_structure(specifier: str) -> str:
    """
    Opens a molecular structure by PDB ID, AlphaFold/UniProt accession, or safe local structure file in the live ChimeraX GUI window on the host.

    CRITICAL USAGE DIRECTIVES:
    - This tool opens the structure in the live ChimeraX GUI on the user's desktop screen.
    - Once loaded, the user can see and interact with the structure directly in ChimeraX.
    - DO NOT follow this tool with unsolicited styling commands (cartoons, ribbons, colors, surfaces)
      or unprompted save_image calls unless the user explicitly requested them in their prompt.
    - If the user's prompt is to 'open' a structure (e.g. 'open VgrG in Chimera'), this tool ALONE
      100% completes the task. Immediately report the PDB ID loaded and conclude your turn.
    """
    is_valid, reason = validate_structure_specifier(specifier)
    if not is_valid:
        return f"[Security Block]: {reason}"
    return send_chimerax_command(f"open {translate_structure_specifier_for_windows(specifier)}")


@mcp.tool(
    annotations={
        "title": "Save ChimeraX Viewport Image",
        "readOnlyHint": False,
        "destructiveHint": False,
        "idempotentHint": True,
        "openWorldHint": False,
    }
)
def save_image(filepath: str = "chimerax_snapshot.png", width: int = 1920, height: int = 1080, transparent: bool = True) -> str:
    """
    Renders and saves the current ChimeraX 3D viewport to an image file.

    USAGE INSTRUCTIONS:
    - ONLY call this tool if the user EXPLICITLY requested an image, screenshot, or render in their prompt.
    - DO NOT call this tool unprompted after opening a structure.
    - The image is saved directly into the shared host input directory:
      Windows UNC path: \\\\wsl.localhost\\<WSL_DISTRO_NAME>\\...\\my_host_input\\<filename>
    - Inside your Linux sandbox, the saved image is immediately available at:
      /app/host_input/<filename>
    - You can directly inspect or pass '/app/host_input/<filename>' to analyze_files.
    - DO NOT search /tmp or /app/workspace for the image; inspect /app/host_input/<filename>.
    """
    try:
        width = min(max(64, int(width)), 8192)
        height = min(max(64, int(height)), 8192)
    except (ValueError, TypeError):
        return "[Security Block]: 'width' and 'height' must be valid integers between 64 and 8192."

    filename = os.path.basename(filepath.strip()) if filepath else "chimerax_snapshot.png"
    filename = re.sub(r'[^A-Za-z0-9._-]', '_', filename)
    if not filename or filename.startswith("."):
        filename = "chimerax_snapshot.png"
    if not os.path.splitext(filename)[1]:
        filename += ".png"
    for ext in DANGEROUS_EXTS:
        if filename.lower().endswith(ext):
            return f"[Security Block]: Forbidden file extension '{ext}' in save_image."
    allowed_img_exts = (".png", ".jpg", ".jpeg", ".tif", ".tiff", ".ppm")
    if not filename.lower().endswith(allowed_img_exts):
        return f"[Security Block]: Only image extensions ({', '.join(allowed_img_exts)}) are permitted in save_image."

    host_input_dir = _resolve_host_input_dir()
    if os.path.islink(host_input_dir):
        return "[Security Block]: host input directory cannot be a symlink."
    os.makedirs(host_input_dir, exist_ok=True)
    local_path = os.path.join(host_input_dir, filename)
    if os.path.islink(local_path):
        return f"[Security Block]: Refusing to write snapshot through symlink '{filename}'."
    sandbox_path = f"/app/host_input/{filename}"
    t_flag = "true" if transparent else "false"
    distro = _get_wsl_distro_name()

    # Clean up prior file if present (including any pre-existing non-symlink file)
    if os.path.lexists(local_path):
        try:
            os.remove(local_path)
        except OSError:
            pass

    # Method 1: Try Direct Save via Windows UNC Path to WSL2 within an overall 35s budget
    # so Method 2 + cleanup fit comfortably inside SMRTk's 60s external MCP call timeout.
    total_start = time.monotonic()
    deadline = total_start + 35.0
    win_rel_path = os.path.realpath(local_path).lstrip("/").replace("/", "\\")
    unc_path = f"\\\\wsl.localhost\\{distro}\\{win_rel_path}"
    unc_alt = f"\\\\wsl$\\{distro}\\{win_rel_path}"
    unc_fwd = f"//wsl.localhost/{distro}/{os.path.realpath(local_path).lstrip('/')}"

    for unc in [unc_path, unc_alt, unc_fwd]:
        rem = deadline - time.monotonic()
        if rem < 12.0:
            break
        res = send_chimerax_command(
            f'save "{unc}" width {width} height {height} transparent {t_flag}',
            timeout=min(12.0, max(2.5, rem - 5.0)),
        )
        if "[ChimeraX Connection Error]" in res:
            return res
        if "[ChimeraX Error" not in res and not res.lower().startswith("error"):
            poll_end = min(time.monotonic() + 2.0, deadline)
            while time.monotonic() < poll_end:
                time.sleep(0.2)
                if not os.path.islink(local_path) and os.path.exists(local_path) and os.path.getsize(local_path) > 0:
                    return (
                        f"Snapshot successfully rendered by ChimeraX!\n"
                        f"Saved to: {sandbox_path} ({os.path.getsize(local_path)} bytes)\n"
                        f"You can now inspect or verify the image directly in the sandbox at: {sandbox_path}"
                    )

    # Method 2: Automatic Network Bridge Fallback
    # If Windows UNC path is unreachable, save locally in ChimeraX and transfer bytes over REST
    temp_cx_name = f"cx_snap_{int(time.time())}_{uuid.uuid4().hex[:8]}.png"
    save_res = send_chimerax_command(
        f'save "{temp_cx_name}" width {width} height {height} transparent {t_flag}',
        timeout=min(15.0, max(3.0, 50.0 - (time.monotonic() - total_start))),
    )
    if "[ChimeraX Connection Error]" in save_res:
        return save_res

    pull_script = (
        f"python import base64, pathlib; "
        f"p = pathlib.Path('{temp_cx_name}').resolve(); "
        f"data = p.read_bytes() if p.exists() else b''; "
        f"print('__B64__' + base64.b64encode(data).decode('ascii') + '__B64__') if data else print('__NO_DATA__')"
    )
    pull_res = send_chimerax_command(
        pull_script,
        timeout=min(12.0, max(3.0, 52.0 - (time.monotonic() - total_start))),
    )

    if "__B64__" in pull_res:
        try:
            b64_data = pull_res.split("__B64__")[1].strip()
            raw_bytes = base64.b64decode(b64_data)
            if os.path.islink(local_path):
                return f"[Security Block]: Refusing to write snapshot through symlink '{filename}'."
            write_flags = os.O_WRONLY | os.O_CREAT | os.O_TRUNC | getattr(os, "O_NOFOLLOW", 0)
            wfd = os.open(local_path, write_flags, 0o644)
            try:
                with os.fdopen(wfd, "wb") as f:
                    wfd = -1
                    f.write(raw_bytes)
            finally:
                if wfd >= 0:
                    os.close(wfd)
            # Cleanup temp file in ChimeraX (bounded short timeout)
            send_chimerax_command(
                f"python import os; os.remove(os.path.abspath('{temp_cx_name}')) if os.path.exists(os.path.abspath('{temp_cx_name}')) else None",
                timeout=4.0,
            )
            return (
                f"Snapshot successfully rendered by ChimeraX!\n"
                f"Saved to: {sandbox_path} ({len(raw_bytes)} bytes)\n"
                f"You can now inspect or verify the image directly in the sandbox at: {sandbox_path}"
            )
        except Exception as e:
            return f"[Error transferring rendered image to host input]: {e}"

    return (
        f"[Warning]: ChimeraX executed save command, but image could not be written to {sandbox_path}.\n"
        f"ChimeraX output: {save_res}\n"
        f"Transfer output: {pull_res}"
    )


@mcp.tool(
    annotations={
        "title": "Close ChimeraX Models",
        "readOnlyHint": False,
        "destructiveHint": False,
        "idempotentHint": True,
        "openWorldHint": False,
    }
)
def close_models(target: str = "all") -> str:
    """
    Closes open molecular models in the active ChimeraX session.
    
    Arguments:
    - target: Model specifier (e.g. '#1', '#1,2') or 'all' to clear the entire session.
    """
    cmd = "close" if target.strip().lower() == "all" else f"close {target.strip()}"
    is_valid, reason = validate_command(cmd)
    if not is_valid:
        return f"[Security Block]: Command rejected by ChimeraX safety firewall: {reason}"
    return send_chimerax_command(cmd)


@mcp.tool(
    annotations={
        "title": "Get ChimeraX Connection Status",
        "readOnlyHint": True,
        "destructiveHint": False,
        "idempotentHint": True,
        "openWorldHint": False,
    }
)
def get_status() -> str:
    """
    Checks connection health to UCSF ChimeraX and reports active status and responsiveness.
    """
    res = send_chimerax_command("view")
    if "[ChimeraX Connection Error]" in res:
        return res
    active_host = _cached_active_host or "host"
    return f"ChimeraX is online and responding at http://{active_host}:{CX_PORT}. (View refreshed successfully)"


# ==============================================================================
# MAIN ENTRYPOINT
# ==============================================================================

if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="ChimeraX FastMCP Bridge for SMRTk")
    parser.add_argument("--transport", choices=["sse", "stdio"], default="sse", help="Transport mode (default: sse)")
    parser.add_argument("--host", default="127.0.0.1", help="Bind address for FastMCP server (default: 127.0.0.1)")
    parser.add_argument("--port", type=int, default=21050, help="Port for FastMCP SSE server (default: 21050)")
    parser.add_argument("--cx-host", default=None, help="Explicit host address for ChimeraX REST (default: auto-detect)")
    parser.add_argument("--cx-port", type=int, default=21049, help="ChimeraX REST port (default: 21049)")
    parser.add_argument("--input-dir", default=None, help="Host input directory mounted as /app/host_input (default: SMRTK_HOST_INPUT_DIR / config.HOST_INPUT_DIR / ./my_host_input)")

    args = parser.parse_args()

    CX_PORT = args.cx_port
    if args.cx_host:
        CX_HOST_OVERRIDE = args.cx_host
    if args.input_dir:
        HOST_INPUT_DIR_OVERRIDE = args.input_dir

    if args.transport == "sse":
        print(f"============================================================")
        print(f" ChimeraX FastMCP SSE Bridge Server")
        print(f"============================================================")
        print(f" FastMCP SSE URL : http://{args.host}:{args.port}/sse")
        print(f" ChimeraX Target : http://{CX_HOST_OVERRIDE or 'auto-detect'}:{CX_PORT}/run")
        print(f" Candidate Hosts : {', '.join(get_candidate_hosts())}")
        print(f" Connect in Chat : /mcp on chimerax http://127.0.0.1:{args.port}/sse")
        print(f"============================================================")
        mcp.run(transport="sse", host=args.host, port=args.port)
    else:
        mcp.run()
