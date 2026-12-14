"""A small local web page for the ECG database. Uses only the Python standard library.

    python -m ecgpipe.web                 # opens http://127.0.0.1:8000
    python -m ecgpipe.web --db demo/ecg_demo.db --port 8001

Two tabs:
  Explore         records, quality results and one record in detail. Needs no key.
  Ask the agent   questions in plain English. The visitor types their OWN key (OpenAI, Gemini ...)
                  or the server URL of another provider into the page. The key stays in the browser tab, is sent only to this local
                  server with each question, is used for that one request and is never
                  written to disk or to the log.

Safety choices:
  * The server listens on 127.0.0.1 only (this computer).
  * Requests with a foreign Host or Origin header are refused (protects against a web page
    on another site that tries to use the server).
  * The database is opened read-only. The agent can only call the fixed tools.
  * Questions are limited in length and the number of tool steps is limited.
"""
import argparse
import json
import os
import threading
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

from .agent import SYSTEM_PROMPT, Agent, load_env, make_client
from .tools import call_tool, open_readonly

STATIC = Path(__file__).parent / "static"
MAX_QUESTION = 500
MAX_HISTORY = 30
MAX_BODY = 200_000
ALLOWED_ROLES = {"user", "assistant", "tool"}


def default_database():
    for candidate in ("data/ecg.db", "demo/ecg_demo.db"):
        if Path(candidate).exists():
            return candidate
    raise SystemExit("No database found. Use the demo database in demo/ or build your own (see the README).")


def make_openai_client(key, base_url=None):
    return make_client(key, base_url)


def check_base_url(base_url):
    """Return an error text if the URL is not an http(s) address, else None."""
    parsed = urlparse(base_url)
    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        return "The server URL must start with http:// or https://"
    return None


def clean_history(history):
    """Keep only what the model needs from the browser's copy of the conversation.

    The browser sends the history back with each question. The server never trusts it
    fully: the system prompt is always ours, only normal chat roles are kept, and it is cut short.
    """
    if not isinstance(history, list):
        return None
    kept = [m for m in history if isinstance(m, dict) and m.get("role") in ALLOWED_ROLES][-MAX_HISTORY:]
    while kept and kept[0]["role"] != "user":      # a cut must not start with an orphaned tool message
        kept.pop(0)
    return [{"role": "system", "content": SYSTEM_PROMPT}] + kept if kept else None


class App:
    """Everything the handlers need. Created once; the database connection is opened per request."""

    def __init__(self, db_path, client_factory=make_openai_client, env_key=None):
        self.db_path = str(db_path)
        self.client_factory = client_factory
        self.env_key = env_key                    # a key from the environment or .env of this computer, if any
        probe = open_readonly(self.db_path)
        self.is_demo = probe.execute("SELECT COUNT(*) FROM sqlite_master WHERE name = 'demo_excluded'").fetchone()[0] == 1
        probe.close()

    # ---- read-only data for the Explore tab
    def _query(self, work):
        conn = open_readonly(self.db_path)
        try:
            return work(conn)
        finally:
            conn.close()

    def summary(self):
        def work(conn):
            result = json.loads(call_tool(conn, "dataset_summary", {}))
            result["demo"] = self.is_demo
            result["checks"] = [dict(r) for r in conn.execute(
                "SELECT check_name, status, COUNT(*) AS n FROM quality_checks GROUP BY 1, 2 ORDER BY 1, 2")]
            return result
        return self._query(work)

    def records(self):
        def work(conn):
            return [dict(r) for r in conn.execute(
                "SELECT r.database, r.name, r.fs, ROUND(r.duration_s / 60, 1) AS minutes, r.age, r.sex, "
                "COALESCE(q.worst_status, 'not checked') AS worst_status FROM records r "
                "LEFT JOIN record_quality q ON q.record_id = r.id ORDER BY r.database, r.name")]
        return self._query(work)

    def record(self, database, name):
        def work(conn):
            info = json.loads(call_tool(conn, "get_record", {"database": database, "name": name}))
            if "error" in info:
                return info
            info["quality"] = json.loads(call_tool(
                conn, "get_quality_report", {"database": database, "name": name, "include_passed": True}))
            return info
        return self._query(work)

    # ---- the agent
    def ask(self, question, history, user_key, model, base_url=""):
        # A key from .env or the environment is only for OpenAI. It is never sent to another server.
        key = user_key if base_url else (user_key or self.env_key)
        if base_url:
            problem = check_base_url(base_url)
            if problem:
                return 400, {"error": problem}
            if not model:
                return 400, {"error": "With another provider, type the model name too (see the provider's list of models)."}
        elif not key:
            return 400, {"error": "Paste your API key into the key field first."}
        if not isinstance(question, str) or not question.strip():
            return 400, {"error": "Write a question first."}
        if len(question) > MAX_QUESTION:
            return 400, {"error": f"The question is too long (limit {MAX_QUESTION} characters)."}
        agent = None
        try:
            agent = Agent(self.db_path, client=self.client_factory(key or ("not-needed" if base_url else None), base_url or None), model=model or None)
            result = agent.ask(question.strip(), clean_history(history))
        except Exception as error:                  # the message of an API error can contain part of the key
            text = str(error)
            body = getattr(getattr(error, "response", None), "text", "")     # some providers put the reason only here
            if body and body not in text:
                text += " " + body
            if key:
                text = text.replace(key, "[key]")
            return 502, {"error": f"The model request failed: {type(error).__name__}: {text[:600]}"}
        finally:
            if agent is not None:
                agent.conn.close()
        return 200, {"answer": result.answer, "finished": result.finished,
                     "tool_calls": result.tool_calls, "history": [m for m in result.messages if m["role"] != "system"]}


