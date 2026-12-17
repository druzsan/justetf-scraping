"""
Capture raw justETF search rows as test data for `justetf_scraping.overview`.

Usage:
    uv run python tests/data/capture_overview.py [ISIN ...]

Captures the rows of the given ETFs (by default those of the 2026-11-24 fixture)
in every response language, as `overview/search_rows_<language>_<date>.json`.
"""

import datetime
import json
import sys
import typing
from pathlib import Path

from justetf_scraping.overview import load_raw_overview
from justetf_scraping.types import Language

OUTPUT_DIR = Path(__file__).parent / "overview"
DEFAULT_ISINS = ["IE00B4L5Y983", "IE000DHZXD61", "GB00BNRRFY34", "IE00077FRP95"]


def capture(language: Language, isins: list[str]) -> Path:
    """
    Capture the long-only search rows of the given ETFs in the given language.
    """
    rows = []
    for isin in isins:
        matches = [
            row
            for row in load_raw_overview(
                strategy="epg-longOnly", isin=isin, language=language
            )
            if row["isin"] == isin
        ]
        if len(matches) != 1:
            raise RuntimeError(f"{len(matches)} rows for {isin} in '{language}'.")
        rows.append(matches[0])
    today = datetime.date.today().isoformat()
    path = OUTPUT_DIR / f"search_rows_{language}_{today}.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(rows, indent=2, ensure_ascii=False) + "\n", encoding="utf-8"
    )
    return path


if __name__ == "__main__":
    isins_ = sys.argv[1:] or DEFAULT_ISINS
    for language_ in typing.get_args(Language):
        print(f"Captured {capture(language_, isins_)}")
