"""The Node, Chromium and page styles the browser tests share: call BrowserFixture.setUpClass(), then use its node, env and config."""
import os
from pathlib import Path
import shutil
import subprocess
import unittest

WEB = Path(__file__).resolve().parents[1] / "app" / "web"


class BrowserFixture:
    @classmethod
    def setUpClass(cls):
        cls.node = shutil.which("node")
        browser = (os.getenv("CAPY_TEST_BROWSER") or os.getenv("SHIELD_TEST_BROWSER")
                   or shutil.which("chromium") or shutil.which("google-chrome"))
        if not browser:
            edge = Path(os.getenv("ProgramFiles(x86)", ".")) / "Microsoft/Edge/Application/msedge.exe"
            browser = str(edge) if edge.is_file() else None
        if not cls.node or not browser:
            raise unittest.SkipTest("Requires local Node and Chromium")
        modules = Path(cls.node).parent.parent / "node_modules"
        cls.env = os.environ.copy()
        cls.env["NODE_PATH"] = os.pathsep.join(filter(None, [
            cls.env.get("NODE_PATH"), str(modules), str(modules / ".pnpm" / "node_modules")]))
        if subprocess.run([cls.node, "-e", "require.resolve('playwright')"], env=cls.env,
                          capture_output=True).returncode:
            raise unittest.SkipTest("Requires an installed copy of Playwright")
        css = (WEB / "index.html").read_text(encoding="utf-8").split("<style>", 1)[1].split("</style>", 1)[0]
        cls.config = dict(browser=browser, css=css)
