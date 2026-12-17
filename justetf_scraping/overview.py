"""
Scrape ETF overview data from justETF (https://www.justetf.com/en/find-etf.html).
"""

import datetime
import itertools
import re
import warnings
from typing import Any, Literal, cast

import pandas as pd
import pycountry
import pycountry.db
import requests

from .helpers import (
    ASSET_CLASSES,
    EXCHANGES,
    INSTRUMENTS,
    REGIONS,
    STRATEGIES,
    USER_AGENT,
    assert_response_status_ok,
)
from .types import (
    AssetClass,
    Country,
    Currency,
    Exchange,
    Instrument,
    Language,
    Region,
    Strategy,
    Universe,
)

BASE_URL = "https://www.justetf.com/en/search.html"
BASE_DATA = {"draw": 1, "start": 0, "length": -1}
PATTERN = re.compile(
    r"(\d)-1.0-container-tabsContentContainer-tabsContentRepeater-1-container-content-etfsTablePanel&search=ETFS&_wicket=1"
)


LAST_FOUR_YEARS = [
    str((pd.Timestamp("now") - pd.DateOffset(years=i)).year) for i in range(1, 5)
]
COLUMN_NAMES = {
    # IDs
    "isin": "isin",
    "wkn": "wkn",
    "ticker": "ticker",
    "valorNumber": "valor",
    # Basic info
    "name": "name",
    # "groupValue": "index",
    "inceptionDate": "inception_date",
    "strategy": "strategy",  # Custom field added during request
    "domicileCountry": "domicile_country",
    "fundCurrency": "currency",
    "hasSecuritiesLending": "securities_lending",
    "distributionPolicy": "dividends",
    "ter": "ter",
    "replicationMethod": "replication",
    "fundSize": "size",
    "sustainable": "is_sustainable",
    "numberOfHoldings": "number_of_holdings",
    # Value return
    "ytdReturnCUR": "yesterday",
    "weekReturnCUR": "last_week",
    "monthReturnCUR": "last_month",
    "threeMonthReturnCUR": "last_three_months",
    "sixMonthReturnCUR": "last_six_months",
    "yearReturnCUR": "last_year",
    "threeYearReturnCUR": "last_three_years",
    "fiveYearReturnCUR": "last_five_years",
    "yearReturn1CUR": LAST_FOUR_YEARS[0],
    "yearReturn2CUR": LAST_FOUR_YEARS[1],
    "yearReturn3CUR": LAST_FOUR_YEARS[2],
    "yearReturn4CUR": LAST_FOUR_YEARS[3],
    # Dividends
    "currentDividendYield": "last_dividends",
    "yearDividendYield": "last_year_dividends",
    # Volatility
    "yearVolatilityCUR": "last_year_volatility",
    "threeYearVolatilityCUR": "last_three_years_volatility",
    "fiveYearVolatilityCUR": "last_five_years_volatility",
    # Return/Risk
    "yearReturnPerRiskCUR": "last_year_return_per_risk",
    "threeYearReturnPerRiskCUR": "last_three_years_return_per_risk",
    "fiveYearReturnPerRiskCUR": "last_five_years_return_per_risk",
    # Drawdown
    "maxDrawdownCUR": "max_drawdown",
    "yearMaxDrawdownCUR": "last_year_max_drawdown",
    "threeYearMaxDrawdownCUR": "last_three_years_max_drawdown",
    "fiveYearMaxDrawdownCUR": "last_five_years_max_drawdown",
}
IGNORED_COLUMNS = [
    "groupParam",  # Same as "groupValue" but prepared for a request
    "selected",  # Irrelevant
    "clazz",  # The most values are empty strings, some are "highl_c"
    "savingsPlanReady",  # "Savings plan ready from x.xx EUR" text
]
BOOL_COLUMNS = ["securities_lending", "is_sustainable"]
INT64_COLUMNS = ["size", "number_of_holdings"]
CATEGORY_COLUMNS = [
    "domicile_country",
    "dividends",
    "replication",
]
FLOAT_COLUMNS = [
    "ter",
    "yesterday",
    "last_week",
    "last_month",
    "last_three_months",
    "last_six_months",
    "last_year",
    "last_three_years",
    "last_five_years",
    "last_dividends",
    "last_year_dividends",
    "last_year_volatility",
    "last_three_years_volatility",
    "last_five_years_volatility",
    "last_year_return_per_risk",
    "last_three_years_return_per_risk",
    "last_five_years_return_per_risk",
    "max_drawdown",
    "last_year_max_drawdown",
    "last_three_years_max_drawdown",
    "last_five_years_max_drawdown",
] + LAST_FOUR_YEARS


