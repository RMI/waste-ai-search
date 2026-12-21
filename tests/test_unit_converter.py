from waste_ai_search.unit_converter import convert_attribute_value, parse_numbers


def test_converts_kg_per_day_to_metric_tonnes_per_year():
    result = convert_attribute_value("annual_incoming_waste_metric_tonnes", "365000", "kg/day")

    assert result.value == "133225"
    assert result.unit == "metric tonnes/year"
    assert result.original_value == "365000"
    assert result.original_unit == "kg/day"
    assert "Converted from kg" in result.note
    assert "Annualized daily rate" in result.note
    assert result.warning == ""


def test_flags_ambiguous_tons_without_silent_conversion():
    result = convert_attribute_value("waste_in_place_metric_tonnes", "1000", "tons")

    assert result.value == "1000"
    assert result.unit == "tons"
    assert "Ambiguous unit" in result.warning


def test_preserves_metric_tonnes_per_year_range_in_canonical_unit():
    result = convert_attribute_value(
        "annual_incoming_waste_metric_tonnes",
        "3,100,000 to 4,000,000",
        "metric tonnes/year",
    )

    assert result.value == "3100000 to 4000000"
    assert result.unit == "metric tonnes/year"
    assert result.warning == ""


def test_metric_tonnes_stock_unit_is_not_mangled():
    result = convert_attribute_value("waste_in_place_metric_tonnes", "1,235,000", "metric tonnes")

    assert result.value == "1235000"
    assert result.unit == "metric tonnes"
    assert result.warning == ""



def test_converts_distance_miles_to_km():
    result = convert_attribute_value("distance_to_original_coordinates_km", "31.2", "miles")

    assert result.value == "50.211533"
    assert result.unit == "km"
    assert "Converted from miles" in result.note
    assert result.warning == ""


import pytest  # noqa: E402


@pytest.mark.parametrize(
    ("attribute", "value", "unit", "expected", "canonical"),
    [
        # As the agent wrote them in the Mexico tests (30 October 2026), each dropped as unsupported.
        ("waste_in_place_metric_tonnes", "2500000", "toneladas", "2500000", "metric tonnes"),
        ("area_square_meters", "280000", "metros cuadrados", "280000", "square meters"),
        ("area_square_meters", "28", "Hectáreas", "280000", "square meters"),
        # Other ways Spanish sources write them.
        ("waste_in_place_metric_tonnes", "2500000", "toneladas métricas", "2500000", "metric tonnes"),
        ("area_square_meters", "1.5", "kilómetros cuadrados", "1500000", "square meters"),
        ("annual_incoming_waste_metric_tonnes", "1300", "toneladas por día", "474500", "metric tonnes/year"),
        ("annual_incoming_waste_metric_tonnes", "1300", "toneladas diarias", "474500", "metric tonnes/year"),
        ("annual_incoming_waste_metric_tonnes", "1300", "ton/día", "474500", "metric tonnes/year"),
        ("annual_incoming_waste_metric_tonnes", "474500", "toneladas al año", "474500", "metric tonnes/year"),
        ("annual_incoming_waste_metric_tonnes", "40000", "toneladas mensuales", "480000", "metric tonnes/year"),
        ("waste_depth", "15", "metros", "15", "meters"),
        # Batches 4 and 5: German, Italian and French.
        ("annual_incoming_waste_metric_tonnes", "120000", "Tonnen pro Jahr", "120000", "metric tonnes/year"),
        ("annual_incoming_waste_metric_tonnes", "120000", "t/a", "120000", "metric tonnes/year"),
        ("annual_incoming_waste_metric_tonnes", "120000", "tonnellate all'anno", "120000", "metric tonnes/year"),
        ("annual_incoming_waste_metric_tonnes", "300", "tonnes par jour", "109500", "metric tonnes/year"),
        ("area_square_meters", "12", "ettari", "120000", "square meters"),
        ("area_square_meters", "12", "Hektar", "120000", "square meters"),
        ("area_square_meters", "5000", "mètres carrés", "5000", "square meters"),
        ("area_square_meters", "5000", "Quadratmeter", "5000", "square meters"),
    ],
)
def test_units_written_in_other_languages_are_read(attribute, value, unit, expected, canonical):
    result = convert_attribute_value(attribute, value, unit)
    assert (result.value, result.unit, result.warning) == (expected, canonical, "")


