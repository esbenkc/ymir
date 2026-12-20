#!/usr/bin/env python3
"""English-only gate: fail on non-ASCII letters and on common Danish words.

- Any character outside ASCII whose Unicode category is a letter (L*) is a hit. Emoji, arrows, box drawing, math
  symbols, typographic quotes and dashes are not letters and pass.
- A list of unambiguous Danish words (ASCII spellings, whole words, case-insensitive, snake_case and camelCase
  split). Words that are also common English (send, til, med, kan, nu, og, dig, vi, ...) are left out on purpose.
  Danish words with non-ASCII letters are already caught by the first rule.

Hits print as path:line: rule. Exit status 1 on any hit. File selection works like privacy_gate.py.
"""
from __future__ import annotations

import argparse
import re
import sys
import unicodedata
from pathlib import Path
from typing import List, Tuple

sys.path.insert(0, str(Path(__file__).resolve().parent))
import repofiles  # noqa: E402

WORDS = """
ikke eller hvis skal kunne besked beskeder beskeden gemt gemmer traad traaden kanal kanaler opgave opgaver agenten
svar svaret svarer vis skjul flere tilbage slet slettet luk lukket aabn aaben ingen nogen noget nogle ogsaa fordi
efter mens denne dette disse hvor hvad hvem hvordan hvorfor siden uden jeg arbejder venter fejl proev klar faerdig
ugen dagen sendt nye nyt hej godt allerede altid aldrig endnu stadig derfor mangler virker fandt bruger brugeren
fjern tilfoej omdoeb udkast kladde indstillinger seneste sidst tidligere annuller fortryd kopier kopieret minutter
sekunder
""".split()
PHRASES = ("i dag", "i gaar")
DANISH = re.compile(r"(?<![A-Za-z0-9])(" + "|".join(sorted(WORDS) + [p.replace(" ", r"\s+") for p in PHRASES])
                    + r")(?![A-Za-z0-9])", re.I)
CAMEL = re.compile(r"(?<=[a-z])(?=[A-Z])")
SELF = Path(__file__).resolve()


def check_line(line: str, words: bool = True) -> List[str]:
    hits = [f"non-ASCII letter U+{ord(c):04X}" for c in line
            if ord(c) > 127 and unicodedata.category(c).startswith("L")]
    if words:
        hits.extend(f"Danish word '{m.group(1)}'" for m in DANISH.finditer(CAMEL.sub(" ", line)))
    return hits


def is_self(path: str) -> bool:
    """This file holds the word list itself; it only gets the non-ASCII rule."""
    p = Path(path)
    return p.name == SELF.name and p.parent.name == SELF.parent.name


def main(argv: List[str]) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    repofiles.add_args(ap)
    args = ap.parse_args(argv)
    files = bad_files = 0
    found: List[Tuple[str, int, str]] = []
    for path, text in repofiles.iter_files(args):
        files += 1
        before = len(found)
        found.extend((path, 0, f"{h} (file name)") for h in check_line(path))
        if text is not None:
            words = not is_self(path)
            for lineno, line in enumerate(text.splitlines(), 1):
                found.extend((path, lineno, h) for h in check_line(line, words))
        bad_files += len(found) > before
    for path, lineno, hit in found:
        print(f"{path}:{lineno}: {hit}")
    if found:
        print(f"danish scan: {len(found)} hit(s) in {bad_files} of {files} file(s)", file=sys.stderr)
        return 1
    print(f"danish scan: OK ({files} files)", file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
