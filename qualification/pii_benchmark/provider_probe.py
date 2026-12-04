"""Untimed EP check. Report nodes from ORT's actual trace, including failed runs."""
from collections import Counter
from importlib.metadata import version
import json
from pathlib import Path
import sys
import tempfile
from gliner_local import Detector

HERE = Path(__file__).resolve().parent
TEXT = "My name is Sela Quorin. Email sela@example.invalid."


def probe(ep):
    results = HERE / "results"
    results.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(dir=results) as tmp:
        model = None
        info = {"requested": ep, "onnxruntime": version("onnxruntime"),
                "qnn_plugin": version("onnxruntime-qnn"), "tokenizers": version("tokenizers")}
        try:
            model = Detector(HERE/"assets", ep, Path(tmp)/"trace")
            info["session_providers"] = model.session.get_providers()
            spans = model(TEXT)
            info["synthetic_spans"] = [[TEXT[a:b], label] for a,b,label in spans]
            info["completed"] = True
        except Exception as e:
            info.update(completed=False, error=str(e))
        if model is not None:
            trace = json.loads(Path(model.session.end_profiling()).read_bytes())
            info["profiled_node_events"] = Counter(
                e["args"]["provider"] for e in trace if e.get("cat") == "Node" and e.get("args", {}).get("provider"))
        (results / ("provider-" + ep + ".json")).write_text(json.dumps(info, indent=2), encoding="utf8")
        print(json.dumps(info))
    return info


if __name__ == "__main__":
    if sys.argv[1:] not in (["cpu"], ["qnn"]):
        raise SystemExit("Usage: provider_probe.py cpu|qnn")
    probe(sys.argv[1])
