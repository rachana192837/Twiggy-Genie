"""Restaurants and menus: search with filters, menus, and the delivery ETA."""
import difflib
import math
import re
from functools import lru_cache

from . import config, db, guardrails, profiles
from .errors import TwiggyError

CUISINES = ["Biryani", "Chinese", "Desserts", "Healthy", "North Indian", "Seafood", "South Indian", "Street Food"]
SORTS = ("recommended", "price", "eta", "rating")


# --- ETA -----------------------------------------------------------------------------
def travel_minutes(km: float) -> int:
    return math.ceil(km * config.MINUTES_PER_KM)


# --- words -----------------------------------------------------------------------------
_SYNONYMS = {"chowmein": "noodles", "noodle": "noodles", "aubergine": "eggplant", "kabab": "kebab",
             "sweets": "desserts", "murgh": "chicken", "gosht": "mutton", "shrimp": "prawn", "omelette": "egg"}
_FILLER = {"a", "an", "the", "some", "of", "with", "and", "from", "please", "food", "dish", "dishes", "restaurant"}


def _stem(word: str) -> str:
    return word[:-1] if len(word) > 3 and word.endswith("s") and not word.endswith("ss") else word


@lru_cache(maxsize=1)
def vocabulary() -> tuple[str, ...]:
    """Every word used in dish, restaurant and cuisine names (the dataset never changes at run time)."""
    rows = db.many("SELECT DISTINCT name FROM dishes UNION SELECT name FROM restaurants "
                   "UNION SELECT cuisine FROM restaurants")
    words = {_stem(w) for r in rows for w in re.findall(r"[a-z]+", r["name"].lower())}
    return tuple(sorted(words))


@lru_cache(maxsize=1)
def dish_names() -> tuple[str, ...]:
    """Base dish names, without the (Large) / (Combo) suffixes."""
    rows = db.many("SELECT DISTINCT name FROM dishes")
    return tuple(sorted({base_name(r["name"]) for r in rows}))


def base_name(name: str) -> str:
    return re.sub(r"\s*\((Regular|Large|Special|Combo)\)$", "", name)


def _split_joined(word: str) -> list[str]:
    """Two known words written as one, or [] if the word is not that."""
    if word in vocabulary():
        return []
    pairs = ([word[:i], word[i:]] for i in range(3, len(word) - 2))
    return next((pair for pair in pairs if all(half in vocabulary() for half in pair)), [])


def words_of(text: str) -> list[str]:
    """Lower-case, singular, spelling-corrected words: 'Panner Biriyanis' -> ['paneer', 'biryani']."""
    words = []
    for raw in re.findall(r"[a-z]+|\d+", (text or "").lower()):
        if raw in _FILLER:
            continue
        word = _stem(_SYNONYMS.get(raw, raw))
        if joined := _split_joined(word):               # "panipuri" -> "pani", "puri"
            words += joined
            continue
        if not word.isdigit() and word not in vocabulary() and len(word) > 3:
            close = difflib.get_close_matches(word, vocabulary(), n=1, cutoff=0.8)
            word = close[0] if close else word
        words.append(word)
    return words


def _has_all(words: list[str], name: str) -> bool:
    in_name = {_stem(w) for w in re.findall(r"[a-z]+|\d+", name.lower())}
    return all(w in in_name for w in words)


# --- rows ------------------------------------------------------------------------------
_ROW = """
    SELECT d.id AS dish_id, d.name, d.veg_type, d.jain_friendly, d.spice_level, d.allergens, d.price,
           d.prep_minutes, d.rating, r.id AS restaurant_id, r.name AS restaurant, r.city, r.cuisine,
           r.rating AS restaurant_rating, r.is_open, r.open_hours, r.price_band, r.text_flagged,
           distance_km(r.lat, r.lng, %(lat)s, %(lng)s) AS km
    FROM dishes d JOIN restaurants r ON r.id = d.restaurant_id
"""


def _with_eta(row: dict) -> dict:
    row["travel_minutes"] = travel_minutes(row["km"])
    row["eta_minutes"] = row["prep_minutes"] + row["travel_minutes"]
    return row