def test_an_english_ton_stays_ambiguous_but_a_spanish_one_is_the_metric_tonne():
    """Mexican sources write "ton/día" for toneladas; an English "tons" may be short tons."""
    assert "Ambiguous unit" in convert_attribute_value("annual_incoming_waste_metric_tonnes", "1300", "tons/day").warning
    assert convert_attribute_value("annual_incoming_waste_metric_tonnes", "1300", "ton/día").value == "474500"


@pytest.mark.parametrize(
    ("attribute", "value", "unit", "expected"),
    [
        # 7482 in the 1 November retest: "1.4 millones de toneladas" loaded as 1.4 t.
        ("waste_in_place_metric_tonnes", "1.4", "millones de toneladas", "1400000"),
        ("waste_in_place_metric_tonnes", "1.4 millones", "toneladas", "1400000"),
        ("waste_in_place_metric_tonnes", "1", "millón de toneladas", "1000000"),
        ("waste_in_place_metric_tonnes", "800", "mil toneladas", "800000"),
        ("waste_in_place_metric_tonnes", "2", "mil millones de toneladas", "2000000000"),
        ("waste_in_place_metric_tonnes", "1.2", "milhões de toneladas", "1200000"),
        ("waste_in_place_metric_tonnes", "3", "Millionen Tonnen", "3000000"),
        ("area_square_meters", "1.5", "millones de metros cuadrados", "1500000"),
        # A decimal comma, as Spanish sources outside Mexico write it; a three-digit group still groups.
        ("waste_in_place_metric_tonnes", "1,4 millones", "toneladas", "1400000"),
        ("waste_in_place_metric_tonnes", "2,75", "millones de toneladas", "2750000"),
        ("waste_in_place_metric_tonnes", "1,235,000", "toneladas", "1235000"),
        ("waste_in_place_metric_tonnes", "1,235", "toneladas", "1235"),
        # Not a magnitude: millimetres and miles only start with "mil".
        ("waste_in_place_metric_tonnes", "5000", "toneladas", "5000"),
    ],
)
def test_a_magnitude_written_in_another_language_is_applied(attribute, value, unit, expected):
    assert convert_attribute_value(attribute, value, unit).value == expected


def test_millimetres_and_miles_are_not_read_as_thousands():
    assert parse_numbers("12", "milímetros") == ([12.0], 1.0)
    assert parse_numbers("3", "millas") == ([3.0], 1.0)
    assert parse_numbers("31.2", "miles") == ([31.2], 1.0)


