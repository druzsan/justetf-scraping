"""
Tests for `inception_date` parsing in `justetf_scraping.overview.load_overview`.

Only the public `load_overview` is used (with `load_raw_overview` mocked), so the
tests hold for any implementation of the date parsing.

Formats seen in the justETF search response:
    - `dd.mm.yy`: English, until 2026-11-23;
    - `dd/mm/yyyy`: English (default), French, Italian, Spanish, since 2026-11-24;
    - `dd.mm.yyyy`: German, since 2026-11-24.
"""

import copy
import json
import warnings
from collections.abc import Sequence
from pathlib import Path
from typing import Any

import pandas as pd
import pytest

import justetf_scraping.overview

DATA_FILE = Path(__file__).parent / "data" / "overview" / "search_rows_2026-11-24.json"
ISINS = ["IE00B4L5Y983", "IE000DHZXD61", "GB00BNRRFY34", "IE00077FRP95"]


@pytest.fixture(scope="module")
def raw_rows() -> list[dict[str, Any]]:
    """
    Raw search rows captured on 2026-11-24 (`dd/mm/yyyy` dates).
    """
    return json.loads(DATA_FILE.read_text(encoding="utf-8"))


def _load(
    monkeypatch: pytest.MonkeyPatch,
    rows: list[dict[str, Any]],
    dates: Sequence[str | None] | None = None,
) -> pd.DataFrame:
    """
    `load_overview` on `rows`, with `inceptionDate` set to `dates` (in row order)
    if given; `None` removes the key from that row.
    """
    rows = copy.deepcopy(rows)
    if dates is not None:
        for row, date in zip(rows, dates, strict=True):
            if date is None:
                del row["inceptionDate"]
            else:
                row["inceptionDate"] = date
    monkeypatch.setattr(
        justetf_scraping.overview, "load_raw_overview", lambda *_, **__: rows
    )
    return justetf_scraping.overview.load_overview(strategy="epg-longOnly")


def _dates(df: pd.DataFrame) -> list[pd.Timestamp | None]:
    return [None if pd.isna(date) else date for date in df["inception_date"]]


def _no_warnings_load(
    monkeypatch: pytest.MonkeyPatch,
    rows: list[dict[str, Any]],
    dates: Sequence[str | None] | None = None,
) -> pd.DataFrame:
    with warnings.catch_warnings():
        warnings.simplefilter("error")
        return _load(monkeypatch, rows, dates)


EXPECTED = [
    pd.Timestamp("2009-09-25"),
    pd.Timestamp("2026-04-28"),
    pd.Timestamp("2022-03-23"),
    pd.Timestamp("2022-02-15"),
]


@pytest.mark.parametrize(
    "dates",
    [
        pytest.param(None, id="captured-dd/mm/yyyy"),
        pytest.param(["25.09.09", "28.04.26", "23.03.22", "15.02.22"], id="dd.mm.yy"),
        pytest.param(
            ["25.09.2009", "28.04.2026", "23.03.2022", "15.02.2022"], id="dd.mm.yyyy"
        ),
        pytest.param(
            ["2009-09-25", "2026-04-28", "2022-03-23", "2022-02-15"], id="iso"
        ),
        pytest.param(
            ["25/09/2009", "28.04.26", "23.03.2022", "2022-02-15"], id="mixed"
        ),
    ],
)
def test_known_formats(
    monkeypatch: pytest.MonkeyPatch,
    raw_rows: list[dict[str, Any]],
    dates: list[str] | None,
) -> None:
    """
    Every known format, also mixed in one response, parses without warnings.
    """
    df = _no_warnings_load(monkeypatch, raw_rows, dates)

    assert df.index.tolist() == ISINS
    assert _dates(df) == EXPECTED
    assert df["age_in_days"].tolist() == [
        (pd.Timestamp("now") - date).days for date in EXPECTED
    ]
    assert df["age_in_years"].tolist() == pytest.approx(
        [days / 365 for days in df["age_in_days"]]
    )


def test_day_comes_first(
    monkeypatch: pytest.MonkeyPatch, raw_rows: list[dict[str, Any]]
) -> None:
    """
    Ambiguous dates are day first, not month first (as `format="mixed"` would
    parse "01/02/2011" without `dayfirst`).
    """
    df = _no_warnings_load(
        monkeypatch, raw_rows, ["01/02/2011", "12/01/2020", "01.02.11", "02.01.2011"]
    )

    assert _dates(df) == [
        pd.Timestamp("2011-02-01"),
        pd.Timestamp("2020-01-12"),
        pd.Timestamp("2011-02-01"),
        pd.Timestamp("2011-01-02"),
    ]


