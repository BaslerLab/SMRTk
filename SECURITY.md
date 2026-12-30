# Security Policy

SMRTk (**Sandboxed Multi-agent Research Toolkit**) is a zero-trust, container-isolated multi-agent research harness. We take security boundaries and vulnerability reports seriously.

## Reporting a Vulnerability

Please report suspected security vulnerabilities privately via GitHub Security Advisories:

- **https://github.com/BaslerLab/SMRTk/security/advisories/new**

Do **not** open a public GitHub issue for unpatched security vulnerabilities. Please include:
- A clear description of the issue and the affected file(s).
- Concrete reproduction steps or a minimal proof of concept.
- Whether the issue crosses a **hard boundary** (host/container isolation, credential exposure, SSRF, or host-side MCP/ChimeraX firewall) or an **in-container guardrail**.

## Security Model & Boundaries

### Hard Security Boundaries (Enforced by Host & Kernel)
- **Rootless Podman Container (`smrtk.py`, `Containerfile`):** UID/GID 1000 (`--userns=keep-id`), `--cap-drop=ALL`, `--security-opt no-new-privileges=true`, `--network=slirp4netns:allow_host_loopback=false`, cgroup CPU/RAM/PID limits, masked `/proc/kallsyms` & `/proc/modules`, and read-only `root:root` runtime directories (`/app`, `/app/.pixi`, `/home/agent/.local`, `/home/agent/.cargo/bin`, `/home/agent/.rustup`) with `PYTHONSAFEPATH=1` and `PYTHONNOUSERSITE=1`.
- **Credential Isolation:** Real upstream provider API keys remain on the host in `chmod 600 ~/.smrtk_llm.env` and the `127.0.0.1:4000` LiteLLM proxy; only a recursively sanitized copy of `llm_config.py` is mounted read-only into the container.
- **Host I/O & Symlink Containment:** `my_host_input` is mounted `:ro`; all host-side reads, atomic writes, appends, and skill exports under `SESSION_DIR` use symlink-free `realpath` checks and fd-level `O_NOFOLLOW | O_NONBLOCK` / `O_EXCL` guards. Skill export to `./skills/` requires interactive `[y/N]` confirmation (automatically denied in `-x` mode).
- **Network & SSRF Defenses:** Outbound HTTP(S) requests, redirects, auxiliary LLM calls, and Playwright browsing (`route.fulfill` pinning + WebSocket/WebRTC blocking) enforce DNS-pinned global-IP checks and explicit `WHITELISTED_HOST_PORTS`.
- **Host MCP Firewalls:** External host MCP server state is stored outside container write scope (`./sessions/.host_state/`). Pre-configured server URLs and prefixes cannot be overridden by the container, and `chimerax_mcp_server.py` enforces a strict single-command visualization whitelist and `my_host_input` path confinement.

### Soft In-Container Guardrails (Data Hygiene, Not Hard Boundaries)
- In-container `execute_bash` anti-deletion inspection (`rm`, `unlink`, `shred`, `truncate`, etc.) and shell overrides exist to protect session data from accidental loss—not as a hard security boundary against arbitrary code already running inside the sandbox container.
- `search_web` DuckDuckGo scraping is intended for educational/research use; switch to an official search API for production workloads.
