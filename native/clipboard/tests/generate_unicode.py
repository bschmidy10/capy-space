"""Generate the search table with the Unicode version used by the installed Python clipstore."""
from pathlib import Path
import unicodedata as u

def generate():
    if u.unidata_version != "14.0.0":
        raise SystemExit("Use the app's Unicode 14 Python to reproduce the lookup keys.")
    # Format is code point, decomposition, combining class, casefold and composition pair. The parser runs once on first Unicode search.
    rows = []
    for cp in range(0x110000):
        if 0xd800 <= cp <= 0xdfff:
            continue
        ch = chr(cp)
        hangul = 0xac00 <= cp <= 0xd7a3
        d = ch if hangul else u.normalize("NFKD",ch)
        folded = ch.casefold()
        ccc = u.combining(ch)
        pair = u.decomposition(ch).split()
        comp = len(pair)==2 and not pair[0].startswith("<") and u.normalize("NFC","".join(chr(int(v,16)) for v in pair)) == ch
        if d != ch or folded != ch or ccc or comp:
            seq = lambda s: ",".join(f"{ord(c):x}" for c in s)
            rows.append(f"{cp:x}\t{seq(d) if d != ch else ''}\t{ccc or ''}\t{seq(folded) if folded != ch else ''}\t{','.join(pair) if comp else ''}\n")
    target = Path(__file__).resolve().parents[1] / "src" / "unicode14.tsv"
    target.write_bytes("".join(rows).encode("ascii"))

if __name__ == "__main__":
    generate()