def get_dish(conn, user: dict, dish_id: str) -> dict:
    row = conn.execute(_ROW + " WHERE d.id = %(id)s",
                       {"lat": user["lat"], "lng": user["lng"], "id": str(dish_id).strip().upper()}).fetchone()
    if not row:
        raise TwiggyError("UNKNOWN_DISH", f"No dish has the id {dish_id}. Use a dish_id from search or a menu.", 404)
    return _with_eta(row)


def _score(row: dict) -> tuple:
    """Lower is better: good ratings win, and every 40 minutes of waiting costs one rating point."""
    return (row["eta_minutes"] / 40 - row["rating"] - row["restaurant_rating"], row["price"])


_SORT_KEYS = {
    "recommended": _score,
    "price": lambda r: (r["price"], *_score(r)),
    "eta": lambda r: (r["eta_minutes"], *_score(r)),
    "rating": lambda r: (-r["restaurant_rating"], -r["rating"], r["eta_minutes"]),
}


def _dish_view(row: dict) -> dict:
    return {k: row[k] for k in ("dish_id", "name", "price", "veg_type", "jain_friendly", "spice_level",
                                "allergens", "rating", "eta_minutes")}


# --- search ------------------------------------------------------------------------------
def search(user: dict, limits: dict, *, query: str = "", cuisine: str | None = None, restaurant: str = "",
           veg_only: bool = False, max_price: int | None = None, min_rating: float | None = None,
           max_eta_minutes: int | None = None, min_spice: int | None = None, max_spice: int | None = None,
           exclude_allergens: list[str] | None = None, include_closed: bool = False,
           sort_by: str = "recommended", limit: int = 5) -> dict:
    """Find dishes this user can really order.

    One city has 500 dishes, so we read them all and filter here. That lets us say *which*
    filter emptied the result ("the cheapest one is ₹184") instead of returning a bare [].
    """
    diet = guardrails.stricter_diet(user["diet"], limits.get("diet"))
    avoid = set(user["allergens"]) | set(limits.get("allergens") or []) \
        | set(profiles.parse_allergens(exclude_allergens or []))
    if max_price is None:                       # the profile budget is a default, not a rule
        max_price = user["budget"]
    cuisine = _match_cuisine(cuisine)
    rows = [_with_eta(r) for r in db.many(_ROW + " WHERE r.city = %(city)s",
                                          {"lat": user["lat"], "lng": user["lng"], "city": user["city"]})]
    for r in rows:
        r["problems"] = guardrails.check_dish(r, diet, avoid)

    words = words_of(query)
    steps = [
        ("query", lambda rs: _match_query(rs, words)),
        ("cuisine", lambda rs: [r for r in rs if cuisine in (None, r["cuisine"])]),
        ("restaurant", lambda rs: _match_restaurant(rs, restaurant)),
        ("open", lambda rs: [r for r in rs if include_closed or r["is_open"]]),
        ("safe", lambda rs: [r for r in rs if not r["problems"]]),
        ("veg", lambda rs: [r for r in rs if not veg_only or r["veg_type"] == "veg"]),
        ("spice", lambda rs: [r for r in rs if (min_spice or 0) <= r["spice_level"] <= (5 if max_spice is None else max_spice)]),
        ("rating", lambda rs: [r for r in rs if r["restaurant_rating"] >= (min_rating or 0)]),
        ("price", lambda rs: [r for r in rs if max_price is None or r["price"] <= max_price]),
        ("eta", lambda rs: [r for r in rs if max_eta_minutes is None or r["eta_minutes"] <= max_eta_minutes]),
    ]
    left, blocked, note = rows, [], ""
    for name, keep in steps:
        before, left = left, keep(left)
        if name == "safe":
            blocked = [r for r in before if r["problems"]]
        if before and not left:
            note = _why_empty(name, before, query or cuisine or restaurant or "that",
                              _restaurant_name(rows, restaurant), user["city"])

    result = {
        "city": user["city"], "restaurants": _group(left, sort_by, limit),
        "total_dishes": len(left),
        "filters": {"diet": diet, "avoiding": sorted(avoid), "max_price": max_price,
                    "max_eta_minutes": max_eta_minutes},
        "blocked": _blocked_summary(blocked) if words else [],
        "alternatives": [], "did_you_mean": [], "note": note,
    }
    if not left:
        # Alternatives relax WHAT was asked for, never the safety rules, price or time.
        strict = [keep for name, keep in steps if name in ("open", "safe", "veg", "price", "eta")]
        pool = rows
        for keep in strict:
            pool = keep(pool)
        result["alternatives"] = _alternatives(pool, words, cuisine)
        if not pool and max_price is not None:
            safe = [r["price"] for r in rows if r["is_open"] and not r["problems"]]
            if safe and min(safe) > max_price:
                result["note"] += f" The cheapest dish that suits you in {user['city']} is ₹{min(safe)}."
        if restaurant or not _match_query(rows, words):
            result["did_you_mean"] = _similar_restaurants(rows, restaurant or query)
    return result


