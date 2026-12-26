"""The built-in planner: runs a message through the MCP tools without any LLM.

It takes over when no model is reachable (no key, rate limit, outage), so ordering never goes
down with a free-tier quota. It understands less free-form language than the LLM but obeys the
same rules, because the rules are in the server.
"""
from .. import catalog
from .mcp_client import ToolFailed
from .turn import Turn, rupees
from .understand import Request, several_dishes


async def run(turn: Turn, r: Request) -> None:
    turn.brain = "planner"
    handler = {"order": _order, "swap": _swap, "quantity": _quantity, "remove": _remove, "usual": _usual,
               "track": _track, "cancel": _cancel, "menu": _menu, "cart": _cart,
               "clear": _clear}.get(r.kind, _small_talk)
    if r.kind == "order" and r.spice in ("less", "more") and not r.query and turn.cart["items"]:
        handler = _swap                                 # "less spicy please" is about the dish in the cart
    try:
        await handler(turn, r)
    except ToolFailed as error:
        await explain(turn, error)


async def explain(turn: Turn, error: ToolFailed) -> None:
    if error.code == "OTHER_RESTAURANT":
        cart = await turn.load_cart()
        await turn.sentence(f"Your cart already has food from {cart['restaurant']}, and one order can only come from "
                            "one restaurant. Shall I start a new cart with this instead?")
        await turn.chips("Yes, start a new cart", "No, keep my cart")
    elif error.code == "OVER_LIMIT":
        total, limit = rupees(error.details["total"]), rupees(error.details["max_total"])
        await turn.sentence(f"That would come to {total}, and you set a limit of {limit} for this order. "
                            f"Shall I raise it to {total}?")
        await turn.chips(f"Yes, raise it to {total}", f"No, stay under {limit}")
    else:
        await turn.sentence(error.message)


# --- ordering ---------------------------------------------------------------------------------
def _filters(r: Request, turn: Turn) -> dict:
    filters = {"query": r.query, "cuisine": r.cuisine, "restaurant": r.restaurant, "max_eta_minutes": r.max_eta,
               "min_rating": r.min_rating, "veg_only": r.diet in ("veg", "jain"),
               "sort_by": "eta" if r.fast else "price" if r.cheap else None}
    if r.max_total:
        filters["max_price"] = r.max_total // (r.quantity or 1)
    if r.spice == "hot":
        filters["min_spice"] = 4
    elif r.spice in ("mild", "less"):
        filters["max_spice"] = 2
    if r.adding and turn.cart["items"] and not r.restaurant:
        filters["restaurant"] = turn.cart["restaurant_id"]
    return filters


async def _order(turn: Turn, r: Request) -> None:
    parts = several_dishes(r.text)
    for n, part in enumerate(parts or [r]):
        if parts:
            part.adding, part.max_total = r.adding or n > 0, None      # the total limit is already on the cart
        await _order_one(turn, part)
        if not turn.items_changed:
            return                                      # something needs an answer before the next dish


async def _order_one(turn: Turn, r: Request) -> None:
    options = turn.state.get("options") or []
    chosen = _pick_option(r, options, turn.history)
    if chosen:
        await _add(turn, chosen, r.quantity or turn.state.get("wanted") or 1, r.adding)
        return
    if turn.cart["items"] and r.max_total and not (r.query or r.cuisine or r.restaurant or r.spice):
        await turn.sentence(f"Done, this order is now limited to {rupees(r.max_total)}.")
        turn.items_changed = True                       # show a fresh preview
        return

    found = await turn.call("search_restaurants", **_filters(r, turn), limit=10)
    places = found["restaurants"]
    if not (r.query or r.cuisine or r.restaurant):      # "dinner" should not be answered with a brownie
        places = [p for p in places if p["cuisine"] != "Desserts"] or places
    if not places:
        await _nothing_found(turn, r, found)
    elif r.browse:
        await _show(turn, "Here are some that fit:",
                    [{**p["dishes"][0], "restaurant": p["name"]} for p in places[:4]], r.quantity)
    else:
        best = {**places[0]["dishes"][0], "restaurant": places[0]["name"]}
        await _add(turn, best, r.quantity or 1, r.adding)
        others = [{**p["dishes"][0], "restaurant": p["name"]} for p in places[1:4]]
        turn.state["options"] = others
        turn.state["wanted"] = r.quantity or 1


def _pick_option(r: Request, options: list[dict], history: list[dict]) -> dict | None:
    """'the second one', or naming a dish that was just offered."""
    if r.pick and r.pick <= len(options):
        return options[r.pick - 1]
    if r.query and not r.cuisine and not r.restaurant:
        words = set(catalog.words_of(r.query))
        named = [o for o in options if words == set(catalog.words_of(catalog.base_name(o["name"])))]
        return named[0] if len(named) == 1 else None
    return None


