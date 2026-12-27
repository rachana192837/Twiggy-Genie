"""One message in, one turn out. Code handles every decision about money and consent; the brain only fills the cart.

    message -> understand() -> waiting for a yes?  -> code places the order (no model involved)
                            -> nothing to go on?   -> code asks one question
                            -> otherwise           -> LLM (or built-in planner) edits the cart
                                                   -> code always shows the preview and waits
"""
import logging
import re

from . import model, planner, policy
from .. import config
from .llm import LLMUnavailable
from .mcp_client import McpTools, ToolFailed
from .turn import Turn, rupees
from .understand import Request, understand

log = logging.getLogger("genie.agent")

_CLAIMS_ORDER = re.compile(r"order (is|has been|was) (now )?(placed|confirmed)|(placed|confirmed) your order", re.I)


async def run_turn(user: dict, token: str, message: str, state: dict, history: list[dict], emit,
                   brain: str = "auto") -> Turn:
    """`brain` is "auto" (LLM, else planner), "llm" or "planner"; the evals use it to measure each one."""
    async with McpTools(token) as tools:
        turn = Turn(user, tools, state, history, emit)
        try:
            await _handle(turn, message, understand(message), brain)
        except ToolFailed as error:
            await turn.sentence(error.message)
    return turn


async def _handle(turn: Turn, message: str, r: Request, brain: str) -> None:
    state = turn.state
    pending, offer = state.pop("pending", None), state.pop("offer", None)
    just_asked = state.pop("asked", False)
    just_emptied = state.pop("emptied", False)

    # 1. Consent is decided by code. Any message that is not a plain yes drops the waiting order.
    if pending and policy.is_yes(message, pending["total"]):
        return await _confirm(turn, pending)
    if offer and policy.accepts_offer(message):
        return await _accept_offer(turn, offer)
    if policy.is_no(message) or (r.kind == "cancel" and (pending or offer)):
        # With a preview on screen, "cancel" means the preview, not an order placed earlier.
        return await turn.sentence("Okay, nothing has been ordered. What would you like to do instead?")
    await turn.load_cart()
    if just_emptied and policy.is_yes(message) and not turn.cart["items"]:
        # The user took out the last dish. A bare "yes" must not be read as "add it back".
        return await turn.sentence("Your cart is empty, so there is nothing to order yet. What would you like to eat?")
    use_llm = brain == "llm" or (brain == "auto" and bool(config.LLM_PROVIDERS))
    if turn.cart["items"] and (r.kind == "checkout" or policy.is_yes(message) and not use_llm):
        return await _show_preview(turn)
    if policy.is_yes(message) and not use_llm and state.get("options"):
        return await planner.show_options_again(turn)       # the LLM knows what it asked; the planner does not

    had_items = bool(turn.cart["items"])

    # 2. Limits said in this message go to the server first, so no brain can forget them.
    await _store_limits(turn, r)

    # 3. Ask or act?
    question = policy.question_to_ask(r, cart_is_empty=not turn.cart["items"],
                                      has_options=bool(state.get("options")), just_asked=just_asked)
    if question and not (use_llm and policy.is_yes(message)):
        state["asked"] = True
        await turn.sentence(question)
        return await turn.chips("Something spicy under 300", "A light meal", "Show me desserts")

    # 4. Let the LLM fill the cart; if none is reachable, use the built-in planner.
    if use_llm:
        try:
            await model.run(turn, r, message)
        except LLMUnavailable:
            if brain == "llm":
                raise
            await turn.emit("notice", {"text": "The AI model is busy, so the built-in planner handled this."})
            if not turn.items_changed:              # nothing done yet: safe to start over
                await planner.run(turn, r)
    else:
        await planner.run(turn, r)
    if _CLAIMS_ORDER.search(turn.text):
        log.warning("model claimed an order was placed; correcting it")
        await turn.sentence("To be clear, nothing has been ordered yet.")

    # 5. The cart changed: always show a preview, whatever the brain said.
    if turn.items_changed:
        await _show_preview(turn)
    state["emptied"] = had_items and not turn.cart["items"]      # whichever tool emptied it
    return None


async def _accept_offer(turn: Turn, steps: list) -> None:
    """The user agreed to start a new cart or to raise their own limit."""
    try:
        for name, arguments in steps:
            await turn.call(name, **arguments)
    except ToolFailed as error:
        return await planner.explain(turn, error)
    lines = ", ".join(f"{i['quantity']} × {i['name']}" for i in turn.cart["items"])
    await turn.sentence(f"Done. Your cart now has {lines} from {turn.cart['restaurant']}.")
    return await _show_preview(turn)


async def _store_limits(turn: Turn, r: Request) -> None:
    # "a dessert under 150" next to a full cart is about the dessert, not about the whole order.
    total = None if turn.cart["items"] and (r.query or r.cuisine or r.adding) else r.max_total
    if r.avoid or r.diet_rule or total:
        await turn.call("set_order_limits", avoid_allergens=r.avoid, diet=r.diet_rule, max_total=total)


async def _show_preview(turn: Turn) -> None:
    """Price the cart, show it, and remember the confirmation id. The model never sees the id."""
    cart = await turn.load_cart()
    if not cart["items"]:
        return
    try:
        preview = await turn.call("preview_order")
    except ToolFailed as error:
        await turn.sentence(error.message)
        return
    turn.state["pending"] = {"id": preview["confirmation_id"], "total": preview["total"], "second_ask": False}
    # The confirmation id stays on the server side; the browser gets everything else.
    await turn.emit("preview", {k: v for k, v in preview.items() if k not in ("confirmation_id", "next_step")})
    budget = f" That is above your usual {rupees(turn.user['budget'])}." if preview["over_budget"] else ""
    await turn.sentence(f"The total is {rupees(preview['total'])}, arriving in about {preview['eta_minutes']} minutes."
                        f"{budget} Shall I place the order?")
    await turn.chips("Yes, place it", "No, change something")


async def _confirm(turn: Turn, pending: dict) -> None:
    """The user said yes to the preview on screen."""
    arguments = {"confirmation_id": pending["id"]}
    if pending["second_ask"]:
        arguments["confirm_total"] = pending["total"]
    try:
        order = await turn.call("place_order", **arguments)
    except ToolFailed as error:
        if error.code == "SECOND_CONFIRMATION_NEEDED":
            turn.state["pending"] = {**pending, "second_ask": True}
            await turn.sentence(f"This is a big order, so let me check once more: {rupees(pending['total'])} in total. "
                                "Are you sure you want to place it?")
            return await turn.chips(f"Yes, place it for {rupees(pending['total'])}", "No, change something")
        if error.code in ("CONFIRMATION_EXPIRED", "CART_CHANGED"):
            await turn.sentence("The cart or the price changed since I showed you the preview, so here is a new one.")
            return await _show_preview(turn)
        raise
    turn.state["options"] = []
    turn.cart = None
    await turn.load_cart()
    await turn.emit("order", order)
    await turn.sentence(f"Your order {order['order_id']} is placed with {order['restaurant']}. "
                        "I'll post updates here as it moves.")
    return None
