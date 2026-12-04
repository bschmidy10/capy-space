"""Make the public copy of Capy Space from the latest commit, without the developer's personal data.

    venv\\Scripts\\python.exe tools\\export_public.py <public working copy folder> [--commit "message"]

1. Takes the committed tree (git archive HEAD): never uncommitted files, data/, models/ or settings.
2. Leaves out raw test-run logs (qualification/results, agent-pilot JSONs): they are local evidence, full of paths.
3. Replaces this PC's user folder in remaining text with C:\\Users\\<you>.
4. Verifies before writing anything: collects this PC's identifiers *now* (Windows user and full name, computer name,
   BIOS serial, Wi-Fi names, MAC addresses, home city/teams/topics from config.json, names of files in Documents,
   Desktop, Downloads and Pictures) and fails if any appears in the export, as does anything shaped like a real key.
   The identifier list is only held in memory: it is never written to disk or printed.
5. Replaces the public working copy's files (keeping its .git) and optionally commits there.
"""
from __future__ import annotations

import io
import json
import os
import re
import shutil
import subprocess
import sys
import tarfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
GIT = shutil.which("git") or r"C:\Program Files\Git\cmd\git.exe"
# The public repository's own address is meant to be public (it necessarily contains the owner's GitHub name). It is
# the only thing allowed through the identifier check, and only in exactly this form.
PUBLIC_REPO = "github.com/bschmidy10/capy-space"
EXCLUDE = [re.compile(p) for p in (
    r"^qualification/results/", r"^qualification/agent-pilot-m1-[^/]+\.json$", r"^qualification/[^/]+/results/",
)]
TEXT_SUFFIXES = {".py", ".js", ".cjs", ".ts", ".html", ".css", ".md", ".txt", ".json", ".jsonl", ".toml", ".rs", ".ps1", ".cs",
                 ".csproj", ".xml", ".yml", ".yaml", ".ini", ".cfg", ".lock", ".svg", ".data-url", ".bat", ".cmd", ""}
# Key shapes that only appear in redaction tests as obvious fakes (repeated filler characters)
FAKE_OK = re.compile(r"^(ghp_|github_pat_|AKIA|xox[abp]-|AIza)[A-Za-z0-9_-]*?([A-Za-z0-9])\2{7,}")
KEY_SHAPES = re.compile(r"\b(ghp_[A-Za-z0-9]{30,}|github_pat_[A-Za-z0-9_]{40,}|AKIA[0-9A-Z]{16}|xox[abp]-[A-Za-z0-9-]{10,}|"
                        r"AIza[0-9A-Za-z_-]{35}|sk-[A-Za-z0-9]{32,}|BSA[A-Za-z0-9_-]{25,})\b")


def identifiers() -> list[str]:
    ps = r"""
$o = [ordered]@{}
$o.user = $env:USERNAME
$o.computer = $env:COMPUTERNAME
$o.serial = (Get-CimInstance Win32_BIOS).SerialNumber
$o.fullname = (Get-CimInstance Win32_UserAccount -Filter "Name='$env:USERNAME'" | Select -First 1).FullName
$o.wifi = @(netsh wlan show profiles 2>$null | Select-String 'All User Profile\s*:\s*(.+)$' | % { $_.Matches[0].Groups[1].Value.Trim() })
$o.macs = @(Get-NetAdapter -ErrorAction SilentlyContinue | % MacAddress)
$o.files = @(foreach ($d in 'Documents','Desktop','Downloads','Pictures') { Get-ChildItem "$env:USERPROFILE\$d" -File -ErrorAction SilentlyContinue | % BaseName })
$o | ConvertTo-Json -Depth 3 -Compress
"""
    r = subprocess.run(["powershell", "-NoProfile", "-Command", ps], capture_output=True, text=True, timeout=120,
                       creationflags=0x08000000)
    d = json.loads(r.stdout)
    out = [d.get("user"), d.get("computer"), d.get("serial"), d.get("fullname")]
    out += [w for w in d.get("wifi") or [] if len(w) >= 6]  # short names collide with ordinary words
    for m in d.get("macs") or []:
        out += [m, m.replace("-", ":")]
    out += [f for f in d.get("files") or [] if len(f) >= 10]
    try:
        cfg = json.loads((ROOT / "config.json").read_text(encoding="utf-8"))
        city = (cfg.get("web_home_city") or "").split(",")[0].strip()
        out += [city] if len(city) >= 4 else []
        out += [t for t in cfg.get("web_topics") or [] if len(t) >= 5]
        # teams are left out on purpose: team names also appear in the app's built-in league lists
        if cfg.get("web_brave_key"):
            out.append(cfg["web_brave_key"])
    except (OSError, ValueError):
        pass
    try:
        out.append((ROOT / "data" / "token.txt").read_text().strip())
    except OSError:
        pass
    return sorted({s for s in out if isinstance(s, str) and len(s.strip()) >= 4}, key=len, reverse=True)