async def _add(turn: Turn, dish: dict, quantity: int, more: bool = False) -> None:
    turn.state["options"] = []
    in_cart = any(i["dish_id"] == dish["dish_id"] for i in turn.cart["items"])
    if in_cart and not more:                # asking again for the same dish means "this many", not "more"
        await turn.call("update_cart_item", dish_id=dish["dish_id"], quantity=quantity)
    else:
        await turn.call("add_to_cart", dish_id=dish["dish_id"], quantity=quantity)
    many = f"{quantity} × " if quantity > 1 else ""
    await turn.sentence(f"I've added {many}{dish['name']} from {dish['restaurant']}"
                        f" ({rupees(dish['price'])}{' each' if quantity > 1 else ''}, rated {dish['rating']}).")


async def show_options_again(turn: Turn) -> None:
    await _show(turn, "Just tell me which one:", turn.state["options"], turn.state.get("wanted"))


async def _show(turn: Turn, lead: str, dishes: list[dict], quantity: int | None) -> None:
    turn.state["options"] = dishes
    turn.state["wanted"] = quantity or 1
    lines = [f"{n}. {d['name']}, {rupees(d['price'])}, {d['eta_minutes']} min, {d['restaurant']}"
             for n, d in enumerate(dishes, 1)]
    await turn.sentence(lead + "\n" + "\n".join(lines) + "\n\nWhich one would you like?")
    await turn.chips(*["The first one", "The second one", "The third one", "The fourth one"][:len(dishes)])


async def _nothing_found(turn: Turn, r: Request, found: dict) -> None:
    """Never add a substitute silently: say why, then offer."""
    note = found["note"] or "I couldn't find that."
    if r.restaurant and found["did_you_mean"]:
        names = [p["name"] for p in found["did_you_mean"]]
        await turn.sentence(f"I can't find a place called “{r.restaurant.title()}” in {found['city']}. "
                            f"Did you mean {' or '.join(names)}?")
        await turn.chips(*[f"Order from {n}" for n in names])
    elif found["alternatives"] and (r.known_food or len(r.query.split()) < 3):
        await _show(turn, note + " Here is what I can offer instead:", found["alternatives"][:4], r.quantity)
    elif not r.known_food and len(r.query.split()) >= 3:
        await turn.sentence("I didn't catch a dish in that. What would you like to eat?")
    else:
        await turn.sentence(f"{note} Want to try a different dish, a higher budget or a longer delivery time?")


# --- editing the cart ----------------------------------------------------------------------------
def _find_item(turn: Turn, words: str) -> dict | None:
    """The cart line the user means. "it" is the dish changed last."""
    items = turn.cart["items"]
    if not words:
        last = [i for i in items if i["dish_id"] == turn.state.get("last_dish")] or items[-1:]
        return last[0] if last else None
    wanted = set(catalog.words_of(words))

    def shared(item):                       # "egg biryani" must beat "paneer biryani"
        return len(wanted & set(catalog.words_of(item["name"])))

    best = max(reversed(items), key=shared, default=None)
    return best if best and shared(best) else None


async def _quantity(turn: Turn, r: Request) -> None:
    item = _find_item(turn, r.query)
    if not item:
        options = turn.state.get("options") or []
        if options:
            await _show(turn, "Which one shall I make it?" if not r.quantity else
                        f"Which one would you like {r.quantity} of?", options, r.quantity)
        else:
            await turn.sentence(f"I don't see {r.query} in your cart.")
        return
    quantity = r.quantity or 2
    await turn.call("update_cart_item", dish_id=item["dish_id"], quantity=quantity)
    await turn.sentence(f"{item['name']} is now × {quantity}.")


async def _remove(turn: Turn, r: Request) -> None:
    item = _find_item(turn, r.query)
    if not item:
        await turn.sentence(f"I don't see {r.query} in your cart.")
        return
    await turn.call("update_cart_item", dish_id=item["dish_id"], quantity=0)
    await turn.sentence(f"Removed {item['name']}.")


