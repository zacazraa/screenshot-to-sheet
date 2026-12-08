"""Optional local text evidence; the image remains authoritative."""

import re
import shutil
import subprocess
from pathlib import Path


def footer_ids(text: str) -> list[str]:
    return re.findall(r"\b[0-9a-fA-F]{8}(?:-[0-9a-fA-F]{4}){3}-[a-zA-Z0-9]{12}\b", text)


def verified_footer_id(reading: str, printed: str) -> str:
    """Resolve one visual glyph disagreement at a specifically located footer.

    This never searches for similar ticket IDs: the caller must first establish
    which printed footer owns the candidate. Broad OCR drift is left unresolved.
    """
    canonical = printed.lower().translate(str.maketrans({'o': '0', 'i': '1', 'l': '1', 's': '5'}))
    pattern = r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}"
    reading = reading.lower()
    if not re.fullmatch(pattern, reading) or not re.fullmatch(pattern, canonical):
        return reading
    differences = [(left, right) for left, right in zip(reading, canonical, strict=True)
                   if left != right]
    if len(differences) == 1 and frozenset(differences[0]) in {
        frozenset('8e'), frozenset('8b'), frozenset('6b'),
    }:
        return canonical
    return reading


def tesseract_binary() -> str | None:
    binary = shutil.which("tesseract")
    if binary is None:
        binary = next((str(p) for p in (
            Path("/opt/homebrew/bin/tesseract"), Path("/usr/local/bin/tesseract"),
        ) if p.is_file()), None)
    return binary


def screenshot_text(path: Path) -> str:
    binary = tesseract_binary()
    if binary is None:
        return ""
    try:
        result = subprocess.run([binary, str(path), "stdout"], capture_output=True,
                                text=True, timeout=15, check=False)
    except (OSError, subprocess.TimeoutExpired):
        return ""
    return result.stdout[:12000] if result.returncode == 0 else ""