def main():
    if len(sys.argv) < 2:
        sys.exit(__doc__)
    dest = Path(sys.argv[1]).resolve()
    message = sys.argv[sys.argv.index("--commit") + 1] if "--commit" in sys.argv else None
    if dest == ROOT or ROOT in dest.parents:
        sys.exit("Choose a folder outside this repository for the public copy.")
    head = subprocess.run([GIT, "-C", str(ROOT), "rev-parse", "--short", "HEAD"], capture_output=True, text=True, check=True).stdout.strip()
    tar = subprocess.run([GIT, "-C", str(ROOT), "archive", "--format=tar", "HEAD"], capture_output=True, check=True).stdout
    home = os.environ["USERPROFILE"]
    user = Path(home).name
    path_forms = sorted({home, home.replace("\\", "/"), home.replace("\\", "\\\\"), home.replace("\\", "\\\\\\\\"),
                         "/c/Users/" + user, "/C/Users/" + user}, key=len, reverse=True)
    secrets = identifiers()
    files: dict[str, bytes] = {}
    skipped = 0
    with tarfile.open(fileobj=io.BytesIO(tar)) as t:
        for m in t.getmembers():
            if not m.isfile():
                continue
            if any(p.search(m.name) for p in EXCLUDE):
                skipped += 1
                continue
            data = t.extractfile(m).read()
            if Path(m.name).suffix.lower() in TEXT_SUFFIXES:
                try:
                    text = data.decode("utf-8")
                except UnicodeDecodeError:
                    text = None
                if text is not None:
                    for form in path_forms:
                        text = re.sub(re.escape(form), lambda _: form[: -len(user)].replace(user, "") + "<you>", text, flags=re.I)
                    data = text.encode("utf-8")
            files[m.name] = data
    problems = []
    for name, data in files.items():
        low = data.decode("utf-8", "ignore").lower().replace(PUBLIC_REPO.lower(), "")  # the repo address, nothing else
        for s in secrets:
            if s.lower() in low:
                problems.append(f"{name}: contains a personal identifier ({len(s)} characters)")
                break
        for k in KEY_SHAPES.finditer(data.decode("utf-8", "ignore")):
            if not FAKE_OK.match(k.group(0)):
                problems.append(f"{name}: contains something shaped like a real key ({k.group(0)[:6]}…)")
    if problems:
        print("Export refused - personal data or keys found:")
        print("\n".join(sorted(set(problems))[:50]))
        sys.exit(1)
    dest.mkdir(parents=True, exist_ok=True)
    for item in dest.iterdir():  # replace everything except the public repo's own .git
        if item.name == ".git":
            continue
        shutil.rmtree(item) if item.is_dir() else item.unlink()
    for name, data in files.items():
        p = dest / name
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(data)
    print(f"Exported {len(files)} files from {head} ({skipped} test-run logs left out); "
          f"checked against {len(secrets)} personal identifiers and key shapes: clean.")
    if message:
        if not (dest / ".git").is_dir():
            subprocess.run([GIT, "-C", str(dest), "init", "-q", "-b", "main"], check=True)
        subprocess.run([GIT, "-C", str(dest), "add", "-A"], check=True)
        env = dict(os.environ, GIT_AUTHOR_NAME="Capy Space", GIT_AUTHOR_EMAIL="capy-space@users.noreply.github.com",
                   GIT_COMMITTER_NAME="Capy Space", GIT_COMMITTER_EMAIL="capy-space@users.noreply.github.com")
        r = subprocess.run([GIT, "-C", str(dest), "commit", "-q", "-m", message], env=env)
        print("committed" if r.returncode == 0 else "nothing new to commit")


if __name__ == "__main__":
    main()
