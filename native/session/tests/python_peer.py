"""Cross-language peer. Called by the Rust test with a unique synthetic namespace."""
import importlib.util
from pathlib import Path
import re
import sys
import types

script, name, nonce, mode = sys.argv[1:]
assert re.fullmatch(r"Local\\Capy\.Session\.Test\.[0-9a-f]{32}", name)
nonce = bytes.fromhex(nonce)
assert len(nonce) == 16 and any(nonce)
spec = importlib.util.spec_from_file_location("fixture_hello", Path(script))
h = importlib.util.module_from_spec(spec)
spec.loader.exec_module(h)
# Replace the namespace before the first operation. No token or WTS query.
h._namespace = lambda: name
if mode == "observer":
    def unexpected_launch():
        raise AssertionError("a live grant must never select a new broker")
    h._broker_command = unexpected_launch
    assert h.grant_id() == nonce
    assert h.unlock() == "Verified"
    assert h.grant_id() == nonce
    assert h.active()
    h.revoke()
    assert h.grant_id() is None
elif mode == "broker":
    interval = object()
    def watch(stop, invalidate, ready):
        ready()
        stop.wait(12)
        invalidate()
    sys.modules["winsession"] = types.SimpleNamespace(
        watch=watch, check_available=lambda: interval, request_stop=lambda stop: stop.set())
    h._contain_verifier = lambda: None
    h._verify = lambda cancel: "Verified"
    assert h._broker(nonce) == "Canceled"
else:
    raise AssertionError(mode)
