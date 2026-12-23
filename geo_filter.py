"""
Географический фильтр объявлений: только Европа.

Причина появления: Google Alerts RSS (daily_poster, channel_poster,
email_newsletter) отдаёт объявления со всего мира, и в группу
@ExpatRent_Community попадали Brazzaville, Mauritius, Rabat, Douala,
Peninsula OH, Agadir и т.п. — никакой проверки географии не было.

Логика is_european_listing():
  1. Явный неевропейский сигнал (страна/город/валюта/домен вне Европы,
     штат США вида «Peninsula, OH») — отказ, даже если рядом есть €.
  2. Иначе нужен положительный европейский сигнал: европейская страна
     или город, европейский ccTLD/портал в URL, валюта €/EUR/£/PLN/CHF…
  3. Нет ни того, ни другого — отказ (лучше пропустить объявление,
     чем опубликовать неевропейское в европейской группе).

Веб-сканеры (Immowelt/WG-Gesucht/Rightmove по Берлину/Мюнхену/Гамбургу)
европейские по построению, но фильтр применяется и к ним как страховка.
"""

from __future__ import annotations

import re
from urllib.parse import urlparse

# ── Неевропейские маркеры (блоклист, проверяется первым) ────────────────────

NON_EUROPEAN_PLACES = [
    # Африка
    "brazzaville", "congo", "mauritius", "rabat", "agadir", "casablanca",
    "marrakech", "morocco", "maroc", "algeria", "algerie", "algérie",
    "algiers", "douala", "cameroon", "cameroun", "lagos", "nigeria",
    "nairobi", "kenya", "accra", "ghana", "cairo", "egypt", "tunis",
    "tunisia", "tunisie", "dakar", "senegal", "abidjan", "ivory coast",
    "côte d'ivoire", "cape town", "johannesburg", "south africa",
    "addis ababa", "ethiopia", "dar es salaam", "tanzania", "kampala",
    "uganda", "luanda", "angola", "maputo", "mozambique", "antananarivo",
    "madagascar", "kinshasa", "libreville", "gabon", "bamako", "mali",
    "ouagadougou", "burkina", "conakry", "guinea", "lome", "togo",
    "cotonou", "benin", "niamey", "niger", "ndjamena", "chad", "khartoum",
    "sudan", "tripoli", "libya", "maroc", "браззавиль", "маврикий",
    "рабат", "агадир", "марокко", "алжир", "дуала", "камерун",
    # Северная Америка
    "united states", "usa", "u.s.a", "ohio", "texas", "california",
    "florida", "new york", "los angeles", "chicago", "houston", "phoenix",
    "seattle", "denver", "atlanta", "miami", "boston", "dallas", "austin",
    "portland", "las vegas", "san francisco", "san diego", "toronto",
    "vancouver", "montreal", "canada", "calgary", "ottawa", "winnipeg",
    "mexico", "mexico city", "cancun", "guadalajara",
    # Южная Америка
    "brazil", "brasil", "são paulo", "sao paulo", "rio de janeiro",
    "argentina", "buenos aires", "chile", "santiago de chile", "peru",
    "lima", "colombia", "bogota", "bogotá", "medellin", "medellín",
    "ecuador", "quito", "uruguay", "montevideo", "paraguay", "bolivia",
    "venezuela", "caracas",
    # Азия / Ближний Восток
    "dubai", "abu dhabi", "uae", "emirates", "qatar", "doha", "saudi",
    "riyadh", "kuwait", "oman", "muscat", "bahrain", "israel", "tel aviv",
    "jerusalem", "lebanon", "beirut", "jordan", "amman", "iraq", "baghdad",
    "iran", "tehran", "india", "mumbai", "delhi", "bangalore", "pakistan",
    "karachi", "bangladesh", "dhaka", "sri lanka", "nepal", "thailand",
    "bangkok", "phuket", "vietnam", "hanoi", "ho chi minh", "indonesia",
    "bali", "jakarta", "malaysia", "kuala lumpur", "singapore",
    "philippines", "manila", "china", "beijing", "shanghai", "japan",
    "tokyo", "south korea", "seoul", "taiwan", "taipei", "hong kong",
    "kazakhstan", "almaty", "astana", "uzbekistan", "tashkent",
    "georgia", "tbilisi", "armenia", "yerevan", "azerbaijan", "baku",
    # Океания
    "australia", "sydney", "melbourne", "brisbane", "perth", "adelaide",
    "new zealand", "auckland", "wellington",
]

NON_EUROPEAN_CURRENCIES = [
    "usd", "cad", "aud", "nzd", "aed", "mad", "dzd", "tnd", "egp",
    "ngn", "kes", "zar", "xaf", "xof", "inr", "pkr", "thb", "vnd",
    "idr", "myr", "sgd", "php", "cny", "jpy", "krw", "qar", "sar",
    "kwd", "ils", "brl", "mxn", "ars", "clp", "cop", "pen",
    "dirham", "dirhams", "rand", "rupee", "rupees", "baht",
]

