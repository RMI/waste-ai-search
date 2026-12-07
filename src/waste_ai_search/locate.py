"""Turn where each source puts the facility into a point (build step 3 of the source-matching plan).

The agent copies where each source puts the facility, as the source writes it, in two fields:
stated_coordinates, its coordinates or grid reference, and stated_address, the site's address
(step 1 of the approve-sources plan; older responses are split into the two by payload.py). This
module turns them into a latitude and longitude, and says how far the point can be trusted, as its
`basis`, and where it came from, as `coordinates_from`:

| Basis | From | coordinates_from | Used for |
|---|---|---|---|
| coordinates | Coordinates with 3 or more decimals (or seconds) | stated | The 5 km check |
| grid reference | A UK or Irish grid reference, 100 m or finer | grid reference | The 5 km check |
| rooftop | An address geocoded to the building or address point | address (building) | The 5 km check |
| street | An address geocoded only to its street | address (street) | The 5 km check, though a point on a street can be a kilometre or more from the address |
| hint | Coordinates with fewer decimals, or a coarser grid reference | - | Nothing yet: approximate |
| none | Anything else, or a location a guard throws out | - | - |

The 5 km check (found_values.py) sends a Tier 1-2 source to SME review where it places the facility
more than 5 km from our site.

Stated coordinates win over the address, unless the address puts the facility more than 2 km from
them, when the source has no location. A source's name and location are only ever used to check
that it is about the site searched: they never replace ours.

Coordinates and grid references are parsed here, with no network, so arbitration can do it too.
Addresses go to a geocoder, which only the locate step calls: it runs in the search phase, beside
the link check, and keeps every answer in the run's `source_locations.json`, so arbitration reads
geocoded points from that file and stays offline. No geocoder is configured by default, and then
an address stays unlocated.

A facility name is never geocoded: geocoders find landfills by name from OpenStreetMap, which is
where most of our sites came from, so it would hand us our own point back. Only the stated address
is sent, with any leading facility name taken off, and never text that has no civic number and a
part ending in a word for a waste site ("Mapleward Road Landfill, Thunder Bay, ON"), which is a
name too.

An address is sent with the town and state the source gives (with_place), so a geocoder doesn't
take a namesake in another town; one with neither isn't sent, and a match in another state than
the source's isn't used.
"""
from __future__ import annotations

import json
import math
import os
import re
import threading
import time
import unicodedata
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from typing import Any, Protocol
from urllib.parse import urlsplit

from .payload import PART_SEPARATOR, is_converted
from .schema import normalize_scalar


SOURCE_LOCATIONS_FILE = "source_locations.json"

# What a stated location became. The first four place the facility well enough to measure how far
# it is from our site (MATCHING_BASES); the first three are exact to the building; a hint is too
# coarse for either.
COORDINATES = "coordinates"
GRID_REFERENCE = "grid reference"
ROOFTOP = "rooftop"
STREET = "street"
HINT = "hint"
NONE = "none"
VALUE_BASES = (COORDINATES, GRID_REFERENCE, ROOFTOP)
MATCHING_BASES = (*VALUE_BASES, STREET)
BASES = (*MATCHING_BASES, HINT, NONE)

# Where a source's point came from, by its basis, as the outputs say it. A point on its street can
# be a kilometre or more from the address. A hint and none have no point to use.
COORDINATES_FROM = {
    COORDINATES: "stated",
    GRID_REFERENCE: "grid reference",
    ROOFTOP: "address (building)",
    STREET: "address (street)",
}

# 0.001 degrees is about 110 m. Two decimals (about 1 km) is what the prompt itself gives, so it
# can only ever be a hint.
MIN_DECIMALS = 3
# The prompt's coordinates are rounded to this many decimals: enough to search with, and nothing
# worth copying. In batch 1, whose prompts carried our full point, the agent copied it to the metre
# and credited it to a registry. A stated point equal to the prompt's rounded one is treated as
# copied. One equal to our own point is not: the prompt no longer carries it, so a source stating
# it agrees with us, as the regulator our seed came from does.
PROMPT_DECIMALS = 2
# A response from before the rounding, attribute-first (payload.py converts it), came from a prompt
# carrying our full point, so there a point this close to ours is the prompt's. Batch 1's six
# copies were each within a few metres, some written with fewer digits. Left in, one search's copy
# filed every search's citation of Ontario's registry entry for Thunder Bay under the copier's site.
COPIED_WITHIN_METRES = 10.0
# Coordinates win over an address in the same source, but an address this far from them makes
# the pair doubtful. A landfill's address marks its gate, which can be well away from its middle.
DOUBTFUL_ADDRESS_KM = 2.0

# wastebook.co.uk republishes the Environment Agency register, but its coordinates are postcode
# centroids.
POSTCODE_CENTROID_SITES = ("wastebook.co.uk",)

# Stated text that means no location at all.
NO_LOCATION_TEXT = {"", "none", "n/a", "na", "not stated", "not given", "unknown", "-", "blank"}

NO_GEOCODER = "no geocoder configured"
NOT_LOCATED = "not located yet: run `locate --run-id` for this run"

# A PO box, private bag or the like, with its number, is where post goes, not where the site is:
# "PO Box 253", "Box 219", "C.P. 123", "Case postale 123", "Private Mail Bag 12", "PMB 12", "BP 45".
PO_BOX = re.compile(
    r"(?<![\w.])(?:p\.?\s*o\.?\s*box|post\s*(?:office\s*)?box|postboks|g\.?\s*p\.?\s*o\.?\s*box|box|"
    r"private\s+(?:mail\s+)?bag|locked\s+bag|p\.?\s*m\.?\s*b\.?|c\.?\s*p\.?|case\s+postale|"
    r"bo[iî]te\s+postale|b\.?\s*p\.?|postfach|apartado(?:\s+postal)?|caixa\s+postal|"
    r"casilla(?:\s+postal)?|postbus)\s*(?:no\.?|n[°º]|#)?\s*\d+[A-Za-z]?(?!\w)",
    re.IGNORECASE,
)
# What is left of an address once its PO box is taken out is still worth sending when it has a
# civic number before a word, or names a road: "29786 Rte. 2, Wellington PE". A town and postcode
# alone ("Hearst, ON P0L 1N0") are not.
STREET_OR_NUMBER = re.compile(
    r"(?<!\w)\d+[A-Za-z]?(?:-\d+)?\s+[^\W\d_]{2,}|"
    r"\b(?:road|rd|street|avenue|ave|highway|hwy|route|rte|lane|drive|boulevard|blvd|chemin|rue|"
    r"rang|concession|strasse|straße|weg|calle|avenida|rua|rodovia|estrada|carretera|via)\b",
    re.IGNORECASE,
)
# A kilometre marker or a distance places a site along a road or away from a town, which a geocoder
# can't: it finds the road or the town by name, and any stretch of the road will do. "Carretera
# Colotlán km 15.5" came back 129 km from the site. Such an address is never sent.
ALONG_A_ROAD = re.compile(
    r"(?<![A-Za-z])(?:km|kms|kil[oó]met(?:ro|re|er)s?)\.?\s*\d"
    r"|\d\s*(?:km|kms|kil[oó]met(?:ro|re|er)s?)(?![A-Za-z])",
    re.IGNORECASE,
)
ALONG_A_ROAD_REASON = "a kilometre marker or a distance can't be placed: a geocoder finds only the road or the town"
# An address is sent with the town and state the source puts the facility in (with_place). One that
# is still a single part has neither, so a geocoder would take whatever place of that name it finds.
NO_PLACE_REASON = "an address with no town or state could be anywhere in the country, so it isn't sent"


@dataclass
class Located:
    """Where one stated location puts the facility, and how far that can be trusted."""

    latitude: float | None = None
    longitude: float | None = None
    basis: str = NONE
    reason: str = ""
    geocoder: str = ""
    # For a hint, how far the true point may be from this one: the half-diagonal of the square its
    # last digit names. An address can agree with a hint only within this, and DOUBTFUL_ADDRESS_KM.
    uncertainty_km: float = 0.0
    # For a doubtful source, which has no point: its coordinates and its address, each with how far
    # off it may be (rough_points).
    doubtful_points: tuple[tuple[float, float, float], ...] = ()
    # For a geocoded address, the state the geocoder put it in, where it says (Nominatim does).
    state: str = ""

    @property
    def point(self) -> tuple[float, float] | None:
        if self.latitude is None or self.longitude is None:
            return None
        return self.latitude, self.longitude

    def rough_points(self) -> tuple[tuple[float, float, float], ...]:
        """Where a source puts the facility when it gives no point good enough to use, each as
        (latitude, longitude, how far off it may be in km): a hint's own point, or a doubtful
        source's coordinates and address. Neither is shown as the source's point, but each still
        says roughly where the source puts the facility, so the 5 km check measures them
        (found_values.py): coordinates 100 km from our site are a reason to look, however coarse."""
        if self.basis == HINT and self.point is not None:
            return ((self.latitude, self.longitude, self.uncertainty_km),)
        return self.doubtful_points

    def value(self) -> str:
        """The point as "lat, lon", which Google Maps finds when pasted into its search box."""
        return format_point(self.latitude, self.longitude) if self.point else ""


def format_point(latitude: float | None, longitude: float | None) -> str:
    if latitude is None or longitude is None:
        return ""
    return f"{format_coordinate(latitude)}, {format_coordinate(longitude)}"


def format_coordinate(number: float | None) -> str:
    """Six decimals, about 0.1 m, without trailing zeros."""
    if number is None:
        return ""
    text = f"{number:.6f}".rstrip("0").rstrip(".")
    return "0" if text in {"-0", ""} else text


def _stated(source: dict[str, Any], field: str) -> str:
    text = normalize_scalar(source.get(field))
    return "" if text.lower() in NO_LOCATION_TEXT else text


def stated_address(source: dict[str, Any]) -> str:
    """The address a source gives for the facility, as written; "" where it gives none."""
    return _stated(source, "stated_address")


def stated_coordinates(source: dict[str, Any]) -> str:
    """The coordinates or grid reference a source gives for the facility, as written; "" where it
    gives none."""
    return _stated(source, "stated_coordinates")


def states_location(source: dict[str, Any]) -> bool:
    """Whether a source states a location at all: an address, coordinates or both."""
    return bool(stated_address(source) or stated_coordinates(source))


