from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass
from typing import Any

from .schema import FRACTION_TARGET_ATTRIBUTES, normalize_scalar


MASS_TARGET_ATTRIBUTES = {
    "annual_incoming_waste_metric_tonnes": "rate",
    "waste_in_place_metric_tonnes": "mass",
    # GCCS quantities are annual totals scoped by the record's `year`, so a daily or monthly
    # source rate annualizes the same way an incoming-waste rate does.
    "gccs_ch4_flared_metric_tonnes": "rate",
    "gccs_ch4_generated_metric_tonnes": "rate",
    "gccs_ch4_collected_metric_tonnes": "rate",
    "gccs_ch4_flow_to_project_metric_tonnes": "rate",
}

# Methane quantities may be reported as a gas volume, which only converts because we know the gas.
CH4_MASS_ATTRIBUTES = {
    "gccs_ch4_flared_metric_tonnes",
    "gccs_ch4_generated_metric_tonnes",
    "gccs_ch4_collected_metric_tonnes",
    "gccs_ch4_flow_to_project_metric_tonnes",
}

# waste_depth still converts to metres here. The spec derives its category FROM a numeric
# measurement, so the metre value remains the evidence; schema.bucket_waste_depth bins it.
LENGTH_TARGET_ATTRIBUTES = {"waste_depth"}

AREA_TARGET_ATTRIBUTES = {"area_square_meters"}

# A unit has to carry a letter or a unit symbol; bare digits and punctuation are not a unit.
# Any letter: a unit in Cyrillic ("га", "тыс. т") is a unit too. Read as none, it was taken for the
# attribute's canonical unit, so 12 га (hectares) loaded as 12 square metres.
UNIT_WORD_PATTERN = re.compile(r"[^\W\d_]|[%°]")

CO2_PATTERN = re.compile(r"co\s?2|co₂|carbon dioxide")

# Degrees, then minutes, then optional seconds: 51°30'26"N, 0° 7' 39" W, 51°30.4'N.
DMS_PATTERN = re.compile(
    r"([-+]?\d+(?:\.\d+)?)\s*°\s*(\d+(?:\.\d+)?)\s*['′’]\s*(?:(\d+(?:\.\d+)?)\s*(?:\"|″|”|''))?"
)

# Spec: methane density 0.0192 kg/ft3 (0.679 kg/m3) at roughly 15 C and 1 atm.
CH4_KG_PER_CUBIC_FOOT = 0.0192
CH4_KG_PER_CUBIC_METRE = 0.679

# The spec stores latitude and longitude as separate numeric columns (Q23).
SINGLE_COORDINATE_ATTRIBUTES = {
    "found_latitude": (-90.0, 90.0),
    "found_longitude": (-180.0, 180.0),
}

DISTANCE_TARGET_ATTRIBUTES = {
    "distance_to_original_coordinates_km",
}

CANONICAL_UNITS = {
    "annual_incoming_waste_metric_tonnes": "metric tonnes/year",
    "waste_in_place_metric_tonnes": "metric tonnes",
    "found_latitude": "decimal degrees",
    "found_longitude": "decimal degrees",
    "waste_depth": "meters",
    "area_square_meters": "square meters",
    "gccs_ch4_flared_metric_tonnes": "metric tonnes CH4",
    "gccs_ch4_generated_metric_tonnes": "metric tonnes CH4",
    "gccs_ch4_collected_metric_tonnes": "metric tonnes CH4",
    "gccs_ch4_flow_to_project_metric_tonnes": "metric tonnes CH4",
    "gccs_collection_efficiency": "fraction",
    "flare_efficiency": "fraction",
    "distance_to_original_coordinates_km": "km",
}


@dataclass(frozen=True)
class ConversionResult:
    value: str
    unit: str
    original_value: str
    original_unit: str
    note: str = ""
    warning: str = ""


def convert_attribute_value(attribute_name: str, value: Any, unit: Any) -> ConversionResult:
    original_value = normalize_scalar(value)
    original_unit = normalize_scalar(unit)
    if attribute_name in SINGLE_COORDINATE_ATTRIBUTES:
        return convert_single_coordinate_value(attribute_name, original_value, original_unit)

    if attribute_name in DISTANCE_TARGET_ATTRIBUTES:
        return convert_distance_value(attribute_name, original_value, original_unit)

    if attribute_name in LENGTH_TARGET_ATTRIBUTES:
        return convert_length_value(attribute_name, original_value, original_unit)

    if attribute_name in AREA_TARGET_ATTRIBUTES:
        return convert_area_value(attribute_name, original_value, original_unit)

    if attribute_name in FRACTION_TARGET_ATTRIBUTES:
        return convert_fraction_value(attribute_name, original_value, original_unit)

    if attribute_name not in MASS_TARGET_ATTRIBUTES or not original_value:
        return ConversionResult(
            value=original_value,
            unit=original_unit,
            original_value=original_value,
            original_unit=original_unit,
        )

    parsed_numbers, multiplier = parse_numbers(original_value, original_unit)
    if not parsed_numbers:
        return ConversionResult(
            value=original_value,
            unit=original_unit,
            original_value=original_value,
            original_unit=original_unit,
            warning=f"Could not parse numeric value {original_value!r} for unit conversion.",
        )

    combined_unit = detect_unit_text(original_value, original_unit)
    if CO2_PATTERN.search(combined_unit):
        # A CO2-equivalent figure is neither waste nor methane mass; for methane it is ~25-28x
        # too high. Canada's GHGRP reports landfill methane this way.
        return ConversionResult(
            value=original_value,
            unit=original_unit,
            original_value=original_value,
            original_unit=original_unit,
            warning=f"{attribute_name}: {combined_unit!r} is a CO2 or CO2-equivalent quantity; not converted.",
        )
    if attribute_name in CH4_MASS_ATTRIBUTES:
        volume_result = convert_ch4_volume(attribute_name, original_value, original_unit, combined_unit)
        if volume_result is not None:
            return volume_result
    mass_factor, mass_note, mass_warning = mass_to_metric_tonnes_factor(combined_unit)
    if mass_factor is None:
        return ConversionResult(
            value=original_value,
            unit=original_unit,
            original_value=original_value,
            original_unit=original_unit,
            warning=mass_warning or f"Unsupported unit {combined_unit!r} for unit conversion.",
        )

    expected_kind = MASS_TARGET_ATTRIBUTES[attribute_name]
    time_factor, time_note, time_warning = annualization_factor(combined_unit, expected_kind)
    if time_factor is None:
        return ConversionResult(
            value=original_value,
            unit=original_unit,
            original_value=original_value,
            original_unit=original_unit,
            warning=time_warning,
        )

    converted_values = [number * multiplier * mass_factor * time_factor for number in parsed_numbers]
    canonical_unit = CANONICAL_UNITS[attribute_name]
    notes = [note for note in [mass_note, time_note] if note]
    if multiplier != 1:
        notes.insert(0, f"Applied value multiplier {format_number(multiplier)} from reported magnitude wording.")
    return ConversionResult(
        value=format_converted_values(converted_values),
        unit=canonical_unit,
        original_value=original_value,
        original_unit=original_unit,
        note=" ".join(notes),
    )


