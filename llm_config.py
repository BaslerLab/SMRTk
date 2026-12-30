"""
LLM Configuration
=================
This file defines:
  1. Role assignments (which profile each agent role uses).
  2. Embeddings endpoint & vector dimension configuration.
  3. Auxiliary LLM sandbox endpoint.
  4. LLM_PROFILES list of available models and endpoints.

Profiles can be addressed from:
  - WSL2 Host (using base_url="http://localhost:4000/v1")
  - Podman Container (using base_url="http://host.containers.internal:4000/v1")
"""

# --- ROLE ASSIGNMENTS ---
# Quick Profile Index Reference (see LLM_PROFILES below):
#   [0] Default Model (WSL2 Host)    | [1] Default Model (Podman Container)
#   [2] Qwen 4 35B vLLM (Host)       | [3] Qwen 4 35B vLLM (Container)
#   [4] Qwen 3.8 Flash Next (Host)   | [5] Qwen 3.8 Flash Next (Container)
#   [6] Gemini 3.8 Flash (Host)      | [7] Gemini 3.8 Flash (Container)
#
# Note: setup_wsl2.sh automatically sets these to 0 (Host) and 1 (Container).
# If configuring manually, change 4/5 below to 0/1 (or your preferred indices).
# The Brain runs on the host (use an even localhost profile), while Coder, Summarizer,
# Adviser, Analyst, and Architect run inside Podman (use odd host.containers.internal profiles).
# You can mix models per role (e.g., strong Brain/Adviser, fast Summarizer, vision Analyst).
ACTIVE_BRAIN_PROFILE = 4
ACTIVE_CODER_PROFILE = 5  # must be reachable from Podman container
ACTIVE_SUMMARIZER_PROFILE = 5  # can be the same as coder, or a cheaper fast model
ACTIVE_ADVISER_PROFILE = 5
ACTIVE_ANALYST_PROFILE = 5  # point this to your vision model
ACTIVE_ARCHITECT_PROFILE = 5

# --- EMBEDDING CONFIGURATION ---
# Optional local Ollama/vLLM endpoint (default port 64165). In cloud-only setups without
# a local Ollama server, embeddings/vector-DB tools simply remain unused until configured.
# Hardcoded to prevent dimension mismatch in the vector database.
EMBEDDING_CONFIG = {
    "base_url": "http://host.containers.internal:64165/v1",  # Point to Ollama/vLLM
    "api_key": "Ollama",
    "model": "qwen3-embedding:8b-q8_0",  # high-end 4096-dimension model
    "dimensions": 4096,  # The Brain needs to know this for the SQL schema!
    "timeout": 120.0,
}

# --- AUXILIARY LLM SANDBOX & ENDPOINT PRESETS ---
# Default endpoint used by the Auxiliary LLM tool when 'endpoint' is omitted by the Brain.
DEFAULT_AUXILIARY_ENDPOINT = "litellm_proxy"

# Pre-configured zero-trust endpoints reachable from within the container.
# Real cloud API keys live safely on the host proxy (LiteLLM) or local Ollama.
AUXILIARY_ENDPOINTS = {
    "ollama": {
        "url": "http://host.containers.internal:64165/v1",
        "default_api_key": "Ollama",
        "description": "Dedicated local Ollama server (port 64165)",
    },
    "litellm_proxy": {
        "url": "http://host.containers.internal:4000/v1",
        "default_api_key": "sk-sandbox-fake-key",
        "description": "Host LiteLLM zero-trust proxy gateway (port 4000 from container)",
    },
}

# --- DECIDER (DECISION MODEL) CONFIGURATION ---
# Optional dedicated local Ollama endpoint (default port 64165) for non-autoregressive
# decision models (e.g. d3:4b / clef-flash) via /v1/systemone. Leave unused in cloud-only setups.
DECIDER_CONFIG = {
    "name": "Decision 3.0 - 4B", #"Clef Flash 9B", #"Clef 27B"
    "base_url": "http://host.containers.internal:64165",  # Ollama base endpoint
    "model": "d3:4b", #"clef-flash:9b", #"clef:27b"
    "timeout": 60.0,
}

