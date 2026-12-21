from __future__ import annotations

import hashlib
import re
from collections import Counter, defaultdict
from typing import Any

from .schema import normalize_scalar


PRIORITY_ISO3 = ["NGA", "PHL"]

GENERIC_EXACT_NAMES = {
    "openstreetmap landfill",
    "domestic landfill",
    "landfill",
    "dump",
    "dumps",
    "municipal garbage dump",
    "municipal dump",
    "solid waste landfill",
    "city landfill",
    "rubbish tip",
    "landfill site",
    "dumping",
    # Batch 4 (Germany, Russia, Turkey): kinds of site written as one word, or as a word for a
    # place rather than a waste site, that the rule below can't read as generic.
    "landfillmsw",
    "biolandfill",
    "pigsty",
    "sump",
    "ruins",
    "shooting range",
    "reclamation lands",
    # Batch 5: a description in place of a name (Indonesia's "Ladang Penduduk", residents' fields).
    "resident farms",
    # Batches 2 and 6: one word for a dump, untranslated (Bulgaria's "Depo").
    "depo",
    # The 15 December 2026 seed: a word or description in place of a name. Serbian "Glavna" (main),
    # Argentina's "Predio" (a plot), Guinea's "Composte", Tunisia's "Ex-Warehouse" (مخزن سابق),
    # Kazakhstan's "Landfill-Complex" (Свалка-Комплекс), Czechia's "Technical services of the
    # city" (technické služby města), which names no city, and its bare "sandpit" (pískovna).
    "glavna", "predio", "composte", "ex-warehouse", "landfill-complex", "technical services of the city",
    "sandpit",
}

# Batches 2 and 6: machine translations that turn a word for a dump into an everyday thing, so the
# words below can't read them: Spanish "Basurero" (a dump) became "Trash can" at 3 sites and
# Ukrainian "Нелегальний смітник" "Illegal trash can"; Algeria's Arabic "مفرغة عمومية" (a public
# dump) became "General dispenser", and Belgium's French "Décharge" (a dump) "Discharge". Each is
# read as the kind of site it means.
MISTRANSLATED_PHRASES = {
    "trash can": "dump",
    "trash cans": "dump",
    "garbage can": "dump",
    "dispenser": "dump",
    "discharge": "dump",
}
# Batch 6: words that end in a word for a landfill and are a landfill too, as German, Scandinavian,
# Finnish, Hungarian and Dutch join words ("Reststoffdeponie", "Maankaatopaikka", "Hulladéklerakó").
GENERIC_SUFFIXES = (
    "deponie", "deponi", "deponija", "kaatopaikka", "lerakó", "lerako", "stortplaats", "losseplads",
    "fyllplass",
)