# Yes/no values of the boolean columns in all response languages.
BOOL_VALUES = {
    "Yes": True,  # en
    "Ja": True,  # de
    "Oui": True,  # fr
    "Si": True,  # it
    "Sí": True,  # es
    "No": False,  # en, it, es
    "Nein": False,  # de
    "Non": False,  # fr
}
# Thousands separators and decimal mark of the number columns per response
# language. French writes thousands with a narrow no-break space.
NUMBER_SEPARATORS: dict[str, tuple[str, str]] = {
    "en": (",", "."),
    "de": (".", ","),
    "fr": ("\u202f\u00a0 ", ","),
    "it": (".", ","),
    "es": (".", ","),
}

# Date formats justETF used for the date columns of the search response, as
# regular expressions with named groups. justETF switched from `dd.mm.yy` to
# `dd/mm/yyyy` (`dd.mm.yyyy` in German) on 2026-11-24 without notice, so every
# known format is accepted.
DATE_PATTERNS = (
    re.compile(r"(?P<day>\d{1,2})\.(?P<month>\d{1,2})\.(?P<year>\d{2})", re.ASCII),
    re.compile(r"(?P<day>\d{1,2})[./](?P<month>\d{1,2})[./](?P<year>\d{4})", re.ASCII),
    re.compile(r"(?P<year>\d{4})-(?P<month>\d{2})-(?P<day>\d{2})", re.ASCII),
)
# The dtype `pd.to_datetime` gives to parsed date strings with the installed
# pandas version (`datetime64[us]` with pandas 3, `datetime64[ns]` before).
DATETIME_DTYPE = pd.to_datetime(pd.Series(["2000-01-01"]), format="%Y-%m-%d").dtype


def _warn_unparsed(values: pd.Series, parsed: pd.Series) -> None:
    """
    Warn about the values of a column that are present but couldn't be parsed.
    """
    unparsed = sorted(set(values[values.notna() & parsed.isna()]))
    if unparsed:
        warnings.warn(
            f"Cannot parse '{values.name}' values, they are set to missing: "
            + ", ".join(f"'{value}'" for value in unparsed[:5])
            + (", ..." if len(unparsed) > 5 else "")
            + ".",
            stacklevel=4,
        )


def _parse_date(value: str) -> datetime.datetime | None:
    """
    Parse a date written in any of the formats in `DATE_PATTERNS`, `None` if the
    value matches none of them or is not a calendar date.

    Two-digit years follow the `%y` convention (69-99 -> 19xx, 00-68 -> 20xx).
    """
    for pattern in DATE_PATTERNS:
        if match := pattern.fullmatch(value.strip()):
            year = int(match["year"])
            if len(match["year"]) == 2:
                year += 1900 if year >= 69 else 2000
            try:
                return datetime.datetime(year, int(match["month"]), int(match["day"]))
            except ValueError:
                return None
    return None


def _parse_dates(values: pd.Series) -> pd.Series:
    """
    Convert a column of date strings to `DATETIME_DTYPE`.

    Missing values (`NA`, as "-" placeholders are cleaned up to) become `NaT`.
    Values that are not recognized as a date also become `NaT`, with a warning
    listing them, so that a new justETF format doesn't make the whole overview
    unusable nor silently yields wrong dates.
    """
    parsed = pd.Series(
        [None if pd.isna(value) else _parse_date(value) for value in values],
        index=values.index,
        name=values.name,
        dtype=DATETIME_DTYPE,
    )
    _warn_unparsed(values, parsed)
    return parsed


def _parse_numbers(values: pd.Series, language: str) -> pd.Series:
    """
    Convert a column of numbers written in `language`, optionally as
    percentages, to `float64`. Values that are not numbers become `NaN`, with a
    warning listing them.
    """
    thousands, decimal = NUMBER_SEPARATORS[language]
    numbers = values.str.strip().str.removesuffix("%")
    for separator in thousands:
        numbers = numbers.str.replace(separator, "", regex=False)
    numbers = numbers.str.replace(decimal, ".", regex=False)
    parsed = pd.to_numeric(numbers, errors="coerce").astype("float64")
    _warn_unparsed(values, parsed)
    return parsed


