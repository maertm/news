"""Yesterday's snowfall in Hakuba, read by code from official sources.

It needs no search credits and no Claude call. Two sources:
- Japan Meteorological Agency weather stations in the villages: measured
  snowfall for the whole of yesterday, midnight to midnight.
- The Hakuba Valley site, where each resort posts its own report: new snow,
  depth, season total and snow surface on the mountain.

Either source can fail without losing the other. All dates are Japan time.
"""

from __future__ import annotations

import logging
import re
import unicodedata
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

import httpx
import lxml.etree
import lxml.html

from research.extractor import USER_AGENT

log = logging.getLogger(__name__)

JAPAN = ZoneInfo("Asia/Tokyo")

RESORTS_URL = "https://www.hakubavalley.com/en/weather_en/"
STATIONS_URL = "https://www.jma.go.jp/bosai/amedas/#amdno=48141&lang=en"
_STATION_DATA_URL = "https://www.jma.go.jp/bosai/amedas/data/point/{station}/{day:%Y%m%d}_00.json"

STATIONS = {"48141": "Hakuba", "48097": "Otari"}     # weather station -> village
RESORTS = {   # page name on hakubavalley.com -> short name
    "happo": "Happo-One",
    "goryu": "Goryu",
    "hakuba47": "Hakuba 47",
    "iwatake": "Iwatake",
    "tsugaike": "Tsugaike",
    "norikura": "Norikura",
    "cortina": "Cortina",
    "sanosaka": "Sanosaka",
    "kashimayari": "Kashimayari",
    "jiigatake": "Jiigatake",
}


class SnowError(RuntimeError):
    """No snowfall figures could be read from any source."""


@dataclass(frozen=True)
class StationSnow:
    name: str
    snowfall_cm: float
    depth_cm: float | None


@dataclass(frozen=True)
class ResortSnow:
    name: str
    updated: datetime
    new_cm: float | None
    depth_cm: float | None
    season_cm: float | None
    surface: str = ""            # such as "Groomed"
    status: str = ""             # such as "Partially Open"; blank if it couldn't be read

    @property
    def is_open(self) -> bool | None:
        """None if the site didn't say. "Before Opening" and "Closed" are not open."""
        return bool(re.search(r"\bopen\b", self.status, re.IGNORECASE)) if self.status else None


@dataclass(frozen=True)
class SnowReport:
    day: date                                              # yesterday in Japan
    stations: list[StationSnow] = field(default_factory=list)
    resorts: list[ResortSnow] = field(default_factory=list)   # open first, then most new snow
    no_report: list[str] = field(default_factory=list)        # resorts with nothing current

    @property
    def has_figures(self) -> bool:
        return bool(self.stations or self.resorts)


def yesterday_in_japan(now: datetime) -> date:
    return now.astimezone(JAPAN).date() - timedelta(days=1)


def _number(text: str) -> float | None:
    """A plain number, or None for blanks and anything unclear, such as "10-15"."""
    text = unicodedata.normalize("NFKC", text).strip()
    return float(text) if re.fullmatch(r"-?\d+(\.\d+)?", text) else None


def _text(element) -> str:
    return " ".join(element.text_content().split())


def parse_station(data: dict, day: date, name: str) -> StationSnow | None:
    """The 24 hours to midnight at the end of `day`. Each value is [number, quality];
    0 and 1 are the agency's normal grades, and anything else is left out."""
    midnight = data.get(f"{day + timedelta(days=1):%Y%m%d}000000") or {}

    def value(key: str) -> float | None:
        number, quality = midnight.get(key) or (None, None)
        return number if quality in (0, 1) else None

    snowfall = value("snow24h")
    return None if snowfall is None else StationSnow(name, snowfall, value("snow"))


def parse_statuses(html: str) -> dict[str, str]:
    """Resort page name -> open/closed status, from the all-resorts page."""
    statuses = {}
    for link in lxml.html.fromstring(html).xpath('//a[contains(@class, "report-link")]'):
        page = re.search(r"/detail_(\w+?)_en/?$", link.get("href", ""))
        label = link.xpath('.//*[contains(@class, "slope_status")]//*[contains(@class, "status-label")]')
        if page and label:
            statuses[page.group(1)] = _text(label[0])
    return statuses