def convert_single_coordinate_value(attribute_name: str, original_value: str, original_unit: str) -> ConversionResult:
    """Convert one latitude or longitude to decimal degrees, range-checked per the spec."""
    if not original_value:
        return ConversionResult(
            value=original_value,
            unit=original_unit,
            original_value=original_value,
            original_unit=original_unit,
        )

    parsed = parse_coordinate(original_value)
    if parsed is None:
        return ConversionResult(
            value=original_value,
            unit=original_unit,
            original_value=original_value,
            original_unit=original_unit,
            warning=f"Could not parse coordinate {original_value!r} for {attribute_name}.",
        )

    low, high = SINGLE_COORDINATE_ATTRIBUTES[attribute_name]
    if parsed < low or parsed > high:
        return ConversionResult(
            value=original_value,
            unit=original_unit,
            original_value=original_value,
            original_unit=original_unit,
            warning=f"{attribute_name} value {parsed!r} is outside valid range {low} to {high}.",
        )

    return ConversionResult(
        value=format_coordinate(parsed),
        unit=CANONICAL_UNITS[attribute_name],
        original_value=original_value,
        original_unit=original_unit,
    )


def convert_distance_value(attribute_name: str, original_value: str, original_unit: str) -> ConversionResult:
    if not original_value:
        return ConversionResult(
            value=original_value,
            unit=original_unit,
            original_value=original_value,
            original_unit=original_unit,
        )

    parsed_numbers, multiplier = parse_numbers(original_value, original_unit)
    if not parsed_numbers:
        return ConversionResult(
            value=original_value,
            unit=original_unit,
            original_value=original_value,
            original_unit=original_unit,
            warning=f"Could not parse numeric value {original_value!r} for distance conversion.",
        )

    combined_unit = detect_unit_text(original_value, original_unit)
    distance_factor, distance_note, distance_warning = distance_to_km_factor(combined_unit)
    if distance_factor is None:
        return ConversionResult(
            value=original_value,
            unit=original_unit,
            original_value=original_value,
            original_unit=original_unit,
            warning=distance_warning,
        )

    converted_values = [number * multiplier * distance_factor for number in parsed_numbers]
    notes = [distance_note] if distance_note else []
    if multiplier != 1:
        notes.insert(0, f"Applied value multiplier {format_number(multiplier)} from reported magnitude wording.")
    return ConversionResult(
        value=format_converted_values(converted_values),
        unit=CANONICAL_UNITS[attribute_name],
        original_value=original_value,
        original_unit=original_unit,
        note=" ".join(notes),
    )


def convert_area_value(attribute_name: str, original_value: str, original_unit: str) -> ConversionResult:
    """Footprint area to square metres.

    Spec: m2 = sq ft x 0.092903, m2 = acres x 4046.856. Hectares and km2 are not in the spec's
    table but are how most non-US sources report a landfill footprint, so they are handled too.
    """
    if not original_value:
        return ConversionResult(original_value, original_unit, original_value, original_unit)

    numbers, multiplier = parse_numbers(original_value, original_unit)
    if not numbers:
        return ConversionResult(
            original_value, original_unit, original_value, original_unit,
            warning=f"Could not parse numeric value {original_value!r} for {attribute_name}.",
        )

    text = detect_unit_text(original_value, original_unit)
    if re.search(r"(mi2|mi\^2|mi²|square miles?|sq\.?\s*mi(?:les?)?\b)", text):
        # Checked before square metres, whose "sq m" pattern would otherwise match "sq mi".
        factor, note = 2_589_988.110336, "Converted from square miles to square meters."
    elif re.search(r"\b(ha|hectares?)\b", text):
        factor, note = 10_000.0, "Converted from hectares to square meters."
    elif re.search(r"\b(daa|decares?)\b", text):
        # Turkey's dönüm.
        factor, note = 1_000.0, "Converted from decares (dönüm) to square meters."
    elif re.search(r"\bmu\b", text):
        # China's mu (亩), a fifteenth of a hectare (batch 5).
        factor, note = 10_000.0 / 15, "Converted from mu (亩) to square meters."
    elif re.search(r"(km2|km\^2|km²|square kilomet(?:er|re)s?|sq\.?\s*km)", text):
        factor, note = 1_000_000.0, "Converted from square kilometers to square meters."
    elif re.search(r"\bacres?\b", text):
        factor, note = 4046.856, "Converted from acres to square meters."
    elif re.search(r"(ft2|ft\^2|ft²|square f(?:ee|oo)t|sq\.?\s*(?:f(?:ee|oo)t|ft)\b)", text):
        factor, note = 0.092903, "Converted from square feet to square meters."
    elif re.search(r"(m2|m\^2|m²|square met(?:er|re)s?|sq\.?\s*m)", text) or not text:
        factor = 1.0
        note = "" if text else "No source unit provided; interpreted as square meters."
    else:
        return ConversionResult(
            original_value, original_unit, original_value, original_unit,
            warning=f"Unsupported area unit {text!r} for {attribute_name}.",
        )

    values = [number * multiplier * factor for number in numbers]
    return ConversionResult(
        value=format_converted_values(values),
        unit=CANONICAL_UNITS[attribute_name],
        original_value=original_value,
        original_unit=original_unit,
        note=note,
    )


