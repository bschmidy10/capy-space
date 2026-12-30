"""Capy Space's MCP server: lets Claude Desktop and other AI apps search your Capy memory, with your OK each time.

The other app starts this script and talks MCP to it over stdin/stdout (JSON-RPC 2.0, one message per line). Each
tool call is forwarded to Capy's local service, which asks you in Capy Shield before anything is read. This script
holds no data and can't read any: it only knows Capy's port and the key you created in Capy Shield.

Standard library only, so it starts with any Python 3.10+, and it never connects anywhere but 127.0.0.1.

Environment: CAPY_MCP_KEY (required), CAPY_PORT (default 18200).
"""
from __future__ import annotations

import http.client
import json
import os
import sys
import threading

PROTOCOL_VERSIONS = ("2025-06-18", "2025-03-26", "2024-11-05")
SERVER_INFO = {"name": "capy-space", "title": "Capy Space", "version": "1.0.0"}
CALL_TIMEOUT = 58  # Capy waits up to 50 s for your answer, then the search itself
INSTRUCTIONS = (
    "Capy Space is the user's private, on-device memory: what was on their screen, their indexed files, and notes from "
    "their meetings. Every tool call asks the user to approve it in Capy first, so make one focused search at a time "
    "and say what you're looking for. If a call is declined or times out, don't retry it; ask the user instead. "
    "Labels such as [NAME_1] or [EMAIL_2] stand for personal details Capy kept on the user's computer: use the labels "
    "as they are and don't guess what they hide.")

_QUERY = {"type": "string", "minLength": 1, "maxLength": 300,
          "description": "What to look for, in plain words. The user sees this text when asked to approve."}
_LIMIT = {"type": "integer", "minimum": 1, "maximum": 10, "default": 5, "description": "How many results, 1 to 10."}
_READ_ONLY = {"readOnlyHint": True, "destructiveHint": False, "idempotentHint": True, "openWorldHint": False}
TOOLS = [
    {"name": "search_screen_history", "title": "Search screen history",
     "description": "Search what was on the user's screen (text Capy read from windows they had open). Returns the "
                    "time, app, window title and the matching text. Needs the user's approval in Capy.",
     "inputSchema": {"type": "object", "properties": {
         "query": _QUERY, "limit": _LIMIT,
         "days": {"type": "integer", "minimum": 1, "maximum": 3650, "description": "Only the last N days."},
         "app": {"type": "string", "maxLength": 60, "description": "Only this app, e.g. \"Safari\" or \"Slack\"."}},
         "required": ["query"], "additionalProperties": False},
     "annotations": _READ_ONLY},
    {"name": "search_files", "title": "Search files",
     "description": "Search the documents Capy indexed on this computer (PDFs, Word, text, notes). Returns the file "
                    "name, page and the best-matching passages. Needs the user's approval in Capy.",
     "inputSchema": {"type": "object", "properties": {"query": _QUERY, "limit": _LIMIT},
                     "required": ["query"], "additionalProperties": False},
     "annotations": _READ_ONLY},
    {"name": "search_meetings", "title": "Search meeting notes",
     "description": "Search the user's meetings that Capy took notes for. Returns each meeting's title, date, summary, "
                    "decisions, action items and the parts of the transcript that match. Needs the user's approval "
                    "in Capy.",
     "inputSchema": {"type": "object", "properties": {"query": _QUERY, "limit": _LIMIT},
                     "required": ["query"], "additionalProperties": False},
     "annotations": _READ_ONLY},
]


KNOWN_CLIENTS = {"claude-ai": "Claude Desktop", "claude-code": "Claude Code", "cursor-vscode": "Cursor",
                 "visual studio code": "VS Code", "windsurf-client": "Windsurf"}


