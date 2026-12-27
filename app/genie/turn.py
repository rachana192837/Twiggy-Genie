"""Everything one chat message needs: the tools, the conversation state, and the stream to the browser."""
from .mcp_client import McpTools, ToolFailed

CART_CHANGERS = {"add_to_cart", "update_cart_item", "set_order_limits", "clear_cart"}


def rupees(amount: int) -> str:
    return f"₹{amount:,}"


class Turn:
    def __init__(self, user: dict, tools: McpTools, state: dict, history: list[dict], emit):
        self.user, self.tools, self.state, self.history, self.emit = user, tools, state, history, emit
        self.cart: dict | None = None
        self.items_changed = False
        self.blocked: ToolFailed | None = None      # the refusal behind state["offer"]
        self.text = ""
        self.brain = "code"             # who handled it: code, planner or the model's name
        self.calls = 0
        self.tokens_in = self.tokens_out = 0

    async def say(self, text: str) -> None:
        self.text += text
        await self.emit("text", {"text": text})

    async def sentence(self, text: str) -> None:
        """A complete sentence from code, separated from whatever came before it."""
        await self.say(("\n\n" if self.text.strip() else "") + text)

    async def chips(self, *labels: str) -> None:
        """Tappable replies. They only send the text; they have no special powers."""
        await self.emit("chips", {"chips": list(labels)})

    async def call(self, name: str, **arguments) -> dict:
        """Call one MCP tool, show it in the trace, and keep the cart panel up to date."""
        arguments = {k: v for k, v in arguments.items() if v is not None and v is not False and v != "" and v != []}
        self.calls += 1
        number = self.calls
        await self.emit("tool", {"n": number, "name": name, "args": arguments, "status": "running"})
        try:
            result = await self.tools.call(name, arguments)
        except ToolFailed as error:
            await self.emit("tool", {"n": number, "name": name, "status": "refused", "summary": error.message})
            self._offer_way_out(name, arguments, error)
            raise
        if name in CART_CHANGERS or name == "view_cart":
            if name in ("add_to_cart", "update_cart_item"):
                self.items_changed = True
                self.state.pop("offer", None)
                self.state["last_dish"] = arguments["dish_id"]      # what "it" means in "make it two"
            self.cart = result
            await self.emit("cart", result)
        await self.emit("tool", {"n": number, "name": name, "status": "ok", "summary": _summary(name, result)})
        return result

    def _offer_way_out(self, name: str, arguments: dict, error: ToolFailed) -> None:
        """Two refusals can be lifted by the user (never by the model): remember what a plain "yes" would do."""
        if error.code in ("OTHER_RESTAURANT", "OVER_LIMIT"):
            self.blocked = error
        if error.code == "OTHER_RESTAURANT":
            self.state["offer"] = [[name, {**arguments, "replace_cart": True}]]
        elif error.code == "OVER_LIMIT":
            self.state["offer"] = [["set_order_limits", {"max_total": error.details["total"]}], [name, arguments]]

    async def load_cart(self) -> dict:
        return self.cart if self.cart is not None else await self.call("view_cart")


def _summary(name: str, r: dict) -> str:
    """One readable line per tool call for the trace."""
    if name == "search_restaurants":
        if not r["restaurants"]:
            return r["note"] or "Nothing matched"
        return f"{r['total_dishes']} safe dishes; best: {r['restaurants'][0]['dishes'][0]['name']}" \
               f" at {r['restaurants'][0]['name']}"
    if name == "get_menu":
        return f"{r['name']}: {sum(d['can_order'] for d in r['dishes'])} of {len(r['dishes'])} dishes suit you"
    if name == "preview_order":
        return f"{rupees(r['total'])}, about {r['eta_minutes']} min; waiting for your yes"
    if name in ("place_order", "track_order", "cancel_order"):
        return f"{r['order_id']} is {r['status'].replace('_', ' ').lower()}"
    if name == "order_history":
        return f"{len(r['orders'])} recent orders"
    if name == "set_order_limits":
        limits = r["limits"]
        parts = [limits["diet"], *(f"no {a.replace('_', ' ')}" for a in limits["allergens"])]
        if limits["max_total"]:
            parts.append(f"up to {rupees(limits['max_total'])}")
        return "Limits for this order: " + ", ".join(p for p in parts if p)
    return f"{r['item_count']} item{'s' * (r['item_count'] != 1)}, {rupees(r['total'])}" if r["items"] else "Cart is empty"