@pytest.mark.parametrize(
    ("attribute", "value", "unit", "expected"),
    [
        # Batch 4. Thousands groups that can only be thousands: they read as several numbers, so
        # 120 000 t became "120 to 0".
        ("annual_incoming_waste_metric_tonnes", "120 000", "tonnes", "120000"),
        ("annual_incoming_waste_metric_tonnes", "1 400 000", "т", "1400000"),
        ("annual_incoming_waste_metric_tonnes", "1.400.000", "Tonnen", "1400000"),
        ("annual_incoming_waste_metric_tonnes", "1.234,5", "t", "1234.5"),
        # German
        ("waste_in_place_metric_tonnes", "1,4", "Mio. t", "1400000"),
        ("waste_in_place_metric_tonnes", "2", "Mrd. t", "2000000000"),
        ("annual_incoming_waste_metric_tonnes", "12", "Tsd. t/a", "12000"),
        # Russian
        ("annual_incoming_waste_metric_tonnes", "250", "тыс. т в год", "250000"),
        ("waste_in_place_metric_tonnes", "1,2", "млн тонн", "1200000"),
        ("annual_incoming_waste_metric_tonnes", "150", "т/сут", "54750"),
        ("annual_incoming_waste_metric_tonnes", "300", "тонн в сутки", "109500"),
        ("annual_incoming_waste_metric_tonnes", "12", "тыс. тонн в месяц", "144000"),
        ("area_square_meters", "42,2", "га", "422000"),
        ("area_square_meters", "45 000", "м²", "45000"),
        ("area_square_meters", "2,5", "кв. км", "2500000"),
        ("waste_depth", "15", "м", "15"),
        # Turkish: "ton" beside Turkish words is the metric tonne.
        ("annual_incoming_waste_metric_tonnes", "650", "ton/gün", "237250"),
        ("annual_incoming_waste_metric_tonnes", "500", "bin ton/yıl", "500000"),
        ("waste_in_place_metric_tonnes", "1,5", "milyon ton", "1500000"),
        ("area_square_meters", "440", "dönüm", "440000"),
        ("area_square_meters", "5", "metrekare", "5"),
    ],
)
def test_german_russian_and_turkish_units_are_read(attribute, value, unit, expected):
    result = convert_attribute_value(attribute, value, unit)
    assert (result.value, result.warning) == (expected, "")


@pytest.mark.parametrize(
    ("attribute", "value", "unit", "expected"),
    [
        # Batch 5, Polish: Mg is the tonne in Polish registers too; "ton" beside Polish words is metric.
        ("annual_incoming_waste_metric_tonnes", "45 000", "Mg/rok", "45000"),
        ("annual_incoming_waste_metric_tonnes", "120", "tys. Mg/rok", "120000"),
        ("annual_incoming_waste_metric_tonnes", "15", "tysięcy ton rocznie", "15000"),
        ("annual_incoming_waste_metric_tonnes", "300", "ton na dobę", "109500"),
        ("waste_in_place_metric_tonnes", "1,2", "mln ton", "1200000"),
        ("waste_in_place_metric_tonnes", "2", "miliony ton", "2000000"),
        ("waste_in_place_metric_tonnes", "850", "tony", "850"),
        ("area_square_meters", "12,5", "hektarów", "125000"),
        ("area_square_meters", "45 000", "metrów kwadratowych", "45000"),
        # Chinese: 万 is ten thousand and 亿 a hundred million; 亩, the mu, a fifteenth of a hectare.
        ("annual_incoming_waste_metric_tonnes", "1000", "吨/日", "365000"),
        ("annual_incoming_waste_metric_tonnes", "1000", "吨每天", "365000"),
        ("annual_incoming_waste_metric_tonnes", "36.5", "万吨/年", "365000"),
        ("waste_in_place_metric_tonnes", "500", "万吨", "5000000"),
        ("waste_in_place_metric_tonnes", "1.2", "亿吨", "120000000"),
        ("area_square_meters", "30", "公顷", "300000"),
        ("area_square_meters", "120", "亩", "80000"),
        ("area_square_meters", "12", "万平方米", "120000"),
        ("area_square_meters", "45000", "平方米", "45000"),
        # Indonesian
        ("annual_incoming_waste_metric_tonnes", "500", "ton/hari", "182500"),
        ("annual_incoming_waste_metric_tonnes", "500", "ton per hari", "182500"),
        ("annual_incoming_waste_metric_tonnes", "120", "ribu ton per tahun", "120000"),
        ("waste_in_place_metric_tonnes", "1,5", "juta ton", "1500000"),
        ("area_square_meters", "46", "hektar", "460000"),
        ("area_square_meters", "1200", "meter persegi", "1200"),
        # Italian shorthand and Catalan
        ("area_square_meters", "45000", "mq", "45000"),
        ("area_square_meters", "45000", "metri quadri", "45000"),
        ("waste_in_place_metric_tonnes", "2", "mln di tonnellate", "2000000"),
        ("annual_incoming_waste_metric_tonnes", "80000", "tonn./anno", "80000"),
        # Methane by volume, at 0.679 kg/m3, with Nmc as Italian permits write Nm3.
        ("gccs_ch4_collected_metric_tonnes", "1000000", "mc CH4/anno", "679"),
        ("gccs_ch4_collected_metric_tonnes", "1000000", "Nmc CH4/anno", "679"),
        ("annual_incoming_waste_metric_tonnes", "80000", "tones/any", "80000"),
        ("area_square_meters", "12", "hectàrees", "120000"),
        ("area_square_meters", "5000", "metres quadrats", "5000"),
    ],
)
def test_polish_chinese_indonesian_italian_and_catalan_units_are_read(attribute, value, unit, expected):
    result = convert_attribute_value(attribute, value, unit)
    assert (result.value, result.warning) == (expected, "")