GENERIC_TOKENS = {
    "landfill",
    "dump",
    "dumpsite",
    "garbage",
    "waste",
    "rubbish",
    "tip",
    "trash",
    "disposal",
    # Spanish, for Mexico (batch 3), where 417 sites are named just "Basurero Municipal".
    "basurero", "basureros",
    "tiradero", "tiraderos",
    "relleno", "rellenos",
    "vertedero", "vertederos",
    "basura",
    "residuos",
    "disposicion", "disposición",
    # Batch 4. Names reach us in English, but OSM's Russian ones translate their words for a
    # landfill as "MSW" (ТБО, ТКО) and "polygon" (полигон), and the kind of non-municipal waste a
    # site holds as its whole name ("Woodworking waste", "Litter storage", "Oil pits").
    "msw", "tbo", "tko", "polygon", "poltgon", "dumping", "dumpsite", "dumps",
    "storage", "pit", "pits", "beds", "pockets", "yard", "hump", "area", "zone", "facility",
    # German and Russian spellings, for a name that reached us untranslated ("ehem. Deponie",
    # "Erdmassendeponie", "Wertstoffhof", "Бывшая свалка").
    "deponie", "mülldeponie", "muelldeponie", "erddeponie", "abfalldeponie", "bauschuttdeponie",
    "bodendeponie", "erdmassendeponie", "erdaushubdeponie", "altdeponie", "kreismülldeponie",
    "müllkippe", "muellkippe", "kippe", "schuttplatz", "wertstoffhof", "recyclinghof",
    "altlastsanierung",
    "свалка", "свалки", "полигон", "тбо", "тко",
    # Batch 5 (China, France, Italy, Poland, Spain, Indonesia). Most French names and a third of the
    # Polish and Spanish ones reach us untranslated ("Décharge", "Nieczynne wysypisko", "TPA"), so
    # their own words for a waste site, and their acronyms for one: French ISDND, ISDI, ISDD, CSDU
    # and CET (centre d'enfouissement technique), Polish PSZOK (a recycling point), Indonesian TPA,
    # TPS and TPST. Basque zabortegi and Galician vertedoiro are Spain's too. In English, a
    # translated "controlled deposit" (depósito controlado) and "sedimentary plots" (sludge beds).
    "décharge", "decharge", "décharges", "stockage", "déchets", "dechets", "enfouissement",
    "isdnd", "isdi", "isdd", "csdu", "ctsdu", "cet", "c.e.t",
    "discarica", "discariche", "rifiuti", "smaltimento",
    "abocador", "dipòsit", "diposit", "depósito", "deposito", "residus", "vertedoiro", "zabortegi",
    "zabortegia",
    "składowisko", "skladowisko", "składowiska", "wysypisko", "wysypiska", "śmietnisko", "smietnisko",
    "odpadów", "odpadow", "odpady", "śmieci", "smieci", "pszok",
    "tpa", "tps", "tpst", "sampah", "pembuangan", "pemrosesan",
    "deposit", "plots",
    # Batches 2 and 6 (every country not in another batch; about 30 languages). Most names reach us
    # translated, but Waste Atlas and E-PRTR ones often don't ("Groapă de gunoi", "Depozit de
    # deșeuri", "Depo za neopasni otpadatsi", "Décharge publique"), and translations bring their own
    # words: Romanian rampă (a landfill) becomes "ramp", and a plural "landfills". Each language's
    # words for a landfill, a dump and waste, with and without accents.
    "landfills", "dumps", "ramp", "ramps", "depo",
    # Romanian and Moldovan.
    "depozit", "depozitul", "deșeuri", "deseuri", "deşeuri", "gunoi", "groapa", "groapă", "rampa",
    "rampă", "gunoiște", "gunoiste", "gunoişte", "deponeu",
    # Bulgarian (written in Latin letters too), Serbian, Croatian, Bosnian, Montenegrin, Macedonian,
    # Slovenian.
    "otpadatsi", "otpadaci", "otpad", "otpada", "otpadom", "deponija", "deponije", "odlagalište",
    "odlagaliste", "odlagališče", "odlagalisce", "smetlište", "smetliste", "odpadkov", "odpadki",
    "сметище", "сметища", "отпадъци", "депо", "депонија", "депонии", "сметлиште", "отпад",
    # Ukrainian and Belarusian.
    "сміттєзвалище", "сміттєзвалища", "звалище", "смітник", "відходів", "тпв", "звалка",
    # Czech and Slovak.
    "skládka", "skladka", "skládky", "skladky", "odpadů", "odpadu", "odpadov", "tko",
    # Hungarian.
    "hulladéklerakó", "hulladeklerako", "lerakó", "lerako", "hulladék", "hulladek", "szeméttelep",
    "szemettelep",
    # Finnish, Swedish, Danish, Norwegian, Dutch.
    "kaatopaikka", "maankaatopaikka", "jäte", "jate", "jätteen", "jätehuolto", "jäteasema",
    "jätekeskus", "läjitys", "lajitys", "läjitysalue",
    "deponi", "soptipp", "tipp", "avfall", "avfallsanläggning", "avfallsanlaggning", "losseplads",
    "affald", "fyllplass", "avfallsplass", "stortplaats", "vuilstort", "stort", "afval",
    # Portuguese and Latin American Spanish: aterro and lixeira, lixão (a dump), and the Andean
    # botadero; desechos are waste.
    "aterro", "aterros", "lixeira", "lixão", "lixao", "botadero", "botaderos", "desechos",
    # Baltic: Lithuanian sąvartynas, Latvian izgāztuve, Estonian prügila.
    "sąvartynas", "savartynas", "sąvartyno", "atliekų", "atlieku", "izgāztuve", "izgaztuve",
    "atkritumu", "prügila", "prugila", "jäätmejaam", "jaatmejaam",
    # Greek: a dump, and the acronyms for a sanitary landfill (ΧΥΤΑ, ΧΥΤΥ) and an uncontrolled dump
    # (ΧΑΔΑ), lower-cased.
    "χωματερή", "χωματερη", "χυτα", "χυτυ", "χαδα", "απορριμμάτων",
    # Albanian (Kosovo): deponia, mbeturina. Malay: tapak pelupusan, a disposal site.
    "deponia", "mbeturina", "mbeturinave", "pelupusan",
    # The 15 December 2026 seed: Portugal's ecocentro (a recycling drop-off), Tunisia's "Bassin
    # Margine" (an olive mill's wastewater pond) and Ukraine's "Settling tanks".
    "ecocentro", "ecocentros", "bassin", "bassins", "tank", "tanks",
    # And Moldova's "Gunoieriște", Greece's ΧΥΤΑ in Latin letters ("XYTA"), and German words for a
    # recycling yard and a green-waste composting plant, one word each.
    "gunoieriște", "gunoieriste", "gunoierişte", "xyta", "xyty", "xada", "altstoffsammelzentrum",
    "altstoffsammelstelle", "kompostierungsanlage", "grünkompostierungsanlage",
}

