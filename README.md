# API Homelab

A self-contained API platform running on Docker Compose, demonstrating production-quality patterns for API gateway management, observability, and multi-service orchestration.

## Architecture

```
                      ┌─────────────────────────────────────────┐
                      │           Kong API Gateway               │
  Client  ──:8080──►  │  key-auth · rate-limit · correlation-id  │
                      │  prometheus plugin → metrics on :8100    │
                      └────────┬──────────┬──────────┬──────────┘
                               │          │          │
                    /api/v1/users  /products  /weather
                               │          │          │
                          ┌────▼───┐ ┌────▼───┐ ┌───▼──────┐
                          │ users  │ │products│ │ weather  │
                          │  api   │ │  api   │ │  mock    │
                          └────┬───┘ └────┬───┘ └──────────┘
                               │          │
                          ┌────▼──────────▼────┐
                          │      PostgreSQL     │
                          └────────────────────┘

  ┌──────────────────────────────────────────────┐
  │                Observability                 │
  │  Prometheus ← scrapes Kong + all APIs        │
  │  Promtail  →  Loki  →  Grafana :3000         │
  └──────────────────────────────────────────────┘
```

## Stack

| Component | Image | Purpose |
|-----------|-------|---------|
| Kong | `kong:3.7.1` | API gateway — auth, rate-limiting, routing |
| Redis | `redis:7.2-alpine` | Kong rate-limit counter store |
| users-api | local build | FastAPI — full CRUD user management |
| products-api | local build | FastAPI — full CRUD product catalogue |
| weather-mock | local build | FastAPI — mock weather API with chaos endpoints |
| PostgreSQL | `postgres:16.3-alpine` | Persistent storage for users + products |
| Prometheus | `prom/prometheus:v2.53.0` | Metrics collection |
| Loki | `grafana/loki:3.1.0` | Log aggregation |
| Promtail | `grafana/promtail:3.1.0` | Docker log shipper → Loki |
| Grafana | `grafana/grafana:11.1.0` | Dashboards |

## Prerequisites

- Docker Engine ≥ 24 and Docker Compose v2
- `gh` CLI (only needed for the GitHub push step)
- Ports `8080`, `3000`, `9090` free on the host

## Quick Start

```bash
# 1. Clone / enter the directory
cd api-homelab

# 2. Configure secrets
cp .env.example .env
$EDITOR .env   # Set strong passwords for POSTGRES_PASSWORD and GF_SECURITY_ADMIN_PASSWORD

# 3. Build service images and start everything
docker compose up -d --build

# 4. Wait ~30 s for health checks to pass, then verify
docker compose ps

# 5. Open Grafana — no login required for read-only view
open http://localhost:3000
```

## Accessing Services

| Service | URL | Notes |
|---------|-----|-------|
| API Gateway | `http://localhost:8080` | All API requests go here |
| Grafana | `http://localhost:3000` | Anonymous viewer; admin via .env creds |
| Prometheus | `http://localhost:9090` | Direct Prometheus UI |
| Users API docs | `http://localhost:8080/api/v1/users/docs` | Via Kong (requires API key) |
| Products API docs | `http://localhost:8080/api/v1/products/docs` | Via Kong (requires API key) |
| Weather API docs | `http://localhost:8080/api/v1/weather/docs` | Via Kong (requires API key) |

## Making API Requests

All requests through Kong require the `x-api-key` header. The demo key from `.env.example`:

```bash
# Health check (no auth required — direct to service, bypassing Kong)
curl http://localhost:8080/api/v1/users/health

# List users (through Kong with API key)
curl -H "x-api-key: demo-api-key-abc123" http://localhost:8080/api/v1/users/

# Create a user
curl -X POST http://localhost:8080/api/v1/users/ \
  -H "x-api-key: demo-api-key-abc123" \
  -H "Content-Type: application/json" \
  -d '{"username": "alice", "email": "alice@example.com", "full_name": "Alice Smith"}'

# List products
curl -H "x-api-key: demo-api-key-abc123" http://localhost:8080/api/v1/products/

# Current weather
curl -H "x-api-key: demo-api-key-abc123" http://localhost:8080/api/v1/weather/current

# Trigger chaos (slow response — tests Kong timeout)
curl -H "x-api-key: demo-api-key-abc123" http://localhost:8080/api/v1/weather/chaos/slow
```

## Kong Configuration

Kong runs in **DB-less declarative mode** (`kong/kong.yml`). Changes take effect after:

```bash
docker exec api-kong kong reload
```

### Active plugins (global)

| Plugin | Config |
|--------|--------|
| `key-auth` | `x-api-key` header; stripped before forwarding upstream |
| `rate-limiting` | 60 req/min, 1000 req/hr per consumer; Redis-backed |
| `prometheus` | Status code, latency, bandwidth, upstream health metrics |
| `correlation-id` | Injects `X-Request-ID` UUID into every request/response |

## Observability

### Prometheus

Scrapes every 15 s from:
- `kong:8100/metrics` — gateway-level traffic, latencies, upstream health
- `users-api:8000/metrics`, `products-api:8000/metrics`, `weather-mock:8000/metrics` — per-service FastAPI metrics

```bash
# Reload Prometheus config without restart
curl -X POST http://localhost:9090/-/reload
```

### Loki + Promtail

Promtail reads container logs via the Docker socket and ships them to Loki. Only containers in the `api-homelab` compose project are scraped.

Useful LogQL queries:
```logql
# All errors across services
{compose_project="api-homelab"} |~ `(?i)error`

# Users API only
{compose_service="users-api"}

# Kong access logs
{compose_service="kong"}
```

### Grafana

The **API Homelab Overview** dashboard auto-provisions on startup with:
- Kong request rate, error rate, p50/p95/p99 latency
- Per-service uptime, request rate, and p95 latency
- Live log panels with error filtering and per-service views

## Useful Commands

```bash
# Tail logs for a specific service
docker compose logs -f users-api

# Rebuild a single service after code changes
docker compose up -d --build users-api

# Check all container health states
docker compose ps

# Destroy everything including volumes (clean slate)
docker compose down -v
```

## Security Notes

- `.env` is gitignored — never commit real secrets
- Kong hides API keys from upstream services (`hide_credentials: true`)
- Kong admin API is bound to `127.0.0.1` only, not port-mapped to host
- All FastAPI services run as a non-root `appuser`
- Grafana anonymous access is enabled for portfolio viewing — disable in `grafana/grafana.ini` for production
