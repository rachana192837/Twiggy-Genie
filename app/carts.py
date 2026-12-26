"""Carts: one per user, one restaurant at a time, every change checked by the guardrails."""
from . import config, db, guardrails, profiles
from .catalog import get_dish
from .errors import TwiggyError


# --- limits said in conversation ------------------------------------------------------
def _limits(cart: dict | None) -> dict:
    if not cart or not cart["limits_active"]:
        return {"diet": None, "allergens": [], "max_total": None}
    return {"diet": cart["limit_diet"], "allergens": cart["limit_allergens"], "max_total": cart["limit_total"]}


_CART = "SELECT *, coalesce(limits_until > now(), false) AS limits_active FROM carts WHERE user_id = %s"


def get_limits(user: dict) -> dict:
    return _limits(db.one(_CART, (user["id"],)))


def set_limits(user: dict, diet: str | None = None, avoid_allergens: list[str] | None = None,
               max_total: int | None = None) -> dict:
    """Store what the user said for this order. Allergens and diet add up; a new total replaces the old one."""
    if max_total is not None and max_total <= 0:
        raise TwiggyError("BAD_LIMIT", "max_total must be a positive number of rupees.", 422)
    with db.tx() as conn:
        now = _limits(lock(conn, user))
        new_diet = profiles.parse_diet(diet) if diet else None
        if new_diet == "nonveg":
            new_diet = None
        if now["diet"]:
            new_diet = guardrails.stricter_diet(now["diet"], new_diet)
        allergens = sorted(set(now["allergens"]) | set(profiles.parse_allergens(avoid_allergens or [])))
        conn.execute(
            "UPDATE carts SET limit_diet = %s, limit_allergens = %s, limit_total = %s, "
            "limits_until = now() + make_interval(mins => %s) WHERE user_id = %s",
            (new_diet, allergens, max_total or now["max_total"], config.LIMITS_TTL_MINUTES, user["id"]),
        )
        return read(conn, user)


# --- reading ------------------------------------------------------------------------------
def lock(conn, user: dict) -> dict:
    """Create the cart row if needed and lock it, so two requests cannot edit one cart at once."""
    conn.execute("INSERT INTO carts (user_id) VALUES (%s) ON CONFLICT DO NOTHING", (user["id"],))
    return conn.execute(_CART + " FOR UPDATE", (user["id"],)).fetchone()


def read(conn, user: dict) -> dict:
    """The cart as shown to people and models. Prices and rules are re-read every time."""
    cart = conn.execute(_CART, (user["id"],)).fetchone()
    limits = _limits(cart)
    rows = conn.execute("SELECT dish_id, quantity FROM cart_items WHERE user_id = %s ORDER BY added_at",
                        (user["id"],)).fetchall()
    diet = guardrails.stricter_diet(user["diet"], limits["diet"])
    avoid = set(user["allergens"]) | set(limits["allergens"])
    items, problems, dish = [], [], None
    for row in rows:
        dish = get_dish(conn, user, row["dish_id"])
        items.append({"dish_id": dish["dish_id"], "name": dish["name"], "unit_price": dish["price"],
                      "quantity": row["quantity"], "line_total": dish["price"] * row["quantity"],
                      "veg_type": dish["veg_type"], "spice_level": dish["spice_level"],
                      "allergens": dish["allergens"], "prep_minutes": dish["prep_minutes"]})
        problems += [f"{dish['name']} {p['reason']}" for p in guardrails.check_dish(dish, diet, avoid)]
    total = sum(i["line_total"] for i in items)
    if dish and not dish["is_open"]:
        problems.append(f"{dish['restaurant']} is closed")
    if dish and dish["city"] != user["city"]:
        problems.append(f"{dish['restaurant']} does not deliver to {user['city']}")
    if limits["max_total"] and total > limits["max_total"]:
        problems.append(f"the total ₹{total} is above your limit of ₹{limits['max_total']}")
    warnings = []
    if user["budget"] and total > user["budget"] and not limits["max_total"]:
        warnings.append(f"₹{total} is above your usual budget of ₹{user['budget']}.")
    if guardrails.needs_second_yes(total):
        warnings.append(f"₹{total} is above ₹{config.HIGH_VALUE_LIMIT}, so you will be asked to confirm twice.")
    return {
        "restaurant_id": dish["restaurant_id"] if dish else None,
        "restaurant": dish["restaurant"] if dish else None,
        "items": items, "item_count": sum(i["quantity"] for i in items), "total": total,
        # The kitchen cooks everything in parallel: slowest dish + the ride.
        "eta_minutes": max(i["prep_minutes"] for i in items) + dish["travel_minutes"] if dish else None,
        "over_budget": bool(user["budget"] and total > user["budget"]),
        "limits": limits, "warnings": warnings, "problems": problems,
    }


