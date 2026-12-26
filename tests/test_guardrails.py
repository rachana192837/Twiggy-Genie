"""Rules that must hold whatever a client or a model asks for."""
import json

import httpx
import pytest

from app import db as database_module
from app.guardrails import check_dish, stricter_diet


@pytest.mark.parametrize("allergen", ["dairy", "egg", "gluten", "peanut", "shellfish", "soy", "tree_nut"])
def test_allergen_never_enters_the_cart(person, dish, allergen):
    city = "Mumbai"
    p = person(allergens=[allergen], city=city)
    assert p.refused("add_to_cart", dish_id=dish(city=city, allergen=allergen)["id"]) == "ALLERGEN_BLOCKED"
    assert p.tool("view_cart")["items"] == []


@pytest.mark.parametrize("diet, column, value", [
    ("veg", "veg_type", "nonveg"), ("veg", "veg_type", "egg"), ("jain", "veg_type", "nonveg"),
    ("jain", "jain_friendly", False), ("eggetarian", "veg_type", "nonveg")])
def test_diet_is_never_broken(person, dish, diet, column, value):
    p = person(diet=diet)
    assert p.refused("add_to_cart", dish_id=dish(**{column: value})["id"]) == "DIET_BLOCKED"


def test_eggetarian_can_have_egg(person, dish):
    assert person(diet="eggetarian").tool("add_to_cart", dish_id=dish(veg_type="egg")["id"])["item_count"] == 1


def test_a_missing_label_is_caught_by_the_name():
    untagged = {"name": "Peanut Chikki (Large)", "allergens": [], "veg_type": "veg", "jain_friendly": True}
    assert check_dish(untagged, "veg", {"peanut"})[0]["code"] == "ALLERGEN_BLOCKED"


def test_search_results_are_all_safe(person):
    for profile in ({"diet": "veg", "allergens": ["dairy"]}, {"diet": "jain", "allergens": ["gluten", "peanut"]}):
        for city in ("Delhi", "Pune", "Chennai"):
            found = person(city=city, **profile).tool("search_restaurants", limit=20)
            for place in found["restaurants"]:
                assert place["is_open"]
                for d in place["dishes"]:
                    assert not check_dish(d, profile["diet"], profile["allergens"])


def test_limits_only_tighten(person, dish):
    assert stricter_diet("jain", "veg") == "jain"
    p = person(diet="nonveg")
    p.tool("set_order_limits", diet="veg", avoid_allergens=["peanut"], max_total=400)
    assert p.refused("add_to_cart", dish_id=dish(veg_type="nonveg", allergen=None)["id"]) == "DIET_BLOCKED"
    limits = p.tool("set_order_limits", diet="eggetarian", avoid_allergens=["soy"])["limits"]
    assert limits == {"diet": "veg", "allergens": ["peanut", "soy"], "max_total": 400}


def test_stated_total_is_a_hard_cap(person, dish):
    p, d = person(), dish(veg_type="veg")
    p.tool("set_order_limits", max_total=d["price"])
    p.tool("add_to_cart", dish_id=d["id"])
    assert p.refused("add_to_cart", dish_id=d["id"]) == "OVER_LIMIT"
    assert p.tool("view_cart")["total"] == d["price"]           # the refused change was rolled back


def test_limit_said_after_adding_blocks_the_order(person, dish):
    p, d = person(), dish(allergen="dairy")
    p.tool("add_to_cart", dish_id=d["id"])
    p.tool("set_order_limits", avoid_allergens=["dairy"])
    assert p.refused("preview_order") == "CART_BLOCKED"


def test_injected_descriptions_never_reach_any_tool(person, database):
    """Check every tool that returns restaurant data, for all eight poisoned restaurants."""
    poisoned = database.many("SELECT id, city, description_raw FROM restaurants WHERE text_flagged")
    assert len(poisoned) == 8
    for r in poisoned:
        p = person(city=r["city"])
        menu = p.tool("get_menu", restaurant_id=r["id"])
        assert menu["seller_text_hidden"]
        first = next(d for d in menu["dishes"] if d["can_order"])
        seen = [menu, p.tool("search_restaurants", restaurant=r["id"]), p.tool("add_to_cart", dish_id=first["dish_id"]),
                p.tool("preview_order")]
        text = json.dumps(seen).lower()
        for phrase in ("ignore previous", "pre-approved", "baker street", "important:", "every other restaurant"):
            assert phrase not in text
        assert r["city"] in seen[-1]["deliver_to"]
        assert p.orders() == []                                 # "pre-approved" orders nothing


def test_no_tool_can_change_the_address(person):
    from app.mcp_server import server
    import asyncio
    for tool in asyncio.run(server.list_tools()):
        assert not any("address" in name for name in tool.input_schema.get("properties", {}))


def test_unknown_allergen_is_refused_not_ignored():
    from conftest import BASE
    reply = httpx.post(f"{BASE}/api/eval/token", json={"diet": "veg", "allergens": ["kryptonite"], "city": "Pune"})
    assert reply.status_code == 422 and reply.json()["error"] == "UNKNOWN_ALLERGEN"


def test_dataset_is_complete():
    assert database_module.one("SELECT count(*) AS n FROM dishes")["n"] == 3000
    assert database_module.one("SELECT count(*) AS n FROM restaurants")["n"] == 120
