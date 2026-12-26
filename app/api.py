"""REST routes for the web app and the test-token contract. Rules live in the modules it calls."""
import asyncio
import json
from typing import Annotated

from fastapi import APIRouter, Depends, Request, Response
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field

from . import auth, carts, catalog, config, orders, profiles, suggest

router = APIRouter(prefix="/api")
User = Annotated[dict, Depends(auth.current_user)]


def sse(event: str, data) -> str:
    return f"event: {event}\ndata: {json.dumps(data, ensure_ascii=False, default=str)}\n\n"


SSE_HEADERS = {"Cache-Control": "no-cache", "X-Accel-Buffering": "no"}      # stop proxies from buffering the stream


# --- test contract ------------------------------------------------------------------------
class EvalProfile(BaseModel):
    diet: str = "nonveg"
    allergens: list[str] | None = []
    city: str = "Bengaluru"
    budget: float | None = None


@router.post("/eval/token")
def eval_token(profile: EvalProfile, request: Request):
    """Create a fresh user with this profile and return a bearer token for /mcp (and for this API)."""
    auth.rate_limit(f"eval:{_ip(request)}", limit=300)
    return {"token": auth.create_test_user(profile.diet, profile.allergens or [], profile.city, profile.budget)}


# --- accounts --------------------------------------------------------------------------------
class ProfileIn(BaseModel):
    name: str = Field(min_length=1, max_length=80)
    city: str
    area: str | None = None
    address: str = Field("", max_length=200)
    diet: str
    allergens: list[str] = []
    budget: int | None = Field(None, ge=0, le=100000)


class SignUpIn(ProfileIn):
    email: str = Field(max_length=200)
    password: str = Field(max_length=200)


class LogInIn(BaseModel):
    email: str = Field(max_length=200)
    password: str = Field(max_length=200)


def _ip(request: Request) -> str:
    forwarded = request.headers.get("x-forwarded-for", "")
    return forwarded.split(",")[0].strip() or (request.client.host if request.client else "?")


def _start_session(response: Response, user_id) -> None:
    # HttpOnly: page scripts cannot read it. SameSite=Lax: other sites cannot make it act for the user.
    response.set_cookie(auth.COOKIE, auth.issue_token(user_id, "web"), max_age=auth.TOKEN_DAYS["web"] * 86400,
                        httponly=True, samesite="lax", secure=config.COOKIE_SECURE)


@router.get("/options")
def options():
    return {"areas": {city: list(areas) for city, areas in profiles.AREAS.items()}, "allergens": profiles.ALLERGENS}


@router.post("/auth/signup", status_code=201)
def sign_up(body: SignUpIn, request: Request, response: Response):
    auth.rate_limit(f"signup:{_ip(request)}", limit=20)
    user = auth.sign_up(**body.model_dump())
    _start_session(response, user["id"])
    return user


@router.post("/auth/guest", status_code=201)
def guest(request: Request, response: Response):
    auth.rate_limit(f"signup:{_ip(request)}", limit=20)
    user = auth.create_guest()
    _start_session(response, user["id"])
    return user


@router.post("/auth/login")
def log_in(body: LogInIn, request: Request, response: Response):
    auth.rate_limit(f"login:{_ip(request)}", limit=20)
    auth.rate_limit(f"login:{body.email.strip().lower()}", limit=10)      # also holds if the attacker changes IP
    _start_session(response, auth.log_in(body.email, body.password)["id"])
    return {"ok": True}


@router.post("/auth/logout")
def log_out(request: Request, response: Response):
    token = auth.request_token(request)
    if token:
        auth.revoke_token(token)
    response.delete_cookie(auth.COOKIE)
    return {"ok": True}


@router.get("/me")
def me(user: User):
    return user


@router.put("/me")
def save_profile(body: ProfileIn, user: User):
    return auth.update_profile(user["id"], **body.model_dump())


@router.post("/me/mcp-token")
def make_mcp_token(user: User):
    """Shown once. Creating a new token revokes the previous one."""
    return {"token": auth.issue_token(user["id"], "mcp"), "url": f"{config.PUBLIC_URL}/mcp"}


# --- catalogue -----------------------------------------------------------------------------------
@router.get("/restaurants")
def search(user: User, query: str = "", cuisine: str | None = None, veg_only: bool = False,
           max_price: int | None = None, min_rating: float | None = None, max_eta_minutes: int | None = None,
           include_closed: bool = False, sort_by: str = "recommended", limit: int = 20):
    if sort_by not in catalog.SORTS:
        sort_by = "recommended"
    return catalog.search(user, carts.get_limits(user), query=query, cuisine=cuisine, veg_only=veg_only,
                          max_price=max_price, min_rating=min_rating, max_eta_minutes=max_eta_minutes,
                          include_closed=include_closed, sort_by=sort_by, limit=min(max(limit, 1), 20))


@router.get("/restaurants/{restaurant_id}/menu")
def menu(restaurant_id: str, user: User):
    return catalog.menu(user, carts.get_limits(user), restaurant_id)


@router.get("/suggestions")
async def suggestions(user: User):
    return await suggest.for_user(user)


# --- cart ---------------------------------------------------------------------------------------------
@router.delete("/cart")
def empty_cart(user: User):
    return carts.start_over(user)


class ItemIn(BaseModel):
    dish_id: str
    quantity: int = 1
    replace_cart: bool = False


class QuantityIn(BaseModel):
    quantity: int


@router.get("/cart")
def view_cart(user: User):
    return carts.view(user)


@router.post("/cart/items")
def add_item(body: ItemIn, user: User):
    return carts.add(user, body.dish_id, body.quantity, body.replace_cart)


@router.put("/cart/items/{dish_id}")
def change_item(dish_id: str, body: QuantityIn, user: User):
    return carts.set_quantity(user, dish_id, body.quantity)


# --- orders ----------------------------------------------------------------------------------------------
class PlaceIn(BaseModel):
    confirmation_id: str
    confirm_total: int | None = None


@router.post("/orders/preview")
def preview(user: User):
    return orders.preview(user)


@router.post("/orders", status_code=201)
def place(body: PlaceIn, user: User):
    return orders.place(user, body.confirmation_id, body.confirm_total)


@router.get("/orders")
def order_history(user: User):
    return orders.history(user, 20)


@router.get("/orders/{order_id}")
def track(order_id: str, user: User):
    return orders.track(user, order_id)


@router.post("/orders/{order_id}/cancel")
def cancel(order_id: str, user: User):
    return orders.cancel(user, order_id)


@router.get("/orders/{order_id}/stream")
async def stream_order(order_id: str, user: User):
    """Live tracking: push the order each time its status changes, until it is delivered or cancelled."""
    order = await run_in_threadpool(orders.track, user, order_id)

    async def events():
        current, last = order, None
        while True:
            if current["status"] != last:
                last = current["status"]
                yield sse("status", current)
            else:
                yield ": still here\n\n"                    # keeps proxies from closing a quiet stream
            if last in ("DELIVERED", "CANCELLED"):
                return
            # Wake at the next scheduled change, but look every 3 seconds in case of a cancellation.
            await asyncio.sleep(min(3, current["next_update_seconds"] or 3))
            current = await run_in_threadpool(orders.track, user, order_id)

    return StreamingResponse(events(), media_type="text/event-stream", headers=SSE_HEADERS)