def convert_length_value(attribute_name: str, original_value: str, original_unit: str) -> ConversionResult:
    """Waste depth to meters. Spec: meters = feet x 0.3048."""
    if not original_value:
        return ConversionResult(original_value, original_unit, original_value, original_unit)

    numbers, multiplier = parse_numbers(original_value, original_unit)
    if not numbers:
        return ConversionResult(
            original_value, original_unit, original_value, original_unit,
            warning=f"Could not parse numeric value {original_value!r} for {attribute_name}.",
        )

    text = detect_unit_text(original_value, original_unit)
    if re.search(r"\b(ft|foot|feet)\b", text):
        factor, note = 0.3048, "Converted from feet to meters."
    elif re.search(r"\b(m|meter|meters|metre|metres)\b", text) or not text:
        factor = 1.0
        note = "" if text else "No source unit provided; interpreted as meters."
    elif re.search(r"\b(yd|yard|yards)\b", text):
        factor, note = 0.9144, "Converted from yards to meters."
    else:
        return ConversionResult(
            original_value, original_unit, original_value, original_unit,
            warning=f"Unsupported length unit {text!r} for {attribute_name}.",
        )

    values = [number * multiplier * factor for number in numbers]
    return ConversionResult(
        value=format_converted_values(values),
        unit=CANONICAL_UNITS[attribute_name],
        original_value=original_value,
        original_unit=original_unit,
        note=note,
    )


def convert_fraction_value(attribute_name: str, original_value: str, original_unit: str) -> ConversionResult:
    """Collection efficiency and similar must land in 0-1, never as a percentage."""
    if not original_value:
        return ConversionResult(original_value, original_unit, original_value, original_unit)

    numbers, _multiplier = parse_numbers(original_value)
    if not numbers:
        return ConversionResult(
            original_value, original_unit, original_value, original_unit,
            warning=f"Could not parse numeric value {original_value!r} for {attribute_name}.",
        )

    if len(numbers) > 1:
        # A range is not one value; taking its lower end would promote a number no source gave.
        return ConversionResult(
            original_value, original_unit, original_value, original_unit,
            warning=f"{attribute_name} value {original_value!r} is a range, not a single value.",
        )

    value = numbers[0]
    text = detect_unit_text(original_value, original_unit)
    note = ""
    if "%" in original_value or "%" in original_unit or re.search(r"\bpercent\b", text):
        value /= 100.0
        note = "Converted from percent to a 0-1 fraction."
    elif value > 1.0:
        value /= 100.0
        note = f"Value {numbers[0]:g} exceeds 1; interpreted as a percentage and divided by 100."

    if value < 0.0 or value > 1.0:
        return ConversionResult(
            original_value, original_unit, original_value, original_unit,
            warning=f"{attribute_name} value {value!r} is outside the required 0-1 range.",
        )

    return ConversionResult(
        value=format_number(value),
        unit=CANONICAL_UNITS[attribute_name],
        original_value=original_value,
        original_unit=original_unit,
        note=note,
    )


def convert_ch4_volume(
    attribute_name: str,
    original_value: str,
    original_unit: str,
    unit_text: str,
) -> ConversionResult | None:
    """Convert a reported methane *volume* to mass, or refuse when the gas is not pure methane.

    Returns None when the unit is not a volume, so the caller falls through to the mass path.

    A landfill-gas volume cannot be converted without the methane fraction, which the spec's
    MMCFD formula takes as an input. Rather than assume a fraction, this refuses and says why.
    """
    is_cubic_feet = bool(re.search(r"(cubic\s*f(?:ee|oo)?t|ft3|ft\^3|ft³|scf|mmcf|mcf)", unit_text))
    is_cubic_metres = bool(re.search(r"(cubic\s*met(?:er|re)s?|m3|m\^3|m³|nm3)", unit_text))
    if not (is_cubic_feet or is_cubic_metres):
        return None

    mentions_methane = bool(re.search(r"(ch4|ch₄|methane)", unit_text)) or bool(
        re.search(r"(ch4|ch₄|methane)", original_value.lower())
    )
    mentions_landfill_gas = bool(re.search(r"(landfill gas|lfg|biogas|raw gas)", unit_text))
    if mentions_landfill_gas and not mentions_methane:
        return ConversionResult(
            original_value, original_unit, original_value, original_unit,
            warning=(
                f"{attribute_name}: {unit_text!r} is a landfill-gas volume, not methane. "
                "Converting needs the methane fraction, which the source did not give."
            ),
        )

    numbers, multiplier = parse_numbers(original_value, original_unit)
    if not numbers:
        return ConversionResult(
            original_value, original_unit, original_value, original_unit,
            warning=f"Could not parse numeric value {original_value!r} for {attribute_name}.",
        )

    notes: list[str] = []
    scale = 1.0
    if re.search(r"\bmmcf", unit_text):
        scale = 1_000_000.0
        notes.append("Interpreted MMCF as million cubic feet.")
    elif re.search(r"\bmcf\b", unit_text):
        scale = 1_000.0
        notes.append("Interpreted MCF as thousand cubic feet.")

    if is_cubic_feet:
        kg_per_unit = CH4_KG_PER_CUBIC_FOOT
        notes.append(f"Converted cubic feet CH4 to mass at {CH4_KG_PER_CUBIC_FOOT} kg/ft3.")
    else:
        kg_per_unit = CH4_KG_PER_CUBIC_METRE
        notes.append(f"Converted cubic metres CH4 to mass at {CH4_KG_PER_CUBIC_METRE} kg/m3.")

    time_factor, time_note, time_warning = annualization_factor(unit_text, "rate")
    if time_factor is None:
        return ConversionResult(
            original_value, original_unit, original_value, original_unit, warning=time_warning
        )
    if time_note:
        notes.append(time_note)

    values = [number * multiplier * scale * kg_per_unit / 1000.0 * time_factor for number in numbers]
    return ConversionResult(
        value=format_converted_values(values),
        unit=CANONICAL_UNITS[attribute_name],
        original_value=original_value,
        original_unit=original_unit,
        note=" ".join(notes),
    )


def parse_coordinate(value: str) -> float | None:
    text = value.lower().replace(",", "")
    dms = DMS_PATTERN.search(text)
    if dms:
        # 51°30'26"N is 51.5072, not 51: the minutes and seconds are part of the coordinate.
        degrees, minutes, seconds = (float(part) if part else 0.0 for part in dms.groups())
        if minutes >= 60 or seconds >= 60:
            return None
        number = abs(degrees) + minutes / 60 + seconds / 3600
        if text.lstrip().startswith("-"):
            number = -number
    else:
        match = re.search(r"[-+]?\d*\.?\d+(?:e[-+]?\d+)?", text)
        if not match:
            return None
        number = float(match.group(0))
    hemisphere = re.search(r"\b(n|north|s|south|e|east|w|west)\b", text)
    if hemisphere and hemisphere.group(1) in {"s", "south", "w", "west"}:
        number = -abs(number)
    return number