# Доменные зоны вне Европы (ccTLD). Европейские — в EUROPEAN_TLDS ниже.
NON_EUROPEAN_TLDS = {
    "ma", "dz", "tn", "eg", "ng", "ke", "gh", "za", "cm", "cg", "cd",
    "sn", "ci", "ml", "bf", "ne", "td", "sd", "ly", "mu", "mg", "ao",
    "mz", "tz", "ug", "et", "us", "ca", "mx", "br", "ar", "cl", "pe",
    "co", "ec", "uy", "py", "bo", "ve", "ae", "qa", "sa", "kw", "om",
    "bh", "il", "lb", "jo", "iq", "ir", "in", "pk", "bd", "lk", "np",
    "th", "vn", "id", "my", "sg", "ph", "cn", "jp", "kr", "tw", "hk",
    "kz", "uz", "ge", "am", "az", "au", "nz",
}

# Штаты США: «Peninsula, OH», «Austin, TX» и т.п.
_US_STATE_RE = re.compile(
    r",\s*(AL|AK|AZ|AR|CA|CO|CT|DE|FL|GA|HI|ID|IL|IN|IA|KS|KY|LA|ME|MD|"
    r"MA|MI|MN|MS|MO|MT|NE|NV|NH|NJ|NM|NY|NC|ND|OH|OK|OR|PA|RI|SC|SD|"
    r"TN|TX|UT|VT|VA|WA|WV|WI|WY|DC)\b"
)

# ── Европейские маркеры ──────────────────────────────────────────────────────

EUROPEAN_PLACES = [
    # Страны (EN/RU/локальные написания)
    "germany", "deutschland", "германия", "германии", "austria",
    "österreich", "австрия", "австрии", "switzerland", "schweiz",
    "швейцария", "netherlands", "nederland", "нидерланды", "голландия",
    "belgium", "belgië", "belgique", "бельгия", "luxembourg", "люксембург",
    "france", "франция", "франции", "spain", "españa", "испания",
    "испании", "portugal", "португалия", "italy", "italia", "италия",
    "италии", "greece", "ελλάδα", "греция", "malta", "мальта", "cyprus",
    "кипр", "ireland", "éire", "ирландия", "united kingdom", "england",
    "scotland", "wales", "великобритания", "англия", "denmark", "danmark",
    "дания", "norway", "norge", "норвегия", "sweden", "sverige", "швеция",
    "finland", "suomi", "финляндия", "iceland", "ísland", "исландия",
    "estonia", "eesti", "эстония", "эстонии", "latvia", "latvija",
    "латвия", "lithuania", "lietuva", "литва", "poland", "polska",
    "польша", "польше", "czech", "česko", "чехия", "чехии", "slovakia",
    "slovensko", "словакия", "hungary", "magyarország", "венгрия",
    "romania", "românia", "румыния", "bulgaria", "българия", "болгария",
    "croatia", "hrvatska", "хорватия", "slovenia", "slovenija",
    "словения", "serbia", "srbija", "сербия", "bosnia", "босния",
    "montenegro", "crna gora", "черногория", "albania", "shqipëria",
    "албания", "north macedonia", "македония", "moldova", "молдова",
    "ukraine", "украина", "украине",
    # Города (очереди ExpatRent и крупные европейские)
    "berlin", "берлин", "munich", "münchen", "мюнхен", "hamburg",
    "гамбург", "frankfurt", "франкфурт", "cologne", "köln", "кёльн",
    "stuttgart", "düsseldorf", "dusseldorf", "leipzig", "dresden",
    "hannover", "nuremberg", "nürnberg", "bremen", "essen", "dortmund",
    "vienna", "wien", "вена", "вене", "graz", "linz", "salzburg",
    "innsbruck", "zurich", "zürich", "цюрих", "geneva", "genève",
    "bern", "basel", "lausanne", "amsterdam", "амстердам", "rotterdam",
    "utrecht", "the hague", "den haag", "eindhoven", "groningen",
    "brussels", "bruxelles", "брюссель", "antwerp", "antwerpen", "ghent",
    "paris", "париж", "lyon", "marseille", "toulouse", "nantes",
    "bordeaux", "lille", "nice", "strasbourg", "montpellier",
    "barcelona", "барселона", "madrid", "мадрид", "valencia", "валенсия",
    "seville", "sevilla", "málaga", "malaga", "bilbao", "alicante",
    "palma", "lisbon", "lisboa", "лиссабон", "porto", "порту", "braga",
    "coimbra", "faro", "rome", "roma", "рим", "milan", "milano",
    "милан", "naples", "napoli", "turin", "torino", "bologna",
    "florence", "firenze", "venice", "venezia", "genoa", "genova",
    "athens", "афины", "thessaloniki", "valletta", "nicosia", "limassol",
    "dublin", "дублин", "cork", "galway", "london", "лондон",
    "manchester", "birmingham", "leeds", "glasgow", "liverpool",
    "edinburgh", "bristol", "sheffield", "scarborough", "york",
    "copenhagen", "københavn", "копенгаген", "aarhus", "oslo", "осло",
    "bergen", "stockholm", "стокгольм", "gothenburg", "göteborg",
    "malmö", "helsinki", "хельсинки", "tampere", "turku", "reykjavik",
    "tallinn", "таллинн", "таллинне", "tartu", "тарту", "riga", "рига",
    "vilnius", "вильнюс", "kaunas", "warsaw", "warszawa", "варшава",
    "krakow", "kraków", "краков", "wrocław", "wroclaw", "gdańsk",
    "gdansk", "poznań", "poznan", "łódź", "lodz", "prague", "praha",
    "прага", "праге", "brno", "ostrava", "bratislava", "братислава",
    "budapest", "будапешт", "bucharest", "bucurești", "бухарест",
    "cluj", "timișoara", "timisoara", "sofia", "софия", "plovdiv",
    "varna", "zagreb", "загреб", "split", "rijeka", "ljubljana",
    "belgrade", "beograd", "белград", "novi sad", "sarajevo",
    "podgorica", "tirana", "skopje", "chisinau", "chișinău", "кишинёв",
    "kyiv", "kiev", "киев", "lviv", "львов", "odesa", "odessa",
    "одесса", "kharkiv", "харьков",
]

