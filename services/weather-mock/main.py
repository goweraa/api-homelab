"""
Weather Mock API
================
Simulates a third-party weather data provider. Demonstrates:
  - Consuming and transforming external API responses (mocked)
  - API versioning via URL prefix
  - Chaos engineering endpoints for troubleshooting demos:
      GET  /api/v1/weather/chaos/slow    — simulates upstream latency
      GET  /api/v1/weather/chaos/error   — returns a specified HTTP error code
      GET  /api/v1/weather/chaos/flaky   — random failures at a configurable rate
      POST /api/v1/weather/chaos/toggle  — global circuit-breaker toggle
  - Prometheus metrics to make chaos events visible in Grafana
  - How to reproduce common API issues for employer demos:
      * Timeout: hit /chaos/slow?delay=12 (Kong timeout is 15s)
      * 500 flood: hit /chaos/error?code=500 repeatedly, watch error rate spike
      * Rate limit: hit any endpoint >60 times/min (Kong will return 429)
"""
import asyncio
import logging
import random
from datetime import datetime, timezone

from fastapi import FastAPI, HTTPException, Query, status
from fastapi.middleware.cors import CORSMiddleware
from prometheus_fastapi_instrumentator import Instrumentator
from pydantic import BaseModel

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s — %(message)s")
logger = logging.getLogger("weather-mock")

# ── Global chaos state ─────────────────────────────────────────────────────────
# Toggle with POST /api/v1/weather/chaos/toggle
_chaos_mode_enabled = False

# ── Static mock data ───────────────────────────────────────────────────────────

CITIES: dict[str, dict] = {
    "london": {"city": "London", "country": "GB", "lat": 51.51, "lon": -0.13, "timezone": "Europe/London"},
    "new-york": {"city": "New York", "country": "US", "lat": 40.71, "lon": -74.01, "timezone": "America/New_York"},
    "tokyo": {"city": "Tokyo", "country": "JP", "lat": 35.69, "lon": 139.69, "timezone": "Asia/Tokyo"},
    "sydney": {"city": "Sydney", "country": "AU", "lat": -33.87, "lon": 151.21, "timezone": "Australia/Sydney"},
    "cape-town": {"city": "Cape Town", "country": "ZA", "lat": -33.93, "lon": 18.42, "timezone": "Africa/Johannesburg"},
    "kigali": {"city": "Kigali", "country": "RW", "lat": -1.95, "lon": 30.06, "timezone": "Africa/Kigali"},
    "berlin": {"city": "Berlin", "country": "DE", "lat": 52.52, "lon": 13.41, "timezone": "Europe/Berlin"},
    "dubai": {"city": "Dubai", "country": "AE", "lat": 25.20, "lon": 55.27, "timezone": "Asia/Dubai"},
}

CONDITIONS = ["clear sky", "few clouds", "scattered clouds", "light rain", "heavy rain", "thunderstorm", "snow", "mist", "fog"]

FORECAST_DESCRIPTIONS = [
    "Partly cloudy with a chance of rain in the afternoon.",
    "Clear skies expected throughout the day.",
    "Strong winds from the west, gusts up to 60 km/h.",
    "Dense fog in the morning, clearing by noon.",
    "Thunderstorms likely in the evening.",
]


def _mock_current(city_slug: str) -> dict:
    """Generates deterministic-ish weather data from city name seed."""
    meta = CITIES[city_slug]
    seed = sum(ord(c) for c in city_slug)
    random.seed(seed + datetime.now().hour)
    return {
        "city": meta["city"],
        "country": meta["country"],
        "coordinates": {"lat": meta["lat"], "lon": meta["lon"]},
        "timezone": meta["timezone"],
        "timestamp": datetime.now(timezone.utc).isoformat(),
        "weather": {
            "condition": CONDITIONS[seed % len(CONDITIONS)],
            "temperature_c": round(random.uniform(-5, 40), 1),
            "feels_like_c": round(random.uniform(-8, 42), 1),
            "humidity_pct": random.randint(30, 95),
            "wind_speed_kmh": round(random.uniform(0, 80), 1),
            "wind_direction": random.choice(["N", "NE", "E", "SE", "S", "SW", "W", "NW"]),
            "visibility_km": round(random.uniform(1, 30), 1),
            "uv_index": random.randint(0, 11),
            "pressure_hpa": random.randint(990, 1030),
        },
        "source": "weather-mock-api",
        "cache_ttl_seconds": 300,
    }