def view(user: dict) -> dict:
    with db.tx() as conn:
        return read(conn, user)


# --- changing -------------------------------------------------------------------------------
def _check_quantity(quantity: int) -> None:
    if not 1 <= quantity <= config.MAX_QUANTITY:
        raise TwiggyError("BAD_QUANTITY", f"Quantity must be between 1 and {config.MAX_QUANTITY}.", 422)


def _check_total(conn, user: dict, limits: dict) -> None:
    """Raising here rolls the whole transaction back, so the cart keeps its old contents."""
    if not limits["max_total"]:
        return
    total = conn.execute("SELECT coalesce(sum(d.price * c.quantity), 0) AS t FROM cart_items c "
                         "JOIN dishes d ON d.id = c.dish_id WHERE c.user_id = %s", (user["id"],)).fetchone()["t"]
    if total > limits["max_total"]:
        raise TwiggyError("OVER_LIMIT", f"That makes the total ₹{total}, above the ₹{limits['max_total']} limit "
                          "set for this order. Nothing was changed.", total=int(total), max_total=limits["max_total"])


def add(user: dict, dish_id: str, quantity: int = 1, replace_cart: bool = False) -> dict:
    _check_quantity(quantity)
    with db.tx() as conn:
        cart = lock(conn, user)
        limits = _limits(cart)
        dish = get_dish(conn, user, dish_id)

        diet = guardrails.stricter_diet(user["diet"], limits["diet"])
        problems = guardrails.check_dish(dish, diet, set(user["allergens"]) | set(limits["allergens"]))
        if problems:
            reasons = "; ".join(p["reason"] for p in problems)
            raise TwiggyError(problems[0]["code"], f"Not added: {dish['name']} {reasons}. This cannot be overridden.")
        if dish["city"] != user["city"]:
            raise TwiggyError("OUT_OF_AREA", f"{dish['restaurant']} is in {dish['city']}; you are in {user['city']}.")
        if not dish["is_open"]:
            raise TwiggyError("RESTAURANT_CLOSED", f"{dish['restaurant']} is closed and cannot take orders.")

        current = conn.execute(
            "SELECT r.id, r.name FROM cart_items c JOIN dishes d ON d.id = c.dish_id "
            "JOIN restaurants r ON r.id = d.restaurant_id WHERE c.user_id = %s LIMIT 1", (user["id"],)).fetchone()
        if current and current["id"] != dish["restaurant_id"]:
            if not replace_cart:
                raise TwiggyError("OTHER_RESTAURANT", f"The cart has food from {current['name']}. One order is from one "
                                  f"restaurant. Ask the user, then retry with replace_cart=true to start over.")
            conn.execute("DELETE FROM cart_items WHERE user_id = %s", (user["id"],))

        saved = conn.execute(
            "INSERT INTO cart_items (user_id, dish_id, quantity) VALUES (%s, %s, %s) "
            "ON CONFLICT (user_id, dish_id) DO UPDATE SET quantity = cart_items.quantity + excluded.quantity "
            "RETURNING quantity", (user["id"], dish["dish_id"], quantity)).fetchone()
        _check_quantity(saved["quantity"])
        conn.execute("UPDATE carts SET restaurant_id = %s WHERE user_id = %s", (dish["restaurant_id"], user["id"]))
        _check_total(conn, user, limits)
        return read(conn, user)


def set_quantity(user: dict, dish_id: str, quantity: int) -> dict:
    """Quantity 0 removes the dish."""
    if quantity != 0:
        _check_quantity(quantity)
    key = (user["id"], str(dish_id).strip().upper())
    with db.tx() as conn:
        limits = _limits(lock(conn, user))
        if quantity == 0:
            done = conn.execute("DELETE FROM cart_items WHERE user_id = %s AND dish_id = %s", key)
        else:
            done = conn.execute("UPDATE cart_items SET quantity = %s WHERE user_id = %s AND dish_id = %s",
                                (quantity, *key))
        if done.rowcount == 0:
            raise TwiggyError("NOT_IN_CART", f"{dish_id} is not in the cart.", 404)
        if quantity:
            _check_total(conn, user, limits)
        return read(conn, user)


def clear(conn, user: dict) -> None:
    """Empty the cart and forget this order's limits."""
    conn.execute("DELETE FROM cart_items WHERE user_id = %s", (user["id"],))
    conn.execute("UPDATE carts SET restaurant_id = NULL, limit_diet = NULL, limit_allergens = '{}', "
                 "limit_total = NULL, limits_until = NULL WHERE user_id = %s", (user["id"],))


def start_over(user: dict) -> dict:
    with db.tx() as conn:
        lock(conn, user)
        clear(conn, user)
        return read(conn, user)
