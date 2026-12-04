"""Package a side-by-side release candidate with its matching cached WebView2 loader."""
import argparse
import hashlib
import sys
from pathlib import Path
import tempfile

ROOT = Path(__file__).resolve().parents[2]


def image_pair(exe):
    if exe.name != "capy-overlay.exe" or not exe.is_file():
        raise ValueError("expected a built capy-overlay.exe")
    loaders = sorted((exe.parent / "build").glob("webview2-com-sys*/**/out/arm64/WebView2Loader.dll"))
    if not loaders:
        loaders = [exe.with_name("WebView2Loader.dll")]
    data = loaders[0].read_bytes()
    if not data or any(p.read_bytes() != data for p in loaders[1:]):
        raise ValueError("could not select one matching ARM64 WebView2Loader.dll")
    return {"capy-overlay.exe": exe.read_bytes(), "WebView2Loader.dll": data}


def write_pair(files, directory):
    for name, data in files.items():
        with (directory / name).open("xb") as output:
            output.write(data)


def install(files):
    sys.path.insert(0, str(ROOT / "app"))
    import nativeplatform as bridge
    actual = {name: hashlib.sha256(data).hexdigest() for name, data in files.items()}
    if actual != bridge.RUST_PINS:
        raise ValueError("build differs from the launcher release pins")
    dest = bridge.RUST_EXE.parent
    for directory in (ROOT, ROOT / "overlay", dest.parent):
        if directory == dest.parent:
            directory.mkdir(exist_ok=True)
        bridge.plain_directory(directory)
    if not dest.exists():
        with tempfile.TemporaryDirectory(dir=dest.parent) as tmp:
            staging = Path(tmp) / "pair"
            staging.mkdir()
            write_pair(files, staging)
            try:
                staging.rename(dest)
            except FileExistsError:
                pass
    with bridge.rust_package() as verified:
        return verified


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--install", action="store_true", help="publish only the launcher-pinned binary pair")
    args = parser.parse_args()
    files = image_pair(ROOT / "native/target/release/capy-overlay.exe")
    if args.install:
        print(install(files))
        return
    digest = hashlib.sha256(b"".join(hashlib.sha256(data).digest() for data in files.values())).hexdigest()
    parent = ROOT / "native/target/overlay-candidate"
    parent.mkdir(parents=True, exist_ok=True)
    destination = parent / digest[:16]
    if not destination.exists():
        with tempfile.TemporaryDirectory(dir=parent) as work:
            staging = Path(work) / "pair"
            staging.mkdir()
            write_pair(files, staging)
            try:
                staging.rename(destination)
            except FileExistsError:
                pass  # Another packager published this hash before us.
    if any((destination / name).read_bytes() != data for name, data in files.items()):
        raise RuntimeError("existing candidate differs from the build")
    print(destination / "capy-overlay.exe")


if __name__ == "__main__":
    main()
