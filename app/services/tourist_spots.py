"""Nearby tourist spots via OpenStreetMap Overpass API (free, no key)."""
import httpx
from app.config import settings

OVERPASS_URL = "https://overpass-api.de/api/interpreter"


async def nearby_attractions(radius_m: int = 5000, limit: int = 6) -> list[dict]:
    lat, lon = settings.hotel_latitude, settings.hotel_longitude
    query = f"""
    [out:json][timeout:15];
    (
      node["tourism"~"attraction|museum|viewpoint|artwork|gallery|zoo|theme_park"](around:{radius_m},{lat},{lon});
      way["tourism"~"attraction|museum|viewpoint|artwork|gallery|zoo|theme_park"](around:{radius_m},{lat},{lon});
    );
    out center {limit * 3};
    """
    try:
        async with httpx.AsyncClient(timeout=20) as c:
            r = await c.post(OVERPASS_URL, data={"data": query})
            r.raise_for_status()
            data = r.json()
    except Exception:
        return [{"name": "Ask our concierge for curated local recommendations",
                 "type": "info", "vicinity": ""}]

    out = []
    for el in data.get("elements", []):
        tags = el.get("tags", {})
        name = tags.get("name")
        if not name:
            continue
        out.append({"name": name, "type": tags.get("tourism", "attraction"),
                    "vicinity": tags.get("addr:street", "")})
        if len(out) >= limit:
            break
    return out or [{"name": "Ask our concierge for curated local recommendations",
                    "type": "info", "vicinity": ""}]
