"""
mock_mcp_server.py - Lightweight Mock MCP Server for SMRTk Testing
======================================================================
Runs a minimal FastMCP SSE server on port 8888.
Provides two test tools:
- get_host_time(): Returns host ISO timestamp string.
- multiply_numbers(a, b): Multiplies two integers.
"""

from fastmcp import FastMCP
import argparse
import datetime

mcp = FastMCP("HostMock")


@mcp.tool(
    annotations={
        "title": "Get Host Timestamp",
        "readOnlyHint": True,
        "destructiveHint": False,
        "idempotentHint": True,
        "openWorldHint": False,
    }
)
def get_host_time() -> str:
    """Returns current system timestamp from the host."""
    return datetime.datetime.now().isoformat()


@mcp.tool(
    annotations={
        "title": "Multiply Two Integers",
        "readOnlyHint": True,
        "destructiveHint": False,
        "idempotentHint": True,
        "openWorldHint": False,
    }
)
def multiply_numbers(a: int, b: int) -> int:
    """Multiplies two numbers on the host."""
    return a * b


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Mock MCP SSE Server for SMRTk Testing")
    parser.add_argument("--host", default="127.0.0.1", help="Bind address for FastMCP server (default: 127.0.0.1)")
    parser.add_argument("--port", type=int, default=8888, help="Port for FastMCP SSE server (default: 8888)")
    args = parser.parse_args()
    print(f"Starting Mock MCP SSE Server on http://{args.host}:{args.port}/sse ...")
    mcp.run(transport="sse", host=args.host, port=args.port)