def parse_numbers(value: str, unit: str = "") -> tuple[list[float], float]:
    """The numbers in a value, and the magnitude its wording implies.

    The magnitude may sit in the unit instead - "1.2" with "million tonnes" - since the prompt
    asks for digits in value and the source's unit in unit. Only whole words are read from the
    unit: an abbreviation there is a unit in its own right ("mm" is millimetres).
    """
    text = _without_thousands_groups(_plain(value.lower()))
    # A comma followed by one or two digits is a decimal comma ("1,4 millones"), since a thousands
    # group always has three; any other comma groups thousands ("1,235,000") and is dropped.
    text = re.sub(r"(?<=\d),(?=\d{1,2}(?!\d))", ".", text).replace(",", "")
    # A hyphen BETWEEN two digits is a range separator, not a sign: sources write "3-8 metres"
    # far more often than they write a negative quantity. Left as-is, "3-8" parses to [3, -8],
    # which then reads as a negative measurement and the whole value is discarded. A leading
    # "-5" has no digit before the hyphen and is untouched, so genuine negatives still parse.
    text = re.sub(r"(?<=\d)\s*-\s*(?=\d)", " to ", text)
    matches = re.findall(r"[-+]?\d*\.?\d+(?:e[-+]?\d+)?", text)
    multiplier = 1.0
    if re.search(r"\b(billion|bn)\b", text):
        multiplier = 1_000_000_000.0
    elif re.search(r"\b(million|mn|mm)\b", text):
        multiplier = 1_000_000.0
    elif re.search(r"\b(thousand|k)\b", text):
        multiplier = 1_000.0
    else:
        unit_text = _plain(_spelled_out(unit).lower())
        for words, scale in _MAGNITUDES:
            if re.search(words, text) or re.search(words, unit_text):
                multiplier = scale
                break
    return [float(match) for match in matches], multiplier


def _without_thousands_groups(text: str) -> str:
    """Thousands groups that can only be thousands, joined: "1 400 000" (Russian, French), and
    "1.400.000" or "1.234,5" (German, Turkish). They read as several numbers, so 120 000 t became
    "120 to 0". A lone "45.000" is left alone: it may be a decimal, and the prompt asks for plain
    digits."""
    text = re.sub(r"(?<=\d)[ \u00a0\u202f\u2009](?=\d{3}(?!\d))", "", text)
    text = re.sub(
        r"\b\d{1,3}(?:\.\d{3}){2,}(?!\d)|\b\d{1,3}(?:\.\d{3})+(?=,\d)",
        lambda match: match.group(0).replace(".", ""),
        text,
    )
    return text


def _plain(text: str) -> str:
    """Text with its accents taken off: "millón" reads as "millon"."""
    decomposed = unicodedata.normalize("NFKD", text)
    # Recomposed: NFKD splits a Korean syllable (톤, 만) into letters that aren't accents (batch 6).
    return unicodedata.normalize("NFC", "".join(c for c in decomposed if not unicodedata.combining(c)))


# A magnitude written out as a word, in English or the languages _FOREIGN_UNITS reads, whole words
# only and with accents off. In the 1 November retest Terra gave 7482's waste in place as "1.4" with
# unit "millones de toneladas", and it loaded as 1.4 t. Spanish "mil millones" and the French,
# Italian and German words for a thousand million are 10^9, so they come before the millions, and
# the millions before the thousands. Spanish "billón" is 10^12, too rare in these sources to read.
# Chinese writes figures in ten-thousands (万) and hundred-millions (亿), with no space before its
# unit ("120万吨"), so those two are matched without word boundaries.
_MAGNITUDES = [
    (r"\bbillions?\b|\bmil millones\b|\bmilliards?\b|\bmiliard[oi]\b|\bmilliarden?\b"
     # Batch 4: German Mrd., Russian млрд and миллиард, Turkish milyar.
     r"|\bmrd\b|\bмлрд\b|\bмиллиард\w*|\bmilyar\b"
     # Batch 5: Polish and Italian mld., Polish miliard(y), Indonesian miliar.
     r"|\bmld\b|\bmiliard(?:y|ow)?\b|\bmiliar\b"
     # Batch 6: Romanian, Czech and Slovak miliard(e/y), Ukrainian мільярд, Bulgarian милиард,
     # Nordic and Dutch miljard/milliard, Finnish miljardi, South Slavic and Lithuanian milijard,
     # Greek δισεκατομμύρια, Arabic مليار, Persian میلیارد.
     r"|\bmiliard\w*|\bмільярд\w*|\bмилиард\w*|\bmiljard\w*|\bmilliard\w*|\bmilijard\w*"
     r"|\bδισ(?:εκατομμυρι\w*|\.)|مليار|میلیارد", 1_000_000_000.0),
    # Chinese 亿, and Japanese and Taiwanese 億; Korean 억 after a number or opening the unit.
    (r"亿|億|(?:(?<=[\d.])|^)\s*억", 100_000_000.0),
    # India's crore and lakh (batch 2): "2 crore", "1.5 lakh tonnes" read as 2 and 1.5.
    (r"\bcrores?\b|करोड", 10_000_000.0),
    (r"\bmillions?\b|\bmillon(?:es)?\b|\bmilh(?:ao|oes)\b|\bmilion[ei]\b|\bmillionen\b"
     r"|\bmio\b|\bмлн\b|\bмиллион\w*|\bmilyon\b"
     # Batch 5: Polish and Italian mln, Polish milion(y), Indonesian juta.
     r"|\bmln\b|\bmilion(?:y|ow)?\b|\bjuta\b"
     # Batch 6: Romanian milioane, Czech milionů, Ukrainian мільйон, Bulgarian and Serbian милион,
     # Swedish miljon(er), Estonian miljon, Finnish miljoona(a) and milj., Dutch miljoen, Danish
     # and Norwegian million(er), Hungarian millió, South Slavic and Lithuanian milijun/milijon,
     # Greek εκατομμύρια and εκατ. (not εκατό, a hundred), Arabic مليون and ملايين, Persian میلیون.
     # Czech and Slovak write a million "mil." with its dot; Spanish and Portuguese "mil", a
     # thousand, have none.
     r"|\bmilion\w*|\bmilioan\w*|\bмільйон\w*|\bмилион\w*|\bmiljon\w*|\bmiljoon\w*|\bmilj\b"
     r"|\bmiljoen\w*|\bmillion\w*|\bmillio\b|\bmilijun\w*|\bmilijon\w*|\bεκατομμυρι\w*|\bεκατ\."
     r"|مليون|ملايين|میلیون|\bmil\.", 1_000_000.0),
    (r"\blakhs?\b|\blacs?\b|लाख", 100_000.0),
    # Chinese 万, its traditional 萬 (Taiwan), and Korean 만 after a number or opening the unit.
    (r"万|萬|(?:(?<=[\d.])|^)\s*만", 10_000.0),
    # Not Spanish "miles" (thousands), which is the English unit too; "5 mil" is how a figure is written.
    (r"\bthousands?\b|\bmil\b|\bmilliers?\b|\bmille\b|\bmila\b|\btausend\b"
     r"|\btsd\b|\bтыс\w*|\bbin\b"
     # Batch 5: Polish tys. and tysiąc, tysięcy; Indonesian ribu.
     r"|\btys\w*|\bribu\b"
     # Batch 6: Romanian mii, Ukrainian тис., Bulgarian хил. and хиляди, Serbian хиљада and
     # hiljada, Macedonian илјади, Czech, Slovak and Slovenian tis. and tisíc, Croatian tisuća,
     # Hungarian ezer, Finnish and Estonian tuhat(ta), Nordic tusen and tusind, Dutch duizend,
     # Lithuanian and Latvian tūkst., Greek χιλιάδες and χιλ. (not χιλιόμετρα), Arabic ألف and
     # آلاف, Persian هزار; Japanese 千 and Korean 천 after a number.
     r"|\bmii\b|\bтис\w*|\bхил\w*|\bхиљ\w*|\bhiljad\w*|\bилј\w*|\btis\w*|\btisuc\w*|\bezer\b"
     r"|\btuhat\w*|\btusen\b|\btusind\w*|\bduizend\w*|\btukst\w*|\bχιλ(?!ιομ)\w*"
     r"|\bالف\b|\bالاف\b|هزار|(?:(?<=[\d.])|^)\s*千|(?:(?<=[\d.])|^)\s*천", 1_000.0),
]