# Words that, beside a generic word, only say what kind of site it is ("Municipal Landfill",
# "Relleno Sanitario Tipo C", "Tiradero a Cielo Abierto"), or that it has no name ("Unnamed
# open-air dump", "Tiradero sin nombre"), and the longer articles that join them. They don't make a
# name generic on their own: "Municipal" alone is still a name. Words for which site it is, such as
# a direction or a place, are left out on purpose ("North Landfill", "Central Landfill").
GENERIC_QUALIFIERS = {
    "municipal", "municpal", "intermunicipal", "regional", "city", "public", "sanitary", "controlled",
    "open", "air", "open-air", "final", "site", "solid",
    "unnamed", "unknown", "without", "name",
    "sanitario", "sanitaria", "controlado", "controlada", "cielo", "abierto", "sitio", "tipo",
    "solidos", "sólidos", "urbanos", "rsu", "sin", "nombre",
    "the", "del", "los", "las",
    # Batch 4. Words that say a site's state or what it held, never which site it is ("Former
    # landfill", "Spontaneous dump", "Excavated landfill", "Woodworking waste"). "Central", "East"
    # and the like are still left out: they say which site.
    "former", "old", "new", "closed", "inactive", "unused", "illegal", "unauthorized",
    "spontaneous", "elemental", "temporary", "currently", "incomplete", "reclaimed",
    "recultivated", "excavated", "district", "village", "household", "urban", "domestic",
    "industrial", "production", "woodworking", "deprocessing", "sawdust", "lignin", "litter",
    "livestock", "alkaline", "rubber", "goods", "oil", "drain", "wastewater", "asbestos", "lime",
    "soda", "ore", "mud", "peat", "clay", "earth", "green", "rubble", "space", "place", "sorting",
    "complex", "collection", "processing", "operating", "use", "fill", "dumping",
    "ehem", "ehemalige", "ehm", "städt", "stillgelegt", "rekultivierte",
    "бывшая", "бывший", "старая", "стихийная", "несанкционированная", "незаконная", "городская",
    "районная", "поселковая", "закрыта", "закрытая",
    # Batch 5. In English translations: what a site takes or does ("Landfill for non-hazardous
    # waste", "Selective waste collection point", "Municipal Waste Management Plant"), its state
    # ("Inoperative landfill", "Landfill No. 1 (mothballed)"), a part of it ("Landfill canopy"),
    # the joining words of three letters or more, and company forms ("Sp. z o.o.", "S.p.A."; not a
    # bare "SA", "SPA" or "Ltd", which can be initials, a town or a name's end, as in "Landfill 33
    # Ltd."). Directions stay out, Spanish and Italian "Sur" and "Sud" among them, and so does
    # "point" ("Center Point Landfill"): they say which site.
    "for", "and", "with", "from", "ex", "non", "non-hazardous", "hazardous", "inert", "inerts",
    "aggregate", "aggregates", "special", "textile", "furnace", "plywood", "sedimentary",
    "rejects", "plant", "plants", "treatment", "management", "centre", "center", "installation",
    "selective", "recycling", "recovery", "composting", "ecological", "platform",
    "integrated", "environmental", "consortium", "commune", "municipality", "municipalities",
    "intercommunal", "construction",
    "abandoned", "inoperative", "mothballed", "canopy", "part", "ground", "reclamation", "control",
    "company", "limited", "liability", "services", "utilization",
    "s.p.a", "s.r.l", "srl", "s.n.c", "snc", "s.a", "sas", "s.l", "ute", "u.t.e", "sp", "o.o",
    "spółka", "spolka",
    # And in the names that reach us untranslated: French, Italian, Spanish and Catalan, Polish
    # and Indonesian words for what a site takes, its state, and who runs it (SICTOM, SMICTOM and
    # SIVOM are kinds of French joint authority, each followed by its area when it names one).
    "technique", "dangereux", "dangeureux", "dangereuse", "ultimes", "inertes", "ménagers", "ménagères",
    "menageres", "ordures", "ancienne", "ancien", "sauvage", "municipale", "municipales", "communale",
    "intercommunale",
    "classe", "des", "les", "aux", "sictom", "smictom", "sivom", "smirtom", "syndicat",
    "per", "della", "delle", "dei", "degli", "dello", "nel", "nella", "con", "pericolosi", "speciali",
    "inerti", "urbani", "controllata", "comunale", "consortile", "ecologica", "piattaforma",
    "impianto", "loc", "località", "localita",
    "controlat", "municipals", "comarcal", "planta", "tratamiento", "clausurado", "sellado",
    "antiguo", "antigua", "para", "por", "dels", "r.s.u", "rcd", "construcció", "construccion",
    "construcción",
    "nieczynne", "nieczynny", "zamknięte", "zamkniete", "zrekultywowane", "zrekultywowana",
    "zrekultywowany", "dawne", "dawny", "stare", "stary", "komunalnych", "komunalne", "komunalnej",
    "komunalna", "komunalny", "gminne", "gminy", "gminny", "miejskie", "miejski", "innych", "niż",
    "niz", "niebezpieczne", "niebezpiecznych", "obojętne", "obojetne", "obojętnych", "zakład",
    "zaklad", "przedsiębiorstwo", "przedsiebiorstwo", "gospodarki", "usług", "uslug", "popiołów",
    "popiolow", "paleniskowych",
    "tempat", "akhir", "terpadu", "sementara", "liar",
    # Batches 2 and 6. In English translations: a site's state ("Disused landfill"), what it is or
    # does ("Technical Landfill of Waste", from Algeria's Arabic; "MSW sorting station", "Solid
    # Waste Transfer Yard", "Solid Waste Environmental Park", "Materials Recovery Facility", "Final
    # disposal site for general waste"), and "rural" ("Rural landfill", Ukraine's Сільське
    # сміттєзвалище). French "publique" (Algeria's "Décharge publique") and Tunisia's "margine", the
    # olive mills' waste. Directions still say which site.
    "disused", "technical", "rural", "station", "transfer", "park", "parque", "general", "unit",
    "location", "service", "utility", "materials", "mrf", "publique", "margine", "margines",
    # Company forms ("Deponija d.o.o."), each a word that can't be initials. "Ltd", "SA", "AD" and
    # "AS" stay names, as batch 5 left them.
    "d.o.o", "doo", "s.r.o", "sro", "gmbh", "m.b.h", "mbh", "a.s", "kft", "zrt", "nonprofit", "oy",
    "uab", "sia", "lda", "b.v", "n.v", "ood", "eood",
    # Untranslated words for what a site takes, its state, and who runs it: Romanian (ecologică,
    # menajere, nepericuloase, neconform, orășenească, fostă), Bulgarian in Latin letters
    # (regionalno, neopasni, za, obshtinite), South Slavic and Slovenian (komunalno, nenevarnih,
    # neopasnog, podjetje), Czech and Slovak, Hungarian, Nordic, Dutch and Portuguese.
    "ecologică", "ecologica", "ecologic", "menajere", "nepericuloase", "neconform", "neconforma",
    "neconformă", "conform", "orășenească", "oraseneasca", "orăşenească", "fostă", "fosta",
    "veche", "zonal", "zonala", "zonală", "judetean", "județean", "comunal", "comunala",
    "regionalno", "regionalna", "regionalni", "neopasni", "obshtinite", "obshtina", "za", "na",
    "комунално", "регионално", "регионална", "неопасни", "общините", "община",
    "komunalno", "komunala", "komunalni", "komunalnih", "komunalnog", "komunalnega", "nenevarnih",
    "neopasnog", "neopasni", "podjetje", "javno", "nekdanje",
    "komunálního", "komunalniho", "komunálny", "komunalny", "bývalá", "byvala", "stará", "stara",
    "technické", "technicke", "služby", "sluzby",
    "települési", "telepulesi", "regionális", "regionalis", "régi", "regi",
    "entinen", "vanha", "gamla", "nedlagd", "gamle", "voormalige", "oude", "affaldsbehandling",
    "sanitário", "sanitario", "resíduos", "não", "nao", "perigosos", "urbano", "gestão", "gestao",
    "ambiental", "tmb",
    "buvęs", "buves", "regioninis", "regioninio",
    # The 15 December 2026 seed: "Mineral landfill" (Austria's Mineralstoffdeponie), "Settling
    # tanks", and Romania's "Deșeuri chimice" (chemical waste) and "Depozit temporar deșeuri".
    "mineral", "settling", "chemical", "chimice", "temporar", "temporară", "temporara",
    # Luxembourg's "tires, plastics, big trash".
    "tires", "tyres", "plastics", "big",
}

