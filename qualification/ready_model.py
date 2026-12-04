"""Check and optionally start Capy's configured local text engine, measuring the cold path."""
import argparse
import json
from pathlib import Path
import sys
import time
import urllib.request
from model_episodes import LOCAL, ROOT, power_source


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", required=True,type=Path)
    args = parser.parse_args()
    if args.output.exists():
        parser.error("Use a new output path")
    sys.path.insert(0,str(ROOT/"app"))
    import myrecall, llmbackend
    cfg = myrecall.load_config()
    endpoint = cfg["llm_url"].rstrip("/")
    if not llmbackend.local_url(endpoint):
        raise ValueError("Only a local Capy model server can be qualified")
    try:
        with LOCAL.open(endpoint+"/models", timeout=2) as resp:
            json.load(resp)
        cold = False
    except OSError:
        cold = True
    start = time.perf_counter()
    error = myrecall.ensure_llm(cfg)
    if error:
        raise RuntimeError(error)
    listening = time.perf_counter()
    body = json.dumps({"model":cfg["llm_model"],"messages":[{"role":"user","content":"Reply only OK."}],
                       "max_tokens":5,"temperature":0,"stream":False}).encode()
    req = urllib.request.Request(endpoint+"/chat/completions",body,{"Content-Type":"application/json"})
    with LOCAL.open(req, timeout=120) as resp:
        result = json.load(resp)
    row = {"power":power_source(),"cold_process":cold,"listener_seconds":round(listening-start,3),
           "first_request_seconds":round(time.perf_counter()-listening,3),
           "cold_to_first_answer_seconds":round(time.perf_counter()-start,3) if cold else None,
           "process":llmbackend.attribution(myrecall._llm_proc,result.get("model")),
           "returned_content":bool(result["choices"][0]["message"].get("content"))}
    args.output.write_text(json.dumps(row,indent=2),encoding="utf-8")
    print(json.dumps(row))


if __name__ == "__main__":
    main()