def _parse_bools(values: pd.Series) -> pd.Series:
    """
    Convert a column of yes/no values in any response language to `bool`, or to
    the nullable `boolean` if some values are missing or not yes/no. Values that
    are not yes/no are set to missing with a warning listing them, instead of
    becoming `True`.
    """
    parsed = values.map(BOOL_VALUES)
    _warn_unparsed(values, parsed)
    return parsed.astype("bool" if parsed.notna().all() else "boolean")


def make_etf_params(
    strategy: Strategy = "epg-longOnly",
    exchange: Literal[Exchange, "any"] | None = "any",
    asset_class: AssetClass | None = None,
    region: Region | None = None,
    country: str | None = None,
    instrument: Instrument | None = None,
    provider: str | None = None,
    index_provider: str | None = None,
    index: str | None = None,
    isin: str | None = None,
) -> str:
    """
    Make `etfParams` for ETF data request for `BASE_PARAMS` enrichment.

    Args
        strategy: Optional strategy query, see `STRATEGIES`. Strategies are
            disjunctive. There is no known way to request all the strategies at
            once, so you should make 3 requests for full results.
        exchange: Optional exchange query, see `EXCHANGES`. If "any" (default),
            all exchanges are requested. If `None`, it seems that country specific
            exchanges are requested (gettex, XETRA and Stuttgart exchanges for DE).
        asset_class: Optional asset class query, see `ASSETS`. Assets are
            disjunctive. If `None` (default), all assets are requested.
        region: Optional region query, see `REGIONS`. Regions are currently
            disjunctive. If `None` (default), all regions are requested.
        country: Optional country query, represents the country targeted by the
            respective ETFs. Can be a country name or an alpha-2 code. If `None`
            (default), all target countries are selected.
        instrument: optional instrument query, see `INSTRUMENTS`. Instruments
            are disjunctive, If `None` (default), all instruments are requested.
        provider: Optional asset provider query.
        index_provider: Optional index provider query.
        index: Optional index query. Can be spotted in `qroupIndex` field in any
            response.
        isin: Optional ISIN query.
    """
    etf_params = f"search=ETF&productGroup={strategy}"
    if exchange is not None:
        etf_params += f"&ls={exchange}"
    if asset_class is not None:
        etf_params += f"&assetClass={asset_class}"
    if region is not None:
        etf_params += f"&region={region}"
    if country is not None:
        if len(country) == 2 and country == country.upper():
            py_country: pycountry.db.Country | None = pycountry.countries.get(
                alpha_2=country
            )
            if py_country is None:
                raise ValueError(f"Country alpha-2 code '{country}' not found.")
        else:
            try:
                matches = pycountry.countries.search_fuzzy(country)
            except LookupError as e:
                raise ValueError(f"Country '{country}' not recognized.") from e
            try:
                py_country = matches[0]
            except IndexError as e:
                raise ValueError(f"Country '{country}' not recognized.") from e
            country = py_country.alpha_2
        etf_params += f"&country={country}"
    if instrument is not None:
        etf_params += f"&instrumentType={instrument}"
    if provider is not None:
        etf_params += f"&ic={provider}"
    if index_provider is not None:
        etf_params += f"&indexProvider={index_provider}"
    if index is not None:
        etf_params += f"&index={index}"
    if isin is not None:
        etf_params += f"&query={isin}"
    return etf_params