# Two-letter words that say nothing about which site it is: articles and prepositions (English,
# Spanish, Portuguese, French, Italian), "no" and "nr" before a number, and "lf" for landfill.
FILLER_SHORT_TOKENS = {
    "no", "nr", "lf",
    "of", "in", "at", "on", "to", "by", "or", "an", "as", "is", "it",
    "de", "do", "da", "di", "du", "el", "la", "le", "lo", "en", "et", "es", "na", "al", "os", "ao",
}
# "Landfill II" numbers a cell or phase; it doesn't name a site.
ROMAN_NUMERAL = re.compile(r"^x{0,3}(ix|iv|v?i{0,3})$")


def stable_int(*parts: Any) -> int:
    text = "|".join(normalize_scalar(part) for part in parts)
    return int(hashlib.sha256(text.encode("utf-8")).hexdigest()[:16], 16)


def sort_key(row: dict[str, Any], salt: str = "default") -> tuple[int, str]:
    return stable_int(row.get("site_id"), row.get("site_name"), row.get("country_iso3"), salt), normalize_scalar(
        row.get("site_id")
    )


def informative_tokens(text: str) -> list[str]:
    """The words of a lowercased name that could say which site it is.

    A word of three or more characters counts unless it is generic or a generic qualifier
    (GENERIC_QUALIFIERS). A shorter one counts when it
    looks like initials or a route code: two letters other than filler and roman numerals
    ("GB Landfill", "SR 85 Landfill"), or single letters joined by "&" ("K & W Landfill"). Short
    numbers ("Dump 1"), lone letters ("Landfill A") and roman numerals ("Landfill II") don't.
    """
    words = _name_words(text)
    informative = []
    for index, word in enumerate(words):
        if not word or _is_generic_word(word) or word in GENERIC_QUALIFIERS:
            continue
        if len(word) > 2:
            informative.append(word)
        elif not word.isalpha() or ROMAN_NUMERAL.match(word):
            continue
        elif len(word) == 2 and word not in FILLER_SHORT_TOKENS:
            informative.append(word)
        elif "&" in words[max(0, index - 1) : index + 2]:
            informative.append(word)
    return informative