def detect_unit_text(value: str, unit: str) -> str:
    """The unit to convert from: the unit field, else any unit wording inside the value.

    A value with no unit at all must come back empty, not as its own digits. Otherwise "487065"
    is read as the unit name, every converter reports "unsupported unit", and - because a failed
    conversion now blocks promotion - a perfectly good value is dropped to leads.
    """
    text = normalize_unit_text(unit) if unit else normalize_unit_text(value)
    return text if UNIT_WORD_PATTERN.search(text) else ""


# Units as sources in other languages write them, put into English so the patterns here read them.
# In the Mexico tests "toneladas", "metros cuadrados" and "Hectáreas" were dropped as unsupported
# units (30 October 2026). Spanish, Portuguese, French, Italian and German, for batches 3 to 5; read
# with accents taken off. Order matters: square and cubic metres before metres. Batch 5 adds Catalan
# (tones, metres quadrats, hectàrees), Italian shorthand (tonn., metri quadri, mq for square metres
# and mc, or Nmc at normal conditions, for cubic), Polish (tona and its forms, metrów kwadratowych, hektarów; Mg is read in
# normalize_unit_text), Indonesian (meter persegi, meter kubik) and Chinese (吨, 平方米, 公顷, 亩).
_FOREIGN_UNITS = [
    (r"\b(?:toneladas?|tonnellat[ae]|tonnen|tones|tonn|ton(?:a|y|ach|ami|e))(?:\s+metricas?)?\b", "tonnes"),
    # Spanish "tn", short for toneladas: "tn/año", which the agent passed on as "tn/year" (batch 5
    # practice run, 7 December 2026, site 23551).
    (r"\btns?\b", "tonnes"),
    # German "Megagramm", the Mg written out (batch 4, 16 November: Bremen's intake in "Megagramm/year").
    (r"\bmegagramm\w*", "tonnes"),
    (r"\b(?:kilogramos?|quilogramas?|kilogrammes?|kilogramm[ei]?|kilogram(?:y|ow|ach))\b", "kg"),
    (r"\b(?:kilometros?|quilometros?|kilometres?|chilometri)\s+(?:cuadrados?|quadrados?|carres?|quadrati|quadri"
     r"|quadrats?)\b|\bquadratkilometer\b|\bkilometr(?:y|ow|a)?\s+kwadratow\w*|\bkilometer\s+persegi\b", "square kilometers"),
    (r"\b(?:metros?|metres?|metri)\s+(?:cuadrados?|quadrados?|carres?|quadrati|quadri|quadrats?|patrat\w*)\b|\bquadratmeter\b"
     r"|\bmetr(?:y|ow|a)?\s+kwadratow\w*|\bmeter\s+persegi\b|\bmq\b", "square meters"),
    (r"\b(?:metros?|metres?|metri)\s+(?:cubicos?|cubes?|cubi|cubics?)\b|\bkubikmeter\b"
     r"|\bmetr(?:y|ow|a)?\s+szescienn\w*|\bmeter\s+kubik\b|\bn?mc\b", "cubic meters"),
    (r"\b(?:hectare(?:as?|es)|ettar[io]|hektar(?:en|e|y|ow|ach|ami)?)\b", "hectares"),
    # Chinese, which has no spaces between words, so matched without word boundaries and spaced out.
    # 万 and 亿 (ten thousand, a hundred million) are magnitudes (_MAGNITUDES); 亩, the mu, is a
    # fifteenth of a hectare.
    (r"平方公里|平方千米", " square kilometers "),
    (r"平方米", " square meters "),
    (r"立方米", " cubic meters "),
    (r"公顷", " hectares "),
    (r"亩", " mu "),
    (r"公吨|吨", " tonnes "),
    (r"千克|公斤", " kg "),
    # Batch 4, Turkish: metrekare, kilometrekare, metreküp, and the dönüm (a decare, 1,000 m2).
    (r"\bkilometrekare\b", "square kilometers"),
    (r"\bmetrekare\b", "square meters"),
    (r"\bmetrekup\b", "cubic meters"),
    (r"\b(?:donum|dekar)\b", "decares"),
    # Russian, read with й as и and ё as е, as _plain leaves them.
    (r"\bквадратн\w*\s+километр\w*|\bкв\.?\s*км\b|\bкм(?:2|²)", "square kilometers"),
    (r"\bквадратн\w*\s+метр\w*|\bкв\.?\s*м\b|\bм(?:2|²)", "square meters"),
    (r"\bкубическ\w*\s+метр\w*|\bкубометр\w*|\bкуб\.?\s*м\b|\bм(?:3|³)", "cubic meters"),
    (r"\bгектар\w*|\bга\b", "hectares"),
    # "тонnes": the model once began the word in Cyrillic and ended it in English (batch 4, site 12370).
    (r"\bтонн\w*|\bтонnes\b|(?<!\w)т(?!\w)", "tonnes"),
    (r"\bкилограмм\w*|\bкг\b", "kg"),
    (r"\bкилометр\w*|\bкм\b", "km"),
    (r"\bметр\w*|(?<!\w)м(?!\w)", "meters"),
    (r"\b(?:metros?|metri|metre)\b", "meters"),
    # German "t/a" is tonnes a year.
    (r"\bt\s*/\s*a\b", "t/year"),
    # Batch 6. Tonnes: Finnish and Estonian tonni(a), Latvian tonnas, Bulgarian, Ukrainian, Belarusian, Serbian and Macedonian
    # тон/тона/тони (Russian тонн above), Czech and Slovak tuna/tun/tuny, Hungarian tonna,
    # Lithuanian tonos/tonų, Greek τόνοι/τόνων, Malay tan, Arabic طن and أطنان, Persian تن,
    # Japanese トン, Korean 톤. A bare "ton" is left to the foreign-word check below, as Swedish,
    # Danish, Dutch and Slovenian "ton" are tonnes only beside one of their words.
    (r"\btonni\w*|\btonnas\b|\bтон\w*|\btun(?:a|y|u|ou|ach|ami)?\b|\btonna\b|\bton(?:os|u)\b|\bτον(?:οι|ων|ους|ο)\b"
     r"|\btan\b|\bطن\b|\bاطنان\b|\bتن\b", "tonnes"),
    (r"トン|톤", " tonnes "),
    # Square and cubic metres, and square kilometres: Romanian metri pătrați and mp, Finnish
    # neliömetri and kuutiometri, Dutch vierkante and kubieke meter, Czech and Slovak čtverečních,
    # štvorcových, krychlových and kubických metrů, Nordic kvadratmeter (kubikmeter above),
    # Hungarian négyzetméter and köbméter, Greek τετραγωνικά and κυβικά μέτρα (τ.μ.), South Slavic
    # četvornih, kvadratnih and kubičnih metara/metrov, Lithuanian kvadratinių and kubinių metrų,
    # Latvian kvadrātmetri and kubikmetri, Estonian ruutmeetrit and kuupmeetrit, Arabic متر مربع
    # and مكعب, Japanese 平方メートル and 立方メートル, Taiwan's 平方公尺 and 立方公尺, Korean 제곱미터,
    # 평방미터, 세제곱미터 and 입방미터. Before the bare metres below.
    (r"\bneliokilometri\w*|\bkvadratkilomet\w*|\bvierkante\s+kilometer\w*|\bkm\s*²", "square kilometers"),
    (r"\bmp\b|\bneliometri\w*|\bvierkante\s+meter\w*|\bmetr\w*\s+(?:ctverecn|stvorcov)\w*"
     r"|\b(?:ctverecn|stvorcov)\w*\s+metr\w*|\bkvadratmet\w*|\bnegyzetmeter\w*|\bτετραγωνικ\w*\s+μετρ\w*|\bτ\.?\s?μ\.?(?!\w)"
     r"|\b(?:cetvorn|kvadratn|kvadratin)\w*\s+met(?:ar|r)\w*|\bruutmeetr\w*|\bمتر\s+مربع|\bمترمربع", "square meters"),
    (r"平方メートル|平方公尺|제곱미터|평방미터|㎡", " square meters "),
    (r"\bkuutiometri\w*|\bkubieke\s+meter\w*|\b(?:krychlov|kubick|kubicn|kubin)\w*\s+met(?:ar|r)\w*"
     r"|\bkobmeter\w*|\bkubikmetr\w*|\bκυβικ\w*\s+μετρ\w*|\bkuupmeetr\w*|\bمتر\s+مكعب", "cubic meters"),
    (r"立方メートル|立方公尺|세제곱미터|입방미터|㎥", " cubic meters "),
    # Hectares: hektar in Nordic, Czech, Slovak, Hungarian, South Slavic, Baltic and Malay forms
    # (above, German and Polish ones), Finnish hehtaari, Bulgarian and Macedonian хектар, Greek
    # εκτάρια, Arabic and Persian هكتار/هکتار, Japanese ヘクタール, Korean 헥타르.
    (r"\bhektar\w*|\bhehtaari\w*|\bхектар\w*|\bεκταρι\w*|\bهكتار\w*|\bهکتار\w*", "hectares"),
    (r"ヘクタール|헥타르", " hectares "),
    # Bulgarian декар (дка) and Greek στρέμμα, a decare each: 1,000 m2.
    (r"\bдекар\w*|\bдка\b|\bστρεμμ\w*", "decares"),
    # Taiwan's traditional 噸 and 公頃 (a tonne and a hectare, simplified 吨 and 公顷 above).
    (r"公噸|噸", " tonnes "),
    (r"公頃", " hectares "),
]
# Words showing a unit is written in a language where "ton" is the metric tonne, though no unit
# word above matched: Turkish "milyon ton", German "Mio. t", Polish "tys. ton", Indonesian "ribu ton".
_FOREIGN_MARKERS = (
    r"\b(?:bin|milyon|milyar|mio|mrd|tsd|тыс\w*|млн|млрд"
    r"|tys\w*|mln|mld|milion\w*|miliard\w*|ribu|juta|miliar"
    # Batch 6: Swedish "tusen ton", Dutch "duizend ton", Slovenian "tisoč ton", and the like.
    r"|mii|тис\w*|хил\w*|tis\w*|tisuc\w*|ezer|tuhat\w*|tusen|tusind\w*|duizend\w*|tukst\w*|milj"
    r"|miljoen\w*|miljon\w*|miljoon\w*|milioan\w*|milijun\w*|milijon\w*|miljard\w*)\b"
)
# "por día", "par jour", "al giorno", "pro Tag", "/día", "diarias": a time denominator. Batch 5:
# Polish "na rok", "na dobę"; Indonesian and Catalan "per hari", "per any". Batch 6: Romanian "pe
# an", Czech "za rok", Swedish "om året", Ukrainian and Bulgarian "на рік", Greek "ανά έτος",
# Arabic "في السنة", Persian "در سال".
_PER = r"\s*(?:\b(?:por|par|pro|al|all'|в|na|per|setiap|pe|za|om|на|ανα|في|در)\s*|/\s*)"
_FOREIGN_PERIODS = [
    (_PER + r"(?:dia|jour|giorno|tag|сут\w*|день|gun|dobe|doba|dzien|hari"
     # Batch 6: Romanian zi, Finnish päivä and vrk (vuorokausi), Dutch and Nordic dag, dygn and døgn,
     # Czech and Slovak den, Ukrainian добу, Bulgarian and Serbian ден and дан, Hungarian nap,
     # Greek ημέρα, South Slavic dan, Lithuanian para and diena, Estonian päev, Arabic يوم, Persian روز.
     r"|zi|paiva\w*|vrk|vuorokau\w*|dag|dygn|døgn|den|добу|ден|дан|nap|ημερα|dan|para|diena|paev\w*"
     r"|يوم|اليوم|روز)\b|\s*\b(?:diari[ao]s?|quotidien(?:ne)?s?"
     r"|giornalier[ei]|taglich|ежедневно|в\s+сутки|gunluk|gunde|dziennie|dobowo|harian"
     r"|zilnic|dagelijks|denne|dagligen|daglig|naponta|дневно|dnevno|ημερησιως|يوميا|روزانه|sehari"
     # Finnish, Estonian and Latvian say "a day" with a case ending and no preposition: "tonnia
     # päivässä", "tonni päevas", "tonnas dienā" (Copilot on #47).
     r"|paivassa|vuorokaudessa|paevas|oopaevas|diena)\b", "/day"),
    (_PER + r"(?:semana|semaine|settimana|woche|неделю|hafta|tydzien|minggu|week|saptamana|viikko|tyden"
     r"|tyzden|vecka|uge|uke|het|εβδομαδα|tjedan|teden|тиждень|седмица|savaite)\b|\s*\b(?:semanal(?:es)?|hebdomadaires?"
     r"|settimanal[ei]|wochentlich|еженедельно|haftalık|tygodniowo|mingguan)\b", "/week"),
    (_PER + r"(?:mes|mois|mese|monat|мес\w*|ay|miesiac|bulan|maand|luna|kuukau\w*|mesic|mesiac|manad"
     r"|maned|honap|μηνα|mjesec|mesec|місяць|месец|menesi)\b|\s*\b(?:mensual(?:es)?|mensuel(?:le)?s?|mensil[ei]"
     r"|monatlich|ежемесячно|aylık|miesiecznie|bulanan)\b", "/month"),
    (_PER + r"(?:ano|an|anno|jahr|год\w*|yıl|rok|any|tahun"
     # Batch 6: Finnish vuosi and "t/v", Dutch jaar, Nordic år, Ukrainian рік, Hungarian év, Greek
     # έτος and χρόνο, South Slavic godina, Slovenian leto, Lithuanian metai, Latvian gads, Estonian
     # aasta, Arabic سنة and عام, Persian سال. (Bulgarian "год." is the Russian year, above.)
     r"|vuo\w*|v|jaar|ar|aret|рік|року|ev|ετος|χρονο|godin\w*|leto|metus|metai|gad\w*|aasta\w*"
     r"|سنة|السنة|عام|العام|سال)\b|\s*\b(?:anual(?:es)?|anuals|annuel(?:le)?s?|annu[ei]"
     r"|jahrlich|ежегодно|yıllık|yılda|rocznie|tahunan|setahun"
     r"|anual|jaarlijks|arligen|arlig|rocne|щорічно|годишн\w*|evente|ετησιως|godisnje|годишње|letno"
     r"|سنويا|سالانه|vuodessa|aastas|gada)\b", "/year"),
    (_PER + r"(?:hora|heure|ora|stunde|час|ч|saat|godz\w*|jam"
     # Batch 6: Dutch uur, Swedish timme, Danish and Norwegian time, Finnish tunti, Czech and Slovak
     # hodina, Greek ώρα, Slovenian uro, Ukrainian годину, Lithuanian valanda, Arabic ساعة.
     r"|uur|timme|time|tunti\w*|tunnissa|hod\w*|ωρα|uro|sat|годину|valand\w*|ساعة|ساعت)\b"
     # Finnish and Estonian "in an hour", with no preposition.
     r"|\s*\b(?:tunnissa|tunnis)\b", "/hour"),
    # Chinese: 吨/日 and 每天 a day, 万吨/年 and 每年 a year.
    (r"\s*(?:/|每)\s*(?:日|天)", "/day"),
    (r"\s*(?:/|每)\s*周", "/week"),
    (r"\s*(?:/|每)\s*月", "/month"),
    (r"\s*(?:/|每)\s*年", "/year"),
    # Japanese 時間 an hour; Korean 일 and 하루 a day, 주 a week, 월 a month, 년 and 연 a year, 시간 an hour.
    (r"\s*/\s*(?:時間|時)", "/hour"),
    (r"\s*/\s*(?:일|하루)", "/day"),
    (r"\s*/\s*주", "/week"),
    (r"\s*/\s*월", "/month"),
    (r"\s*/\s*(?:년|연)|\s*연간", "/year"),
    (r"\s*/\s*시간", "/hour"),
]