def load_raw_overview(
    strategy: Strategy | None = None,
    exchange: Literal[Exchange, "any"] | None = "any",
    asset_class: AssetClass | None = None,
    region: Region | None = None,
    country: str | None = None,
    instrument: Instrument | None = None,
    provider: str | None = None,
    index_provider: str | None = None,
    index: str | None = None,
    isin: str | None = None,
    language: Language = "en",
    local_country: Country = "DE",
    universe: Universe = "private",
    currency: Currency = "EUR",
) -> list[dict[str, Any]]:
    """
    Load raw ETF overview data for the given parameters.

    Args
        strategy: Optional strategy query, see `STRATEGIES`. Strategies are
            disjunctive. If `None` (default), merge requests for all strategies.
        exchange: Optional exchange query, see `EXCHANGES`. If "any" (default),
            all exchanges are requested. If `None`, it seems that country specific
            exchanges are requested (gettex, XETRA and Stuttgart exchanges for DE).
        asset_class: Optional asset class query, see `ASSETS`. Assets are
            disjunctive. If `None` (default), all assets are requested.
        region: Optional region query, see `REGIONS`. Regions are currently
            disjunctive. If `None` (default), all regions are requested.
        country: Optional country query, represents the country targeted by the
            respective ETFs. Can be a country name or an alpha-2 code. If `None`
            (default), all target countries are selected.
        instrument: optional instrument query, see `INSTRUMENTS`. Instruments
            are disjunctive, If `None` (default), all instruments are requested.
        provider: Optional asset provider query.
        index_provider: Optional index provider query.
        index: Optional index query. Can be spotted in `qroupIndex` field in any
            response.
        isin: Optional ISIN query.
        language: Optional response language, see `Language`.
        local_country: Optional response country, see `Country`.
        universe: Optional investor type, see `Universe`.
        currency: Currency to get data in, see `Currency`.
    """
    # If `strategy` is `None`, make requests for all strategies.
    strategies: list[Strategy] = list(STRATEGIES) if strategy is None else [strategy]
    rows: list[dict[str, Any]] = []
    with requests.Session() as session:
        session.headers["User-Agent"] = USER_AGENT
        html_response = session.get(f"{BASE_URL}?search=ETFS")
        assert_response_status_ok(html_response, "overview-html")
        if match := PATTERN.search(html_response.text):
            counter = int(match.group(1))
        else:
            warnings.warn(
                "Cannot parse dynamic counter from HTML page, assuming 0.", stacklevel=2
            )
            counter = 0
        for strategy_ in strategies:
            response = session.post(
                f"{BASE_URL}?{counter}-1.0-container-tabsContentContainer-tabsContentRepeater-1-container-content-etfsTablePanel=&search=ETFS&_wicket=1",
                {
                    **BASE_DATA,
                    "lang": language,
                    "country": local_country,
                    "universeType": universe,
                    "defaultCurrency": currency,
                    "etfsParams": make_etf_params(
                        strategy_,
                        exchange,
                        asset_class,
                        region,
                        country,
                        instrument,
                        provider,
                        index_provider,
                        index,
                        isin,
                    ),
                },
            )
            assert_response_status_ok(response, "overview")
            strategy_rows = response.json()["data"]

            for row in strategy_rows:
                for old_row in rows:
                    if row["isin"] == old_row["isin"]:
                        old_value = old_row["strategy"]
                        old_row["strategy"] = f"{old_value}, {STRATEGIES[strategy_]}"
                        break
                else:
                    row["strategy"] = STRATEGIES[strategy_]
                    rows.append(row)
    return rows