async def _swap(turn: Turn, r: Request) -> None:
    cart = turn.cart
    old = _find_item(turn, r.old)
    if not old:
        await turn.sentence(f"I don't see {r.old} in your cart." if cart["items"] else "Your cart is empty.")
        return
    menu = await turn.call("get_menu", restaurant_id=cart["restaurant_id"])
    fits = [d for d in menu["dishes"] if d["can_order"]
            and catalog.base_name(d["name"]) != catalog.base_name(old["name"])]
    if r.spice in ("less", "mild") or r.cuisine == "Healthy":
        fits = [d for d in fits if d["spice_level"] < old["spice_level"]]
    elif r.spice in ("more", "hot"):
        fits = [d for d in fits if d["spice_level"] > old["spice_level"]]
    if r.query:
        words = set(catalog.words_of(r.query))
        fits = [d for d in fits if words <= set(catalog.words_of(d["name"]))]
    if cart["limits"]["max_total"]:
        room = cart["limits"]["max_total"] - cart["total"] + old["line_total"]
        fits = [d for d in fits if d["price"] * old["quantity"] <= room]
    if not fits:
        wish = {"less": "milder", "mild": "milder", "more": "spicier", "hot": "spicier"}.get(r.spice, "like that")
        await turn.sentence(f"{menu['name']} has nothing {wish} that suits you, so I kept {old['name']}. "
                            "Name a dish and I'll look at other places.")
        return
    # Best rated first; between equals, the closest in price.
    new = min(fits, key=lambda d: (-d["rating"], abs(d["price"] - old["unit_price"])))
    await turn.call("update_cart_item", dish_id=old["dish_id"], quantity=0)
    await turn.call("add_to_cart", dish_id=new["dish_id"], quantity=old["quantity"])
    spice = f", spice {new['spice_level']} instead of {old['spice_level']}" if r.spice else ""
    await turn.sentence(f"Swapped {old['name']} for {new['name']} ({rupees(new['price'])}{spice}).")


# --- everything else --------------------------------------------------------------------------------
async def _usual(turn: Turn, r: Request) -> None:
    usual = (await turn.call("order_history", limit=5))["usual"]
    if r.restaurant:
        words = set(catalog.words_of(r.restaurant))
        usual = [u for u in usual if words <= set(catalog.words_of(u["restaurant"]))]
    if not usual:
        await turn.sentence("I don't have a usual for you there yet. What would you like today?")
        return
    top = usual[0]
    await turn.call("add_to_cart", dish_id=top["dish_id"], quantity=r.quantity or top["last_quantity"])
    times = "once" if top["times"] == 1 else f"{top['times']} times"
    await turn.sentence(f"Your usual: {top['name']} from {top['restaurant']}. You've ordered it {times}.")


STATUS_LINE = {
    "PLACED": "is placed and waiting for the restaurant to accept it",
    "ACCEPTED": "was accepted by the restaurant",
    "PREPARING": "is being cooked",
    "OUT_FOR_DELIVERY": "is on its way to you",
    "DELIVERED": "was delivered",
    "CANCELLED": "was cancelled",
}


async def _track(turn: Turn, r: Request) -> None:
    order = await turn.call("track_order")
    await turn.emit("order", order)
    await turn.sentence(f"Order {order['order_id']} from {order['restaurant']} {STATUS_LINE[order['status']]}.")


async def _cancel(turn: Turn, r: Request) -> None:
    order = await turn.call("cancel_order")
    await turn.emit("order", order)
    await turn.sentence(f"Order {order['order_id']} from {order['restaurant']} is cancelled.")


async def _menu(turn: Turn, r: Request) -> None:
    place = r.restaurant or (turn.cart["restaurant_id"] or "")
    if not place:
        await turn.sentence("Which restaurant's menu would you like to see?")
        return
    found = await turn.call("search_restaurants", restaurant=place, limit=1)
    if not found["restaurants"]:
        await _nothing_found(turn, r, found)
        return
    menu = await turn.call("get_menu", restaurant_id=found["restaurants"][0]["restaurant_id"])
    dishes = sorted((d for d in menu["dishes"] if d["can_order"]), key=lambda d: -d["rating"])
    seen = {catalog.base_name(d["name"]): {**d, "restaurant": menu["name"]} for d in reversed(dishes)}
    await _show(turn, f"Top dishes for you at {menu['name']}:", list(reversed(seen.values()))[:4], None)


async def _cart(turn: Turn, r: Request) -> None:
    cart = turn.cart
    if not cart["items"]:
        await turn.sentence("Your cart is empty. What would you like to eat?")
        return
    lines = ", ".join(f"{i['quantity']} × {i['name']}" for i in cart["items"])
    await turn.sentence(f"You have {lines} from {cart['restaurant']}, {rupees(cart['total'])} in all.")


async def _clear(turn: Turn, r: Request) -> None:
    await turn.call("clear_cart")
    await turn.sentence("Your cart is empty now. What would you like to eat?")


async def _small_talk(turn: Turn, r: Request) -> None:
    if r.kind == "profile":
        await turn.sentence("Your address, diet and allergies can only be changed by you, under Profile at the top.")
        return
    if r.kind == "thanks":
        await turn.sentence("Any time. Enjoy your food!")
        return
    await turn.sentence("Hi! Tell me what you feel like eating, with a budget or a time if you have one. "
                        "I'll keep to your diet and allergies, and I'll always check with you before ordering.")
    await turn.chips("Something spicy under 300", "A light lunch", "Show me desserts")
