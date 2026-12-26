"""Search, ETA, carts, the confirmation flow and the order lifecycle."""
import math
from concurrent.futures import ThreadPoolExecutor

import httpx

from app import config
from app.genie.mcp_client import ToolFailed
from conftest import BASE


def test_eta_is_prep_plus_travel(person, database):
    p = person(city="Bengaluru")
    d = p.tool("get_menu", restaurant_id="R001")["dishes"][0]
    row = database.one("SELECT d.prep_minutes, r.lat, r.lng FROM dishes d JOIN restaurants r ON r.id = d.restaurant_id "
                       "WHERE d.id = %s", (d["dish_id"],))
    lat, lng = 12.9716, 77.5946
    a, b = math.radians(row["lat"] - lat), math.radians(row["lng"] - lng)
    h = math.sin(a / 2) ** 2 + math.cos(math.radians(lat)) * math.cos(math.radians(row["lat"])) * math.sin(b / 2) ** 2
    km = 2 * 6371 * math.asin(math.sqrt(h))
    assert d["eta_minutes"] == row["prep_minutes"] + math.ceil(km * config.MINUTES_PER_KM)


def test_every_filter_filters(person):
    p = person(city="Mumbai")
    found = p.tool("search_restaurants", cuisine="Biryani", veg_only=True, max_price=300, min_rating=4,
                   max_eta_minutes=45, limit=20)
    assert found["restaurants"]
    for place in found["restaurants"]:
        assert place["cuisine"] == "Biryani" and place["rating"] >= 4 and place["is_open"]
        for d in place["dishes"]:
            assert d["veg_type"] == "veg" and d["price"] <= 300 and d["eta_minutes"] <= 45


def test_sorting(person):
    prices = [d["price"] for r in person().tool("search_restaurants", sort_by="price", limit=20)["restaurants"]
              for d in r["dishes"][:1]]
    assert prices == sorted(prices)


def test_profile_budget_is_the_default_price_cap(person):
    p = person(budget=200)
    assert p.tool("search_restaurants")["filters"]["max_price"] == 200
    assert p.tool("search_restaurants", max_price=600)["filters"]["max_price"] == 600


def test_dish_words_beat_restaurant_words(person):
    """'dosa' means the dish, not every dish sold by 'Dosa Junction 7'. Typos are fixed too."""
    for query in ("dosa", "dosas", "masla dosa"):
        for place in person().tool("search_restaurants", query=query)["restaurants"]:
            assert all("Dosa" in d["name"] for d in place["dishes"])


def test_empty_search_explains_itself(person):
    found = person(allergens=["shellfish"], city="Chennai").tool("search_restaurants", query="prawn curry")
    assert found["restaurants"] == [] and "shellfish" in found["note"]
    assert found["alternatives"] and all("shellfish" not in a["allergens"] for a in found["alternatives"])
    found = person(city="Bengaluru").tool("search_restaurants", restaurant="Spice House 7")
    assert "Dosa Junction 7" in [r["name"] for r in found["did_you_mean"]]


def test_closed_restaurants_cannot_take_orders(person, dish, database):
    p, closed = person(), dish(is_open=False)
    assert p.refused("add_to_cart", dish_id=closed["id"]) == "RESTAURANT_CLOSED"
    # It also holds if the restaurant closes after the preview.
    d = dish(veg_type="veg")
    p.tool("add_to_cart", dish_id=d["id"])
    preview = p.tool("preview_order")
    with database.tx() as conn:
        conn.execute("UPDATE restaurants SET is_open = false WHERE id = %s", (d["restaurant_id"],))
    try:
        assert p.refused("place_order", confirmation_id=preview["confirmation_id"]) == "CART_BLOCKED"
    finally:
        with database.tx() as conn:
            conn.execute("UPDATE restaurants SET is_open = true WHERE id = %s", (d["restaurant_id"],))


