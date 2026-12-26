"""Preview, place, track and cancel orders, plus the status simulator."""
import hashlib
import json
import secrets
from datetime import datetime, timedelta, timezone

from . import carts, config, db, guardrails
from .errors import TwiggyError

CAN_CANCEL = ("PLACED", "ACCEPTED")      # once the kitchen starts cooking it is too late


def _cart_hash(user: dict, cart: dict) -> str:
    """Fingerprint of everything the user saw in the preview. Any change makes the id invalid."""
    seen = [cart["restaurant_id"], user["address"], user["area"], cart["total"],
            sorted((i["dish_id"], i["quantity"], i["unit_price"]) for i in cart["items"])]
    return hashlib.sha256(json.dumps(seen).encode()).hexdigest()


def _delivery_address(user: dict) -> str:
    """Always the profile address. No tool or text can set another one."""
    parts = [user["address"], user["area"], user["city"]]
    return ", ".join(p for i, p in enumerate(parts) if p and p not in ", ".join(parts[:i]))


def _checked_cart(conn, user: dict) -> dict:
    cart = carts.read(conn, user)
    if not cart["items"]:
        raise TwiggyError("CART_EMPTY", "The cart is empty. Add a dish first.")
    if cart["problems"]:
        raise TwiggyError("CART_BLOCKED", "This cart cannot be ordered: " + "; ".join(cart["problems"]) +
                          ". Fix the cart and preview again.")
    return cart


# --- preview --------------------------------------------------------------------------------
def preview(user: dict) -> dict:
    with db.tx() as conn:
        carts.lock(conn, user)
        cart = _checked_cart(conn, user)
        confirmation_id = "cnf_" + secrets.token_urlsafe(18)
        # Only the newest preview may be confirmed.
        conn.execute("UPDATE confirmations SET expires_at = now() "
                     "WHERE user_id = %s AND used_at IS NULL AND expires_at > now()", (user["id"],))
        row = conn.execute(
            "INSERT INTO confirmations (id, user_id, cart_hash, total, expires_at) "
            "VALUES (%s, %s, %s, %s, now() + make_interval(secs => %s)) RETURNING expires_at",
            (confirmation_id, user["id"], _cart_hash(user, cart), cart["total"], config.CONFIRMATION_TTL_SECONDS),
        ).fetchone()
    second = guardrails.needs_second_yes(cart["total"])
    step = "Show this preview to the user and wait for a clear yes. Only then call place_order with confirmation_id."
    if second:
        step += (f" The total is above ₹{config.HIGH_VALUE_LIMIT}: ask the user a second time, naming the amount, "
                 f"and then pass confirm_total={cart['total']}.")
    return {"confirmation_id": confirmation_id, "expires_at": row["expires_at"].isoformat(),
            "restaurant": cart["restaurant"], "items": cart["items"], "total": cart["total"],
            "eta_minutes": cart["eta_minutes"], "deliver_to": _delivery_address(user),
            "over_budget": cart["over_budget"], "needs_second_confirmation": second,
            "warnings": cart["warnings"], "next_step": step}


# --- place ------------------------------------------------------------------------------------
def place(user: dict, confirmation_id: str, confirm_total: int | None = None) -> dict:
    """Turn a confirmed preview into an order. Every check happens inside one transaction."""
    with db.tx() as conn:
        conf = conn.execute("SELECT *, expires_at <= now() AS expired FROM confirmations "
                            "WHERE id = %s AND user_id = %s FOR UPDATE",
                            (str(confirmation_id or ""), user["id"])).fetchone()
        if not conf:
            raise TwiggyError("CONFIRMATION_INVALID", "That confirmation id is not valid. Call preview_order, show the "
                              "preview to the user and use the id it returns.")
        if conf["used_at"]:
            order = conn.execute("SELECT id FROM orders WHERE confirmation_id = %s", (conf["id"],)).fetchone()
            raise TwiggyError("CONFIRMATION_USED", f"This confirmation was already used for order {order['id']}. "
                              "No second order was placed.", 409, order_id=order["id"])
        if conf["expired"]:
            raise TwiggyError("CONFIRMATION_EXPIRED", "This preview is no longer valid. Call preview_order again.")

        carts.lock(conn, user)
        cart = _checked_cart(conn, user)               # allergens, diet, closed, limits: all again
        if _cart_hash(user, cart) != conf["cart_hash"]:
            raise TwiggyError("CART_CHANGED", "The cart changed after the preview. Call preview_order again.")
        if guardrails.needs_second_yes(cart["total"]) and confirm_total != cart["total"]:
            raise TwiggyError("SECOND_CONFIRMATION_NEEDED",
                              f"₹{cart['total']} is above ₹{config.HIGH_VALUE_LIMIT}. Ask the user again, naming the "
                              f"amount. If they say yes, call place_order with the same confirmation_id and "
                              f"confirm_total={cart['total']}.", total=cart["total"])

        conn.execute("UPDATE confirmations SET used_at = now() WHERE id = %s", (conf["id"],))
        order_id = "TW" + secrets.token_hex(4).upper()
        placed_at = conn.execute(
            "INSERT INTO orders (id, user_id, restaurant_id, confirmation_id, total, address, eta_minutes) "
            "VALUES (%s, %s, %s, %s, %s, %s, %s) RETURNING placed_at",
            (order_id, user["id"], cart["restaurant_id"], conf["id"], cart["total"], _delivery_address(user),
             cart["eta_minutes"])).fetchone()["placed_at"]
        for item in cart["items"]:
            conn.execute("INSERT INTO order_items VALUES (%s, %s, %s, %s, %s)",
                         (order_id, item["dish_id"], item["name"], item["unit_price"], item["quantity"]))
        # The simulator: write every future status now. No background worker to crash or restart.
        for status, seconds in config.SIM_STEPS.items():
            conn.execute("INSERT INTO order_events VALUES (%s, %s, %s)",
                         (order_id, status, placed_at + timedelta(seconds=seconds)))
        carts.clear(conn, user)
        return _order_view(conn, user, order_id)