def _in_english(text: str) -> str:
    """A unit written in another language, in English. "ton" counts as tonnes only beside words in
    one of those languages ("ton/día"), where it means the metric tonne; an English "tons" stays
    ambiguous."""
    text = _plain(text)
    foreign = len(re.findall(_FOREIGN_MARKERS, text))
    for pattern, english in (*_FOREIGN_UNITS, *_FOREIGN_PERIODS):
        text, count = re.subn(pattern, english, text)
        foreign += count
    if foreign:
        text = re.sub(r"\btons?\b", "tonnes", text)
    return text


def normalize_unit_text(value: str) -> str:
    text = _in_english(_spelled_out(value).lower().strip())
    # Gas-flow abbreviations bundle the volume scale and the time denominator into one token, so
    # split them out or the per-day factor is silently lost. MMCFD is the spec's own example.
    text = re.sub(r"\bmmscfd\b|\bmmcfd\b", "mmcf/day", text)
    text = re.sub(r"\bmscfd\b|\bmcfd\b", "mcf/day", text)
    text = re.sub(r"\bscfd\b|\bcfd\b", "cubic feet/day", text)
    text = re.sub(r"\bscfm\b|\bcfm\b", "cubic feet/minute", text)
    text = re.sub(r"\bmmscf\b", "mmcf", text)
    text = re.sub(r"\bmetric\s+tons?\b", "metric tonnes", text)
    text = re.sub(r"\bkilograms?\b", "kg", text)
    text = re.sub(r"\bpounds?\b", "lb", text)
    text = re.sub(r"\bper\s+annum\b", "per year", text)
    text = re.sub(r"\bper\s+yr\b", "per year", text)
    text = re.sub(r"/yr\b", "/year", text)
    text = re.sub(r"/y\b", "/year", text)
    text = re.sub(r"\s+per\s+", "/", text)
    return re.sub(r"\s+", " ", text)