def _mock_forecast(city_slug: str, days: int) -> dict:
    meta = CITIES[city_slug]
    seed = sum(ord(c) for c in city_slug)
    random.seed(seed)
    daily = []
    for i in range(days):
        daily.append({
            "day_offset": i + 1,
            "condition": random.choice(CONDITIONS),
            "temp_high_c": round(random.uniform(5, 40), 1),
            "temp_low_c": round(random.uniform(-5, 20), 1),
            "rain_probability_pct": random.randint(0, 100),
            "summary": random.choice(FORECAST_DESCRIPTIONS),
        })
    return {
        "city": meta["city"],
        "country": meta["country"],
        "forecast_days": days,
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "daily": daily,
    }


# ── Pydantic Schemas ───────────────────────────────────────────────────────────

class WeatherResponse(BaseModel):
    city: str
    country: str
    coordinates: dict
    timezone: str
    timestamp: str
    weather: dict
    source: str
    cache_ttl_seconds: int


class ForecastResponse(BaseModel):
    city: str
    country: str
    forecast_days: int
    generated_at: str
    daily: list[dict]


class HealthResponse(BaseModel):
    status: str
    service: str
    chaos_mode: bool


class ChaosStatusResponse(BaseModel):
    chaos_mode_enabled: bool
    message: str


# ── App ────────────────────────────────────────────────────────────────────────

app = FastAPI(
    title="Weather Mock API",
    version="1.0.0",
    description="""
## Weather Mock API

Simulates a third-party weather data provider.

### Normal Endpoints
- `GET /api/v1/weather/{city}` — current conditions
- `GET /api/v1/weather/{city}/forecast` — multi-day forecast

**Supported cities**: london, new-york, tokyo, sydney, cape-town, kigali, berlin, dubai

### Chaos Endpoints (for troubleshooting demos)
Use these to reproduce real-world API failure scenarios and watch them appear in Grafana:

| Endpoint | What it demonstrates |
|---|---|
| `/chaos/slow?delay=N` | Upstream latency, Kong timeout behaviour |
| `/chaos/error?code=500` | Error rate spikes, alerting thresholds |
| `/chaos/flaky?fail_rate=0.5` | Intermittent failures, retry logic |
| `POST /chaos/toggle` | Circuit-breaker simulation — all endpoints fail |

### Authentication
Add header `x-api-key: demo-api-key-abc123` when calling through Kong.
    """,
)

app.add_middleware(CORSMiddleware, allow_origins=["*"], allow_methods=["*"], allow_headers=["*"])
Instrumentator().instrument(app).expose(app, include_in_schema=False)


# ── Health ─────────────────────────────────────────────────────────────────────

@app.get("/health", response_model=HealthResponse, tags=["Health"])
def health_check():
    return {"status": "healthy", "service": "weather-mock", "chaos_mode": _chaos_mode_enabled}


# ── Weather Endpoints ──────────────────────────────────────────────────────────

@app.get(
    "/api/v1/weather/{city}",
    response_model=WeatherResponse,
    summary="Current weather",
    tags=["Weather"],
)
async def get_current_weather(city: str):
    """
    Returns current weather conditions for the specified city.
    If global chaos mode is enabled (`POST /chaos/toggle`), all requests fail with 503.
    """
    if _chaos_mode_enabled:
        logger.warning("chaos=global_mode_active endpoint=current_weather city=%s", city)
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Service temporarily unavailable — chaos mode is active. POST /api/v1/weather/chaos/toggle to disable.",
        )

    city_slug = city.lower()
    if city_slug not in CITIES:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"City '{city}' not found. Supported: {', '.join(CITIES.keys())}",
        )

    logger.info("Returning weather for city=%s", city_slug)
    return _mock_current(city_slug)


@app.get(
    "/api/v1/weather/{city}/forecast",
    response_model=ForecastResponse,
    summary="Weather forecast",
    tags=["Weather"],
)
async def get_forecast(
    city: str,
    days: int = Query(default=5, ge=1, le=14, description="Number of forecast days (1–14)"),
):
    """Returns a multi-day weather forecast. Max 14 days."""
    if _chaos_mode_enabled:
        raise HTTPException(status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail="Chaos mode active.")

    city_slug = city.lower()
    if city_slug not in CITIES:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=f"City '{city}' not found.")

    return _mock_forecast(city_slug, days)