def test_two_digit_year_pivot(
    monkeypatch: pytest.MonkeyPatch, raw_rows: list[dict[str, Any]]
) -> None:
    """
    Two-digit years keep the `%y` convention: 69-99 -> 19xx, 00-68 -> 20xx.
    """
    df = _no_warnings_load(
        monkeypatch, raw_rows, ["31.12.99", "01.01.69", "01.01.68", "01.01.00"]
    )

    assert _dates(df) == [
        pd.Timestamp("1999-12-31"),
        pd.Timestamp("1969-01-01"),
        pd.Timestamp("2068-01-01"),
        pd.Timestamp("2000-01-01"),
    ]


def test_dtype_unchanged_by_format(
    monkeypatch: pytest.MonkeyPatch, raw_rows: list[dict[str, Any]]
) -> None:
    """
    The column dtype doesn't depend on the format justETF uses.
    """
    legacy = _load(
        monkeypatch, raw_rows, ["25.09.09", "28.04.26", "23.03.22", "15.02.22"]
    )
    current = _load(monkeypatch, raw_rows)

    assert current["inception_date"].dtype == legacy["inception_date"].dtype
    assert current["inception_date"].dtype.kind == "M"


def test_some_dates_missing(
    monkeypatch: pytest.MonkeyPatch, raw_rows: list[dict[str, Any]]
) -> None:
    """
    "-" placeholders and an absent key are missing dates, not unknown formats.
    """
    df = _no_warnings_load(
        monkeypatch, raw_rows, ["25/09/2009", "-", None, "15/02/2022"]
    )

    assert _dates(df) == [EXPECTED[0], None, None, EXPECTED[3]]
    assert df["age_in_days"].isna().tolist() == [False, True, True, False]


def test_all_dates_missing(
    monkeypatch: pytest.MonkeyPatch, raw_rows: list[dict[str, Any]]
) -> None:
    """
    A response without any date still gives a datetime column and ages.
    """
    df = _no_warnings_load(monkeypatch, raw_rows, ["-"] * len(ISINS))

    assert df["inception_date"].dtype.kind == "M"
    assert df["inception_date"].isna().all()
    assert df["age_in_days"].isna().all()
    assert df["age_in_years"].isna().all()


@pytest.mark.parametrize(
    "value",
    [
        "19 May 2010",  # Unknown format.
        "05/19/2010",  # Month first.
        "31/02/2010",  # Not a calendar date.
        "29.02.2023",  # Not a leap year.
        "19/05/10",  # Two-digit year with slashes is not a known format.
        "19.05.2010 10:15",  # Trailing time.
    ],
)
def test_unknown_value_is_missing_with_warning(
    monkeypatch: pytest.MonkeyPatch, raw_rows: list[dict[str, Any]], value: str
) -> None:
    """
    A value in no known format never becomes a (wrong) date nor an error: it is
    missing, the warning names it, and the other rows are unaffected.
    """
    with pytest.warns(UserWarning, match="inception_date") as record:
        df = _load(monkeypatch, raw_rows, ["25/09/2009", value, "23.03.22", "-"])

    assert any(f"'{value}'" in str(warning.message) for warning in record)
    assert _dates(df) == [EXPECTED[0], None, EXPECTED[2], None]
    # The warning points at the caller of `load_overview`, not at the library.
    assert record[0].filename == __file__


def test_many_unknown_values_warn_once(
    monkeypatch: pytest.MonkeyPatch, raw_rows: list[dict[str, Any]]
) -> None:
    """
    A wholesale format change gives one warning for the column, not one per row.
    """
    rows = [copy.deepcopy(raw_rows[0]) for _ in range(8)]
    for i, row in enumerate(rows):
        row["isin"] = f"XX{i:010d}"
    dates = [f"{i + 1} Jan 2020" for i in range(8)]

    with pytest.warns(UserWarning, match="inception_date") as record:
        df = _load(monkeypatch, rows, dates)

    date_warnings = [w for w in record if "inception_date" in str(w.message)]
    assert len(date_warnings) == 1
    assert df["inception_date"].isna().all()
