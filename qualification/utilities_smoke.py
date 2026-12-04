"""Exercise utility navigation over disposable loopback HTTP in WebView2 or explicit headless Edge."""
import argparse
import hashlib
import http.client
import json
import os
from pathlib import Path
import secrets
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import threading
from contextlib import ExitStack, nullcontext
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from unittest.mock import patch

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import native_smoke as native

DRIVER = r"""
(async () => {
  const reports = [];
  const bridge = !!window.chrome?.webview;
  let hostShown = false;
  window.chrome?.webview?.addEventListener("message", e => { if (e.data.type === "show") hostShown = true; });
  const sleep = ms => new Promise(r => setTimeout(r, ms));
  async function wait(test, label) {
    for (let n=0;n<220;n++) { if (test()) return; await sleep(50); }
    throw Error(label);
  }
  const el = q => document.querySelector(q);
  function click(q) {
    const node = el(q);
    if (!node || node.disabled) throw Error("Unavailable control: " + q);
    node.click();
  }
  function select(q, value) {
    const node = el(q);
    node.value = value;
    if (node.value !== value) throw Error("Missing choice in " + q);
    node.dispatchEvent(new Event("change", {bubbles:true}));
  }
  async function setProtection(enabled) {
    click("#shieldIndicator");
    await wait(() => el("#shieldSwitch")?.disabled === false, "Shield settings ready");
    if (el("#shieldSwitch").checked !== enabled) {
      click("#shieldSwitch");
      click("#applyShield");
    }
    await wait(() => el("#shieldIndicator").dataset.state === (enabled ? "on" : "off"), "applied Shield setting");
  }
  const fixturePost = path => fetch("/_fixture/" + path, {method:"POST", headers:{"X-MyRecall":"1"}});
  const traffic = async () => (await fetch("/_fixture/traffic")).json();
  function pickTool(id, query) {
    click("#toolPickerBtn");
    const box = el("#toolQuery"); box.value = query;
    box.dispatchEvent(new Event("input", {bubbles:true}));
    const match = el('#toolGroups [data-nav="' + id + '"]');
    if (!match?.getClientRects().length) throw Error("Tool search did not reveal " + id);
    match.click();
  }
  function submitPrivate(text) {
    click('[popovertarget="answerOptions"]');
    select("#compactMode", "chat");
    if (!el("#hubweb").classList.contains("on")) {
      click('[popovertarget="answerOptions"]');
      click("#hubweb");
    }
    if (el("#hubdeep").getAttribute("aria-pressed") !== "true") {
      click('[popovertarget="answerOptions"]');
      click("#hubdeep");
      el("#answerOptions").hidePopover();
    }
    if (hub.mode !== "chat" || !hub.web || !hub.deep) throw Error("Home modes");
    el("#hubq").value = "Capy Shield: " + text;
    el("#hubform").requestSubmit();
  }
  try {
    if (bridge !== EXPECT_NATIVE) throw Error("Unexpected browser host");
    if (EXPECT_NATIVE) await wait(() => hostShown, "native show message");
    await wait(() => el("#hubq") && el("#shieldIndicator")?.dataset.state === "on", "protected Home");
    pickTool("capysend", "nearby   transfer");
    await wait(() => el("#capy-send [data-action=browse]"), "send screen");
    click("#capy-send [data-action=browse]");
    await wait(() => el("#capy-send [data-path]")?.value.endsWith("demo-document.pdf"), "choose file");
    reports.push("Send file selection without transfer");
    click("#homeBtn");
    pickTool("capyfind", "filename");
    await wait(() => el("#findRoots") && !el("#findRoots").disabled, "Find ready");
    if (!el("#findScope").open) click("#findScope summary");
    el("#findRoots").value = ROOT_PATH; click("#findApply");
    for (let i=0;i<120;i++) {
      const st = await capyToolRequest("find","status",{});
      if(st.count === 1) break;
      await sleep(75);
    }
    el("#findQuery").value = "ext:pdf demo";
    el("#findSearch").requestSubmit();
    await wait(() => el("#findResults")?.textContent.includes("demo-document.pdf"), "Find real indexed result");
    reports.push("Find Apply and filtered search");
    const privateText = "Email person@example.invalid about a fixture.\n</textarea><i id='fixture-mark'>draft</i>";
    const history = JSON.stringify(hub.chat);
    // Schedule a real morning briefing independently of the host clock, then leave Home.
    await fixturePost("arm-briefing");
    localStorage.removeItem("mrBriefed");
    const getHours = Date.prototype.getHours;
    Date.prototype.getHours = () => 8;
    try { await showHome(); } finally { Date.prototype.getHours = getHours; }
    submitPrivate(privateText);
    await wait(() => el("#shield-text")?.value === privateText, "Home private text");
    await sleep(450);
    if (el("#fixture-mark") || JSON.stringify(hub.chat) !== history) throw Error("Private text or briefing entered Home history");
    if ((await traffic()).images !== 0) throw Error("Unexpected image inspection");
    reports.push("Typed Shield text bypasses chat, web, deep thinking and delayed briefing");

    const sample = document.createElement("canvas");
    sample.width = 40; sample.height = 24;
    sample.getContext("2d").fillRect(1, 1, 12, 8);
    // Exercise local rejection, including an ordinary URL on the fixture origin.
    for (const malformed of [location.origin + "/_fixture/unexpected-image", "data:image/svg+xml;base64,PHN2Zz4=",
        "data:image/png;base64,%%%%", "data:image/webp;base64," + btoa("not a WebP image"),
        sample.toDataURL().replace("image/png", "image/jpeg")]) {
      await showHome();
      setImage(malformed);
      submitPrivate(privateText);
      await wait(() => el("#shield-image [role=status]")?.textContent.includes("readable still"), "invalid image rejected locally");
      if (el("#shield-text").value !== privateText || !el("#shield-image [data-save]").disabled) throw Error("Invalid handoff");
    }
    if ((await traffic()).images !== 0) throw Error("Invalid image reached the preview route");
    for (const format of ["jpeg", "webp", "png"]) {
      await showHome();
      const image = sample.toDataURL("image/" + format);
      if (!image.startsWith("data:image/" + format + ";base64,")) throw Error("Fixture encoder unavailable");
      setImage(image);
      submitPrivate(privateText);
      await wait(() => el("#shield-image [data-save]")?.disabled === false, "Home " + format + " preview");
      if (el("#shield-text").value !== privateText || el("#fixture-mark") || hub.image ||
          JSON.stringify(hub.chat) !== history || el("#shield-image canvas").width !== sample.width) {
        throw Error("Incorrect Shield handoff");
      }
    }
    const seen = await traffic();
    if (seen.images !== 3 || seen.unexpected || seen.redactions || seen.previews) throw Error("Unexpected request during prefill");
    reports.push("Three local image formats handed off with no chat, vision, model or public request");
    await wait(() => el("#shield-provider")?.options.length >= 4, "Shield providers");
    click("#shield-local-tools summary");
    click("#shield-redact");
    await wait(() => el("#shield-private-answer").textContent.includes("[redacted]"), "local redaction");
    click("#shield-library summary");
    select("#shield-provider", "claude");
    select("#shield-request", "agenda");
    click("#shield-preview");
    await wait(() => !el("#shield-review").hidden && el("#shield-wire").textContent.includes("messages"), "public preview");
    if(el("#shield-wire").textContent.includes("example.invalid")) throw Error("private text in preview");
    reports.push("Shield local redaction and fixed request preview");
    await wait(() => el("#shield-image canvas") && el("#shield-client [data-create]"), "Shield components");
    reports.push("Image editor and local client controls mounted");
    const custom = name => el("#shield-custom-" + name);
    // Exercise the public Plugins entry with Shield on. The reviewed prompt is fixed.
    click("#homeBtn");
    click('#appNav [data-nav="capyplugins"]');
    await wait(() => el('#plugin-tools button[aria-label="Sports Scores"]'), "local Plugins catalog");
    click('#plugin-tools button[aria-label="Sports Scores"]');
    await wait(() => el("#sports-scores fieldset") && !el("#sports-scores fieldset").disabled, "score plugin");
    const nba = '#sports-scores input[value="nba"]';
    if (el(nba).checked || !el("#sports-scores [data-apply]").disabled) throw Error("Expected disabled subscriptions");
    click(nba);
    if ((await capyToolRequest("plugins","sports-status")).leagues.length) throw Error("Dirty selection persisted before Apply");
    click("#sports-scores [data-apply]");
    await wait(() => el("#sports-scores [data-notice]").textContent.includes("saved"), "Apply in test profile");
    if (!(await capyToolRequest("plugins","sports-status")).leagues.includes("nba")) throw Error("NBA subscription missing");
    click(nba); click("#sports-scores [data-apply]");
    await wait(() => el("#sports-scores [data-notice]").textContent.includes("saved"), "Remove test subscription");
    if ((await capyToolRequest("plugins","sports-status")).leagues.length) throw Error("Test subscription still active");
    click("#sports-scores [data-back]");
    await wait(() => el("#plugin-cloud")?.hidden === false, "return to Plugins");
    reports.push("Sports Scores opens inside Plugins and only Apply changes fixture subscriptions");
    click("#plugin-cloud");
    select("#plugin-provider", "claude");
    click("#plugin-preview");
    await wait(() => el("#plugin-confirm")?.disabled === false, "protected public plugin preview");
    if (!el("#plugin-wire").textContent.includes(el("#plugin-prompt").textContent) ||
        (await traffic()).outbound.length) throw Error("Unexpected plugin payload or send");
    click("#plugin-dismiss");
    reports.push("Protected Plugins entry previews and discards a fixed public prompt");

    // Opt out only in the fixture profile. The real policy and confirm gates remain active.
    await setProtection(false);
    click("#homeBtn");
    setImage(sample.toDataURL());
    submitPrivate(privateText);
    await wait(() => custom("include-image")?.disabled === false &&
      custom("provider")?.querySelector('option[value="claude"]'), "unprotected inspector");
    select("#shield-custom-scan", "rules");
    click("#shield-custom-prepare");
    await wait(() => !custom("text").disabled && custom("text").value.includes("[redacted]"), "editable cloud draft");
    select("#shield-custom-provider", "claude");
    click("#shield-custom-include-image");
    click("#shield-custom-preview");
    // Empty fixture OCR on a nonuniform raster must withhold approval.
    await wait(() => !custom("review").hidden && custom("final-image").naturalWidth > 0, "unverified image review");
    const blocked = await traffic();
    const check = blocked.imageChecks.at(-1);
    if (!custom("confirm").disabled || !check || check.verification !== "unverified" ||
        check.confirmable !== false || check.sendAllowed !== false || !check.nullToken ||
        !custom("image-notice").textContent.includes("could not verify text") || blocked.outbound.length)
      throw Error("Unverified image received approval or had an unexpected block reason");
    const blockedImage = custom("final-image").getAttribute("src");
    click("#shield-custom-edit-image");
    if (!custom("review").hidden || !custom("confirm").disabled) throw Error("Editing kept the old review");
    click("#shield-image [data-conceal]");
    click("#shield-custom-recheck");
    await wait(() => !custom("confirm").disabled && custom("final-image").naturalWidth > 0, "custom approval ready");
    const checked = await traffic();
    const recovered = checked.imageChecks.at(-1);
    if (checked.imageChecks.length !== blocked.imageChecks.length + 1 || recovered.verification !== "checked" ||
        recovered.confirmable !== true || recovered.sendAllowed !== true || recovered.nullToken ||
        custom("final-image").getAttribute("src") === blockedImage || checked.outbound.length)
      throw Error("A fresh checked image review was required after concealing");
    reports.push("Unverified nonuniform image receives no token; manual concealment and a fresh final-pixel check enable approval");
    const edited = "What changed in this chart? Copy sample@example.invalid.";
    custom("text").value = edited;
    custom("text").dispatchEvent(new Event("input"));
    if (!custom("review").hidden || !custom("confirm").disabled) throw Error("Previous approval still valid after edit");
    click("#shield-custom-preview");
    await wait(() => !custom("confirm").disabled && custom("final-image").naturalWidth > 0, "final approved pixels");
    if (!custom("final-text").textContent.includes("What changed") || custom("final-text").textContent.includes("example.invalid"))
      throw Error("Did not show final server redaction");
    custom("raw").open = true;
    await wait(() => custom("wire").textContent.length > 0, "exact JSON");
    click("#shield-custom-actual");
    if (getComputedStyle(custom("final-image")).maxWidth !== "none" || custom("confirm").disabled)
      throw Error("Cannot inspect the exact image at full size");
    const final = custom("final-image");
    const pixels = document.createElement("canvas");
    pixels.width = final.naturalWidth; pixels.height = final.naturalHeight;
    const ctx = pixels.getContext("2d");
    ctx.drawImage(final, 0, 0);
    if (pixels.width !== sample.width || pixels.height !== sample.height ||
        !ctx.getImageData(0,0,pixels.width,pixels.height).data.every((v,i) => v === (i % 4 === 3 ? 255 : 0)))
      throw Error("The reviewed final pixels did not preserve the opaque manual mask");
    const wire = custom("wire").textContent;
    const content = JSON.parse(wire).messages[0].content;
    const png = content.find(p => p.type === "image").source.data;
    if (custom("final-image").getAttribute("src") !== "data:image/png;base64," + png ||
        content.find(p => p.type === "text").text !== custom("final-text").textContent ||
        wire.includes("example.invalid") || wire.includes("fixture-mark") || (await traffic()).outbound.length)
      throw Error("Preview inconsistent or egress before confirmation");
    const hash = await crypto.subtle.digest("SHA-256", new TextEncoder().encode(wire));
    const expected = [...new Uint8Array(hash)].map(byte => byte.toString(16).padStart(2,"0")).join("");
    click("#shield-custom-confirm");
    await wait(() => custom("answer").textContent.includes("Fixture acknowledgement"), "confirmed synthetic reply");
    const captured = (await traffic()).outbound;
    if (captured.length !== 1 || captured[0] !== expected) throw Error("Wire body differs from review");
    reports.push("Custom text and image preview matches the one approved request byte for byte at a local test receiver");
    const oldText = el("#shield-text");
    await fixturePost("lock");
    await refreshStatus();
    await wait(() => el("[data-utility-locked]") && !el("#shield-text"), "private screen cleared on lock");
    if (oldText.value) throw Error("Detached private draft survived lock");
    await showHome();
    setImage(sample.toDataURL());
    submitPrivate(privateText);
    await wait(() => el("[data-utility-locked]"), "locked handoff");
    click("[data-utility-locked] button");
    await wait(() => el("#shield-provider")?.options.length >= 4, "unlocked empty Shield");
    if (el("#shield-text").value || hub.image || !el("#shield-image [data-save]").disabled ||
        JSON.stringify(hub.chat) !== history || (await traffic()).images !== 4) throw Error("Locked draft replayed");
    reports.push("Lock clears the displayed utility and drops drafts submitted while locked");
    await setProtection(true);
    click("#shieldSettings details summary");
    click("#openShieldReview");
    await wait(() => custom("provider")?.querySelector('option[value="claude"]'), "protected inspector");
    el("#shield-text").value = privateText;
    el("#shield-text").dispatchEvent(new Event("input"));
    select("#shield-custom-scan", "rules");
    click("#shield-custom-prepare");
    await wait(() => custom("text")?.disabled === false, "protected local draft");
    select("#shield-custom-provider", "claude");
    click("#shield-custom-preview");
    await wait(() => !custom("preview").disabled, "protected preview finished");
    if (custom("review").hidden || !custom("confirm").disabled ||
        !custom("final-text").textContent.includes("[redacted]") || (await traffic()).outbound.length !== 1) {
      throw Error("Protected custom review must show exact text with sending disabled. " + custom("status").textContent);
    }
    reports.push("Protected custom review stays local and disarmed");
    await report({ok:true,reports,host:bridge ? "WebView2" : "headless Edge", loopbackBodies:captured.length, approvedSha256:expected});
  } catch(e) { await report({ok:false, reports, error:String(e), selected:el(".nav [data-nav].on")?.dataset.nav}); }
  async function report(r) {
    await fetch("/_fixture/result", {method:"POST",headers:{"X-MyRecall":"1","Content-Type":"application/json"}, body: JSON.stringify(r)});
  }
})();
"""