@pytest.mark.parametrize(
    ("unit", "expected_warning"),
    [
        # English tons stay ambiguous: the new words don't make an English unit foreign.
        ("tons per year", "Ambiguous unit"),
        ("million tons", "Ambiguous unit"),
        ("tons per annum", "Ambiguous unit"),
    ],
)
def test_english_tons_stay_ambiguous_beside_the_batch_5_words(unit, expected_warning):
    assert convert_attribute_value("annual_incoming_waste_metric_tonnes", "100", unit).warning.startswith(expected_warning)


def test_a_unit_in_cyrillic_is_a_unit_not_none():
    """Read as no unit, 12 га (hectares) loaded as 12 square metres, and a volume in млн м3 as
    tonnes. An unread Cyrillic unit is refused, like any unsupported unit."""
    assert convert_attribute_value("waste_in_place_metric_tonnes", "3,5", "млн м3").warning.startswith("Unsupported mass unit")
    assert convert_attribute_value("area_square_meters", "3", "десятин").warning.startswith("Unsupported area unit")


def test_a_lone_dot_group_stays_a_decimal():
    """'45.000' may be a decimal; the prompt asks for plain digits, so it is left as written."""
    assert convert_attribute_value("area_square_meters", "26.799", "ha").value == "267990"


@pytest.mark.parametrize(
    ("value", "unit", "expected"),
    [
        # Batch 4 practice run: German reports write tonnes as Mg (megagrams) and "to".
        ("100000", "Mg/year", "100000"),
        ("100000", "Mg/a", "100000"),
        ("100000", "Megagramm/year", "100000"),
        ("100000", "тонnes/year", "100000"),
        ("5473.96", "to/year", "5473.96"),
        ("5473.96", "to/Jahr", "5473.96"),
        # Batch 5 practice run: Spanish "tn", passed on as "tn/year".
        ("120000", "tn/year", "120000"),
        ("120000", "Tn/año", "120000"),
    ],
)
def test_german_tonnes_written_mg_or_to_are_read(value, unit, expected):
    result = convert_attribute_value("annual_incoming_waste_metric_tonnes", value, unit)
    assert (result.value, result.warning) == (expected, "")


INTAKE = "annual_incoming_waste_metric_tonnes"
IN_PLACE = "waste_in_place_metric_tonnes"
AREA = "area_square_meters"