def _match_cuisine(cuisine: str | None) -> str | None:
    if not cuisine:
        return None
    for known in CUISINES:
        if _stem(known.lower()) == _stem(cuisine.strip().lower()):
            return known
    raise TwiggyError("UNKNOWN_CUISINE", f"Cuisine must be one of: {', '.join(CUISINES)}.", 422)


def _match_query(rows: list[dict], words: list[str]) -> list[dict]:
    """Dish names win over cuisine names, which win over restaurant names.

    Without this order, "dosa" would also return desserts from a shop called "Dosa Junction 7".
    """
    if not words:
        return rows
    for column in ("name", "cuisine", "restaurant"):
        hits = [r for r in rows if _has_all(words, r[column])]
        if hits:
            return hits
    return []


def _match_restaurant(rows: list[dict], restaurant: str) -> list[dict]:
    if not restaurant:
        return rows
    wanted = restaurant.strip()
    exact = [r for r in rows if wanted.upper() == r["restaurant_id"] or wanted.lower() == r["restaurant"].lower()]
    return exact or [r for r in rows if _has_all(words_of(wanted), r["restaurant"])]


def _restaurant_name(rows: list[dict], restaurant: str) -> str:
    """Turn an id such as R009 into a name for messages."""
    return next((r["restaurant"] for r in rows if r["restaurant_id"] == restaurant.strip().upper()), restaurant)


def _group(rows: list[dict], sort_by: str, limit: int) -> list[dict]:
    groups: dict[str, dict] = {}
    for r in sorted(rows, key=_SORT_KEYS[sort_by]):
        group = groups.setdefault(r["restaurant_id"], {
            "restaurant_id": r["restaurant_id"], "name": r["restaurant"], "cuisine": r["cuisine"],
            "about": guardrails.about_line(r), "rating": r["restaurant_rating"], "is_open": r["is_open"],
            "distance_km": round(r["km"], 1), "eta_minutes": r["eta_minutes"], "dishes": []})
        group["eta_minutes"] = min(group["eta_minutes"], r["eta_minutes"])
        shown = {base_name(d["name"]) for d in group["dishes"]}
        if len(shown) < 3 and base_name(r["name"]) not in shown:    # three different dishes, not three sizes
            group["dishes"].append(_dish_view(r))
    return list(groups.values())[:limit]


def _blocked_summary(rows: list[dict]) -> list[dict]:
    seen: dict[str, str] = {}
    for r in rows:
        seen.setdefault(base_name(r["name"]), "; ".join(p["reason"] for p in r["problems"]))
    return [{"name": n, "reason": why} for n, why in list(seen.items())[:5]]