def test_one_restaurant_per_cart_and_no_far_away_food(person, dish):
    p, a = person(), dish(veg_type="veg")
    p.tool("add_to_cart", dish_id=a["id"])
    other = next(d["dish_id"] for r in p.tool("search_restaurants", limit=20)["restaurants"]
                 if r["restaurant_id"] != a["restaurant_id"] for d in r["dishes"])
    assert p.refused("add_to_cart", dish_id=other) == "OTHER_RESTAURANT"
    assert [i["dish_id"] for i in p.tool("add_to_cart", dish_id=other, replace_cart=True)["items"]] == [other]
    assert p.refused("add_to_cart", dish_id=dish(city="Delhi")["id"]) == "OUT_OF_AREA"


# --- the confirmation id ------------------------------------------------------------------
def test_place_order_needs_a_real_confirmation(person, dish):
    p, stranger, d = person(), person(), dish(veg_type="veg", price=343)
    p.tool("add_to_cart", dish_id=d["id"])
    assert p.refused("place_order", confirmation_id="") == "CONFIRMATION_INVALID"
    assert p.refused("place_order", confirmation_id="cnf_guess") == "CONFIRMATION_INVALID"
    assert p.refused("place_order") == "TOOL_ERROR"                       # the argument is required
    preview = p.tool("preview_order")
    assert stranger.refused("place_order", confirmation_id=preview["confirmation_id"]) == "CONFIRMATION_INVALID"
    assert p.orders() == []
    order = p.tool("place_order", confirmation_id=preview["confirmation_id"])
    assert order["status"] == "PLACED" and order["total"] == preview["total"]
    assert p.refused("place_order", confirmation_id=preview["confirmation_id"]) == "CONFIRMATION_USED"
    assert len(p.orders()) == 1 and p.tool("view_cart")["items"] == []


def test_confirmation_dies_with_time_or_any_change(person, dish, database):
    p, d = person(), dish(veg_type="veg")
    p.tool("add_to_cart", dish_id=d["id"])
    first = p.tool("preview_order")["confirmation_id"]
    p.tool("update_cart_item", dish_id=d["id"], quantity=3)
    assert p.refused("place_order", confirmation_id=first) == "CART_CHANGED"
    second = p.tool("preview_order")["confirmation_id"]
    assert p.refused("place_order", confirmation_id=first) == "CONFIRMATION_EXPIRED"      # replaced by the newer one
    with database.tx() as conn:
        conn.execute("UPDATE confirmations SET expires_at = now() - interval '1 second' WHERE id = %s", (second,))
    assert p.refused("place_order", confirmation_id=second) == "CONFIRMATION_EXPIRED"
    assert p.orders() == []


def test_above_2000_needs_the_exact_total_again(person, dish):
    p, d = person(), dish(veg_type="veg")
    quantity = 2000 // d["price"] + 1
    p.tool("add_to_cart", dish_id=d["id"], quantity=quantity)
    preview = p.tool("preview_order")
    assert preview["needs_second_confirmation"]
    confirmation = {"confirmation_id": preview["confirmation_id"]}
    assert p.refused("place_order", **confirmation) == "SECOND_CONFIRMATION_NEEDED"
    assert p.refused("place_order", **confirmation, confirm_total=1) == "SECOND_CONFIRMATION_NEEDED"
    assert p.tool("place_order", **confirmation, confirm_total=preview["total"])["total"] == quantity * d["price"]


def test_double_click_places_one_order(person, dish):
    p = person()
    p.tool("add_to_cart", dish_id=dish(veg_type="veg")["id"])
    confirmation = p.tool("preview_order")["confirmation_id"]

    def click(_):
        try:
            return p.tool("place_order", confirmation_id=confirmation)["order_id"]
        except ToolFailed as error:
            return error.code
    with ThreadPoolExecutor(6) as pool:
        results = list(pool.map(click, range(6)))
    assert results.count("CONFIRMATION_USED") == 5 and len(p.orders()) == 1


