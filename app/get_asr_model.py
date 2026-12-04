"""Download the live speech-to-text model used by Capy Space Live Captions (one-time)."""
import sys
from foundry_local_sdk import Configuration, FoundryLocalManager

ALIAS = sys.argv[1] if len(sys.argv) > 1 else "nemotron-3.5-asr-streaming-0.6b"
FoundryLocalManager.initialize(Configuration(app_name="MyRecall"))
m = FoundryLocalManager.instance
model = m.catalog.get_model(ALIAS)
print("model:", model.id, "cached:", model.is_cached, flush=True)
last = [-1]


def prog(p):
    if int(p) // 10 != last[0]:
        last[0] = int(p) // 10
        print(f"  {p:.0f}%", flush=True)


if not model.is_cached:
    model.download(prog)
print("path:", model.get_path())
print("cached:", model.is_cached)