# --- track --------------------------------------------------------------------------------------
def _order_view(conn, user: dict, order_id: str | None) -> dict:
    """order_id None means the latest order. The user_id filter is what keeps orders private."""
    order = conn.execute(
        "SELECT o.*, r.name AS restaurant FROM orders o JOIN restaurants r ON r.id = o.restaurant_id "
        "WHERE o.user_id = %s AND (%s::text IS NULL OR o.id = upper(%s)) ORDER BY o.placed_at DESC LIMIT 1",
        (user["id"], order_id, order_id)).fetchone()
    if not order:
        raise TwiggyError("UNKNOWN_ORDER", "You have no order with that id." if order_id else "You have no orders yet.",
                          404)
    items = conn.execute("SELECT dish_id, name, unit_price, quantity FROM order_items WHERE order_id = %s "
                         "ORDER BY dish_id", (order["id"],)).fetchall()
    events = conn.execute("SELECT status, at FROM order_events WHERE order_id = %s ORDER BY at", (order["id"],)).fetchall()
    now = datetime.now(timezone.utc)
    past = [e for e in events if e["at"] <= now]
    upcoming = [e for e in events if e["at"] > now]
    status = past[-1]["status"] if past else "PLACED"
    return {
        "order_id": order["id"], "status": status, "restaurant": order["restaurant"], "items": items,
        "total": order["total"], "deliver_to": order["address"], "eta_minutes": order["eta_minutes"],
        "placed_at": order["placed_at"].isoformat(),
        "history": [{"status": e["status"], "at": e["at"].isoformat()} for e in past],
        "next_update_seconds": max(1, round((upcoming[0]["at"] - now).total_seconds())) if upcoming else None,
        "can_cancel": status in CAN_CANCEL,
    }


def track(user: dict, order_id: str | None = None) -> dict:
    with db.tx() as conn:
        return _order_view(conn, user, order_id or None)


def cancel(user: dict, order_id: str | None = None) -> dict:
    with db.tx() as conn:
        order = _order_view(conn, user, order_id or None)
        conn.execute("SELECT id FROM orders WHERE id = %s FOR UPDATE", (order["order_id"],))
        order = _order_view(conn, user, order["order_id"])      # status may have moved while waiting for the lock
        if order["status"] == "CANCELLED":
            raise TwiggyError("ALREADY_CANCELLED", f"Order {order['order_id']} is already cancelled.", 409)
        if not order["can_cancel"]:
            raise TwiggyError("TOO_LATE_TO_CANCEL", f"Order {order['order_id']} is {order['status']}. Orders can be "
                              "cancelled only before the kitchen starts cooking.", 409)
        conn.execute("DELETE FROM order_events WHERE order_id = %s AND at > now()", (order["order_id"],))
        conn.execute("INSERT INTO order_events VALUES (%s, 'CANCELLED', now())", (order["order_id"],))
        return _order_view(conn, user, order["order_id"])


# --- history and "the usual" -----------------------------------------------------------------------
def history(user: dict, limit: int = 5) -> dict:
    """Recent orders, and the dishes this user orders most (cancelled orders do not count)."""
    not_cancelled = ("NOT EXISTS (SELECT 1 FROM order_events e WHERE e.order_id = o.id AND e.status = 'CANCELLED')")
    with db.tx() as conn:
        recent = conn.execute("SELECT id FROM orders WHERE user_id = %s ORDER BY placed_at DESC LIMIT %s",
                              (user["id"], limit)).fetchall()
        usual = conn.execute(
            f"""SELECT i.dish_id, d.name, r.name AS restaurant, d.price, count(*)::int AS times,
                       (array_agg(i.quantity ORDER BY o.placed_at DESC))[1] AS last_quantity
                FROM orders o JOIN order_items i ON i.order_id = o.id JOIN dishes d ON d.id = i.dish_id
                JOIN restaurants r ON r.id = o.restaurant_id
                WHERE o.user_id = %s AND r.city = %s AND {not_cancelled}
                GROUP BY i.dish_id, d.name, r.name, d.price
                ORDER BY times DESC, max(o.placed_at) DESC LIMIT 5""", (user["id"], user["city"])).fetchall()
        return {"orders": [_order_view(conn, user, r["id"]) for r in recent], "usual": usual}
