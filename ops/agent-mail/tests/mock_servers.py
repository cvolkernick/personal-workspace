"""Local mock servers for agent-mail tests (loopback only, no external network)."""

from __future__ import annotations

import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

TOKEN = "test-bearer-0123456789abcdef"


class _Server(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True


def start(handler_cls):
    srv = _Server(("127.0.0.1", 0), handler_cls)
    t = threading.Thread(target=srv.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True)
    t.start()
    return srv


class MockMCP:
    """Mocks MCP Agent Mail: initialize + tools/call fetch_inbox_events/fetch_inbox/reply_message."""

    def __init__(self, sse: bool = False, require_session: bool = True):
        self.sse = sse
        self.require_session = require_session
        self.messages: dict[str, list[dict]] = {}
        self.calls: list[tuple[str, dict]] = []
        self.inits = 0
        self.auth_failures = 0
        self.expire_session_once = False
        self.replies: list[dict] = []
        outer = self

        class H(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, *a):
                pass

            def _send(self, status, payload=None, headers=None):
                if payload is None:
                    body = b""
                elif outer.sse:
                    body = ("event: message\ndata: " + json.dumps(payload) + "\n\n").encode()
                else:
                    body = json.dumps(payload).encode()
                self.send_response(status)
                for k, v in (headers or {}).items():
                    self.send_header(k, v)
                if payload is not None:
                    self.send_header("Content-Type", "text/event-stream" if outer.sse else "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def do_POST(self):
                n = int(self.headers.get("Content-Length") or 0)
                req = json.loads(self.rfile.read(n) or b"{}")
                if self.headers.get("Authorization") != f"Bearer {TOKEN}":
                    outer.auth_failures += 1
                    self._send(401, {"error": "unauthorized"})
                    return
                method = req.get("method")
                if method == "initialize":
                    outer.inits += 1
                    self._send(200, {"jsonrpc": "2.0", "id": req["id"], "result": {"protocolVersion": "2025-03-26", "capabilities": {}, "serverInfo": {"name": "mock", "version": "0"}}}, {"Mcp-Session-Id": f"sess-{outer.inits}"})
                    return
                if outer.require_session and not (self.headers.get("Mcp-Session-Id") or "").startswith("sess-"):
                    self._send(404, {"error": "session"})
                    return
                if outer.expire_session_once:
                    outer.expire_session_once = False
                    self._send(404, {"error": "session expired"})
                    return
                if "id" not in req:
                    self._send(202)
                    return
                if method == "tools/call":
                    name = req["params"]["name"]
                    args = req["params"].get("arguments", {})
                    outer.calls.append((name, args))
                    result = outer.handle_tool(name, args)
                    self._send(200, {"jsonrpc": "2.0", "id": req["id"], "result": result})
                    return
                self._send(200, {"jsonrpc": "2.0", "id": req["id"], "error": {"code": -32601, "message": "nope"}})

        self.server = start(H)
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}/mcp/"

    def stop(self):
        self.server.shutdown()
        self.server.server_close()

    def deliver(self, agent: str, message_id: int, subject: str = "hi", sender: str = "grok-chief", body: str = "hello body", thread: str = "T-1"):
        self.messages.setdefault(agent, []).append({
            "message_id": message_id, "subject": subject, "from": sender, "body": body, "thread_id": thread,
        })

    @staticmethod
    def _tool_ok(obj):
        return {"content": [{"type": "text", "text": json.dumps(obj)}], "isError": False}

    def handle_tool(self, name, args):
        agent = args.get("agent_name")
        msgs = self.messages.get(agent, [])
        if name == "fetch_inbox_events":
            tail = len(msgs)
            if args.get("position_now"):
                return self._tool_ok({"events": [], "next_cursor": tail, "has_more": False, "oldest_available_cursor": 1 if msgs else None, "tail_cursor": tail})
            after = args.get("after")
            start = 0 if after is None else int(after)
            limit = int(args.get("limit") or 100)
            page = msgs[start:start + limit]
            events = [{"cursor": start + i + 1, "message_id": m["message_id"], "kind": "to", "subject": m["subject"], "from": m["from"], "importance": "normal", "ack_required": False} for i, m in enumerate(page)]
            nxt = start + len(page) if page else max(start, tail) if start <= tail else start
            return self._tool_ok({"events": events, "next_cursor": nxt, "has_more": start + len(page) < tail, "oldest_available_cursor": 1 if msgs else None, "tail_cursor": tail})
        if name == "fetch_inbox":
            assert args.get("mark_read") is False, "watcher must peek without marking read"
            out = [{"id": m["message_id"], "subject": m["subject"], "from": m["from"], "thread_id": m["thread_id"], "importance": "normal", "ack_required": False, **({"body_md": m["body"]} if args.get("include_bodies") else {})} for m in msgs]
            return self._tool_ok(out)
        if name == "reply_message":
            self.replies.append(args)
            return self._tool_ok({"id": 999})
        return {"content": [{"type": "text", "text": "unknown tool"}], "isError": True}


class MockWebhook:
    def __init__(self, status: int = 200):
        self.status = status
        self.requests: list[dict] = []
        outer = self

        class H(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, *a):
                pass

            def do_POST(self):
                n = int(self.headers.get("Content-Length") or 0)
                body = self.rfile.read(n)
                outer.requests.append({"body": body, "headers": {k.lower(): v for k, v in self.headers.items()}})
                out = b'{"ok":true}'
                self.send_response(outer.status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(out)))
                self.end_headers()
                self.wfile.write(out)

        self.server = start(H)
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}/automations/webhook/test"

    def stop(self):
        self.server.shutdown()
        self.server.server_close()


class MockUpstream:
    """Mocks the Agent Mail HTTP server behind the UI proxy."""

    def __init__(self):
        self.requests: list[dict] = []
        self.reflect_auth = False
        outer = self

        class H(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, *a):
                pass

            def _handle(self):
                n = int(self.headers.get("Content-Length") or 0)
                body = self.rfile.read(n) if n else b""
                outer.requests.append({
                    "method": self.command,
                    "path": self.path,
                    "auth": self.headers.get_all("Authorization") or [],
                    "host": self.headers.get("Host"),
                    "body": body,
                })
                if self.headers.get("Authorization") != f"Bearer {TOKEN}":
                    out = b"unauthorized"
                    self.send_response(401)
                else:
                    out = json.dumps({"path": self.path, "method": self.command, "echo": body.decode()}).encode()
                    self.send_response(200)
                self.send_header("Content-Type", "application/json")
                if outer.reflect_auth:
                    self.send_header("X-Debug-Auth", self.headers.get("Authorization") or "")
                self.send_header("X-Upstream", "yes")
                if self.command != "HEAD":
                    self.send_header("Content-Length", str(len(out)))
                else:
                    self.send_header("Content-Length", str(len(out)))
                self.end_headers()
                if self.command != "HEAD":
                    self.wfile.write(out)

            do_GET = do_POST = do_HEAD = do_PUT = do_DELETE = do_OPTIONS = do_PATCH = _handle

        self.server = start(H)
        self.port = self.server.server_address[1]

    def stop(self):
        self.server.shutdown()
        self.server.server_close()
