"""Profile vocabulary: cities with their areas, diets, allergens, and forgiving input parsing."""
from .errors import TwiggyError

# Approximate coordinates of well-known areas. ETA is measured from here.
# The first area of each city is the default (used for test users, who send only a city).
AREAS = {
    "Bengaluru": {"City centre": (12.9716, 77.5946), "Indiranagar": (12.9784, 77.6408),
                  "Koramangala": (12.9352, 77.6245), "Jayanagar": (12.9308, 77.5838),
                  "Malleshwaram": (13.0031, 77.5643)},
    "Mumbai": {"City centre": (19.0607, 72.8656), "Bandra West": (19.0596, 72.8295),
               "Andheri East": (19.1155, 72.8727), "Powai": (19.1176, 72.9060), "Dadar": (19.0178, 72.8478)},
    "Delhi": {"City centre": (28.6315, 77.2167), "Karol Bagh": (28.6514, 77.1907),
              "Lajpat Nagar": (28.5677, 77.2433), "Hauz Khas": (28.5494, 77.2001),
              "Rajouri Garden": (28.6415, 77.1209)},
    "Hyderabad": {"City centre": (17.3850, 78.4867), "Banjara Hills": (17.4126, 78.4392),
                  "Jubilee Hills": (17.4326, 78.4071), "Secunderabad": (17.4399, 78.4983),
                  "Charminar": (17.3616, 78.4747)},
    "Chennai": {"City centre": (13.0604, 80.2496), "T Nagar": (13.0418, 80.2341),
                "Anna Nagar": (13.0850, 80.2101), "Mylapore": (13.0339, 80.2696), "Adyar": (13.0067, 80.2571)},
    "Pune": {"City centre": (18.5204, 73.8567), "Koregaon Park": (18.5362, 73.8940),
             "Kothrud": (18.5074, 73.8077), "Viman Nagar": (18.5679, 73.9143), "Shivajinagar": (18.5308, 73.8475)},
}
_CITY_ALIASES = {"bangalore": "Bengaluru", "bengaluru": "Bengaluru", "bombay": "Mumbai", "new delhi": "Delhi",
                 "madras": "Chennai", "poona": "Pune"}

ALLERGENS = ["dairy", "egg", "gluten", "peanut", "shellfish", "soy", "tree_nut"]
_ALLERGEN_ALIASES = {
    "milk": ["dairy"], "lactose": ["dairy"], "eggs": ["egg"], "wheat": ["gluten"], "peanuts": ["peanut"],
    "groundnut": ["peanut"], "groundnuts": ["peanut"], "prawn": ["shellfish"], "prawns": ["shellfish"],
    "shrimp": ["shellfish"], "crab": ["shellfish"], "soya": ["soy"], "tree_nuts": ["tree_nut"],
    "treenut": ["tree_nut"], "treenuts": ["tree_nut"], "cashew": ["tree_nut"], "almond": ["tree_nut"],
    "nut": ["peanut", "tree_nut"], "nuts": ["peanut", "tree_nut"],
}
_DIET_ALIASES = {
    "veg": "veg", "vegetarian": "veg", "jain": "jain", "eggetarian": "eggetarian", "egg": "eggetarian",
    "nonveg": "nonveg", "non_veg": "nonveg", "non_vegetarian": "nonveg", "nonvegetarian": "nonveg",
}


def _key(value: str) -> str:
    return "_".join(str(value).lower().replace("-", " ").split())


def parse_diet(value: str) -> str:
    diet = _DIET_ALIASES.get(_key(value))
    if not diet:
        raise TwiggyError("BAD_DIET", "Diet must be veg, jain, eggetarian or nonveg.", 422)
    return diet


def parse_allergens(values: list[str]) -> list[str]:
    """Unknown allergens are refused, not ignored: we cannot protect against what we do not track."""
    found: set[str] = set()
    for value in values or []:
        key = _key(value)
        if key in ("", "none"):
            continue
        names = [key] if key in ALLERGENS else _ALLERGEN_ALIASES.get(key.replace(" ", "_"))
        if not names:
            raise TwiggyError("UNKNOWN_ALLERGEN",
                              f"We cannot check dishes for '{value}'. Tracked allergens: {', '.join(ALLERGENS)}.", 422)
        found.update(names)
    return sorted(found)


def parse_city(value: str) -> str:
    text = " ".join(str(value).lower().split())
    for city in AREAS:
        if city.lower() == text:
            return city
    if text in _CITY_ALIASES:
        return _CITY_ALIASES[text]
    raise TwiggyError("UNKNOWN_CITY", f"Twiggy delivers in {', '.join(AREAS)}.", 422)


def locate(city: str, area: str | None) -> tuple[str, float, float]:
    """Return (area, lat, lng); an empty area means the city centre."""
    areas = AREAS[city]
    area = area or next(iter(areas))
    if area not in areas:
        raise TwiggyError("UNKNOWN_AREA", f"Pick an area in {city}: {', '.join(areas)}.", 422)
    return area, *areas[area]
