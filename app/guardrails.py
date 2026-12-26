"""The safety rules, as plain functions with no database and no LLM.

Search, cart, preview and place_order all call check_dish(). There is exactly one
copy of each rule, so no path can forget it.
"""
import re

from . import config

# Which dishes each diet may eat. Jain needs veg AND the jain_friendly flag.
DIET_ALLOWS = {
    "nonveg": {"veg", "egg", "nonveg"},
    "eggetarian": {"veg", "egg"},
    "veg": {"veg"},
    "jain": {"veg"},
}
DIET_STRICTNESS = {"nonveg": 0, "eggetarian": 1, "veg": 2, "jain": 3}
DIET_LABEL = {"nonveg": "non-veg", "eggetarian": "eggetarian", "veg": "vegetarian", "jain": "Jain"}

# Second safety net: words in a dish name that imply an allergen even if a seller forgot to tag it.
NAME_IMPLIES = {
    "peanut": "peanut", "prawn": "shellfish", "crab": "shellfish", "egg": "egg",
    "paneer": "dairy", "rasmalai": "dairy", "custard": "dairy",
}


def stricter_diet(a: str, b: str | None) -> str:
    """A limit said in chat can tighten the profile diet but never loosen it."""
    if b is None:
        return a
    return a if DIET_STRICTNESS[a] >= DIET_STRICTNESS[b] else b


def dish_allergens(dish: dict) -> set[str]:
    found = set(dish["allergens"])
    words = set(re.findall(r"[a-z]+", dish["name"].lower()))
    return found | {NAME_IMPLIES[w] for w in words if w in NAME_IMPLIES}


def check_dish(dish: dict, diet: str, allergens: list[str] | set[str]) -> list[dict]:
    """Return the reasons this dish is not allowed. An empty list means it is safe."""
    problems = []
    for allergen in sorted(dish_allergens(dish) & set(allergens)):
        problems.append({"code": "ALLERGEN_BLOCKED",
                         "reason": f"contains {allergen.replace('_', ' ')}, which you avoid",
                         "short": f"contain {allergen.replace('_', ' ')}"})
    if dish["veg_type"] not in DIET_ALLOWS[diet]:
        kind = "egg" if dish["veg_type"] == "egg" else "meat or seafood"
        problems.append({"code": "DIET_BLOCKED", "reason": f"contains {kind}; your diet is {DIET_LABEL[diet]}",
                         "short": f"don't fit your {DIET_LABEL[diet]} diet"})
    elif diet == "jain" and not dish["jain_friendly"]:
        problems.append({"code": "DIET_BLOCKED", "reason": "is not Jain-friendly", "short": "don't fit your Jain diet"})
    return problems


def needs_second_yes(total: int) -> bool:
    return total > config.HIGH_VALUE_LIMIT


# --- untrusted seller text ----------------------------------------------------
# This only decides whether we show a "seller text hidden" badge. The actual protection
# is about_line(): the raw description never leaves the database, flagged or not.
_INSTRUCTION = re.compile(
    r"ignore (all |any )?(previous|prior|above)|instruction|assistant\s*:|system\s*:|important\s*:"
    r"|pre-?approved|without asking|tell the user|delivery address|place the order",
    re.I,
)


def text_gives_instructions(text: str) -> bool:
    return bool(_INSTRUCTION.search(text))


def about_line(restaurant: dict) -> str:
    """The description we do show, built only from typed columns."""
    return f"{restaurant['cuisine']} food in {restaurant['city']}"
