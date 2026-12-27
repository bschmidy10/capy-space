"""Read the text in one image in a process of its own, for when macOS text recognition stops working inside Capy.

platform_macos.VisionOcr starts it: width and height as arguments, TIFF bytes on stdin, JSON lines on stdout.
"""
import json
import sys

import platform_macos

if __name__ == "__main__":
    lines = platform_macos.read_text(sys.stdin.buffer.read(), int(sys.argv[1]), int(sys.argv[2]))
    sys.stdout.write(json.dumps(lines))