def make_handler(app, port):
    allowed_hosts = {f"127.0.0.1:{port}", f"localhost:{port}"}

    class Handler(BaseHTTPRequestHandler):
        server_version = "ecgpipe"

        def log_message(self, *args):               # no request log: nothing about questions or keys is printed
            pass

        # ---- helpers
        def _send(self, status, body, content_type="application/json"):
            data = body if isinstance(body, bytes) else json.dumps(body, default=str).encode()
            self.send_response(status)
            self.send_header("Content-Type", content_type + "; charset=utf-8")
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Content-Security-Policy", "default-src 'self'; style-src 'self' 'unsafe-inline'; script-src 'self' 'unsafe-inline'")
            self.end_headers()
            self.wfile.write(data)

        def _host_ok(self):
            if self.headers.get("Host") not in allowed_hosts:
                self._send(403, {"error": "unknown host"})
                return False
            return True

        def _origin_ok(self):
            origin = self.headers.get("Origin")
            if origin is not None and urlparse(origin).netloc not in allowed_hosts:
                self._send(403, {"error": "request from another site refused"})
                return False
            return True

        # ---- routes
        def do_GET(self):
            if not self._host_ok():
                return
            url = urlparse(self.path)
            query = {k: v[0] for k, v in parse_qs(url.query).items()}
            if url.path in ("/", "/index.html"):
                return self._send(200, (STATIC / "index.html").read_bytes(), "text/html")
            if url.path == "/api/summary":
                return self._send(200, app.summary())
            if url.path == "/api/records":
                return self._send(200, app.records())
            if url.path == "/api/record":
                result = app.record(query.get("database"), query.get("name"))
                return self._send(404 if "error" in result else 200, result)
            self._send(404, {"error": "not found"})

        def do_POST(self):
            if not (self._host_ok() and self._origin_ok()):
                return
            if urlparse(self.path).path != "/api/ask":
                return self._send(404, {"error": "not found"})
            if "application/json" not in (self.headers.get("Content-Type") or ""):
                return self._send(415, {"error": "send JSON"})
            try:
                length = int(self.headers.get("Content-Length") or 0)
                if not 0 < length <= MAX_BODY:
                    return self._send(413, {"error": "request too large"})
                body = json.loads(self.rfile.read(length))
                if not isinstance(body, dict):
                    raise ValueError
            except ValueError:
                return self._send(400, {"error": "the request is not valid JSON"})
            status, payload = app.ask(body.get("question"), body.get("history"),
                                      self.headers.get("X-OpenAI-Key", "").strip(), str(body.get("model") or "").strip(),
                                      str(body.get("base_url") or "").strip())
            self._send(status, payload)

    return Handler


def serve(db_path, port=8000, client_factory=make_openai_client, env_key=None):
    """Create the server (not started). port=0 picks a free port; read it from server.server_address."""
    app = App(db_path, client_factory, env_key)
    server = ThreadingHTTPServer(("127.0.0.1", port), None)
    server.RequestHandlerClass = make_handler(app, server.server_address[1])
    return server


def main():
    parser = argparse.ArgumentParser(description="Local web page for the ECG database.")
    parser.add_argument("--db", default=None, help="database file (default: data/ecg.db, else demo/ecg_demo.db)")
    parser.add_argument("--port", type=int, default=8000)
    parser.add_argument("--no-browser", action="store_true")
    parser.add_argument("--use-env-key", action="store_true",
                        help="use OPENAI_API_KEY from .env or the environment when the page has no key (this computer only)")
    args = parser.parse_args()
    env_key = None
    if args.use_env_key:
        load_env()
        env_key = os.environ.get("OPENAI_API_KEY")
    server = serve(args.db or default_database(), args.port, env_key=env_key)
    url = f"http://127.0.0.1:{server.server_address[1]}/"
    print(f"ECG page: {url}   (stop with Ctrl+C)")
    if not args.no_browser:
        threading.Timer(0.5, webbrowser.open, args=[url]).start()
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("stopped")


if __name__ == "__main__":
    main()
