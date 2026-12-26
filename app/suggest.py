"""Opening suggestions from the time of day, the weather and past orders."""
import time
from datetime import datetime
from zoneinfo import ZoneInfo

import httpx
from fastapi.concurrency import run_in_threadpool

from . import carts, catalog, orders, profiles

IST = ZoneInfo("Asia/Kolkata")
_weather_cache: dict[str, tuple[float, str | None]] = {}

# (part of day, hours, dishes people order then)
DAY = [
    ("breakfast", range(5, 11), ["Idli Sambar", "Masala Dosa", "Rava Upma"]),
    ("lunch", range(11, 16), ["Veg Thali", "Jeera Rice", "Hyderabadi Chicken Biryani", "Chole Bhature"]),
    ("evening snack", range(16, 19), ["Pani Puri", "Vada Pav", "Bhel Puri", "Sprouts Chaat"]),
    ("dinner", range(19, 24), ["Butter Chicken", "Kadai Paneer", "Millet Khichdi", "Dal Makhani"]),
    ("late-night bite", range(0, 5), ["Chicken Kathi Roll", "Schezwan Fried Rice", "Pav Bhaji"]),
]
WEATHER = {
    "rainy": ["Pav Bhaji", "Vada Pav", "Medu Vada"],
    "hot": ["Fruit Custard", "Sprouts Chaat", "Quinoa Salad"],
    "cold": ["Dal Makhani", "Rogan Josh", "Gulab Jamun"],
}


def part_of_day(hour: int) -> tuple[str, list[str]]:
    return next((name, dishes) for name, hours, dishes in DAY if hour in hours)


async def weather(city: str) -> str | None:
    """'rainy', 'hot', 'cold' or None. Open-Meteo needs no key; any failure just means no weather hint."""
    cached = _weather_cache.get(city)
    if cached and time.monotonic() - cached[0] < 1800:
        return cached[1]
    _, lat, lng = profiles.locate(city, None)
    kind = None
    try:
        async with httpx.AsyncClient(timeout=2.5) as http:
            reply = await http.get("https://api.open-meteo.com/v1/forecast", params={
                "latitude": lat, "longitude": lng, "current": "temperature_2m,precipitation"})
            now = reply.raise_for_status().json()["current"]
        if now["precipitation"] > 0:
            kind = "rainy"
        elif now["temperature_2m"] >= 32:
            kind = "hot"
        elif now["temperature_2m"] <= 16:
            kind = "cold"
    except (httpx.HTTPError, KeyError, ValueError):
        pass
    _weather_cache[city] = (time.monotonic(), kind)
    return kind


def _orderable(user: dict, wanted: list[str]) -> list[str]:
    """Keep only dishes that are safe, open and in budget for this user right now."""
    limits = carts.get_limits(user)
    return [name for name in wanted if catalog.search(user, limits, query=name, limit=1)["restaurants"]]


async def for_user(user: dict) -> dict:
    meal, dishes = part_of_day(datetime.now(IST).hour)
    sky = await weather(user["city"])
    ideas = WEATHER.get(sky, []) + dishes
    names = await run_in_threadpool(_orderable, user, list(dict.fromkeys(ideas)))
    usual = (await run_in_threadpool(orders.history, user, 1))["usual"][:1]
    return {"meal": meal, "weather": sky, "dishes": names[:3], "usual": usual[0] if usual else None}