@app.get("/api/v1/weather/cities/supported", summary="List supported cities", tags=["Weather"])
def list_cities():
    """Returns all cities supported by this mock API."""
    return [
        {"slug": slug, "city": meta["city"], "country": meta["country"]}
        for slug, meta in CITIES.items()
    ]


# ── Chaos Endpoints ────────────────────────────────────────────────────────────

@app.get(
    "/api/v1/weather/chaos/slow",
    summary="Simulate slow upstream",
    tags=["Chaos Engineering"],
)
async def chaos_slow(
    delay: float = Query(default=5.0, ge=0.1, le=30.0, description="Delay in seconds before responding"),
):
    """
    Sleeps for `delay` seconds before returning a response.

    **Demo**: Set `delay=12` and watch Kong return a 504 Gateway Timeout.
    Kong's read_timeout for the weather service is 15s. This simulates a
    slow third-party API and shows how Kong protects your clients.
    """
    logger.warning("chaos=slow delay=%.1fs", delay)
    await asyncio.sleep(delay)
    return {
        "message": f"Responded after {delay}s artificial delay.",
        "chaos_type": "slow_response",
        "delay_seconds": delay,
        "tip": "Set delay >= 15 to trigger Kong's upstream read timeout (504).",
    }


@app.get(
    "/api/v1/weather/chaos/error",
    summary="Return a specific HTTP error",
    tags=["Chaos Engineering"],
)
def chaos_error(
    code: int = Query(default=500, description="HTTP status code to return (4xx or 5xx)"),
    message: str = Query(default="Simulated upstream error", description="Error message"),
):
    """
    Returns any HTTP error status code you specify.

    **Demo**: Hit this endpoint 10 times and watch the error rate panel in
    Grafana spike. Set up a Grafana alert for error_rate > 5% to see alerting fire.
    Useful codes: 500 (server error), 502 (bad gateway), 503 (unavailable), 429 (rate limited).
    """
    if code < 400 or code > 599:
        raise HTTPException(status_code=422, detail="code must be between 400 and 599")
    logger.error("chaos=forced_error code=%d message=%s", code, message)
    raise HTTPException(status_code=code, detail=f"[CHAOS] {message}")


@app.get(
    "/api/v1/weather/chaos/flaky",
    summary="Intermittent random failures",
    tags=["Chaos Engineering"],
)
def chaos_flaky(
    fail_rate: float = Query(default=0.5, ge=0.0, le=1.0, description="Failure probability 0.0–1.0"),
    error_code: int = Query(default=503, description="HTTP status code when failing"),
):
    """
    Randomly fails `fail_rate` proportion of requests.

    **Demo**: Set fail_rate=0.5 and loop this endpoint 50 times with a shell loop:
    `for i in $(seq 50); do curl -s http://localhost:8000/api/v1/weather/chaos/flaky -H 'x-api-key: demo-api-key-abc123'; done`
    Watch the Grafana error rate panel show ~50% errors.
    """
    if random.random() < fail_rate:
        logger.warning("chaos=flaky_failure fail_rate=%.2f", fail_rate)
        raise HTTPException(status_code=error_code, detail=f"[CHAOS] Flaky failure (rate={fail_rate})")

    logger.info("chaos=flaky_success fail_rate=%.2f", fail_rate)
    return {
        "status": "success",
        "message": "Request succeeded (this time).",
        "fail_rate": fail_rate,
        "chaos_type": "flaky",
    }


@app.post(
    "/api/v1/weather/chaos/toggle",
    response_model=ChaosStatusResponse,
    summary="Toggle global chaos mode",
    tags=["Chaos Engineering"],
)
def chaos_toggle():
    """
    Toggles global chaos mode ON/OFF. When enabled, ALL weather endpoints
    return 503. Call this endpoint again to re-enable normal operation.

    **Demo**: Toggle chaos ON, then show clients receiving 503. Toggle OFF to restore.
    This simulates a full upstream provider outage — discuss retry strategies,
    circuit breakers, and fallback caching with your interviewer.
    """
    global _chaos_mode_enabled
    _chaos_mode_enabled = not _chaos_mode_enabled
    state = "ENABLED" if _chaos_mode_enabled else "DISABLED"
    logger.warning("chaos=global_toggle new_state=%s", state)
    return {
        "chaos_mode_enabled": _chaos_mode_enabled,
        "message": f"Global chaos mode is now {state}. All weather endpoints will {'return 503' if _chaos_mode_enabled else 'respond normally'}.",
    }