# --- HOST PORT WHITELIST (CONTAINER -> HOST / WINDOWS 11) ---
# Explicit list of host/Windows 11 ports reachable from inside the Podman sandbox
# via 'host.containers.internal' (or 'localhost' / '127.0.0.1' in REST/LLM tools).
# smrtk.py automatically bridges these whitelisted ports from the container gateway IP
# (e.g. 10.255.255.254) to 127.0.0.1 on the WSL2 host so Windows 11 SSH tunnels and
# localhost services work seamlessly while keeping all other host ports (like ChimeraX 21049) isolated.
# Add or remove port numbers here manually as needed.
WHITELISTED_HOST_PORTS = [
    4000,   # Host LiteLLM zero-trust proxy
    64165,  # Ollama / Decider (d3:4b) / Embeddings (qwen3-embedding) SSH tunnel
    64100,  # Remote vLLM SSH tunnel
    3000,   # Local web service / OpenWebUI SSH tunnel
]


# --- LLM PARAMETERS ---
LLM_PROFILES = [
    # [0] Configured Default Model - WSL2 Host
    {
        "name": "default-llm",
        "base_url": "http://localhost:4000/v1",
        "api_key": "sk-sandbox-fake-key",
        "model": "default-llm",
        "api_params": {
            "temperature": 0.7,
            "top_p": 0.95,
            "timeout": 300.0,
            "max_tokens": 16384,
            "extra_body": {
                "chat_template_kwargs": {"enable_thinking": True}
            },
        },
    },
    # [1] Configured Default Model - Podman Container
    {
        "name": "default-llm",
        "base_url": "http://host.containers.internal:4000/v1",
        "api_key": "sk-sandbox-fake-key",
        "model": "default-llm",
        "api_params": {
            "temperature": 0.7,
            "top_p": 0.95,
            "timeout": 300.0,
            "max_tokens": 16384,
            "extra_body": {
                "chat_template_kwargs": {"enable_thinking": True}
            },
        },
    },
    # [2] Local Model - vLLM - from WSL2  Qwen/Qwen4-35B-A3B-FP8
    {
        "name": "Qwen4 35B-A3B - vLLM",
        "base_url": "http://localhost:4000/v1",
        "api_key": "sk-sandbox-fake-key",
        "model": "Qwen/Qwen4-35B-A3B-FP8",
        "api_params": {
            "temperature": 1.0,
            "top_p": 0.95,
            "presence_penalty": 0.0,
            "frequency_penalty": 0.0,
            "timeout": 1800.0,
            "max_tokens": 65536,
            "extra_body": {
                "top_k": 20,
                "min_p": 0.0,
                "repetition_penalty": 1.0,
                "mm_processor_kwargs": {"fps": 1, "max_frames": 1200, "do_sample_frames": True},
                "chat_template_kwargs": {"enable_thinking": True},
            },
            "seed": None,
        },
    },
    # [3] Local Model - vLLM - from Podman
    {
        "name": "Qwen4 35B-A3B - vLLM",
        "base_url": "http://host.containers.internal:4000/v1",
        "api_key": "sk-sandbox-fake-key",
        "model": "Qwen/Qwen4-35B-A3B-FP8",
        "api_params": {
            "temperature": 1.0,
            "top_p": 0.95,
            "presence_penalty": 0.0,
            "frequency_penalty": 0.0,
            "timeout": 1800.0,
            "max_tokens": 65536,
            "extra_body": {
                "top_k": 20,
                "min_p": 0.0,
                "repetition_penalty": 1.0,
                "mm_processor_kwargs": {"fps": 1, "max_frames": 1200, "do_sample_frames": True},
                "chat_template_kwargs": {"enable_thinking": True},
            },
            "seed": None,
        },
    },
    # [4] Secondary Remote Server - from WSL2
    {
        "name": "Qwen 3.8 Flash Next",
        "base_url": "http://localhost:4000/v1",
        "api_key": "sk-sandbox-fake-key",
        "model": "Qwen3.8-Flash-Next-FP8",
        "api_params": {
            "temperature": 1.0, # 1.0 for thinking, 0.7 non-reasoning
            "top_p": 0.95, # 0.95 for thinking, 0.8 non-reasoning
            "reasoning_effort": "medium",
            "max_tokens": 65536,
            "presence_penalty": 0.0, # 0.0 for thinking, 1.5 non-reasoning
            "timeout": 600.0,
            "extra_body": {
                "top_k": 20,
                "min_p": 0.0,
                "repetition_penalty": 1.00,
                "chat_template_kwargs": {"enable_thinking": True},
            },
            "seed": None,
        },
    },
    # [5] Secondary Remote Server - from Podman
    {
        "name": "Qwen 3.8 Flash Next",
        "base_url": "http://host.containers.internal:4000/v1",
        "api_key": "sk-sandbox-fake-key",
        "model": "Qwen3.8-Flash-Next-FP8",
        "api_params": {
            "temperature": 1.0, # 1.0 for thinking, 0.7 non-reasoning
            "top_p": 0.95, # 0.95 for thinking, 0.8 non-reasoning
            "reasoning_effort": "medium",
            "max_tokens": 65536,
            "presence_penalty": 0.0, # 0.0 for thinking, 1.5 non-reasoning
            "timeout": 600.0,
            "extra_body": {
                "top_k": 20,
                "min_p": 0.0,
                "repetition_penalty": 1.00,
                "chat_template_kwargs": {"enable_thinking": True},
            },
            "seed": None,
        },
    },
    # [6] OpenRouter - example of Gemini 3.8 Flash - from WSL2
    {
        "name": "Gemini 3.8 Flash",
        "base_url": "http://localhost:4000/v1",
        "api_key": "sk-sandbox-fake-key",
        "model": "openrouter/google/gemini-3.8-flash",  # or "gemini/gemini-3.8-flash" for direct Google API
        "api_params": {
            "temperature": 1,
            "top_p": 0.95,
            "presence_penalty": 0.0,
            "frequency_penalty": 0.0,
            "timeout": 180.0,
            "max_tokens": 16384,
        },
    },
    # [7] OpenRouter - example of Gemini 3.8 Flash - from Podman
    {
        "name": "Gemini 3.8 Flash",
        "base_url": "http://host.containers.internal:4000/v1",
        "api_key": "sk-sandbox-fake-key",
        "model": "openrouter/google/gemini-3.8-flash",  # or "gemini/gemini-3.8-flash" for direct Google API
        "api_params": {
            "temperature": 1,
            "top_p": 0.95,
            "presence_penalty": 0.0,
            "frequency_penalty": 0.0,
            "timeout": 180.0,
            "max_tokens": 16384,
        },
    },
    # --------------------------------------------------------------------------
    # Additional commented templates (uncomment as pairs and update indices)
    # --------------------------------------------------------------------------
    # Template A: Direct OpenAI or Anthropic via LiteLLM proxy (no vLLM extra_body)
    # {
    #     "name": "OpenAI / Anthropic (Host)",
    #     "base_url": "http://localhost:4000/v1",
    #     "api_key": "sk-sandbox-fake-key",
    #     "model": "openai/gpt-4o",  # or "openrouter/anthropic/claude-sonnet-4"
    #     "api_params": {"temperature": 0.7, "timeout": 180.0, "max_tokens": 16384},
    # },
    # {
    #     "name": "OpenAI / Anthropic (Container)",
    #     "base_url": "http://host.containers.internal:4000/v1",
    #     "api_key": "sk-sandbox-fake-key",
    #     "model": "openai/gpt-4o",  # or "openrouter/anthropic/claude-sonnet-4"
    #     "api_params": {"temperature": 0.7, "timeout": 180.0, "max_tokens": 16384},
    # },
    #
    # Template B: Direct Local Ollama (bypassing LiteLLM; add 11434 to WHITELISTED_HOST_PORTS above)
    # {
    #     "name": "Local Ollama (Host)",
    #     "base_url": "http://localhost:11434/v1",
    #     "api_key": "ollama",
    #     "model": "qwen2.5:latest",
    #     "api_params": {"temperature": 0.7, "timeout": 300.0, "max_tokens": 8192},
    # },
    # {
    #     "name": "Local Ollama (Container)",
    #     "base_url": "http://host.containers.internal:11434/v1",
    #     "api_key": "ollama",
    #     "model": "qwen2.5:latest",
    #     "api_params": {"temperature": 0.7, "timeout": 300.0, "max_tokens": 8192},
    # },
]
