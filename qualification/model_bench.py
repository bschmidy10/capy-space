"""Compare local inference engines with the same synthetic Capy questions."""

import argparse
import http.client
import json
import platform
import statistics
import time


CASES = {
    "short": ("What is 12 multiplied by 7? Reply with the number only.", "84"),
    "grounded": ("Use only this note: Atlas ships May 8; Birch ships May 12. "
                 "When does Birch ship? Reply with the date only.", "may 12"),
    "long": ("Read this activity log. " + "A fixture task finished without reporting a release date. " * 210
             + "The release is scheduled for June 23. Reply with the release date only.", "june 23"),
}


def ask(port, model, prompt):
    request = json.dumps({"model": model, "messages": [{"role": "user", "content": prompt}],
                          "temperature": 0, "max_tokens": 48, "stream": True})
    connection = http.client.HTTPConnection("127.0.0.1", port, timeout=90)
    started = time.perf_counter()
    first = None
    words = []
    timings = {}
    try:
        connection.request("POST", "/v1/chat/completions", request, {"Content-Type": "application/json"})
        with connection.getresponse() as response:
            if response.status != 200:
                raise RuntimeError(f"Model server returned HTTP {response.status}")
            for raw in response:
                if not raw.startswith(b"data:"):
                    continue
                payload = raw[5:].strip()
                if payload == b"[DONE]":
                    break
                event = json.loads(payload)
                timings.update(event.get("timings") or {})
                choices = event.get("choices") or []
                text = choices[0].get("delta", {}).get("content") if choices else None
                if text:
                    if first is None:
                        first = time.perf_counter()
                    words.append(text)
    finally:
        connection.close()
    if first is None:
        raise RuntimeError("Model returned no answer")
    return {"first_ms": round(1000 * (first - started)), "total_ms": round(1000 * (time.perf_counter() - started)),
            "decode_tokens_per_second": timings.get("predicted_per_second"),
            "answer": "".join(words).strip()}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, required=True, help="Port of the local model server")
    parser.add_argument("--model", required=True, help="Model ID accepted by its local server")
    parser.add_argument("--label", required=True, help="Short label to identify the candidate in this report")
    parser.add_argument("--runs", type=int, default=3)
    args = parser.parse_args()
    if not 1 <= args.port <= 65535 or not 1 <= args.runs <= 10:
        parser.error("Choose a valid port and 1 to 10 runs.")
    results = {}
    for name, (prompt, expected) in CASES.items():
        runs = []
        for _ in range(args.runs):
            result = ask(args.port, args.model, prompt)
            result["matches"] = expected in result.pop("answer").lower()
            runs.append(result)
        results[name] = {"first_run_ms": runs[0]["first_ms"],
                         "median_first_ms": statistics.median(x["first_ms"] for x in runs),
                         "median_total_ms": statistics.median(x["total_ms"] for x in runs),
                         "correct": sum(x["matches"] for x in runs), "runs": runs}
    print(json.dumps({"label": args.label, "system": platform.system(), "arch": platform.machine(),
                      "results": results}, indent=2))


if __name__ == "__main__":
    main()