def stated_location_text(source: dict[str, Any]) -> str:
    """Everything a source states about where the facility is, as one text: its coordinates, then
    its address, joined by " | " where it gives both. For notes, which show them together; the
    locate step reads the two apart. `source` may be a source or an evidence
    row, which carries both fields."""
    return f" {PART_SEPARATOR} ".join(text for text in (stated_coordinates(source), stated_address(source)) if text)


def coordinates_from(basis: str) -> str:
    """Where a point with this basis came from (COORDINATES_FROM): "stated", "grid reference",
    "address (building)" or "address (street)"; "" for a hint or none, which have no point to use."""
    return COORDINATES_FROM.get(normalize_scalar(basis), "")


def haversine_km(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    radius = 6371.0088
    phi1, phi2 = math.radians(lat1), math.radians(lat2)
    dphi = phi2 - phi1
    dlambda = math.radians(lon2 - lon1)
    a = math.sin(dphi / 2) ** 2 + math.cos(phi1) * math.cos(phi2) * math.sin(dlambda / 2) ** 2
    return 2 * radius * math.asin(math.sqrt(a))


def _float(value: Any) -> float | None:
    try:
        return float(normalize_scalar(value).replace(",", ""))
    except ValueError:
        return None


def seed_point(site: dict[str, Any]) -> tuple[float, float] | None:
    lat, lon = _float(site.get("latitude")), _float(site.get("longitude"))
    return None if lat is None or lon is None else (lat, lon)


def prompt_point(site: dict[str, Any]) -> tuple[float, float] | None:
    """Our coordinates as the prompt gives them: rounded to PROMPT_DECIMALS, about 1 km."""
    point = seed_point(site)
    if point is None:
        return None
    return round(point[0], PROMPT_DECIMALS), round(point[1], PROMPT_DECIMALS)


# --- coordinates -----------------------------------------------------------------------------
_HEMISPHERE_SIGN = {"N": 1, "S": -1, "E": 1, "W": -1}
_MINUS = "-−–"
# West is O in Spanish, Portuguese, French and Italian (oeste, ouest, ovest), so a Mexican page's
# "98° 50’ 42.8” O" is west. In German and Dutch O is east (Ost, oost): it is east in the countries
# that write them, which all lie east of Greenwich.
O_IS_EAST_ISO3 = {"AUT", "BEL", "CHE", "DEU", "LIE", "LUX", "NLD"}
# A hemisphere written as a word, "49.1234 North, 97.1234 West" or "98.8452 oeste", is read as its
# letter. Words that are also common words in these languages ("sur", "est", "este") are not.
_HEMISPHERE_LETTERS = {"north": "N", "south": "S", "east": "E", "west": "W", "oeste": "W", "ouest": "W", "ovest": "W"}
_HEMISPHERE_WORDS = re.compile(
    rf"(?<![A-Za-z])({'|'.join(_HEMISPHERE_LETTERS)})(?![A-Za-z])", re.IGNORECASE
)
# A hemisphere written with its axis rather than beside the number: "98° 50’ 42.8” longitud oeste",
# "Longitude West: 97.1234", "south latitude". Read once words are letters, and only for a number
# with no sign or hemisphere of its own. After a latitude's name, south may be a word ("latitud
# sur", "latitude sul", "latitude sud"): there it can't be anything else.
_SOUTH_AFTER_LATITUDE = {"sur": "S", "sul": "S", "sud": "S"}
_AXIS_HEMISPHERE = {
    axis: re.compile(
        rf"(?<![A-Za-z]){label}\.?\s*:?\s*(?P<after>{after})(?![A-Za-z])"
        rf"|(?<![A-Za-z])(?P<before>[{letters}])\s+{label}(?![A-Za-z])"
    )
    for axis, label, letters, after in (
        ("lat", r"(?i:lat(?:itud(?:e|ine)?)?)", "NS", rf"[NS]|(?i:{'|'.join(_SOUTH_AFTER_LATITUDE)})"),
        ("lon", r"(?i:long?(?:itud(?:e|ine)?)?)", "EWO", "[EWO]"),
    )
}
# A number followed by a unit is a distance, an area or the like, never a coordinate: "12.345 ha
# at 48.8434, -87.4296".
_UNIT = re.compile(
    r"\s*(?:km|kms|kilomet(?:re|er)s?|met(?:re|er)s?|m|ha|hectares?|%|t|tonnes?|tons?|mi|miles?|ft|"
    r"feet|acres?|m2|m²|m3|m³|sq)(?![A-Za-z])",
    re.IGNORECASE,
)
# A label belongs to the number in its own part of the text: in "45.42 (lat), -75.70 (long)" the
# "lat" before the comma is the first number's. "And" parts them as a comma does: in "19° 24' latitud
# norte y 98° 50' longitud oeste" the latitude is the first number's.
_SEPARATOR = re.compile(r"[,;]|\s(?:and|y|e|et|und)\s", re.IGNORECASE)
# One degree of latitude, in km; a degree of longitude is never longer.
_KM_PER_DEGREE = 111.32

# Degrees, minutes and seconds: 63° 43' 58.15" N, or 51°30.25'N. The degree mark is required, so a
# bare number in an address is never read as a coordinate. A hemisphere letter goes before or
# after, never both: in "N 48.8 W 87.4" the W belongs to the second number. O is west or east by
# country (O_IS_EAST_ISO3).
_DMS = re.compile(
    r"(?<![A-Za-z])(?P<pre>[NSEWO](?![A-Za-z]))?\s*(?P<sign>[-+−–])?\s*"
    r"(?P<deg>\d{1,3}(?:\.\d+)?)\s*[°º˚]\s*"
    r"(?:(?P<min>\d{1,2}(?:[.,]\d+)?)\s*['′’`]\s*"
    r"(?:(?P<sec>\d{1,2}(?:[.,]\d+)?)\s*(?:\"|″|”|''|’’)?\s*)?)?"
    r"(?(pre)|(?P<post>[NSEWO](?![A-Za-z]))?)"
)
# Decimal degrees: 48.8434, -87.4296, or 48.8434°N 87.4296°W. A decimal point is required.
_DECIMAL = re.compile(
    r"(?<![A-Za-z\d.])(?P<pre>[NSEWO](?![A-Za-z]))?\s*(?P<sign>[-+−–])?\s*"
    r"(?P<deg>\d{1,3}\.\d+)(?!\d|\.\d)\s*[°º˚]?\s*(?(pre)|(?P<post>[NSEWO](?![A-Za-z]))?)"
)
# Spanish "Latitud", "Longitud", and Italian "latitudine", "longitudine", as well as English.
_LAT_LABEL = re.compile(r"\blat(?:itud(?:e|ine)?)?\b", re.IGNORECASE)
_LON_LABEL = re.compile(r"\b(?:lon|long|lng|longitud(?:e|ine)?)\b", re.IGNORECASE)
# Well-known text, as open data writes a point: POINT(-75.6972 45.4215) is longitude first.
_WKT_POINT = re.compile(r"\bpoint\s*z?\s*\(\s*$", re.IGNORECASE)
# Words that may sit around a location that is nothing but coordinates or a grid reference.
_LABELS = re.compile(
    r"\b(?:lat|latitude|latitud|latitudine|lon|long|lng|longitude|longitud|longitudine|coordinates?|coords?|"
    r"coordenadas|coordonnees|coordonnées|gps|wgs\s*-?\s*84|decimal|"
    r"degrees|dd|dms|location|position|point|wkt|centroid|site|ngr|os|ordnance|survey|national|grid|ref|"
    r"reference|irish|itm|transverse|mercator|easting|northing|e|n|x|y|at|"
    r"utm[xy]?|etrs\s*-?\s*89|ed\s*-?\s*50|huso|fuso|fuseau|zona|zone|lambert(?:\s*-?\s*(?:93|ii|2))?|"
    r"rgf\s*-?\s*93|l93|etendu|étendu)\b",
    re.IGNORECASE,
)


@dataclass
class _Component:
    value: float
    hemisphere: str
    fine: bool
    label: str
    span: tuple[int, int]
    # The step its last digit names, in degrees: 0.01 for "48.84", 1/60 for whole minutes.
    resolution: float
    # Followed by a unit, so not a coordinate at all.
    unit: bool


def _decimals(number: str) -> int:
    parts = re.split(r"[.,]", number)
    return len(parts[1]) if len(parts) > 1 else 0


def _axis_label(text: str) -> str:
    """"lat" or "lon" if the text names one axis. Where it names both, as a header does ("Lat/Long:",
    "Coordinates (lat, long):"), the first named is the first number's. A WKT "POINT(" is longitude
    first."""
    if _WKT_POINT.search(text):
        return "lon"
    lat, lon = _LAT_LABEL.search(text), _LON_LABEL.search(text)
    if lat and lon:
        return "lat" if lat.start() < lon.start() else "lon"
    return "lon" if lon else "lat" if lat else ""


def _hemisphere(letter: str, iso3: str) -> str:
    """N, S, E or W for a hemisphere letter, O being west or east by country."""
    letter = letter.upper()
    if letter == "O":
        return "E" if iso3.upper() in O_IS_EAST_ISO3 else "W"
    return letter


def _component(match: re.Match, text: str, previous_end: int, dms: bool, iso3: str = "") -> _Component:
    degrees = float(match["deg"])
    minute_text = match.groupdict().get("min") or ""
    second_text = match.groupdict().get("sec") or ""
    value = degrees + float(minute_text.replace(",", ".") or 0) / 60 + float(second_text.replace(",", ".") or 0) / 3600
    if match["sign"] and match["sign"] in _MINUS:
        value = -value
    hemisphere = _hemisphere(match["pre"] or match["post"] or "", iso3)
    if hemisphere and _HEMISPHERE_SIGN[hemisphere] < 0:
        value = -abs(value)
    if dms and minute_text:
        # A second is about 30 m; a hundredth of a minute about 18 m. Whole minutes are 1.8 km.
        fine = bool(second_text) or _decimals(minute_text) >= 2
        if second_text:
            resolution = 10 ** -_decimals(second_text) / 3600
        else:
            resolution = 10 ** -_decimals(minute_text) / 60
    else:
        fine = _decimals(match["deg"]) >= MIN_DECIMALS
        resolution = 10 ** -_decimals(match["deg"])
    # A label is read from the text before the number, back to the last comma: "Lat: 48.84, Long:
    # -87.43". So in "48.84 lat, -87.43 long" the second number takes no label, rather than the
    # first's. The first number takes a header naming both.
    before = text[previous_end:match.start()]
    label = _axis_label(before) if previous_end == 0 else _axis_label(_SEPARATOR.split(before)[-1])
    unit = bool(_UNIT.match(text, match.end()))
    return _Component(value, hemisphere, fine, label, match.span(), resolution, unit)


def _components(text: str, iso3: str = "") -> list[_Component]:
    found: list[tuple[re.Match, bool]] = [(match, True) for match in _DMS.finditer(text)]
    taken = [match.span() for match, _dms in found]
    for match in _DECIMAL.finditer(text):
        if not any(start < match.end() and match.start() < end for start, end in taken):
            found.append((match, False))
    found.sort(key=lambda item: item[0].start())
    out: list[_Component] = []
    previous_end = 0
    for match, dms in found:
        out.append(_component(match, text, previous_end, dms, iso3))
        previous_end = match.end()
    return out


def _axis_hemispheres(text: str, iso3: str) -> dict[str, str]:
    """The hemisphere written with each axis's name, by axis: {"lon": "W"} for "longitud oeste"."""
    said: dict[str, str] = {}
    for axis, pattern in _AXIS_HEMISPHERE.items():
        match = pattern.search(text)
        if match:
            written = match["after"] or match["before"]
            said[axis] = _hemisphere(_SOUTH_AFTER_LATITUDE.get(written.lower(), written), iso3)
    return said


def _only_labels(text: str, spans: list[tuple[int, int]]) -> bool:
    """Whether nothing but labels and punctuation is left once `spans` are taken out of `text`."""
    rest = text
    for start, end in sorted(spans, reverse=True):
        rest = rest[:start] + " " + rest[end:]
    rest = _LABELS.sub(" ", rest)
    return not re.search(r"[A-Za-z\d]", rest)


def _axes(first: _Component, second: _Component) -> tuple[_Component, _Component]:
    """A pair as (latitude, longitude): "lat, lon" unless a hemisphere, a label or a value beyond 90
    says otherwise."""
    if first.hemisphere in {"E", "W"} or second.hemisphere in {"N", "S"}:
        return second, first
    if first.hemisphere in {"N", "S"} or second.hemisphere in {"E", "W"}:
        return first, second
    if first.label == "lon" or second.label == "lat":
        return second, first
    if first.label == "lat" or second.label == "lon":
        return first, second
    if abs(first.value) > 90 >= abs(second.value):
        return second, first
    return first, second


def _in_range(latitude: float, longitude: float) -> bool:
    return -90 <= latitude <= 90 and -180 <= longitude <= 180 and not (latitude == 0 and longitude == 0)


def parse_coordinates(text: str, strict: bool = False, iso3: str = "") -> Located | None:
    """Read a latitude and longitude from text, or None if it holds no coordinate pair.

    "lat, lon" is assumed. "lon, lat" is read only when it is unambiguous: a hemisphere letter or
    word, or a label, says so, or the first number is beyond 90. `strict` asks for text that is
    nothing but the coordinates and their labels, for text the agent labelled something else.
    `iso3` is the site's country, which says whether O is west or east (O_IS_EAST_ISO3).
    """
    text = normalize_scalar(text)
    # Decimal commas: "48,8434; 2,3488", "Latitud: 42,010490 Longitud: -4,531830". With no point
    # anywhere, a comma between digits is a decimal one; a comma between numbers has a space after.
    if "." not in text:
        text = re.sub(r"(\d),(\d)", r"\1.\2", text)
    text = _HEMISPHERE_WORDS.sub(lambda match: _HEMISPHERE_LETTERS[match[1].lower()], text)
    components = [component for component in _components(text, iso3) if not component.unit]
    if len(components) < 2:
        return None
    if strict and (len(components) > 2 or not _only_labels(text, [c.span for c in components])):
        return None
    # In prose ("1.5 km north of 48.8434, -87.4296"), the first neighbouring pair that is in range
    # and precise enough to be a location is the one meant; failing that, the first in range.
    pairs = [_axes(one, two) for one, two in zip(components, components[1:])]
    in_range = [pair for pair in pairs if _in_range(pair[0].value, pair[1].value)]
    precise = [pair for pair in in_range if pair[0].fine and pair[1].fine]
    latitude, longitude = (precise or in_range or pairs)[0]

    lat, lon = latitude.value, longitude.value
    said = _axis_hemispheres(text, iso3)
    if said.get("lat") == "S" and not latitude.hemisphere and lat > 0:
        lat = -lat
    if said.get("lon") == "W" and not longitude.hemisphere and lon > 0:
        lon = -lon
    if not _in_range(lat, lon):
        return None if strict else Located(reason=f"coordinates out of range ({lat:g}, {lon:g})")
    if latitude.fine and longitude.fine:
        return Located(lat, lon, COORDINATES, "")
    uncertainty = max(latitude.resolution, longitude.resolution) / 2 * _KM_PER_DEGREE * math.sqrt(2)
    return Located(
        lat, lon, HINT, f"coordinates with fewer than {MIN_DECIMALS} decimals are approximate",
        uncertainty_km=uncertainty,
    )


# --- grid references ---------------------------------------------------------------------------
# The OS National Grid: two letters naming a 100 km square, then an easting and northing of equal
# length. The first letter is H, J, N, O, S or T for Great Britain; no letter I is used.
_OS_GRID = re.compile(r"(?<![A-Za-z])([HJNOST][A-HJ-Z])\s*(\d{2,10})(?:\s+(\d{1,5}))?(?![\d.A-Za-z])")
# The Irish Grid: one letter naming a 100 km square.
_IRISH_GRID = re.compile(r"(?<![A-Za-z])([A-HJ-Z])\s*(\d{2,10})(?:\s+(\d{1,5}))?(?![\d.A-Za-z])")
# Irish Transverse Mercator: plain metres, read only where the text says ITM.
_ITM_LABEL = re.compile(r"\bITM\b|irish\s+transverse\s+mercator", re.IGNORECASE)
_METRES = re.compile(r"(?<![\d.])(\d{6}(?:\.\d+)?)(?![\d])")
# An easting and a northing in metres, each with its label: "E 531090 N 180600", "Easting 531090,
# Northing 180600", "X 531090 Y 180600". The letters are labels here, never a grid square.
_EASTING = re.compile(r"(?<![A-Za-z])(?:(?i:eastings?)|E|X)(?![A-Za-z])\s*[:=]?\s*(\d{5,7}(?:\.\d+)?)(?![\d.])")
_NORTHING = re.compile(r"(?<![A-Za-z])(?:(?i:northings?)|N|Y)(?![A-Za-z])\s*[:=]?\s*(\d{5,7}(?:\.\d+)?)(?![\d.])")
_IRISH_LABEL = re.compile(r"\birish\b", re.IGNORECASE)
# Irish Grid letters apply to Ireland and Northern Ireland only.
IRISH_GRID_ISO3 = {"IRL", "GBR", ""}
# A grid reference this fine (3 digits a side, 100 m) or finer is a location; coarser is a hint.
MIN_GRID_DIGITS = 3

_transformers: dict[str, Any] = {}


def _to_wgs84(crs: str, easting: float, northing: float) -> tuple[float, float]:
    """Convert a projected point to latitude and longitude with pyproj."""
    if crs not in _transformers:
        from pyproj import Transformer

        _transformers[crs] = Transformer.from_crs(crs, "EPSG:4326", always_xy=True)
    lon, lat = _transformers[crs].transform(easting, northing)
    return lat, lon


def _split_digits(first: str, second: str | None) -> tuple[str, str] | None:
    if second is not None:
        return (first, second) if len(first) == len(second) and len(first) <= 5 else None
    if len(first) % 2:
        return None
    half = len(first) // 2
    return first[:half], first[half:]


def _grid_point(square_east: int, square_north: int, digits: tuple[str, str], crs: str, label: str) -> Located:
    precision = len(digits[0])
    resolution = 10 ** (5 - precision)
    # The reference names the square's south-west corner; its middle is the better point.
    easting = square_east * 100_000 + int(digits[0]) * resolution + resolution / 2
    northing = square_north * 100_000 + int(digits[1]) * resolution + resolution / 2
    lat, lon = _to_wgs84(crs, easting, northing)
    if precision >= MIN_GRID_DIGITS:
        return Located(lat, lon, GRID_REFERENCE, "")
    return Located(
        lat, lon, HINT, f"{label} coarser than 100 m is approximate",
        uncertainty_km=resolution * math.sqrt(2) / 2 / 1000,
    )


def _letter_index(letter: str) -> int:
    index = ord(letter) - ord("A")
    return index - 1 if index > 8 else index  # the grids skip I


def parse_os_grid(match: re.Match) -> Located | None:
    letters = match[1].upper()
    digits = _split_digits(match[2], match[3])
    if digits is None:
        return None
    first, second = _letter_index(letters[0]), _letter_index(letters[1])
    square_east = ((first - 2) % 5) * 5 + (second % 5)
    square_north = (19 - (first // 5) * 5) - (second // 5)
    if not (0 <= square_east <= 6 and 0 <= square_north <= 12):
        return None
    return _grid_point(square_east, square_north, digits, "EPSG:27700", "an OS grid reference")


def parse_irish_grid(match: re.Match) -> Located | None:
    digits = _split_digits(match[2], match[3])
    if digits is None:
        return None
    index = _letter_index(match[1].upper())
    return _grid_point(index % 5, 4 - index // 5, digits, "EPSG:29903", "an Irish Grid reference")


def parse_itm(text: str) -> Located | None:
    if not _ITM_LABEL.search(text):
        return None
    numbers = _METRES.findall(text)
    if len(numbers) < 2:
        return None
    easting, northing = float(numbers[0]), float(numbers[1])
    first_label = text[: text.find(numbers[0])]
    if re.search(r"\bN(?:orthing)?\b", first_label, re.IGNORECASE) and not re.search(
        r"\bE(?:asting)?\b", first_label, re.IGNORECASE
    ):
        easting, northing = northing, easting
    if not (300_000 <= easting <= 900_000 and 400_000 <= northing <= 1_000_000):
        return None
    lat, lon = _to_wgs84("EPSG:2157", easting, northing)
    return Located(lat, lon, GRID_REFERENCE, "")


def _labelled_metres(text: str) -> tuple[float, float, list[tuple[int, int]]] | None:
    """An easting and a northing, each labelled, and where they are in the text."""
    east, north = _EASTING.search(text), _NORTHING.search(text)
    if east is None or north is None:
        return None
    return float(east[1]), float(north[1]), [east.span(), north.span()]


def parse_labelled_metres(easting: float, northing: float, iso3: str, text: str) -> Located | None:
    """Labelled metres in the grid the country uses: the British National Grid in the UK, and in
    Ireland the Irish Grid or ITM, which never overlap. A UK text that says Irish is in Ireland's
    grids, as Northern Ireland's sources are. Anywhere else the grid is unknown, so None."""
    iso3 = iso3.upper()
    if iso3 == "GBR" and not _IRISH_LABEL.search(text):
        if 0 <= easting <= 700_000 and 0 <= northing <= 1_300_000:
            lat, lon = _to_wgs84("EPSG:27700", easting, northing)
            return Located(lat, lon, GRID_REFERENCE, "")
        return None
    if iso3 not in {"GBR", "IRL"}:
        return None
    if easting >= 400_000 and northing >= 500_000:
        crs_ok = 400_000 <= easting <= 900_000 and northing <= 1_000_000
        crs = "EPSG:2157"  # ITM
    else:
        crs_ok = 0 <= easting < 400_000 and 0 <= northing < 500_000
        crs = "EPSG:29903"  # the Irish Grid
    if not crs_ok:
        return None
    lat, lon = _to_wgs84(crs, easting, northing)
    return Located(lat, lon, GRID_REFERENCE, "")


# Metres in a projected grid, as Spanish and French sources give a site: UTM, as "X = 437.750, Y =
# 4.501.412", "438598- 4501749" or "(229.840 – 4.041.765; 30)", the 30 being its zone, and France's
# Lambert-93, as "1227419.0 , 6124273.0 (Lambert 93)". In the batch 5 practice run (7 December
# 2026) six sources' points went unread for want of these. Spanish groups thousands with points.
_GRID_METRES = re.compile(r"(?<![\d.,])(?P<int>\d{1,3}(?:\.\d{3}){1,2}|\d{6,7})(?:[.,](?P<frac>\d+))?(?![\d])")
_UTM_LABEL = re.compile(r"\bUTM|\bETRS\s*-?\s*89|\bED\s*-?\s*50\b|\b(?:huso|fuso|fuseau)\b", re.IGNORECASE)
_ED50 = re.compile(r"\bED\s*-?\s*50\b|european\s+datum\s+1950", re.IGNORECASE)
# A zone named as such ("huso 30", "UTM 30N", "H30"), or a number standing alone beside the pair
# ("; 30)", "30T"): its latitude band letter, if any, says nothing about the hemisphere here.
_NAMED_ZONE = re.compile(r"\b(?:h|huso|fuso|fuseau|zona|zone|utm)\s*[:=]?\s*(\d{1,2})(?:\s*[C-HJ-NP-X])?(?![\w.,])", re.IGNORECASE)
_LONE_ZONE = re.compile(r"(?<![\w.,])(\d{1,2})(?:\s*[C-HJ-NP-X])?(?![\w.,])")
_LAMBERT_93 = re.compile(r"lambert\s*-?\s*93|\bRGF\s*-?\s*93\b|\bL93\b", re.IGNORECASE)
_LAMBERT_II = re.compile(r"lambert\s*-?\s*(?:II|2)\b|[ée]tendu", re.IGNORECASE)
# Countries whose sources give a bare pair of metres, with no label, in UTM.
BARE_UTM_ISO3 = {"ESP"}
# Northing labels: in "Y = 4.501.412, X = 437.750" the northing comes first.
_NORTHING_FIRST = re.compile(r"(?<![A-Za-z])(?:(?i:northings?|norte|nord)|N|Y)(?![A-Za-z])")
_EASTING_FIRST = re.compile(r"(?<![A-Za-z])(?:(?i:eastings?|este|est)|E|X)(?![A-Za-z])|UTMX")


def _grid_metres(text: str) -> tuple[float, float, list[tuple[int, int]]] | None:
    """The first two numbers of metres in the text, as (easting, northing), and where they are.
    Written easting first unless a label says otherwise, or the first is a northing of 1,000 km and
    more beside an easting under it."""
    numbers = [
        (float(match["int"].replace(".", "") + "." + (match["frac"] or "0")), match.span())
        for match in _GRID_METRES.finditer(text)
    ]
    if len(numbers) < 2:
        return None
    (first, first_span), (second, second_span) = numbers[:2]
    label = text[: first_span[0]]
    swapped = bool(_NORTHING_FIRST.search(label)) and not _EASTING_FIRST.search(label)
    if not label.strip() or not swapped:
        swapped = swapped or first >= 1_000_000 > second
    easting, northing = (second, first) if swapped else (first, second)
    return easting, northing, [first_span, second_span]


def _utm_zone(text: str, spans: list[tuple[int, int]]) -> int | None:
    """The zone the text gives, if it gives one."""
    named = _NAMED_ZONE.search(text)
    if named and 1 <= int(named[1]) <= 60:
        return int(named[1])
    lone = [
        int(match[1]) for match in _LONE_ZONE.finditer(text)
        if 1 <= int(match[1]) <= 60 and not any(start <= match.start() < end for start, end in spans)
    ]
    return lone[0] if len(lone) == 1 else None


def _zone_of(longitude: float) -> int:
    return min(60, max(1, int((longitude + 180) // 6) + 1))


def parse_utm(
    easting: float, northing: float, text: str, near: tuple[float, float] | None
) -> Located | None:
    """UTM metres, in the zone the text gives. Where it gives none, the zone is the one of the
    site's and its two neighbours that puts the point nearest the site, `near`: a wrong zone is 6°
    of longitude away, about 500 km in Spain, so the zone the source meant is never in doubt. With
    neither, the point can't be placed. The hemisphere is the site's. ETRS89 and WGS 84 agree to a
    metre; ED50, the datum older Spanish maps use, is about 200 m off them and is read as such."""
    south = near is not None and near[0] < 0
    if not (100_000 <= easting <= 900_000) or not (
        1_000_000 <= northing <= 10_000_000 if south else 0 <= northing <= 9_400_000
    ):
        return None
    ed50 = bool(_ED50.search(text))

    def point(zone: int) -> tuple[float, float]:
        crs = f"EPSG:230{zone:02d}" if ed50 and 28 <= zone <= 38 else f"EPSG:32{7 if south else 6}{zone:02d}"
        return _to_wgs84(crs, easting, northing)

    zone = _utm_zone(text, [])
    if zone is None and near is None:
        return Located(reason="UTM coordinates with no zone, and no site to say which")
    if zone is None:
        home = _zone_of(near[1])
        zones = {(home - 2) % 60 + 1, home, home % 60 + 1}
        lat, lon = min((point(zone) for zone in zones), key=lambda found: haversine_km(*near, *found))
    else:
        lat, lon = point(zone)
    return Located(lat, lon, GRID_REFERENCE, "")


def parse_lambert(easting: float, northing: float, text: str) -> Located | None:
    """France's Lambert-93, or the Lambert II étendu older French documents use where they say so."""
    if 100_000 <= easting <= 1_300_000 and 6_000_000 <= northing <= 7_200_000:
        lat, lon = _to_wgs84("EPSG:2154", easting, northing)
        return Located(lat, lon, GRID_REFERENCE, "")
    if _LAMBERT_II.search(text) and 0 <= easting <= 1_300_000 and 1_600_000 <= northing <= 2_800_000:
        lat, lon = _to_wgs84("EPSG:27572", easting, northing)
        return Located(lat, lon, GRID_REFERENCE, "")
    return None


def parse_projected(
    text: str, iso3: str = "", near: tuple[float, float] | None = None, strict: bool = False
) -> Located | None:
    """Metres in UTM, where the text says UTM or the country writes it bare (BARE_UTM_ISO3), or in
    France's Lambert grids; None if the text holds neither. A grid the text names wins over the one
    its country uses: "zone 31 500000 4800000" from a French source is UTM."""
    metres = _grid_metres(text)
    if metres is None:
        return None
    easting, northing, spans = metres
    iso3 = iso3.upper()
    if strict:
        zone = _NAMED_ZONE.search(text) or _LONE_ZONE.search(text)
        if not _only_labels(text, spans + ([zone.span()] if zone else [])):
            return None
    if _LAMBERT_93.search(text) or _LAMBERT_II.search(text):
        return parse_lambert(easting, northing, text)
    if _UTM_LABEL.search(text) or _NAMED_ZONE.search(text):
        return parse_utm(easting, northing, text, near)
    if iso3 == "FRA":
        return parse_lambert(easting, northing, text)
    if iso3 in BARE_UTM_ISO3:
        return parse_utm(easting, northing, text, near)
    return None


def parse_grid_reference(
    text: str, iso3: str = "", strict: bool = False, near: tuple[float, float] | None = None
) -> Located | None:
    """Read a UK or Irish grid reference, ITM metres labelled as such, a labelled easting and
    northing, or UTM or Lambert metres (parse_projected); None if there is none. `near` is the
    site's point, which says a UTM zone the text doesn't.

    Where the text holds several references, as in "Licence W0123, grid ref T 285 935", the first
    one 100 m or finer wins over a coarser one before it.
    """
    text = normalize_scalar(text)
    itm = parse_itm(text)
    if itm is not None:
        return itm
    # "E 531090 N 180600" is metres. Read as the Irish Grid's square E, it would land in Scotland.
    labels: list[tuple[int, int]] = []
    metres = _labelled_metres(text)
    if metres is not None:
        easting, northing, labels = metres
        if not strict or _only_labels(text, labels):
            located = parse_labelled_metres(easting, northing, iso3, text)
            if located is not None:
                return located
    if iso3.upper() not in {"GBR", "IRL"}:
        projected = parse_projected(text, iso3, near, strict)
        if projected is not None:
            return projected
    candidates = [(_OS_GRID, parse_os_grid)]
    if iso3.upper() in IRISH_GRID_ISO3:
        candidates.append((_IRISH_GRID, parse_irish_grid))
    found: list[Located] = []
    for pattern, parse in candidates:
        for match in pattern.finditer(text):
            if any(start < match.end() and match.start() < end for start, end in labels):
                continue
            if strict and not _only_labels(text, [match.span()]):
                continue
            located = parse(match)
            if located is not None:
                found.append(located)
    return next((item for item in found if item.basis == GRID_REFERENCE), found[0] if found else None)


def parse_point(
    text: str, iso3: str = "", strict: bool = False, near: tuple[float, float] | None = None
) -> Located | None:
    """Coordinates or a grid reference, read locally; None if the text holds neither. `near`, the
    site's point, says which UTM zone metres are in where the text doesn't."""
    return parse_coordinates(text, strict=strict, iso3=iso3) or parse_grid_reference(
        text, iso3, strict=strict, near=near
    )


# --- addresses ---------------------------------------------------------------------------------
# A match on a major road itself, its house number not found: the road runs for kilometres, and the
# geocoder picks a stretch of it by name. Each of the four in the October 2026 test runs was more
# than 5 km from the site (one 129 km), so none is used.
MAJOR_ROAD = "major road"
MAJOR_ROAD_REASON = "only a major road matched, and any stretch of it could be the one meant, so not used"
# OpenStreetMap's classes of road between towns, which in a city are its arterials.
MAJOR_ROADS = {"motorway", "trunk", "primary", "secondary"}


@dataclass
class GeocodeMatch:
    latitude: float
    longitude: float
    # ROOFTOP or STREET; MAJOR_ROAD, or "" for anything coarser, are not used.
    precision: str
    # What the geocoder said about the match, kept in source_locations.json.
    match: str
    # The state, province or region the match is in, as the geocoder names it; "" where it doesn't say.
    state: str = ""


class Geocoder(Protocol):
    name: str

    def geocode(self, address: str, iso2: str) -> GeocodeMatch | None: ...


def _session(session: Any) -> Any:
    if session is not None:
        return session
    import requests

    return requests.Session()


# https://learn.microsoft.com/en-us/rest/api/maps/search/get-geocoding?view=rest-maps-2026-01-01
# GET {endpoint}/geocode, api-version 2026-01-01. A free-text address goes in addressLine, since
# countryRegion (ISO 3166-1 alpha-2) may not be combined with `query`. Auth is a `subscription-key`
# header, or a Microsoft Entra ID token for https://atlas.microsoft.com/.default with the account's
# client id in `x-ms-client-id`. Each feature's properties carry `type` (Address, RoadBlock,
# RoadIntersection, Postcode1, PopulatedPlace...), `confidence` (High, Medium, Low), `matchCodes`
# (Good, Ambiguous, UpHierarchy) and `geocodePoints`, each with a `calculationMethod` (Rooftop,
# Parcel, Interpolation, InterpolationOffset). Coordinates are [longitude, latitude].
AZURE_MAPS_ENDPOINT = "https://atlas.microsoft.com"
AZURE_MAPS_API_VERSION = "2026-01-01"
AZURE_MAPS_SCOPE = "https://atlas.microsoft.com/.default"


class AzureMapsGeocoder:
    """Azure Maps geocoding, by subscription key or by Entra ID (`az login`)."""

    name = "azure-maps"

    def __init__(
        self,
        subscription_key: str = "",
        client_id: str = "",
        credential: Any = None,
        session: Any = None,
        endpoint: str = AZURE_MAPS_ENDPOINT,
        timeout: float = 15.0,
    ) -> None:
        if not subscription_key and not client_id:
            raise ValueError(
                "Azure Maps needs AZURE_MAPS_SUBSCRIPTION_KEY, or AZURE_MAPS_CLIENT_ID to sign in with "
                "Entra ID."
            )
        self.subscription_key = subscription_key
        self.client_id = client_id
        self.credential = credential
        self.session = _session(session)
        self.endpoint = endpoint.rstrip("/")
        self.timeout = timeout

    @classmethod
    def from_env(cls, session: Any = None) -> "AzureMapsGeocoder":
        return cls(
            subscription_key=_env("AZURE_MAPS_SUBSCRIPTION_KEY"),
            client_id=_env("AZURE_MAPS_CLIENT_ID"),
            session=session,
        )

    def _headers(self) -> dict[str, str]:
        if self.subscription_key:
            return {"subscription-key": self.subscription_key}
        if self.credential is None:
            from azure.identity import DefaultAzureCredential

            self.credential = DefaultAzureCredential()
        token = self.credential.get_token(AZURE_MAPS_SCOPE).token
        return {"Authorization": f"Bearer {token}", "x-ms-client-id": self.client_id}

    def geocode(self, address: str, iso2: str) -> GeocodeMatch | None:
        params: dict[str, Any] = {"api-version": AZURE_MAPS_API_VERSION, "addressLine": address, "top": 1}
        if iso2:
            params["countryRegion"] = iso2
        response = self.session.get(
            f"{self.endpoint}/geocode", params=params, headers=self._headers(), timeout=self.timeout
        )
        response.raise_for_status()
        features = (response.json() or {}).get("features") or []
        return azure_match(features[0]) if features else None


def azure_match(feature: dict[str, Any]) -> GeocodeMatch | None:
    """Read one Azure Maps feature: an exact address point is rooftop, a street or block is street.

    An interpolated house number is placed along its street, so it counts as street. A match the
    service had to broaden (UpHierarchy), one of several candidates (Ambiguous), or Low confidence
    is not used.
    """
    properties = feature.get("properties") or {}
    points = properties.get("geocodePoints") or []
    point = next((p for p in points if "Display" in (p.get("usageTypes") or [])), points[0] if points else {})
    coordinates = ((point or {}).get("geometry") or feature.get("geometry") or {}).get("coordinates") or []
    if len(coordinates) < 2:
        return None
    kind = normalize_scalar(properties.get("type"))
    method = normalize_scalar((point or {}).get("calculationMethod"))
    confidence = normalize_scalar(properties.get("confidence"))
    codes = [normalize_scalar(code) for code in properties.get("matchCodes") or []]
    described = f"{kind or '?'}, {method or 'no method'}, {confidence or 'no confidence'}, {'/'.join(codes) or 'no match code'}"
    precision = ""
    if confidence != "Low" and "UpHierarchy" not in codes and "Ambiguous" not in codes:
        if kind == "Address" and method in {"Rooftop", "Parcel"}:
            precision = ROOFTOP
        elif kind in {"Address", "RoadBlock", "RoadIntersection"}:
            precision = STREET
    return GeocodeMatch(float(coordinates[1]), float(coordinates[0]), precision, described)


NOMINATIM_URL = "https://nominatim.openstreetmap.org"
# Nominatim's usage policy asks for a User-Agent naming the application. It comes from
# configuration, never from whoever is running the search.
DEFAULT_NOMINATIM_USER_AGENT = "waste-ai-search (RMI)"
# The public instance allows at most one request a second.
NOMINATIM_MIN_INTERVAL_SECONDS = 1.0


class NominatimGeocoder:
    """OpenStreetMap's Nominatim: the public instance or a configured one, one request a second."""

    name = "nominatim"

    def __init__(
        self,
        url: str = NOMINATIM_URL,
        user_agent: str = DEFAULT_NOMINATIM_USER_AGENT,
        session: Any = None,
        min_interval: float = NOMINATIM_MIN_INTERVAL_SECONDS,
        clock: Any = time.monotonic,
        sleep: Any = time.sleep,
        timeout: float = 15.0,
    ) -> None:
        self.url = url.rstrip("/")
        self.user_agent = user_agent or DEFAULT_NOMINATIM_USER_AGENT
        self.session = _session(session)
        self.min_interval = min_interval
        self.clock = clock
        self.sleep = sleep
        self.timeout = timeout
        self._lock = threading.Lock()
        self._last: float | None = None

    @classmethod
    def from_env(cls, session: Any = None) -> "NominatimGeocoder":
        return cls(
            url=_env("NOMINATIM_URL") or NOMINATIM_URL,
            user_agent=_env("NOMINATIM_USER_AGENT") or DEFAULT_NOMINATIM_USER_AGENT,
            session=session,
        )

    def _wait(self) -> None:
        with self._lock:
            if self._last is not None:
                delay = self._last + self.min_interval - self.clock()
                if delay > 0:
                    self.sleep(delay)
            self._last = self.clock()

    # A timed-out or refused (429) request is tried again after these pauses, in seconds. The public
    # instance does both now and then; unretried, one stopped a 47-site batch 4 practice run while
    # it looked up our other sites' towns, before anything was searched (16 November 2026). So is a
    # server error (5xx), and OpenStreetMap's 629, an HTML page its CDN sends a client it finds too
    # busy, which requests doesn't count as an error: read as JSON, one stopped batch 5's town fill
    # after 414 places (7 December 2026), when the practice search's address lookups overlapped it.
    RETRY_PAUSES = (5.0, 20.0, 60.0)

    def _get(self, path: str, params: dict[str, Any]) -> Any:
        """GET a Nominatim endpoint at one request a second and return its JSON, retrying a
        timeout, a dropped connection, a 429, a 5xx or 629, or an answer that isn't JSON
        (RETRY_PAUSES). Any other failure is raised at once."""
        import requests

        for pause in (*self.RETRY_PAUSES, None):
            self._wait()
            try:
                response = self.session.get(
                    f"{self.url}/{path}", params=params, headers={"User-Agent": self.user_agent}, timeout=self.timeout
                )
                status = getattr(response, "status_code", 200)
                if (status == 429 or status >= 500) and pause is not None:
                    self.sleep(pause)
                    continue
                if status >= 400:
                    # Not raise_for_status, which leaves out 600 and over, the 629 among them: a
                    # refusal must never be read as an answer, whatever its body.
                    raise requests.HTTPError(f"{status} from Nominatim {path}", response=response)
                return response.json()
            except (requests.Timeout, requests.ConnectionError, ValueError):
                # requests' JSONDecodeError is a ValueError.
                if pause is None:
                    raise
                self.sleep(pause)
        raise AssertionError("unreachable")

    def geocode(self, address: str, iso2: str) -> GeocodeMatch | None:
        params: dict[str, Any] = {"q": address, "format": "jsonv2", "addressdetails": 1, "limit": 1}
        if iso2:
            params["countrycodes"] = iso2.lower()
        results = self._get("search", params) or []
        return nominatim_match(results[0]) if results else None

    def reverse(self, latitude: float, longitude: float) -> dict[str, str]:
        """The municipality and state a point is in (nominatim_place), or {} where it finds none."""
        params = {"lat": latitude, "lon": longitude, "format": "jsonv2", "zoom": 10, "addressdetails": 1}
        return nominatim_place((self._get("reverse", params) or {}).get("address") or {})

    def state(self, text: str, iso2: str) -> str:
        """A state, province or region's name as Nominatim writes it, from any way of writing it:
        "N.L.", "Nuevo Leon" and "Nuevo León" are all "Nuevo León". "" where it finds none."""
        params: dict[str, Any] = {"q": text, "format": "jsonv2", "limit": 1, "featureType": "state"}
        if iso2:
            params["countrycodes"] = iso2.lower()
        results = self._get("search", params) or []
        return normalize_scalar(results[0].get("name")) if results else ""


def nominatim_place(address: dict[str, Any]) -> dict[str, str]:
    """Nominatim's address parts as our place fields. The municipality is the smallest of its
    local-government names: a city, town or village, else Nominatim's `municipality`, else `county`.
    Mexico's municipios come back as `county`. Nominatim's `municipality` is often the level above
    the town: an Italian union of communes ("Unione Terre di Pianura" for Baricella), a Polish gmina
    ("gmina Świecie" for Sulnówko). Read first, it put that name in batch 5's prompts and flagged
    pages naming the town as in another municipality (7 December 2026). The state is `state`, or a
    country's other first-level name."""
    municipality = next(
        (normalize_scalar(address.get(key)) for key in ("city", "town", "village", "municipality", "county") if address.get(key)),
        "",
    )
    admin1 = next(
        (normalize_scalar(address.get(key)) for key in ("state", "province", "region") if address.get(key)), ""
    )
    if not municipality and not admin1:
        return {}
    return {"municipality": municipality, "admin1": admin1, "admin2": normalize_scalar(address.get("state_district"))}


def nominatim_match(result: dict[str, Any]) -> GeocodeMatch | None:
    """Read one Nominatim result: an address point or building is rooftop, a road is street, and the
    state it is in.

    A house number Nominatim interpolated along its street comes back as place=house too, but on
    the interpolation line, a way, so it counts as street, as Azure Maps' interpolated addresses
    do. A major road is not used (MAJOR_ROAD). Anything else - a town, a postcode, or a mapped
    feature such as a landfill that happens to carry the address - is not used: the last would be
    OpenStreetMap's own point for the site.
    """
    lat, lon = _float(result.get("lat")), _float(result.get("lon"))
    if lat is None or lon is None:
        return None
    category = normalize_scalar(result.get("category") or result.get("class"))
    kind = normalize_scalar(result.get("type"))
    on_way = normalize_scalar(result.get("osm_type")).lower() in {"way", "w"}
    described = (
        f"{category or '?'}={kind or '?'}"
        + (f" on {normalize_scalar(result.get('osm_type')).lower()}" if result.get("osm_type") else "")
        + f", rank {normalize_scalar(result.get('place_rank')) or '?'}"
    )
    precision = ""
    if category == "building":
        precision = ROOFTOP
    elif category == "place" and kind in {"house", "building"}:
        precision = STREET if on_way else ROOFTOP
    elif category == "highway":
        precision = MAJOR_ROAD if kind.removesuffix("_link") in MAJOR_ROADS else STREET
    # The state it is in, from the address details asked for with it, at no extra request.
    state = nominatim_place(result.get("address") or {}).get("admin1", "")
    return GeocodeMatch(lat, lon, precision, described, state)


def _env(name: str) -> str:
    return (os.environ.get(name) or "").strip()


def _load_env() -> None:
    try:
        from dotenv import load_dotenv  # type: ignore

        load_dotenv()
    except ImportError:
        pass


GEOCODERS = {"azure-maps": AzureMapsGeocoder, "nominatim": NominatimGeocoder}


def make_geocoder(name: str = "") -> Geocoder | None:
    """The configured geocoder: `name`, else WASTE_AI_SEARCH_GEOCODER. None when neither names one."""
    _load_env()
    choice = (name or _env("WASTE_AI_SEARCH_GEOCODER")).strip().lower()
    if choice in {"", "none"}:
        return None
    if choice not in GEOCODERS:
        raise ValueError(f"Unknown geocoder {choice!r}: use one of {', '.join(sorted(GEOCODERS))}, or none.")
    return GEOCODERS[choice].from_env()


# ISO 3166-1 alpha-3 to alpha-2, which both geocoders take to keep an address in its country.
_ISO_PAIRS = """
AFG AF ALA AX ALB AL DZA DZ ASM AS AND AD AGO AO AIA AI ATA AQ ATG AG ARG AR ARM AM ABW AW AUS AU
AUT AT AZE AZ BHS BS BHR BH BGD BD BRB BB BLR BY BEL BE BLZ BZ BEN BJ BMU BM BTN BT BOL BO BES BQ
BIH BA BWA BW BVT BV BRA BR IOT IO BRN BN BGR BG BFA BF BDI BI CPV CV KHM KH CMR CM CAN CA CYM KY
CAF CF TCD TD CHL CL CHN CN CXR CX CCK CC COL CO COM KM COG CG COD CD COK CK CRI CR CIV CI HRV HR
CUB CU CUW CW CYP CY CZE CZ DNK DK DJI DJ DMA DM DOM DO ECU EC EGY EG SLV SV GNQ GQ ERI ER EST EE
SWZ SZ ETH ET FLK FK FRO FO FJI FJ FIN FI FRA FR GUF GF PYF PF ATF TF GAB GA GMB GM GEO GE DEU DE
GHA GH GIB GI GRC GR GRL GL GRD GD GLP GP GUM GU GTM GT GGY GG GIN GN GNB GW GUY GY HTI HT HMD HM
VAT VA HND HN HKG HK HUN HU ISL IS IND IN IDN ID IRN IR IRQ IQ IRL IE IMN IM ISR IL ITA IT JAM JM
JPN JP JEY JE JOR JO KAZ KZ KEN KE KIR KI PRK KP KOR KR KWT KW KGZ KG LAO LA LVA LV LBN LB LSO LS
LBR LR LBY LY LIE LI LTU LT LUX LU MAC MO MDG MG MWI MW MYS MY MDV MV MLI ML MLT MT MHL MH MTQ MQ
MRT MR MUS MU MYT YT MEX MX FSM FM MDA MD MCO MC MNG MN MNE ME MSR MS MAR MA MOZ MZ MMR MM NAM NA
NRU NR NPL NP NLD NL NCL NC NZL NZ NIC NI NER NE NGA NG NIU NU NFK NF MKD MK MNP MP NOR NO OMN OM
PAK PK PLW PW PSE PS PAN PA PNG PG PRY PY PER PE PHL PH PCN PN POL PL PRT PT PRI PR QAT QA REU RE
ROU RO RUS RU RWA RW BLM BL SHN SH KNA KN LCA LC MAF MF SPM PM VCT VC WSM WS SMR SM STP ST SAU SA
SEN SN SRB RS SYC SC SLE SL SGP SG SXM SX SVK SK SVN SI SLB SB SOM SO ZAF ZA SGS GS SSD SS ESP ES
LKA LK SDN SD SUR SR SJM SJ SWE SE CHE CH SYR SY TWN TW TJK TJ TZA TZ THA TH TLS TL TGO TG TKL TK
TON TO TTO TT TUN TN TUR TR TKM TM TCA TC TUV TV UGA UG UKR UA ARE AE GBR GB USA US UMI UM URY UY
UZB UZ VUT VU VEN VE VNM VN VGB VG VIR VI WLF WF ESH EH YEM YE ZMB ZM ZWE ZW XKX XK
""".split()
ISO3_TO_ISO2 = dict(zip(_ISO_PAIRS[::2], _ISO_PAIRS[1::2]))


def iso2(iso3: Any) -> str:
    return ISO3_TO_ISO2.get(normalize_scalar(iso3).upper(), "")


def _plain(text: Any) -> str:
    """Words only, in one case, with "&" read as "and"."""
    return re.sub(r"[\W_]+", " ", normalize_scalar(text).casefold().replace("&", " and ")).strip()


def _bare(text: Any) -> str:
    """Words only, in one case, without accents: "Nuevo León" is "nuevo leon"."""
    return "".join(c for c in unicodedata.normalize("NFKD", _plain(text)) if not unicodedata.combining(c))


def _leading_name(name: str) -> re.Pattern:
    """A name at the start of an address, in any case and punctuation, "&" or "and", ending where
    a separator or a number follows: "Hart" never leads "Hartland Avenue 1", nor "Eastview" leads
    "Eastview Road 18499"."""
    words = re.sub(r"[\W_]+", " ", name.lower().replace("&", " and ")).split()
    pattern = r"[\W_]*".join(r"(?:and|&)" if word == "and" else re.escape(word) for word in words)
    return re.compile(rf"[\W_]*{pattern}(?=\s*(?:[,;:|(\-–—]|$)|\s+\d)", re.IGNORECASE)


def without_po_box(text: str) -> tuple[str, bool]:
    """The address with any PO box taken out, and whether there was one."""
    rest, count = PO_BOX.subn(",", text)
    if not count:
        return text, False
    return re.sub(r"\s*,[\s,;]*", ", ", rest).strip(" ,;:-–—"), True


def address_to_send(text: str, names: list[str]) -> str:
    """The address text a geocoder may see: never a facility name, and never one leading it.

    "Brady Road Landfill, 1777 Brady Road, Winnipeg" is sent as "1777 Brady Road, Winnipeg". Text
    that is only a name gives nothing to send. `names` are the source's names for the facility and
    our own, since an address the agent filled with our site's name is just as much a name.
    """
    address = normalize_scalar(text)
    for name in sorted({normalize_scalar(n) for n in names if _plain(n)}, key=len, reverse=True):
        if _plain(address) == _plain(name):
            return ""
        leading = _leading_name(name).match(address)
        if leading:
            rest = address[leading.end():].lstrip(" ,;:-–—|(")
            if rest:
                address = rest
    return address


# Sources write an address as part of a sentence, and a geocoder finds nothing in it: "765 33rd
# Street East in Brandon, Manitoba", "Reynolds Bach Drive, accessed from Eastern Hutt Road in
# Silverstream". When the words as written place nothing, the address is sent again without them.
#
# A Canadian legal land description names a quarter section, which no geocoder reads: "on NW 1/4
# 17-10-18 WPM", "on NW1/4 Sec. 17, Twp. 10, and Rge. 18 W.", "SW-02-17-26-W2M".
_LEGAL_LAND_DESCRIPTION = re.compile(
    r"(?:\b(?:on|at|in)\s+(?:the\s+)?)?"
    r"\b(?-i:[NS][EW])\s*(?:1/4|quarter)?(?:\s+of)?\s*[-,]?\s*"
    r"(?:sec(?:tion)?\.?\s*)?\d{1,2}\s*[-,]\s*(?:(?:twp|township)\.?\s*)?\d{1,3}\s*[-,]\s*"
    r"(?:and\s+)?(?:(?:rge|range)\.?\s*)?\d{1,2}"
    r"(?:\s*[-,]?\s*(?:W\.?\s*P\.?\s*M\.?|E\.?\s*P\.?\s*M\.?|W\s*\d\s*M|[WE]\.?)(?!\w))?",
    re.IGNORECASE,
)
# Words joining a street to its place: "in the southeast part of Guelph", "in Brandon", "at 3000
# Victoria Avenue East".
_JOINING_WORDS = (
    re.compile(
        r"\s+in\s+(?:the\s+)?(?:[\w-]+\s+){0,3}?(?:part|area|section|corner|end|outskirts|vicinity)\s+of\s+",
        re.IGNORECASE,
    ),
    re.compile(r"\s+(?:in|at)\s+", re.IGNORECASE),
)
# A part that gives directions rather than an address: "approximately 21 kilometers from downtown",
# "accessed from Eastern Hutt Road", "off Highway 11", "the end of Sand Dam Road".
_DIRECTIONS = re.compile(
    r"^(?:approx(?:imately|\.)?|about|around|roughly|some|accessed|access|entrance|entered|off|via|near|"
    r"adjacent|next\s+to|behind|opposite|beside|located|situated|"
    r"(?:the\s+)?(?:end|corner|junction|intersection|top|bottom)\s+of|"
    r"\d+(?:\.\d+)?\s*(?:km|kilomet(?:re|er)s?|mi(?:les?)?|m|metres|meters)\b)",
    re.IGNORECASE,
)
# A part naming only a lot or unit, which a geocoder takes for a street: "Lots 1 & 2".
_LOT = re.compile(r"^(?:lots?|units?|suites?|parcels?|plots?|blocks?)\s+\S", re.IGNORECASE)
# "City of Thunder Bay" is Thunder Bay to a geocoder.
_LOCAL_GOVERNMENT = re.compile(r"^(?:city|town|village|township|municipality|borough)\s+of\s+", re.IGNORECASE)


def with_place(text: str, municipality: str, state: str) -> str:
    """An address with the town and the state the source puts the facility in, each added where the
    text doesn't already name it, accents and case aside: "colonia El Zarco" is sent as "colonia El
    Zarco, Yautepec, Morelos". Sent bare, it was matched to a street of that name 66 km away, in
    another state. A place is named by a part that is it, or that a later part holds: the first part
    is the street or place itself, which is often named after a state, as Calle Morelos is. "" stays
    "".
    """
    parts = [_bare(part) for part in re.split(r"[,;]", text) if _bare(part)]
    placed = text
    for place in (municipality, state):
        bare = _bare(place)
        named = any(part == bare or (index and f" {bare} " in f" {part} ") for index, part in enumerate(parts))
        if text and bare and not named:
            placed = f"{placed}, {place}"
            parts.append(bare)
    return placed


def _one_part(text: str) -> bool:
    """Whether an address is a single part, with no town or state after a comma."""
    return len([part for part in re.split(r"[,;]", text) if part.strip()]) < 2


def plainer_address(text: str, names: list[str]) -> str:
    """The address without the words around it that keep a geocoder from finding it, or "" when
    there are none, or taking them out leaves no street with its place.

    "3610 Victoria Avenue East on NW 1/4 17-10-18 WPM in Brandon, Manitoba" is sent again as
    "3610 Victoria Avenue East, Brandon, Manitoba". A street left without its place ("3610 Victoria
    Avenue East") is not sent: a geocoder could find a street of that name in another town.
    `names` are the facility's, as for address_to_send.
    """
    original = normalize_scalar(text)
    address = original.replace("⁄", "/").replace("¼", "1/4")
    address = re.sub(r"\([^)]*\)", " ", address)
    address = _LEGAL_LAND_DESCRIPTION.sub(" ", address)
    for words in _JOINING_WORDS:
        address = words.sub(", ", address)
    parts: list[str] = []
    for part in re.split(r"[,;]", address):
        part = _LOCAL_GOVERNMENT.sub("", part.strip(" .:-–—"))
        if not part or _DIRECTIONS.match(part) or (_LOT.match(part) and not STREET_OR_NUMBER.search(part)):
            continue
        if parts and part.casefold() == parts[-1].casefold():
            continue
        parts.append(part)
    plainer = address_to_send(", ".join(parts), names)
    has_place = len([part for part in plainer.split(",") if part.strip()]) >= 2
    if plainer == original or not has_place or not STREET_OR_NUMBER.search(plainer):
        return ""
    return plainer


# --- the cache ---------------------------------------------------------------------------------
def cache_key(text: str, iso3: Any) -> str:
    """Located text is keyed by itself and its country, never by site, so one answer serves all."""
    return f"{normalize_scalar(iso3).upper()}|{normalize_scalar(text)}"


def load_locations(path: Path) -> dict[str, dict[str, Any]]:
    """A run's source_locations.json. Missing or unreadable means nothing located, never an error."""
    if not path.exists():
        return {}
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError:
        return {}
    return payload if isinstance(payload, dict) else {}


def save_locations(path: Path, entries: dict[str, dict[str, Any]]) -> None:
    """Write under a hidden temporary name, then rename: a hard stop never leaves half a file, which
    would read as nothing located and send every address again."""
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f".{path.name}.tmp")
    try:
        temporary.write_text(json.dumps(dict(sorted(entries.items())), indent=2, ensure_ascii=False), encoding="utf-8")
        os.replace(temporary, path)
    except BaseException:
        temporary.unlink(missing_ok=True)
        raise


def _record(cache: dict[str, dict[str, Any]], text: str, iso3: Any, located: Located, match: str = "") -> None:
    """Keep one answer in the cache. An unchanged one keeps its date, so the file only changes
    when an answer does."""
    key = cache_key(text, iso3)
    entry = {
        "text": text,
        "country": normalize_scalar(iso3).upper(),
        "latitude": located.latitude,
        "longitude": located.longitude,
        "basis": located.basis,
        "reason": located.reason,
        "geocoder": located.geocoder,
        "match": match,
    }
    if located.state:
        # Where the geocoder put it, so a match in another state than the source's isn't used.
        entry["state"] = located.state
    earlier = cache.get(key) or {}
    same = all(earlier.get(field) == value for field, value in entry.items())
    entry["located_at"] = earlier.get("located_at") if same and earlier.get("located_at") else date.today().isoformat()
    cache[key] = entry


def _from_entry(entry: dict[str, Any]) -> Located:
    return Located(
        _float(entry.get("latitude")) if entry.get("latitude") is not None else None,
        _float(entry.get("longitude")) if entry.get("longitude") is not None else None,
        normalize_scalar(entry.get("basis")) or NONE,
        normalize_scalar(entry.get("reason")),
        normalize_scalar(entry.get("geocoder")),
        state=normalize_scalar(entry.get("state")),
    )


class GeocoderError(RuntimeError):
    """A geocoder could not answer; the address is tried again next time."""


def geocode_address(
    address: str,
    iso3: Any,
    cache: dict[str, dict[str, Any]] | None,
    geocoder: Geocoder | None,
    live: bool,
) -> Located:
    """Where an address is, from the cache first. Only a live locate step asks the geocoder.

    An answer is cached whatever it is, so an address is never sent twice. One cached before a
    geocoder was configured is asked again once there is one. A failed request is not cached.
    """
    key = cache_key(address, iso3)
    entry = (cache or {}).get(key)
    if entry is not None and not (live and geocoder is not None and entry.get("reason") == NO_GEOCODER):
        return _from_entry(entry)
    if not live:
        return Located(reason=NOT_LOCATED)
    if geocoder is None:
        located, match = Located(reason=NO_GEOCODER), ""
    else:
        try:
            found = geocoder.geocode(address, iso2(iso3))
        except Exception as exc:  # noqa: BLE001 - one bad lookup must not end the locate step
            raise GeocoderError(f"{geocoder.name}: {type(exc).__name__}: {exc}") from exc
        if found is None:
            located, match = Located(reason="the geocoder found no match", geocoder=geocoder.name), ""
        elif found.precision in (ROOFTOP, STREET):
            located = Located(found.latitude, found.longitude, found.precision, "", geocoder.name, state=found.state)
            match = found.match
        else:
            reason = MAJOR_ROAD_REASON if found.precision == MAJOR_ROAD else "geocoded only coarser than a street, so not used"
            located = Located(found.latitude, found.longitude, NONE, reason, geocoder.name, state=found.state)
            match = found.match
    if cache is not None:
        _record(cache, address, iso3, located, match)
    return located


# --- states ------------------------------------------------------------------------------------
# A state written any way ("N.L.", "Edo. Méx.", "CDMX") as the geocoder names it, by country, so
# where a source puts the facility can be compared with where our site is (found_values.py).
STATE_NAMES_FILE = "state_names.json"


def canonical_state(
    text: Any, iso3: Any, cache: dict[str, dict[str, Any]] | None, geocoder: Any, live: bool
) -> str:
    """A state's name as the geocoder writes it, from the cache first; only a live locate step asks
    a geocoder that can look states up (Nominatim). "" where none is known."""
    written = normalize_scalar(text)
    if not written:
        return ""
    key = cache_key(written, iso3)
    entry = (cache or {}).get(key)
    if entry is not None:
        return normalize_scalar(entry.get("name"))
    if not live or geocoder is None or not hasattr(geocoder, "state"):
        return ""
    try:
        name = geocoder.state(written, iso2(iso3))
    except Exception as exc:  # noqa: BLE001 - one bad lookup must not end the locate step
        raise GeocoderError(f"{geocoder.name}: {type(exc).__name__}: {exc}") from exc
    if cache is not None:
        cache[key] = {
            "text": written, "country": normalize_scalar(iso3).upper(), "name": name,
            "geocoder": geocoder.name, "located_at": date.today().isoformat(),
        }
    return name


def same_state(ours: str, theirs: str) -> bool:
    """Whether two states' names, as canonical_state gives them, are one state, accents aside: a
    seed's own state may be written without them."""
    return _bare(ours) == _bare(theirs)


def _in_state(located: Located, state: str) -> Located:
    """A geocoded address the geocoder put in another state than the source's is a namesake there,
    and isn't used. Only where both states are known: an answer kept before the geocoder's state was
    has none."""
    if located.basis in MATCHING_BASES and located.state and state and not same_state(located.state, state):
        return Located(
            reason=f"the geocoder put it in {located.state}, not {state} as the source says, so not used",
            geocoder=located.geocoder,
        )
    return located


# --- one source --------------------------------------------------------------------------------
def _host_is(url: Any, sites: tuple[str, ...]) -> bool:
    try:
        host = (urlsplit(normalize_scalar(url)).hostname or "").rstrip(".")
    except ValueError:
        return False
    return any(host == site or host.endswith("." + site) for site in sites)


def _copied(located: Located, site: dict[str, Any], source: dict[str, Any]) -> bool:
    """Whether stated coordinates are the prompt's: its rounded point, or for a response from before
    the rounding, our own point to within COPIED_WITHIN_METRES."""
    point = located.point
    if point is None:
        return False
    rounded = prompt_point(site)
    if rounded is not None and all(abs(a - b) < 1e-9 for a, b in zip(point, rounded)):
        return True
    ours = seed_point(site)
    return is_converted(source) and ours is not None and haversine_km(*ours, *point) * 1000 <= COPIED_WITHIN_METRES


# Text the agent labelled a street address that is really a facility's name: no civic number, and
# a part ending in a word for a waste site ("Mapleward Road Landfill", "Highway 16 Transfer
# Station", or "Mapleward Road Landfill, Thunder Bay, ON", as sources usually write it). A geocoder
# would find it by name in OpenStreetMap, or place it on the road it names.
_CIVIC_NUMBER = re.compile(r"(?:^|[,;])\s*\d+[A-Za-z]?(?:-\d+)?\s+[^\W\d_]")
_ENDS_IN_FACILITY_WORD = re.compile(
    r"(?:\b(?:landfills?|dump|dumpsite|tip|eco-?centre)|"
    r"\b(?:waste|refuse|resource|recovery|recycling|disposal|management|transfer|landfill|dump|nuisance)\s+"
    r"(?:facility|centre|center|site|depot|park|grounds?|station))\W*$",
    re.IGNORECASE,
)


def names_a_facility(text: str) -> bool:
    """Whether address text is a facility's name: no civic number, and a waste-site word ending one
    of its comma-separated parts."""
    text = normalize_scalar(text)
    parts = re.split(r"[,;]", text)
    return any(_ENDS_IN_FACILITY_WORD.search(part) for part in parts) and not _CIVIC_NUMBER.search(text)


def _parts(text: str) -> list[str]:
    """The parts of a stated field: usually one, several where an older response gave several of a
    kind (payload.split_stated_location)."""
    parts = [part.strip() for part in text.split(PART_SEPARATOR)]
    return [part for part in parts if part and part.lower() not in NO_LOCATION_TEXT]


def locate_source(
    source: dict[str, Any],
    site: dict[str, Any],
    cache: dict[str, dict[str, Any]] | None = None,
    geocoder: Geocoder | None = None,
    live: bool = False,
    states: dict[str, dict[str, Any]] | None = None,
) -> Located:
    """Where one source puts the facility, after the guards. `site` is the site searched.

    The source's stated coordinates or grid reference are read here, and so is an address that is
    nothing but coordinates: the agent does not always fill the right field. Any other address is
    looked up in `cache`, and only a `live` call (the locate step) asks `geocoder` for one that
    isn't there, and records every part it reads in `cache`.

    An address goes with the town and state the source puts the facility in (with_place), the state
    named as `states`, the run's state_names.json, names it. The locate step and arbitration both
    pass it, so both look up the same text. A match the geocoder put in another state isn't used.
    """
    if not states_location(source):
        return Located(reason="no location stated")
    iso3 = normalize_scalar(site.get("country_iso3")).upper()
    municipality = _stated(source, "stated_municipality")
    known_state = canonical_state(_stated(source, "stated_state"), iso3, states, None, live=False)
    state = known_state or _stated(source, "stated_state")
    # Every name the facility goes by, the source's and ours: none of them is ever geocoded.
    names = [
        source.get("facility_name_in_source"),
        source.get("facility_name_english"),
        *(
            value.get("value") for value in source.get("values") or []
            if isinstance(value, dict) and normalize_scalar(value.get("attribute_name")) == "found_facility_name"
        ),
        site.get("site_name"),
        site.get("original_site_name"),
    ]

    point: Located | None = None
    address: Located | None = None

    def take_point(part: str, found: Located) -> None:
        nonlocal point
        if live and cache is not None:
            _record(cache, part, iso3, found)
        if point is None or (point.point is None and found.point is not None):
            point = found

    ours = seed_point(site)
    for part in _parts(stated_coordinates(source)):
        take_point(part, parse_point(part, iso3, near=ours) or Located(reason="could not read the stated coordinates"))
    for part in _parts(stated_address(source)):
        written_as_point = parse_point(part, iso3, strict=True, near=ours)
        if written_as_point is not None:
            take_point(part, written_as_point)
            continue
        if address is not None and address.point is not None:
            continue
        # A PO box is taken out, and what is left is sent if it still has a street or a number.
        rest, boxed = without_po_box(part)
        sent = address_to_send(rest, names)
        # A name taken off the front can leave only its town ("Mapleward Road Landfill, Thunder
        # Bay, ON" sends "Thunder Bay, ON"), which places the town, not the site.
        only_its_town = sent != normalize_scalar(rest) and not STREET_OR_NUMBER.search(sent)
        if boxed and not STREET_OR_NUMBER.search(rest):
            tried = Located(reason="a PO box is not where the site is")
        elif not sent or only_its_town or names_a_facility(sent):
            tried = Located(reason="the stated location is the facility's name, which is never geocoded")
        else:
            placed = with_place(sent, municipality, state)
            # Text with a kilometre marker or a distance is never sent, nor one with no town or
            # state, but its plainer form, with the directions taken out, may be: "4 Sand Dam Road,
            # North Bay".
            if ALONG_A_ROAD.search(placed):
                tried = Located(reason=ALONG_A_ROAD_REASON)
                if live and cache is not None:
                    _record(cache, placed, iso3, tried)
            elif _one_part(placed):
                tried = Located(reason=NO_PLACE_REASON)
            else:
                tried = _in_state(geocode_address(placed, iso3, cache, geocoder, live), known_state)
            plainer = with_place(plainer_address(placed, names), municipality, state) if tried.basis not in MATCHING_BASES else ""
            if plainer and not ALONG_A_ROAD.search(plainer):
                retried = _in_state(geocode_address(plainer, iso3, cache, geocoder, live), known_state)
                if retried.basis in MATCHING_BASES:
                    tried = retried
        # A later address takes over from one that placed nothing, such as a mailing address.
        if address is None or (address.point is None and tried.point is not None):
            address = tried

    if point is not None and point.point is not None:
        if point.basis in {COORDINATES, GRID_REFERENCE, HINT} and _host_is(source.get("url"), POSTCODE_CENTROID_SITES):
            point = Located(reason="wastebook.co.uk's coordinates are postcode centroids")
        elif point.basis in {COORDINATES, HINT} and _copied(point, site, source):
            point = Located(reason="copied from the prompt")
    located_address = address is not None and address.basis in MATCHING_BASES
    if point is not None and point.point is not None:
        if located_address:
            # The coordinates win, unless the address puts the site somewhere else entirely. A hint
            # may be off by up to its own coarseness as well.
            km = haversine_km(*point.point, *address.point)
            allowed = DOUBTFUL_ADDRESS_KM + (point.uncertainty_km if point.basis == HINT else 0.0)
            if km > allowed:
                return Located(
                    reason=f"doubtful: its address lands {km:.1f} km from its coordinates",
                    geocoder=address.geocoder,
                    doubtful_points=(
                        (*point.point, point.uncertainty_km if point.basis == HINT else 0.0),
                        (*address.point, 0.0),
                    ),
                )
            if point.basis == HINT:
                # Coarse coordinates say less than an address that agrees with them.
                return address
        return point
    if address is not None and (address.point is not None or point is None):
        return address
    if point is not None:
        return point
    return Located(reason="no location stated")


def describe_bases(located: list[Located]) -> str:
    """Counts by basis, most useful first: "coordinates 3, street 1, hint 2, none 4", or "0"."""
    return count_bases([item.basis for item in located])


def count_bases(bases: list[str]) -> str:
    counts = {basis: sum(1 for item in bases if item == basis) for basis in BASES}
    parts = [f"{basis} {count:,}" for basis, count in counts.items() if count]
    return ", ".join(parts) if parts else "0"


def describe_geocoders(entries: dict[str, dict[str, Any]], located: bool) -> str:
    """Which geocoder answered a run's addresses, for Run_Config. `located` says the locate step
    wrote source_locations.json at all."""
    names = sorted({normalize_scalar(entry.get("geocoder")) for entry in entries.values()} - {""})
    if names:
        return ", ".join(names)
    if any(entry.get("reason") == NO_GEOCODER for entry in entries.values()):
        return "none configured"
    return "none needed (no address stated)" if located else "locate step not run"
