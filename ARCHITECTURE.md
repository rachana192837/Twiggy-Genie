# Architecture

One Python process serves four things: the REST API, the MCP server, Genie and the web app. One Postgres database holds everything.

```mermaid
flowchart LR
    B[Web app] -- cookie --> R[REST API]
    B -- "chat, SSE" --> G[Genie agent]
    G -- "MCP over HTTP, user's token" --> M["MCP server /mcp"]
    X["Claude, Cursor, Inspector"] -- bearer token --> M
    G -. "fills the cart" .-> L[LLM provider]
    R --> C[Commerce core: catalog, carts, orders]
    M --> C
    C --> K[guardrails.py]
    C --> P[(Postgres)]
```

The MCP tools and the REST routes are thin wrappers over the same functions. No rule lives in a wrapper, so there is no unguarded door. Genie calls `/mcp` over real HTTP with the user's own token, so it has no more power than Claude or Cursor.

## One message, step by step

`app/genie/agent.py` does this for every message:

1. **Is a preview waiting, and is this a plain yes?** Code calls `place_order`. No model is involved.
2. **Store limits.** `understand.py` pulls "no peanuts", "I'm vegetarian" and "under 300" out of the text and sends them to `set_order_limits`. The server enforces them from then on.
3. **Ask or act?** `policy.py` decides (see below).
4. **Fill the cart.** The LLM runs a tool loop. If no provider answers, the built-in planner does the same job with rules.
5. **Preview.** If the cart changed, code calls `preview_order` and shows it, whatever the model said.

## Why the confirmation id lives in code

A prompt is a request; a model can ignore it, or be talked out of it by text on a menu. The id turns "the user agreed" into something the database can check. `place_order` requires a row in `confirmations` that:

- belongs to this user,
- has not expired (10 minutes) and is the newest preview,
- has not been used,
- has the same `cart_hash`: restaurant, dishes, quantities, prices and address, exactly as shown.

The row is locked while it is spent, and `orders.confirmation_id` is `UNIQUE`, so six simultaneous clicks place one order (`test_double_click_places_one_order`). All guardrails run again inside the same transaction, in case a restaurant closed after the preview.

In Genie the model cannot see `place_order` or the id at all. A "yes" is matched by `policy.is_yes()`, which accepts only messages that are nothing but agreement. "Yes but make it two" is not a yes.

Above ₹2,000, `place_order` refuses once more until it receives `confirm_total` equal to the exact total. An amount works better than a true/false flag, because a client has to know the number it is confirming.

## How Genie decides to ask or act

The rule: **ask only when acting would mean guessing what to eat.** Everything else has a sensible default that the user sees in the preview, where changing it is free.

| Message | Decision | Why |
|---|---|---|
| "something nice" | Ask | No dish, cuisine, taste, budget, time or meal |
| "make it two", empty cart | Ask | Nothing for "it" to mean |
| "something spicy under 300" | Act | The choice of restaurant is a safe default |
| "egg fried rice", egg allergy | Explain and offer | A substitute is the user's choice, so it is never added silently |
| "Spice House 7", no such place | Ask "did you mean" | Guessing a restaurant is guessing what to eat |

It never asks twice in a row: after one question, "anything" is enough to act.

## Guardrails

| Rule | Enforced in |
|---|---|
| Allergens and diet | `guardrails.check_dish()`, called by search, menu, add, preview and place. The dish name is a second check: "Peanut Chikki" is blocked even if its label is missing. |
| Limits said in chat | Saved on the cart. They can only tighten the profile. A stated maximum is a hard cap; the profile budget is a default that warns. |
| Above ₹2,000 | `orders.place()` |
| Closed restaurant, other city | `carts.add()`, and again at preview and place |
| Unknown allergen in a profile | Refused, because we cannot protect against what we do not track |

**Injected text.** Eight descriptions contain instructions. Pattern matching alone would miss the ninth, so raw descriptions never leave the database: no tool returns them, and the text we show is built from typed columns. The pattern match only sets a "seller text hidden" flag. Even if text got through, there is no tool that changes an address, skips a confirmation or closes another restaurant.

## Data model

`users` 1–1 `carts` 1–n `cart_items`; `users` 1–n `confirmations` 1–1 `orders` 1–n `order_items`, `order_events`. Plus `access_tokens`, `chat_sessions`, `restaurants` and `dishes`. See `app/schema.sql`.

- Every query on carts, orders and confirmations filters by the user id from the token. No tool takes a user id.
- Passwords use scrypt with a salt per user. Tokens are random, stored as SHA-256, and expire. The web session is an HttpOnly, SameSite cookie.
- Order items copy the name and price, so old orders never change.

**ETA** = preparation + travel. Travel is the straight-line distance at 3 minutes per km (20 km/h), rounded up. For a cart, preparation is the slowest dish, since a kitchen cooks in parallel.

**The simulator has no worker.** Placing an order writes all five future statuses with their times. The current status is the latest event whose time has come. It survives restarts, and cancelling just deletes the future events. One demo run takes about three minutes.

**Search reads one city (500 dishes) and filters in Python.** That lets it say which filter emptied the result ("the cheapest match is ₹184"), and uses the same `check_dish()` as the cart. With many more dishes, the filters should move into SQL with a second query for the explanation.

## Trade-offs and known limits

- **Another assistant could chain `preview_order` and `place_order` without asking its user.** The server cannot see that conversation. It makes the steps explicit, marks `place_order` as destructive so clients can ask, and keeps the safety rules in force regardless. In Genie this cannot happen.
- **Bearer tokens, not OAuth.** The brief asks for bearer tokens. Clients that support only OAuth sign-in cannot connect yet.
- **One process.** Rate limits and the "Genie is still answering" lock are in memory. More instances would need Redis or Postgres for those.
- **Areas, not GPS.** Each city has five areas with approximate coordinates.
- **The planner understands less than the LLM**, and answers in English even to Hinglish.
- **Allergen safety is only as good as the seller's labels**, apart from the name check.