def _spelled_out(value: str) -> str:
    """Abbreviations whose case says what they are, spelled out before lowering.

    German reports give tonnes as Mg (megagrams), which lowercasing would make milligrams, and as
    "to" ("to/a", "to/Jahr") (batch 4 practice run, 16 November 2026). India's (batch 2): MT is a
    metric tonne there (a megatonne is "Mt", left unread), TPD tonnes a day and TPA a year, MTPA a
    million tonnes a year; kt is a kilotonne. Spelled out, the magnitude in "MTPA" and "kt" is a
    word parse_numbers reads."""
    value = re.sub(r"\bMg\b", "tonnes", value)
    value = re.sub(r"\b[Tt]o(?=\s*/)", "tonnes", value)
    value = re.sub(r"\bMTPA\b", "million tonnes/year", value)
    value = re.sub(r"\bM?TPD\b|\bMTD\b", "tonnes/day", value, flags=re.IGNORECASE)
    value = re.sub(r"\bTPA\b", "tonnes/year", value, flags=re.IGNORECASE)
    value = re.sub(r"\bTPH\b", "tonnes/hour", value, flags=re.IGNORECASE)
    value = re.sub(r"\bMTs?\b", "metric tonnes", value)
    return re.sub(r"\b[kK][tT]\b", "thousand tonnes", value)