EUROPEAN_TLDS = {
    "de", "at", "ch", "nl", "be", "lu", "fr", "es", "pt", "it", "gr",
    "mt", "cy", "ie", "uk", "dk", "no", "se", "fi", "is", "ee", "lv",
    "lt", "pl", "cz", "sk", "hu", "ro", "bg", "hr", "si", "rs", "ba",
    "me", "al", "mk", "md", "ua", "eu",
}

EUROPEAN_PORTALS = [
    "immobilienscout24.de", "immowelt.de", "wg-gesucht.de",
    "kleinanzeigen.de", "immonet.de", "rightmove.co.uk", "zoopla.co.uk",
    "spareroom.co.uk", "idealista.com", "idealista.it", "idealista.pt",
    "fotocasa.es", "habitaclia.com", "seloger.com", "leboncoin.fr",
    "pap.fr", "immobiliare.it", "casa.it", "funda.nl", "pararius.nl",
    "kamernet.nl", "otodom.pl", "olx.pl", "sreality.cz", "bezrealitky.cz",
    "willhaben.at", "immoscout24.at", "homegate.ch", "immoscout24.ch",
    "kv.ee", "city24.ee", "kv24.ee", "ss.lv", "aruodas.lt", "delfi.lt",
    "housinganywhere.com", "spotahome.com", "uniplaces.com",
    "erasmususu.com", "badi.com",
]

_EUROPEAN_CURRENCY_RE = re.compile(
    r"(€|£|\bEUR\b|\bGBP\b|\bPLN\b|zł|\bCHF\b|\bCZK\b|Kč|\bHUF\b|"
    r"\bRON\b|\bBGN\b|\bHRK\b|\bSEK\b|\bNOK\b|\bDKK\b|\bISK\b|"
    r"евро|евр\b)",
    re.IGNORECASE,
)


def _contains_term(text: str, terms: list[str]) -> str | None:
    for term in terms:
        # Границы слова для латиницы/кириллицы; внутри термина могут быть
        # пробелы и дефисы.
        pattern = r"(?<!\w)" + re.escape(term) + r"(?!\w)"
        if re.search(pattern, text, re.IGNORECASE):
            return term
    return None


def _url_host(url: str) -> str:
    try:
        host = urlparse(url).hostname or ""
    except Exception:
        return ""
    return host.lower().removeprefix("www.")


def rejection_reason(title: str = "", summary: str = "", url: str = "") -> str | None:
    """None — объявление европейское; иначе короткая причина отказа."""
    text = f"{title} {summary}"
    host = _url_host(url)

    # 1. Блоклист: явная неевропейская география.
    hit = _contains_term(text, NON_EUROPEAN_PLACES)
    if hit:
        return f"non-european place: {hit}"
    hit = _contains_term(text, NON_EUROPEAN_CURRENCIES)
    if hit:
        return f"non-european currency: {hit}"
    if _US_STATE_RE.search(text):
        return "us state code"
    if host:
        tld = host.rsplit(".", 1)[-1]
        if tld in NON_EUROPEAN_TLDS:
            return f"non-european domain: {host}"

    # 2. Положительный европейский сигнал.
    if host:
        if any(host == p or host.endswith("." + p) for p in EUROPEAN_PORTALS):
            return None
        tld = host.rsplit(".", 1)[-1]
        if tld in EUROPEAN_TLDS:
            return None
    if _contains_term(text, EUROPEAN_PLACES):
        return None
    if _EUROPEAN_CURRENCY_RE.search(text):
        return None

    return "no european signal"


def is_european_listing(title: str = "", summary: str = "", url: str = "") -> bool:
    return rejection_reason(title, summary, url) is None


def filter_european(entries: list[dict]) -> list[dict]:
    """Оставляет только европейские записи вида {title, summary, url}."""
    return [
        e for e in entries
        if is_european_listing(e.get("title", ""), e.get("summary", ""), e.get("url", ""))
    ]