@pytest.mark.parametrize(
    ("attribute", "value", "unit", "expected"),
    [
        # Batch 2, India: lakh and crore were dropped silently ("1.5 lakh tonnes" loaded as 1.5 t),
        # and TPD, MT, MTPA and kt were refused.
        (IN_PLACE, "1.5 lakh", "tonnes", "150000"),
        (IN_PLACE, "2", "lakh tonnes", "200000"),
        (IN_PLACE, "2 crore", "tonnes", "20000000"),
        (INTAKE, "500", "TPD", "182500"),
        (INTAKE, "500", "MT/day", "182500"),
        (IN_PLACE, "500", "MT", "500"),
        (INTAKE, "3", "MTPA", "3000000"),
        (INTAKE, "12", "kT/year", "12000"),
        # Batch 6: magnitudes, which were also dropped silently.
        (IN_PLACE, "1,2", "milioane tone", "1200000"),  # Romanian
        (INTAKE, "60", "тис. т/рік", "60000"),  # Ukrainian
        (IN_PLACE, "3", "mil. tun", "3000000"),  # Czech: a million, with its dot
        (IN_PLACE, "5", "mil toneladas", "5000"),  # Spanish: a thousand, without
        (INTAKE, "5", "tisoč ton letno", "5000"),  # Slovenian
        (INTAKE, "2", "miljoner ton/år", "2000000"),  # Swedish
        (IN_PLACE, "5", "χιλ. τόνοι", "5000"),  # Greek
        (IN_PLACE, "5", "εκατ. τόνοι", "5000000"),
        (INTAKE, "12", "tūkst. t per metus", "12000"),  # Lithuanian
        (IN_PLACE, "5", "萬噸", "50000"),  # Taiwan
        (IN_PLACE, "5", "만 톤", "50000"),  # Korean
        (IN_PLACE, "3千", "トン", "3000"),  # Japanese
        # Batch 6: units and time words.
        (INTAKE, "30000", "ton/år", "30000"),  # Swedish "ton" beside a Swedish word is a tonne
        (INTAKE, "15000", "ton/jaar", "15000"),
        (INTAKE, "40000", "tonnia vuodessa", "40000"),
        (INTAKE, "40000", "t/v", "40000"),
        (INTAKE, "100000", "тона годишно", "100000"),
        (INTAKE, "10000", "tonna/év", "10000"),
        (INTAKE, "8000", "τόνοι/έτος", "8000"),
        (INTAKE, "200", "トン/日", "73000"),
        (INTAKE, "300", "톤/일", "109500"),
        (INTAKE, "450", "طن يوميا", "164250"),
        (INTAKE, "100", "tan sehari", "36500"),
        # Copilot on #47: "a day" and "an hour" with a case ending and no preposition, and Persian.
        (INTAKE, "100", "tonnia päivässä", "36500"),
        (INTAKE, "100", "tonni päevas", "36500"),
        (INTAKE, "100", "tonnas dienā", "36500"),
        (INTAKE, "100", "tonnia tunnissa", "876000"),
        (INTAKE, "100", "تن در ساعت", "876000"),
        (INTAKE, "100", "تن در روز", "36500"),
        (AREA, "15", "hehtaaria", "150000"),
        (AREA, "5", "hektara", "50000"),
        (AREA, "7", "хектара", "70000"),
        (AREA, "45", "ヘクタール", "450000"),
        (AREA, "10", "公頃", "100000"),
        (AREA, "12", "декара", "12000"),  # Bulgarian decares
        (AREA, "30", "στρέμματα", "30000"),  # Greek stremmata, decares too
        (AREA, "4000", "metri pătrați", "4000"),
        (AREA, "4000", "mp", "4000"),
        (AREA, "4000", "metrů čtverečních", "4000"),
        (AREA, "4000", "τ.μ.", "4000"),
        (AREA, "4000", "متر مربع", "4000"),
        (AREA, "4000", "平方公尺", "4000"),
    ],
)
def test_batch_2_and_6_units_and_magnitudes_are_read(attribute, value, unit, expected):
    result = convert_attribute_value(attribute, value, unit)
    assert (result.value, result.warning) == (expected, "")


def test_a_finnish_daily_rate_is_no_stock():
    assert convert_attribute_value(IN_PLACE, "100", "tonnia päivässä").warning.startswith("Rate unit supplied")


def test_greek_kilometres_are_not_read_as_thousands():
    assert convert_attribute_value(AREA, "5", "χιλιόμετρα").warning.startswith("Unsupported area unit")


def test_a_bare_nordic_ton_stays_ambiguous():
    """Swedish and Dutch "ton" is a tonne, but alone it can't be told from an English one."""
    assert "Ambiguous unit" in convert_attribute_value(INTAKE, "30000", "ton").warning