def mass_to_metric_tonnes_factor(unit_text: str) -> tuple[float | None, str, str]:
    text = unit_text
    if not text:
        return 1.0, "No source unit provided; interpreted as already in metric tonnes.", ""
    if re.search(r"\b(short|us)\s+tons?\b", text):
        return 0.90718474, "Converted from US short tons to metric tonnes.", ""
    if re.search(r"\b(long|imperial)\s+tons?\b", text):
        return 1.0160469088, "Converted from long tons to metric tonnes.", ""
    if re.search(r"\bkg\b", text):
        return 0.001, "Converted from kg to metric tonnes.", ""
    if re.search(r"\blb\b", text):
        return 0.00045359237, "Converted from pounds to metric tonnes.", ""
    if re.search(r"\bmetric tonnes?\b|\btonnes?\b|\bt\b", text):
        return 1.0, "", ""
    if re.search(r"\btons?\b", text):
        return (
            None,
            "",
            "Ambiguous unit 'ton(s)' is not converted; source must distinguish metric tonnes, short tons, or long tons.",
        )
    return None, "", f"Unsupported mass unit {unit_text!r}."


def distance_to_km_factor(unit_text: str) -> tuple[float | None, str, str]:
    text = unit_text
    if not text:
        return 1.0, "No source unit provided; interpreted as kilometers.", ""
    if re.search(r"\b(km|kilomet(?:er|re)s?)\b", text):
        return 1.0, "", ""
    if re.search(r"\b(mi|mile|miles)\b", text):
        return 1.609344, "Converted from miles to kilometers.", ""
    if re.search(r"\b(m|meter|meters|metre|metres)\b", text):
        return 0.001, "Converted from meters to kilometers.", ""
    return None, "", f"Unsupported distance unit {unit_text!r}."


def annualization_factor(unit_text: str, expected_kind: str) -> tuple[float | None, str, str]:
    text = unit_text
    has_time_denominator = bool(
        re.search(
            r"(/day|/d\b|daily|/week|weekly|/month|monthly|/year|annual|annually|per year"
            r"|/hour|/hr\b|/h\b|hourly|/minute|/min\b)",
            text,
        )
    )

    if expected_kind == "mass":
        if has_time_denominator:
            return None, "", "Rate unit supplied for stock attribute; cannot convert to waste-in-place mass."
        return 1.0, "", ""

    if re.search(r"(/day|/d\b|daily)", text):
        return 365.0, "Annualized daily rate using 365 days/year.", ""
    if re.search(r"(/week|weekly)", text):
        return 52.0, "Annualized weekly rate using 52 weeks/year.", ""
    if re.search(r"(/month|monthly)", text):
        return 12.0, "Annualized monthly rate using 12 months/year.", ""
    if re.search(r"(/minute|/min\b)", text):
        return 525600.0, "Annualized per-minute rate using 525600 minutes/year.", ""
    # "/h" is how European sources write gas flow (Nm3/h); missing it read an hourly flow as annual.
    if re.search(r"(/hour|/hr\b|/h\b|hourly)", text):
        return 8760.0, "Annualized hourly rate using 8760 hours/year.", ""
    if re.search(r"(/year|annual|annually|per year)", text):
        return 1.0, "", ""
    return 1.0, "No time denominator provided; interpreted as an annual total.", ""


def format_number(value: float) -> str:
    if abs(value - round(value)) < 1e-9:
        return str(int(round(value)))
    return f"{value:.6f}".rstrip("0").rstrip(".")


def format_coordinate(value: float) -> str:
    return f"{value:.8f}".rstrip("0").rstrip(".")


def format_converted_values(values: list[float]) -> str:
    if len(values) == 1:
        return format_number(values[0])
    return " to ".join(format_number(value) for value in values)