def load_overview(
    strategy: Strategy | None = None,
    exchange: Literal[Exchange, "any"] | None = "any",
    asset_class: AssetClass | None = None,
    region: Region | None = None,
    country: str | None = None,
    instrument: Instrument | None = None,
    provider: str | None = None,
    index_provider: str | None = None,
    index: str | None = None,
    isin: str | None = None,
    language: Language = "en",
    local_country: Country = "DE",
    universe: Universe = "private",
    currency: Currency = "EUR",
    enrich: bool = False,
) -> pd.DataFrame:
    """
    Load ETF overview data for the given parameters.

    Args
        strategy: Optional strategy query, see `STRATEGIES`. Strategies are
            disjunctive. If `None` (default), merge requests for all strategies.
        exchange: Optional exchange query, see `EXCHANGES`. If "any" (default),
            all exchanges are requested. If `None`, it seems that country
            specific exchanges are requested (e.g. gettex, XETRA and Stuttgart
            exchanges for DE).
        asset_class: Optional asset class query, see `ASSETS`. Assets are
            disjunctive. If `None` (default), all assets are requested.
        region: Optional region query, see `REGIONS`. Regions are currently
            disjunctive. If `None` (default), all regions are requested.
        country: Optional country query, represents the country targeted by the
            respective ETFs. Can be a country name or an alpha-2 code. If `None`
            (default), all target countries are selected.
        instrument: optional instrument query, see `INSTRUMENTS`. Instruments
            are disjunctive, If `None` (default), all instruments are requested.
        provider: Optional asset provider query.
        index_provider: Optional index provider query.
        index: Optional index query. Can be spotted in `qroupIndex` field in any
            response.
        isin: Optional ISIN query.
        language: Optional language for the response data, see `Language` for
            available options.
        local_country: Optional response country, see `Country` for available
            options.
        universe: Optional investor type, see `Universe` for available options.
        currency: Currency to get data in, see `Currency` for available options.
        enrich: Whether to enrich data with extra information. Currently, adds
            the following fields:
                `asset_class`: equity, bonds etc.
                `instrument`: ETC, ETF or ETN
                `region`: target region
                `exchange`: all exchanges the asset is available at.
    """
    rows = load_raw_overview(
        strategy,
        exchange,
        asset_class,
        region,
        country,
        instrument,
        provider,
        index_provider,
        index,
        isin,
        language,
        local_country,
        universe,
        currency,
    )
    # Rebuild rows to columns
    data: dict[str, list] = {key: [] for key in itertools.chain.from_iterable(rows)}
    for row in rows:
        for key, values in data.items():
            values.append(row.get(key))

    df = pd.DataFrame(data)
    # Remove ignored columns.
    df = df.drop(columns=df.columns.intersection(IGNORED_COLUMNS))
    if len(df) == 0:
        # No rows received.
        return df
    # Reorder columns.
    if set(df.columns.tolist()) == set(COLUMN_NAMES):
        columns = list(COLUMN_NAMES)
    else:
        missing_columns = [column for column in COLUMN_NAMES if column not in df]
        unknown_columns = df.columns.difference(list(COLUMN_NAMES)).tolist()
        message = "Received overview columns are not as expected."
        if missing_columns:
            message += "\n\tMissing columns: '" + "', '".join(missing_columns) + "'."
        if unknown_columns:
            message += "\n\tUnknown columns: '" + "', '".join(unknown_columns) + "'."
        warnings.warn(message, stacklevel=2)
        columns = [
            column for column in COLUMN_NAMES if column in df
        ] + df.columns.difference(list(COLUMN_NAMES)).tolist()
    df = df[columns]
    # Rename columns.
    df = df.rename(columns=COLUMN_NAMES)
    # Clean up data.
    for column in df.columns.difference(["strategy"]):
        df[column] = df[column].str.replace("<br />", " ").replace("-", pd.NA)
    # Convert columns.
    for column in df.columns.intersection(BOOL_COLUMNS):
        df[column] = _parse_bools(df[column])
    for column in df.columns.intersection(INT64_COLUMNS):
        df[column] = _parse_numbers(df[column], language).astype("Int64")
    for column in df.columns.intersection(CATEGORY_COLUMNS):
        df[column] = df[column].astype("category")
    for column in df.columns.intersection(FLOAT_COLUMNS):
        df[column] = _parse_numbers(df[column], language)
    if "inception_date" in df:
        df["inception_date"] = _parse_dates(df["inception_date"])
    # Enrich existing columns.
    if "inception_date" in df:
        columns = df.columns.tolist()
        df["age_in_days"] = (pd.Timestamp("now") - df["inception_date"]).dt.days
        df["age_in_years"] = df["age_in_days"] / 365
        columns.insert(columns.index("inception_date") + 1, "age_in_days")
        columns.insert(columns.index("age_in_days") + 1, "age_in_years")
        df = df[columns]
    if "currency" in df:
        columns = df.columns.tolist()
        df["hedged"] = df["currency"].str.endswith("Hedged")
        df["currency"] = df["currency"].str.removesuffix(" Hedged").astype("category")
        columns.insert(columns.index("currency") + 1, "hedged")
        df = df[columns]
    # Make requests for further enrichment.
    if enrich:
        for enrichment_name, enrichments in {
            "asset_class": ASSET_CLASSES,
            "instrument": INSTRUMENTS,
            "region": REGIONS,
            "exchange": EXCHANGES,
        }.items():
            df[enrichment_name] = ""
            for enrichment, value in cast(dict, enrichments).items():
                kwargs = {
                    "strategy": strategy,
                    enrichment_name: enrichment,
                    "language": language,
                    "universe": universe,
                }
                for row in load_raw_overview(**kwargs):  # ty: ignore[invalid-argument-type]
                    for index_ in df[df["isin"] == row["isin"]].index:
                        old_value = df.at[index_, enrichment_name]
                        old_value = cast(str, old_value)
                        if old_value == "":
                            df.at[index_, enrichment_name] = value
                        elif value not in old_value:
                            df.at[index_, enrichment_name] = f"{old_value}, {value}"
    return df.set_index("isin")
