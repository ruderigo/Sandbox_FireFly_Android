#!/usr/bin/env python3
"""What's new in a version, in a few short lines, from its part of the README.

    python3 tools/release_notes.py v0.8.15-beta.164 > notes.txt

The GitHub release carries it, and FireFly shows it under "FireFly … is available". Each point of the
README starts with a few words in bold: those are the lines. Nothing found: nothing written, and the
release has no notes.
"""
import os, re, sys

def notes(readme, version):
    m = re.search(r"^### " + re.escape(version.lstrip("v")) + r"(?::[ ]*([^\n]*))?\n(.*?)(?=^#{1,3} |\Z)", readme, re.M | re.S)
    if not m:
        return ""
    title, out = (m.group(1) or "").strip(), []
    for point in re.split(r"^- ", m.group(2), flags=re.M)[1:]:
        text = " ".join(point.split("\n\n")[0].split())
        bold = re.match(r"\*\*(.+?)\*\*", text)
        line = re.sub(r"[*`]", "", bold.group(1) if bold else re.split(r"(?<=[.!?]) ", text)[0]).rstrip(" ,:.;")
        out.append("• " + line)
    return "\n".join(([title[:1].upper() + title[1:]] if title else []) + out)

if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    here = os.path.dirname(os.path.abspath(__file__))
    print(notes(open(os.path.join(here, "..", "README.md"), encoding="utf-8").read(), sys.argv[1]))