def is_generic_site_name(name: Any) -> bool:
    text = normalize_scalar(name).lower().strip()
    if not text:
        return True
    if text in GENERIC_EXACT_NAMES:
        return True
    for phrase, meaning in MISTRANSLATED_PHRASES.items():
        text = re.sub(rf"\b{phrase}\b", meaning, text)
    return any(_is_generic_word(word) for word in _name_words(text)) and not informative_tokens(text)


def _is_generic_word(word: str) -> bool:
    # Not across a hyphen: "PWA-Betriebsdeponie" names its firm.
    return word in GENERIC_TOKENS or (len(word) > 8 and "-" not in word and word.endswith(GENERIC_SUFFIXES))


def _name_words(text: str) -> list[str]:
    """A lowercased name's words, with brackets, slashes and their outer punctuation off, and a
    French or Italian elided article taken off its word: "d'enfouissement" is "enfouissement",
    "dell'ambiente" "ambiente" (batch 5). Other apostrophes stay inside their word, as in Na'an
    (a kibbutz) and O'Brien."""
    text = ELIDED_ARTICLE.sub(" ", text)
    return [word.strip(".,;:()[]{}\"'«»") for word in re.sub(r"[()/\[\]]", " ", text).split()]


# A French or Italian article elided onto the next word: d', l', qu', dell', all', nell', sull', dall'.
ELIDED_ARTICLE = re.compile(r"(?<!\w)(?:d|l|qu|dell|all|nell|sull|dall)['’](?=\w)")


