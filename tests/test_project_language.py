"""Check project-authored text, including skill files and portable acceptance examples."""
import os
import re
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
RANGES = ((0x2E80, 0x2FFF), (0x3000, 0x303F), (0x3100, 0x312F),
          (0x31A0, 0x31EF), (0x3400, 0x4DBF), (0x4E00, 0x9FFF),
          (0xF900, 0xFAFF), (0xFE10, 0xFE1F), (0xFE30, 0xFE4F),
          (0xFF01, 0xFF60), (0x20000, 0x2FA1F), (0x30000, 0x3347F))
CJK = re.compile("[" + "".join(chr(lo) + "-" + chr(hi) for lo, hi in RANGES) + "]")
ESCAPE = re.compile(r"\\(?:u([0-9a-fA-F]{4})|U([0-9a-fA-F]{8}))")


def contains_cjk(text):
    if CJK.search(text):
        return True
    # Check escaped text as well, including the surrogate pairs used in JSON.
    if "\\" in text:
        def character(match):
            code = int(match[1] or match[2], 16)
            return chr(code) if code <= 0x10FFFF else match[0]
        decoded = ESCAPE.sub(character, text)
        if decoded != text:
            normalized = decoded.encode("utf-16-le", "surrogatepass").decode("utf-16-le", "replace")
            return bool(CJK.search(normalized))
    return False


class ProjectLanguage(unittest.TestCase):
    def test_project_text_and_paths_are_free_of_cjk(self):
        found = []
        for directory, dirs, files in os.walk(ROOT):
            dirs[:] = [name for name in dirs if name not in {".git", "__pycache__"}]
            for name in dirs + files:
                path = Path(directory) / name
                if contains_cjk(name):
                    found.append(str(path.relative_to(ROOT)))
            for name in files:
                path = Path(directory) / name
                try:
                    text = path.read_text(encoding="utf-8")
                except UnicodeDecodeError:
                    continue
                if contains_cjk(text):
                    found.append(str(path.relative_to(ROOT)))
        self.assertEqual(found, [], "Project text and file names must be in English")
