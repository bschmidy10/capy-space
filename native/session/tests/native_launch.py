"""Exercise the real production launcher against ONLY the disposable broker binary."""
import importlib.util
from pathlib import Path
import secrets
import sys

script, root = map(Path, sys.argv[1:])
assert root.name.startswith("capy-session-fixture-") and not (root / "data").exists()
spec = importlib.util.spec_from_file_location("isolated_launcher", script)
h = importlib.util.module_from_spec(spec)
spec.loader.exec_module(h)
h._SCRIPT = root / "app/hello_session.py"
fixture = r"Local\Capy.Session.Test." + secrets.token_hex(16)
h._namespace = lambda: fixture
assert h._broker_command() == [str(root / "bin/capy-session-broker.exe"), "--broker"]
assert h.grant_id() is None
assert h.unlock() == "Error"  # Native broker read the nonce but the fixture has no installation token.
assert h.grant_id() is None