def add_unique(
    selected: list[dict[str, Any]],
    seen: set[str],
    row: dict[str, Any],
    reason: str,
) -> bool:
    site_id = normalize_scalar(row.get("site_id"))
    if not site_id or site_id in seen:
        return False
    copy = dict(row)
    copy["pilot_selection_reason"] = reason
    selected.append(copy)
    seen.add(site_id)
    return True


def select_mixed_pilot(
    sites: list[dict[str, Any]],
    size: int = 150,
    priority_iso3: list[str] | None = None,
) -> list[dict[str, Any]]:
    if size <= 0:
        return []
    priority_iso3 = priority_iso3 or PRIORITY_ISO3
    selected: list[dict[str, Any]] = []
    seen: set[str] = set()

    by_country: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for site in sites:
        by_country[normalize_scalar(site.get("country_iso3"))].append(site)

    for iso3 in priority_iso3:
        for row in sorted(by_country.get(iso3, []), key=lambda item: sort_key(item, "priority")):
            add_unique(selected, seen, row, f"priority_country:{iso3}")
            if len(selected) >= size:
                return selected

    remaining_slots = size - len(selected)
    high_volume_target = min(50, max(0, remaining_slots // 2))
    top_countries = [
        iso3
        for iso3, _count in Counter(normalize_scalar(site.get("country_iso3")) for site in sites).most_common()
        if iso3 and iso3 not in priority_iso3
    ]
    country_queues = {
        iso3: sorted(by_country[iso3], key=lambda item: sort_key(item, "country_balance"))
        for iso3 in top_countries
    }
    added_high_volume = 0
    while added_high_volume < high_volume_target and len(selected) < size:
        progressed = False
        for iso3 in top_countries:
            queue = country_queues.get(iso3, [])
            while queue:
                row = queue.pop(0)
                if add_unique(selected, seen, row, f"country_balanced:{iso3}"):
                    added_high_volume += 1
                    progressed = True
                    break
            if added_high_volume >= high_volume_target or len(selected) >= size:
                break
        if not progressed:
            break

    generic_target = min(30, size - len(selected))
    generic_candidates = [
        site
        for site in sites
        if normalize_scalar(site.get("site_id")) not in seen and is_generic_site_name(site.get("site_name"))
    ]
    for row in sorted(generic_candidates, key=lambda item: sort_key(item, "generic_hard_case"))[:generic_target]:
        add_unique(selected, seen, row, "generic_name_hard_case")
        if len(selected) >= size:
            return selected

    remaining = [site for site in sites if normalize_scalar(site.get("site_id")) not in seen]
    for row in sorted(remaining, key=lambda item: sort_key(item, "deterministic_fill")):
        add_unique(selected, seen, row, "deterministic_fill")
        if len(selected) >= size:
            break

    return selected
