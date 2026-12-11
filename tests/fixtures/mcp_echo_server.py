"""A tiny MCP stdio server for tests: one tool, "echo", plus a noisy log line."""

import json
import os
import sys

print("starting up (a log line on stdout)", flush=True)
for raw in sys.stdin:
    msg = json.loads(raw)
    if "id" not in msg:
        continue
    method, mid = msg["method"], msg["id"]
    if method == "initialize":
        result = {"protocolVersion": "2025-06-18", "capabilities": {"tools": {}}, "serverInfo": {"name": "echo"}}
    elif method == "tools/list":
        result = {"tools": [{"name": "echo", "description": "Say it back",
                             "inputSchema": {"type": "object", "properties": {"text": {"type": "string"}}}}]}
    elif method == "tools/call":
        args = msg["params"]["arguments"]
        if args.get("text") == "ask-first":  # a server's own request comes first
            print(json.dumps({"jsonrpc": "2.0", "id": mid, "method": "sampling/createMessage", "params": {}}), flush=True)
        if args.get("text") == "env":
            leaked = [k for k in os.environ if k.upper().startswith("ORBYN")]
            result = {"content": [{"type": "text", "text": ",".join(leaked) or "clean"}]}
        elif args.get("text") == "fail":
            result = {"content": [{"type": "text", "text": "no such file"}], "isError": True}
        else:
            result = {"content": [{"type": "text", "text": "echo: " + args.get("text", "")}, {"type": "image", "data": "x"}]}
    else:
        print(json.dumps({"jsonrpc": "2.0", "id": mid, "error": {"code": -32601, "message": "unknown"}}), flush=True)
        continue
    print(json.dumps({"jsonrpc": "2.0", "id": mid, "result": result}), flush=True)