def parse_resort(html: str, name: str, status: str = "") -> ResortSnow | None:
    """One resort's report, or None if it hasn't posted one."""
    page = lxml.html.fromstring(html)
    updated = re.search(
        r"(\d{4})/(\d{1,2})/(\d{1,2}) (\d{1,2}):(\d{2})",
        " ".join(_text(e) for e in page.xpath('//*[contains(@class, "detail_date")]')),
    )
    rows = page.xpath('(//div[contains(@class, "area_detail_table")])[1]//tr')
    if not updated or len(rows) < 2:
        return None
    # Columns are matched by heading, so a reordered table can't swap figures.
    headings = [_text(c).lower() for c in rows[0].xpath("./th|./td")]
    cells = [_text(c) for c in rows[1].xpath("./th|./td")]
    row = dict(zip(headings, cells))

    def cell(heading: str) -> str:
        return next((v for k, v in row.items() if k.startswith(heading)), "")

    report = ResortSnow(
        name=name,
        updated=datetime(*map(int, updated.groups()), tzinfo=JAPAN),
        new_cm=_number(cell("today")),
        depth_cm=_number(cell("snow depth")),
        season_cm=_number(cell("total snowfall")),
        surface=cell("snow condition").replace("Snow Snow", "Snow"),   # the site prints "Corn Snow Snow"
        status=status,
    )
    return None if report.new_cm is None and report.depth_cm is None else report


def fetch_snow_report(
    now: datetime, *, timeout_seconds: float = 15, transport: httpx.BaseTransport | None = None,
) -> SnowReport:
    """Read every source, keeping whatever works. Raises SnowError if nothing does."""
    day = yesterday_in_japan(now)

    def get(url: str) -> httpx.Response | None:
        try:
            response = client.get(url)
            response.raise_for_status()
            return response
        except httpx.HTTPError as exc:
            log.warning("Snow source failed: %s (%s)", url, type(exc).__name__)
            return None

    def station(item: tuple[str, str]) -> StationSnow | None:
        number, name = item
        response = get(_STATION_DATA_URL.format(station=number, day=day + timedelta(days=1)))
        try:
            return parse_station(response.json(), day, name) if response else None
        except (ValueError, TypeError, AttributeError) as exc:
            log.warning("Unexpected data from station %s: %s", number, exc)
            return None

    def page(url: str) -> str:
        response = get(url)
        return response.text if response else ""

    with httpx.Client(timeout=timeout_seconds, transport=transport, headers={"User-Agent": USER_AGENT}) as client:
        with ThreadPoolExecutor(max_workers=4) as pool:
            stations = [s for s in pool.map(station, STATIONS.items()) if s]
            overview, *pages = pool.map(page, [RESORTS_URL, *(f"{RESORTS_URL}detail_{r}_en/" for r in RESORTS)])

    def parse(parser, html: str, *args):
        """One odd page must not lose the rest of the report."""
        try:
            return parser(html, *args) if html.strip() else None
        except (ValueError, lxml.etree.LxmlError) as exc:
            log.warning("Unexpected resort page %s: %s", args, exc)
            return None

    statuses = parse(parse_statuses, overview) or {}
    resorts, no_report = [], []
    for (key, name), html in zip(RESORTS.items(), pages):
        report = parse(parse_resort, html, name, statuses.get(key, ""))
        # An older report says nothing about yesterday's snow.
        if report and report.updated.date() >= day:
            resorts.append(report)
        else:
            no_report.append(name)

    if not stations and not resorts:
        raise SnowError("No snowfall figures could be read from the weather agency or the resorts")
    resorts.sort(key=lambda r: (r.is_open is not False, r.new_cm or 0, r.depth_cm or 0), reverse=True)
    log.info("Snowfall for %s: %d station(s), %d resort report(s), none from %s",
             day, len(stations), len(resorts), no_report or "nobody else")
    return SnowReport(day=day, stations=stations, resorts=resorts, no_report=no_report)