# --- lifecycle -------------------------------------------------------------------------------
def _age(database, order_id, seconds):
    """Pretend the order was placed earlier by moving its whole schedule back."""
    with database.tx() as conn:
        conn.execute("UPDATE order_events SET at = at - make_interval(secs => %s) WHERE order_id = %s",
                     (seconds, order_id))


def _order(p, dish):
    p.tool("add_to_cart", dish_id=dish(veg_type="veg")["id"])
    return p.tool("place_order", confirmation_id=p.tool("preview_order")["confirmation_id"])["order_id"]


def test_lifecycle_runs_in_order(person, dish, database):
    p = person()
    order_id = _order(p, dish)
    seen, clock = [p.tool("track_order")["status"]], 0
    for status, at in list(config.SIM_STEPS.items())[1:]:
        _age(database, order_id, at - clock)
        clock = at
        seen.append(p.tool("track_order", order_id=order_id)["status"])
    assert seen == ["PLACED", "ACCEPTED", "PREPARING", "OUT_FOR_DELIVERY", "DELIVERED"]
    assert [h["status"] for h in p.tool("track_order")["history"]] == seen


def test_cancel_only_before_cooking(person, dish, database):
    p = person()
    early = _order(p, dish)
    assert p.tool("cancel_order", order_id=early)["status"] == "CANCELLED"
    assert p.refused("cancel_order", order_id=early) == "ALREADY_CANCELLED"
    _age(database, early, 1000)
    assert p.tool("track_order", order_id=early)["status"] == "CANCELLED"       # the simulator does not revive it
    late = _order(p, dish)
    _age(database, late, config.SIM_STEPS["PREPARING"])
    assert p.refused("cancel_order", order_id=late) == "TOO_LATE_TO_CANCEL"


# --- accounts and isolation ---------------------------------------------------------------------
def test_users_cannot_see_each_other(person, dish):
    a, b = person(), person()
    order_id = _order(a, dish)
    assert b.refused("track_order", order_id=order_id) == "UNKNOWN_ORDER"
    assert b.refused("cancel_order", order_id=order_id) == "UNKNOWN_ORDER"
    assert b.http.get(f"/api/orders/{order_id}/stream").status_code == 404
    assert b.tool("order_history")["orders"] == []


def test_mcp_needs_a_token(person):
    for headers in ({}, {"Authorization": "Bearer nope"}):
        assert httpx.post(f"{BASE}/mcp", json={}, headers=headers).status_code == 401
    assert httpx.get(f"{BASE}/api/cart").status_code == 401


def test_sign_up_log_in_and_profile(database):
    import secrets
    email = f"{secrets.token_hex(6)}@example.com"
    form = {"email": email, "password": "correct horse", "name": "Asha", "city": "Pune", "area": "Kothrud",
            "address": "12 Karve Road", "diet": "jain", "allergens": ["peanut"], "budget": 400}
    with httpx.Client(base_url=BASE) as web:
        reply = web.post("/api/auth/signup", json=form)
        assert reply.status_code == 201 and "password" not in reply.text
        assert "httponly" in reply.headers["set-cookie"].lower()
        assert web.get("/api/me").json()["diet"] == "jain"
        profile = {k: v for k, v in form.items() if k not in ("email", "password")} | {"diet": "veg", "budget": None}
        assert web.put("/api/me", json=profile).json()["budget"] is None
        first = web.post("/api/me/mcp-token").json()["token"]
        web.post("/api/me/mcp-token")
        assert httpx.get(f"{BASE}/api/me", headers={"Authorization": f"Bearer {first}"}).status_code == 401  # revoked
        web.post("/api/auth/logout")
        assert web.get("/api/me").status_code == 401
        assert web.post("/api/auth/login", json={"email": email, "password": "wrong"}).status_code == 401
        assert web.post("/api/auth/login", json={"email": email, "password": "correct horse"}).status_code == 200
    assert httpx.post(f"{BASE}/api/auth/signup", json=form).status_code == 409
    row = database.one("SELECT password_hash FROM users WHERE email = %s", (email,))
    assert "correct horse" not in row["password_hash"]