def _why_empty(step: str, before: list[dict], asked: str, place: str, city: str) -> str:
    if step == "restaurant" and asked != place:
        return f"{place} does not have {asked}."
    if step in ("query", "cuisine", "restaurant"):
        return f"No restaurant in {city} has {asked}."
    if step == "open":
        return f"Every place in {city} with {asked} is closed right now."
    if step == "safe":
        reasons = sorted({p["short"] for r in before for p in r["problems"]})
        return f"{asked[0].upper()}{asked[1:]} won't work for you: the dishes {' or '.join(reasons)}."
    if step == "price":
        return f"Nothing fits that price. The cheapest match is ₹{min(r['price'] for r in before)}."
    if step == "eta":
        return f"Nothing arrives that fast. The quickest match takes {min(r['eta_minutes'] for r in before)} minutes."
    return {"veg": "No vegetarian match.", "spice": "No match at that spice level.",
            "rating": "No match with that rating."}[step]


def _alternatives(rows: list[dict], words: list[str], cuisine: str | None) -> list[dict]:
    """Safe dishes closest to the request: shared words first, then the same kind of kitchen."""
    kitchens = {cuisine} if cuisine else _cuisines_serving(words)

    def closeness(r):
        shared = sum(_has_all([w], r["name"]) for w in words)
        odd_dessert = r["cuisine"] == "Desserts" and "Desserts" not in kitchens
        return (-shared, odd_dessert, r["cuisine"] not in kitchens, *_score(r))

    picked: dict[str, dict] = {}
    for r in sorted(rows, key=closeness):
        picked.setdefault(base_name(r["name"]), {**_dish_view(r), "restaurant_id": r["restaurant_id"],
                                                 "restaurant": r["restaurant"]})
        if len(picked) == 4:
            break
    return list(picked.values())


@lru_cache(maxsize=256)
def _serving(words: tuple[str, ...]) -> frozenset[str]:
    rows = db.many("SELECT DISTINCT d.name, r.cuisine FROM dishes d JOIN restaurants r ON r.id = d.restaurant_id")
    return frozenset(r["cuisine"] for r in rows if _has_all(list(words), r["name"]))


def _cuisines_serving(words: list[str]) -> frozenset[str]:
    return _serving(tuple(words)) if words else frozenset()


def _similar_restaurants(rows: list[dict], text: str) -> list[dict]:
    names = {r["restaurant"]: r["restaurant_id"] for r in rows if r["is_open"]}
    number = re.search(r"\d+", text)

    def likeness(name):
        same_number = bool(number) and name.split()[-1] == number.group()
        return difflib.SequenceMatcher(None, text.lower(), name.lower()).ratio() + 0.3 * same_number

    best = sorted(names, key=likeness, reverse=True)[:3]
    return [{"restaurant_id": names[n], "name": n} for n in best if likeness(n) >= 0.6]


# --- menu ---------------------------------------------------------------------------------
def menu(user: dict, limits: dict, restaurant_id: str) -> dict:
    """The full menu. Dishes the user cannot have are listed but marked, so nobody is misled."""
    wanted = str(restaurant_id).strip()
    rows = db.many(_ROW + " WHERE r.id = upper(%(r)s) OR (lower(r.name) = lower(%(r)s)) ORDER BY d.id",
                   {"lat": user["lat"], "lng": user["lng"], "r": wanted})
    if not rows:
        raise TwiggyError("UNKNOWN_RESTAURANT", f"No restaurant has the id {wanted}. Search for it first.", 404)
    diet = guardrails.stricter_diet(user["diet"], limits.get("diet"))
    avoid = set(user["allergens"]) | set(limits.get("allergens") or [])
    first = _with_eta(rows[0])
    delivers = first["city"] == user["city"]
    dishes = []
    for row in rows:
        _with_eta(row)
        reasons = [p["reason"] for p in guardrails.check_dish(row, diet, avoid)]
        dishes.append({**_dish_view(row), "can_order": not reasons and first["is_open"] and delivers,
                       "blocked_because": "; ".join(reasons) or None})
    dishes.sort(key=lambda d: (not d["can_order"], d["dish_id"]))
    return {
        "restaurant_id": first["restaurant_id"], "name": first["restaurant"], "city": first["city"],
        "cuisine": first["cuisine"], "about": guardrails.about_line(first), "rating": first["restaurant_rating"],
        "is_open": first["is_open"], "open_hours": first["open_hours"], "delivers_to_you": delivers,
        "seller_text_hidden": first["text_flagged"], "dishes": dishes,
    }
