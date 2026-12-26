"""The decisions that must not depend on a model: was that a yes, and should we ask or act?"""
import re

from .understand import Request

_YES = set("yes y yeah yep yup ya sure ok okay confirm confirmed correct right fine perfect go ahead proceed do it "
           "please place the my this order now haan han ha haanji ji theek thik hai kar karo kardo de mangwa mangao bilkul "
           "sahi pakka absolutely definitely sounds good great that's thats looks order".split())
_YES_CORE = set("yes y yeah yep yup ya sure ok okay confirm confirmed proceed ahead haan han ha haanji theek thik bilkul "
                "pakka absolutely definitely mangwa mangao kardo perfect place".split())
_NO = set("no nope nah nahi nahin not now don't dont do stop wait leave it that mat karo thanks thank you yet "
          "please the keep my cart change something under stay".split())
_NO_CORE = set("no nope nah nahi nahin not don't dont stop wait leave mat".split())


_AMOUNT = re.compile(r"(?:\b(?:for|to|under)\s*)?₹\s*([\d,]+)")


def _words(message: str) -> list[str]:
    return re.findall(r"[a-z']+|\d+", message.lower())


def is_yes(message: str, total: int | None = None) -> bool:
    """True only when the whole message is agreement.

    "yes please go ahead" is a yes. "yes but make it two" is not: it changes the order,
    so it goes through the normal path and gets a new preview.
    "yes, place it for ₹2,280" is a yes only if ₹2,280 is the total being confirmed.
    """
    amount = _AMOUNT.search(message)
    if amount and int(amount[1].replace(",", "") or 0) != total:
        return False
    words = _words(_AMOUNT.sub(" ", message))
    if words == ["do", "it"]:
        return True
    return 0 < len(words) <= 8 and set(words) <= _YES and bool(set(words) & _YES_CORE)


def accepts_offer(message: str) -> bool:
    """A yes to "shall I start a new cart?" or "shall I raise the limit?". Never used to place an order."""
    return is_yes(message) or bool(re.match(r"(yes|ok|okay|haan)\b.{0,3}(start a new cart|raise it to ₹[\d,]+)$",
                                            message.lower().strip()))


def is_no(message: str) -> bool:
    """Also whole-message only: "no peanuts please" is a new limit, not a refusal."""
    words = _words(_AMOUNT.sub(" ", message))
    return 0 < len(words) <= 6 and set(words) <= _NO and bool(set(words) & _NO_CORE)


def question_to_ask(r: Request, *, cart_is_empty: bool, has_options: bool, just_asked: bool) -> str | None:
    """Return the one clarifying question to ask, or None to act.

    Ask when acting would mean guessing WHAT to order. Everything else (which restaurant,
    which size) has a sensible default the user sees in the preview, so we act.
    """
    if r.kind in ("quantity", "swap", "remove", "checkout") and cart_is_empty:
        if has_options or (r.kind == "swap" and r.query):
            return None
        return {"quantity": "Your cart is empty, so I'm not sure what to change. Which dish would you like"
                            + (f", and shall I make it {r.quantity}?" if r.quantity else "?"),
                "swap": "Your cart is empty, so there's nothing to swap yet. What would you like to eat?",
                "remove": "Your cart is already empty. What would you like to eat?",
                "checkout": "Your cart is empty. What would you like to eat?"}[r.kind]
    if r.pick and not has_options:
        return "I haven't given you a list to pick from yet. What would you like to eat?"
    if r.kind == "order" and not r.has_anchor and r.pick is None and not just_asked:
        return "Happy to. What are you in the mood for: something spicy, something light, or a dish you already have in mind?"
    return None