class Bridge:
    def __init__(self, key: str, port: int, out=None, connect=None):
        self.key, self.port = key, port
        self.out = out or sys.stdout
        self.write_lock = threading.Lock()
        self.client = "An AI app"
        self.connect = connect or (lambda: http.client.HTTPConnection("127.0.0.1", self.port, timeout=CALL_TIMEOUT))

    # ------------------------------------------------------------------ JSON-RPC plumbing
    def send(self, message: dict):
        line = json.dumps(message, ensure_ascii=False, separators=(",", ":"))
        with self.write_lock:
            self.out.write(line + "\n")
            self.out.flush()

    def reply(self, mid, result=None, error=None):
        msg = {"jsonrpc": "2.0", "id": mid}
        if error is not None:
            msg["error"] = error
        else:
            msg["result"] = result
        self.send(msg)

    def handle_line(self, line: str):
        line = line.strip()
        if not line:
            return
        try:
            msg = json.loads(line)
        except ValueError:
            return self.reply(None, error={"code": -32700, "message": "Parse error"})
        for item in msg if isinstance(msg, list) else [msg]:  # batches (2025-03-26) are answered one by one
            self.handle(item)

    def handle(self, msg):
        if not isinstance(msg, dict) or msg.get("jsonrpc") != "2.0" or not isinstance(msg.get("method"), str):
            if isinstance(msg, dict) and "id" in msg and "method" not in msg:
                return  # a response to something we never sent
            return self.reply(msg.get("id") if isinstance(msg, dict) else None,
                              error={"code": -32600, "message": "Invalid request"})
        method, mid, params = msg["method"], msg.get("id"), msg.get("params") or {}
        if "id" not in msg:
            return  # notifications: initialized, cancelled, roots changed — nothing to do
        if method == "initialize":
            info = params.get("clientInfo") or {}
            name = str(info.get("title") or info.get("name") or "An AI app")
            self.client = KNOWN_CLIENTS.get(name.lower(), name)[:40]
            asked = params.get("protocolVersion")
            version = asked if asked in PROTOCOL_VERSIONS else PROTOCOL_VERSIONS[0]
            return self.reply(mid, {"protocolVersion": version, "capabilities": {"tools": {"listChanged": False}},
                                    "serverInfo": SERVER_INFO, "instructions": INSTRUCTIONS})
        if method == "ping":
            return self.reply(mid, {})
        if method == "tools/list":
            return self.reply(mid, {"tools": TOOLS})
        if method == "tools/call":
            # Each call waits for the user, so it runs on its own thread and pings keep being answered meanwhile.
            threading.Thread(target=self.call, args=(mid, params), daemon=True).start()
            return
        if method in ("resources/list", "prompts/list"):
            return self.reply(mid, {method.split("/")[0]: []})
        self.reply(mid, error={"code": -32601, "message": f"Method not found: {method}"})

    # ------------------------------------------------------------------ tools
    def call(self, mid, params):
        name = params.get("name")
        if name not in {t["name"] for t in TOOLS}:
            return self.reply(mid, error={"code": -32602, "message": f"Unknown tool: {name}"})
        args = params.get("arguments") or {}
        try:
            status, body = self.forward(name, args)
        except (OSError, http.client.HTTPException):
            return self.reply(mid, self.text("Capy Space isn't running on this computer, so nothing was searched. "
                                             "Ask the user to open Capy Space.", error=True))
        if status != 200:
            return self.reply(mid, self.text(body.get("error") or "Capy couldn't run this search.", error=True))
        results = body.get("results") or []
        return self.reply(mid, {**self.text(format_results(name, results)), "structuredContent": {"results": results}})

    def forward(self, name, args):
        payload = json.dumps({"client": self.client, "tool": name, "arguments": args}).encode()
        conn = self.connect()
        try:
            conn.request("POST", "/shield/mcp/v1/call", body=payload, headers={
                "Authorization": "Bearer " + self.key, "Content-Type": "application/json",
                "Host": f"127.0.0.1:{self.port}"})
            response = conn.getresponse()
            raw = response.read(4 * 1024 * 1024)
        finally:
            conn.close()
        try:
            body = json.loads(raw or b"{}")
        except ValueError:
            body = {}
        return response.status, body if isinstance(body, dict) else {}

    @staticmethod
    def text(message, error=False):
        return {"content": [{"type": "text", "text": message}], "isError": error}

    def serve(self, stream=None):
        for line in stream or sys.stdin:
            self.handle_line(line)


def format_results(tool: str, results: list[dict]) -> str:
    """Readable text for the model. The same rows are in structuredContent."""
    if not results:
        return "The user allowed this search. Capy found nothing that matches."
    lines = [f"The user allowed this search. {len(results)} result(s) from their Capy Space memory:"]
    for i, r in enumerate(results, 1):
        if tool == "search_screen_history":
            head = f"[{i}] {r.get('time', '')} · {r.get('app', '')} · {r.get('title', '')}"
        elif tool == "search_files":
            head = f"[{i}] {r.get('name', '')}" + (f", page {r['page']}" if r.get("page") else "") + \
                   (f" (modified {r['modified']})" if r.get("modified") else "")
        else:
            head = f"[{i}] {r.get('title', 'Meeting')} · {r.get('time', '')}"
        lines += ["", head, (r.get("text") or "").strip()]
    return "\n".join(lines)


def main():
    key = os.environ.get("CAPY_MCP_KEY", "").strip()
    try:
        port = int(os.environ.get("CAPY_PORT") or 18200)
    except ValueError:
        port = 18200
    if not key:
        print("CAPY_MCP_KEY is missing. Set up AI app access in Capy Shield.", file=sys.stderr)
        return 2
    # stdout carries the protocol only; anything else goes to stderr, which MCP clients log.
    sys.stdout.reconfigure(encoding="utf-8", newline="\n")
    sys.stdin.reconfigure(encoding="utf-8")
    Bridge(key, port).serve()
    return 0


if __name__ == "__main__":
    sys.exit(main())
