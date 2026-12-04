"""Compare synthetic foreground requests on the installed service and frozen shadow before activation."""
import argparse
from contextlib import ExitStack
import http.client
import http.server
import json
import os
from pathlib import Path
import secrets
import sys
import tempfile
import threading
import time

from live_smoke import find_fingerprint
from model_episodes import ROOT, git, import_root


def request(port, token, path, body=None):
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=12)
    headers = {"X-MyRecall": "1", "X-MyRecall-Token": token, "Content-Type": "application/json"}
    try:
        conn.request("GET" if body is None else "POST", path, None if body is None else json.dumps(body), headers)
        res = conn.getresponse()
        raw = res.read()
        if res.status != 200:
            raise RuntimeError(f"{path} returned {res.status}")
        if body is None:
            return json.loads(raw)
        rows = [json.loads(line) for line in raw.splitlines() if line]
        return "".join(row.get("t", "") for row in rows)
    finally:
        conn.close()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--revision", required=True)
    parser.add_argument("--stage", choices=("shadow", "activated"), required=True)
    parser.add_argument("--shadow-report", type=Path)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    if args.output.exists() or (args.stage == "activated" and not args.shadow_report):
        parser.error("Supply a new report path and the prior shadow report for activation")
    revision = git("rev-parse", "--verify", args.revision + "^{commit}").decode().strip()
    token = (ROOT / "data/token.txt").read_text().strip()
    disk = json.loads((ROOT / "config.json").read_text(encoding="utf-8-sig"))
    port = int(disk.get("web_port", 18200))
    start = time.monotonic()
    live = request(port, token, "/api/status")
    fingerprint = find_fingerprint(revision)
    result = {"stage": args.stage, "revision": revision, "candidate_sha256": fingerprint}
    if args.stage == "activated":
        shadow = json.loads(args.shadow_report.read_text(encoding="utf-8-sig"))
        result.update(installed_sha256=(live.get("startup_fingerprint") or {}).get("sha256"),
                      policy=live.get("policy_fingerprint"), shadow_policy=shadow["policy"])
        result["passed"] = bool(shadow["passed"] and revision == shadow["revision"] and
                                result["installed_sha256"] == fingerprint and result["policy"] == shadow["policy"])
    else:
        with tempfile.TemporaryDirectory(prefix="capy-shadow-") as tmp, ExitStack() as cleanup:
            folder = Path(tmp)
            os.environ.update(LOCALAPPDATA=tmp, MYRECALL_ROOT=str(folder / "MyRecall"))
            sys.path.insert(0, str(import_root(revision, folder)))
            import myrecall as app
            import websearch
            cleanup.callback(websearch.STORE.c.close)
            cfg = dict(app.DEFAULT_CONFIG)
            cfg.update({key:disk[key] for key in app.POLICY_KEYS if key in disk})
            result["policy"] = app.policy_fingerprint(cfg)
            result["incumbent_sha256"] = (live.get("startup_fingerprint") or {}).get("sha256")
            # Only the chosen HTTP handler runs here. No input capture, scheduled learning or desktop actions.
            app.DATA.mkdir(parents=True, exist_ok=True)
            app.init_db()
            secret = secrets.token_urlsafe(24)
            server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), app.make_handler(cfg, app.State(), None, secret, threading.Event()))
            cleanup.callback(server.server_close)
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            cleanup.callback(server.shutdown)
            rows = []
            q = "What was their record afterward?"
            expected = "Which team and game" if cfg.get("web_auto", True) else "Web answers are off"
            for path, body in (("/api/webchat", {"messages":[{"role":"user", "content":q}], "fresh":True}),
                               ("/api/quick", {"q":q, "events":True})):
                before = request(port, token, path, body)
                candidate = request(server.server_port, secret, path, body)
                rows.append({"path":path, "matches_incumbent":candidate == before, "correct":expected in candidate})
            result["public_comparisons"] = rows
            result["passed"] = all(r["matches_incumbent"] and r["correct"] for r in rows)
    result["elapsed_ms"] = round(1000 * (time.monotonic() - start))
    args.output.write_text(json.dumps(result, indent=2), encoding="utf-8")
    print(json.dumps(result))
    return int(not result["passed"])


if __name__ == "__main__":
    raise SystemExit(main())