def run(*, headless=False):
    with tempfile.TemporaryDirectory(prefix="capy-tools-ui-") as dirname, ExitStack() as stack:
        tmp = Path(dirname).resolve()
        env = native.fixture_env(tmp)
        stack.enter_context(patch.dict(os.environ, env, clear=True))
        sys.path.insert(0, str(native.APP))
        import myrecall as mr
        import capyfind
        import capysend
        import shieldfaces
        import shieldpolicy
        root = Path(env["MYRECALL_ROOT"]).resolve()
        if not (root.is_relative_to(tmp) and mr.ROOT == root and mr.DATA == root / "data"
                and mr.CONFIG_PATH == root / "config.json" and shieldpolicy._state_path() == mr.DATA / "shield-policy.json"):
            raise RuntimeError("Utility fixture must use its disposable installation and policy")
        stack.enter_context(patch.object(shieldpolicy, "_STATE_PATH", mr.DATA / "shield-policy.json"))
        stack.enter_context(patch.object(shieldfaces, "detect_faces", return_value=[]))
        fixture = tmp / "library"
        fixture.mkdir()
        chosen = fixture / "demo-document.pdf"
        chosen.write_bytes(b"synthetic")
        mr.DATA.mkdir(exist_ok=True, parents=True)
        page = tmp / "assets"
        shutil.copytree(native.WEB, page)
        html = page / "index.html"
        html.write_bytes(html.read_bytes().replace(b"<head>", b'<head><script>localStorage.mrOnboarded="1"</script>')
                         .replace(b"</body>", b'<script src="/_fixture/driver.js"></script></body>'))
        stack.enter_context(patch.object(mr, "WEB_DIR", page))
        stack.enter_context(patch.object(mr, "db", side_effect=lambda: sqlite3.connect(":memory:")))
        stack.enter_context(patch.object(mr, "pick_path", return_value=str(chosen)))
        stack.enter_context(patch.object(mr, "ocr_lines", return_value=[]))
        # The system temp directory lives under excluded AppData. Treat the
        # disposable folder as the volume boundary, retaining all descendant checks.
        parents = capyfind._ancestors
        def fixture_ancestors(path):
            if not path.is_relative_to(fixture) or ".." in path.parts:
                raise PermissionError("Find can inspect only the synthetic fixture library")
            return [parent for parent in parents(path) if parent.is_relative_to(tmp)]

        stack.enter_context(patch.object(capyfind, "_ancestors", fixture_ancestors))
        stack.callback(capysend.stop)
        if hasattr(capyfind, "stop"):
            stack.callback(capyfind.stop)
        locked, done, stop = threading.Event(), threading.Event(), threading.Event()
        stack.callback(stop.set)
        stack.enter_context(patch.object(mr.LOCK, "locked", side_effect=lambda cfg: locked.is_set()))
        import hello_session
        stack.enter_context(patch.object(hello_session, "grant_id", side_effect=lambda: None if locked.is_set() else b"fixture"))
        token = secrets.token_urlsafe(32)
        state = {}
        outbound = []
        image_checks = []
        import capyshield
        class Capture(BaseHTTPRequestHandler):
            def do_POST(self):
                raw = self.rfile.read(int(self.headers["Content-Length"]))
                outbound.append(hashlib.sha256(raw).hexdigest())
                valid = self.path == "/v1/messages" and self.headers.get("x-api-key") == "fixture-only"
                result = json.dumps({"content":[{"type":"text","text":"Fixture acknowledgement"}]}).encode()
                self.send_response(200 if valid else 400)
                self.send_header("Content-Type","application/json")
                self.send_header("Content-Length",str(len(result)))
                self.end_headers()
                self.wfile.write(result)

            def log_message(self, *args):
                pass

        sink = ThreadingHTTPServer(("127.0.0.1",0), Capture)
        receiver = threading.Thread(target=sink.serve_forever, daemon=True)
        receiver.start()
        stack.callback(receiver.join, 3)
        stack.callback(sink.server_close)
        stack.callback(sink.shutdown)
        stack.enter_context(patch.object(capyshield, "_connection", side_effect=lambda _: http.client.HTTPConnection(
            "127.0.0.1", sink.server_port, timeout=6)))
        stack.enter_context(patch.object(capyshield, "getenv", return_value="fixture-only"))
        stack.enter_context(patch.object(mr.trustedlocal, "chat", return_value="[]"))
        posts = []
        allowed = {"/api/utilities/" + action for action in (
            "send/status", "send/pick-file", "find/resume", "find/status", "find/apply", "find/search",
            "shield/status", "shield/client-status", "shield/image-preview", "shield/redact", "shield/preview", "shield/discard",
            "shield/custom-redact", "shield/custom-preview", "shield/confirm", "shield/set-protection",
            "plugins/status", "plugins/preview", "plugins/discard", "plugins/sports-status", "plugins/sports-games",
            "plugins/sports-settings")}
        assets = {"/" + asset.name for asset in page.iterdir() if asset.is_file()} | {"/favicon.ico"}
        morning = threading.Event()
        driver = (f"const EXPECT_NATIVE={json.dumps(not headless)}, ROOT_PATH={json.dumps(str(fixture))};\n" + DRIVER)
        cfg = dict(mr.DEFAULT_CONFIG, files_roots=[str(fixture)])
        base = mr.make_handler(cfg, None, None, token, stop)
        class Fixture(base):
            def _json(self, obj, code=200):
                if self.path == "/api/utilities/shield/custom-preview" and "image_verification" in obj:
                    image_checks.append({"verification": obj["image_verification"], "confirmable": obj.get("confirmable"),
                                         "sendAllowed": obj.get("send_allowed"), "nullToken": obj.get("token", False) is None})
                return super()._json(obj, code)

            def _local_client(self, method):
                return self._json({}, 404)

            def _get_route(self, c, u, qs):
                if u.path == "/_fixture/driver.js":
                    return self._send(200, driver.encode(), "text/javascript")
                if u.path == "/_fixture/unexpected-image":
                    posts.append(u.path)
                    return self._json({}, 400)
                if u.path == "/_fixture/traffic":
                    return self._json({"outbound": list(outbound), "imageChecks": list(image_checks), "unexpected": any(p not in allowed for p in posts),
                        "images": posts.count("/api/utilities/shield/image-preview"),
                        "redactions": posts.count("/api/utilities/shield/redact"),
                        "previews": posts.count("/api/utilities/shield/preview")})
                if u.path == "/api/hub/prefs":
                    brief = morning.is_set()
                    morning.clear()
                    return self._json({"briefing_auto": brief})
                if u.path == "/api/shield/status":
                    return self._json(shieldpolicy.status())
                safe = {"/api/status":{"paused": True, "frames":0, "disk_mb":0, "ui_version":1,
                                      "shield":shieldpolicy.status(), "lock":{"locked":locked.is_set()}},
                        "/api/hub/inbox":[], "/api/meetings":[],
                        "/api/clips":[], "/api/timeline":[], "/api/create/recent":[]}
                if u.path in safe:
                    return self._json(safe[u.path])
                if u.path == "/" or u.path in assets:
                    return super()._get_route(c,u,qs)
                return self._json({}, 404)

            def _post_route(self,c,u):
                if u.path == "/_fixture/arm-briefing":
                    morning.set()
                    return self._json({"ok":True})
                if u.path == "/api/unlock":
                    locked.clear()
                    return self._json({"unlocked":True})
                if u.path == "/_fixture/lock":
                    locked.set()
                    return self._json({"ok":True})
                if u.path == "/_fixture/result":
                    state.update(json.loads(self.rfile.read(int(self.headers["Content-Length"]))))
                    self._json({"ok":True})
                    done.set()
                    return
                posts.append(u.path)
                if u.path not in allowed:
                    return self._json({"error":"Unexpected request in the isolated fixture"}, 409)
                return super()._post_route(c,u)

        server = ThreadingHTTPServer(("127.0.0.1",0),Fixture)
        # HubOrigin independently checks this port against the token-bearing startup URL.
        cfg["web_port"] = server.server_port
        with mr.CONFIG_PATH.open("x", encoding="utf-8") as config:
            json.dump({"web_port": server.server_port}, config)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        stack.callback(thread.join, 4)
        stack.callback(server.server_close)
        stack.callback(server.shutdown)
        origin = f"http://127.0.0.1:{server.server_port}"
        url = f"{origin}/?t={token}"
        flags = [flag for flag in native.BROWSER_FLAGS if flag != "--no-proxy-server"]
        desktop = None
        if headless:
            edge = Path(os.environ["ProgramFiles(x86)"]) / "Microsoft/Edge/Application/msedge.exe"
            native.check(edge.is_file(), "Installed headless Edge required")
            argv = [edge, "--headless=new", "--edge-skip-compat-layer-relaunch", "--disable-gpu", "--window-size=1200,840",
                    "--user-data-dir=" + str(tmp / "browser"), *flags,
                    "--proxy-server=http://fixture-blocked.invalid:80",
                    "--proxy-bypass-list=<-loopback>;" + origin, url + "&view=home"]
        else:
            host = native.build_host(tmp, env)
            argv = [*host, "--url=" + url, "show", "home"]
            desktop = "CapyTools-" + secrets.token_hex(10)
            env.update(WEBVIEW2_USER_DATA_FOLDER=str(tmp / "browser"),
                       WEBVIEW2_ADDITIONAL_BROWSER_ARGUMENTS=subprocess.list2cmdline(flags))
        with native.private_desktop(desktop) if desktop else nullcontext(), native.component_process(argv, env, tmp, desktop) as alive:
            for _ in range(450):
                if done.wait(.2) or not alive():
                    break
        if any(path not in allowed for path in posts):
            raise RuntimeError("Unexpected fixture routes: " + str(sorted(set(posts) - allowed)))
        if not done.is_set() or not state.get("ok"):
            raise RuntimeError("Utility smoke failed: " + str(state))
        print(json.dumps(state))
if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--headless", action="store_true", help="Run the JS driver in a fresh headless Edge profile")
    run(headless=parser.parse_args().headless)
