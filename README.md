# AI Deal Verdict Microservice

A standalone, production-grade **FastAPI** microservice designed to sit behind price scrapers or e-commerce aggregators. It compares product offers across retailers, applies deterministic pre-AI guardrails, and generates strictly typed buying verdicts using **Google Gemini**, backed by a **two-tier Redis + PostgreSQL caching layer** and containerized with **Docker Compose**.

---

## Architecture

```text
Client / Aggregator
        │  (X-API-Key header)
        ▼
┌──────────────────────────────────────────┐
│           FastAPI Microservice           │
│  1. Timing-Safe API Key Auth             │
│  2. Deterministic Guardrails (0 ms)      │
│     • Filter out-of-stock offers         │
│     • Compute exact lowest price         │
└────────────────────┬─────────────────────┘
                     │
                     ▼
        ┌─────────────────────────┐
        │  L1 Cache: Redis (RAM)  │──── HIT (~5–20 ms) ────► Return Verdict
        │  24h TTL • Async Client │
        └────────────┬────────────┘
                     │ MISS (or graceful fallback if Redis is down)
                     ▼
        ┌─────────────────────────┐
        │ L2 Cache: Supabase (PG) │──── HIT (~1.29 s) ─────► Warm L1 & Return
        │ Composite Key + B-Tree  │
        └────────────┬────────────┘
                     │ MISS (new product / price or store changed)
                     ▼
        ┌─────────────────────────┐
        │   Google Gemini API     │──── ~13.7 s ───────────► Save L2 + L1 & Return
        │ Structured JSON + Retry │
        └─────────────────────────┘
```

---

## Performance Benchmarks

Measured end-to-end latency for `POST /api/v1/analyze-deal`:

| Cache Tier | Execution Path | Latency | Speedup |
| :--- | :--- | :--- | :--- |
| **Cache MISS** | Gemini AI inference + L2/L1 write | `13,709 ms` (measured) | Baseline |
| **L2 Cache HIT** | Supabase PostgreSQL lookup + L1 warm | `1,291 ms` (measured) | **>10× faster** |
| **L1 Cache HIT** | In-memory Redis lookup (`redis.asyncio`) | `~5–20 ms` (expected) | **>600× faster** |

> **Database Query Optimization:** Added a composite B-Tree index on `(product_name, created_at DESC)` to optimize recency-ordered history queries. Query execution plans verified via `EXPLAIN ANALYZE` — see [`docs/db-benchmark.md`](docs/db-benchmark.md).

---

## Key Engineering Features

- **Two-Tier Cache-Aside Architecture (Redis L1 + Supabase L2):** Normalizes cache keys using `product_name + cheapest_store + lowest_price_inr` (lowercased and trimmed) so any price or store change triggers a fresh AI evaluation without serving stale deals.
- **Graceful Degradation:** All Redis L1 operations are wrapped in fault-tolerant error handling — if Redis is unavailable, the service logs a warning and seamlessly falls back to Supabase L2 without dropping requests.
- **Deterministic Pre-AI Guardrails:** Filters out-of-stock offers and computes the exact lowest price in Python (`0 ms`, zero LLM cost) before invoking Gemini.
- **Timing-Safe Authentication:** Protects API endpoints (`/api/v1/analyze-deal` and `/api/v1/deals/history`) via `X-API-Key` header validation using `Depends(verify_api_key)` and `secrets.compare_digest` to prevent timing attacks.
- **Structured AI Outputs & Fallback Resilience:** Uses Google GenAI SDK with strict JSON schema constraints (`response_schema=AIDealVerdict`) to guarantee strictly typed outputs without brittle prompt parsing, plus sequential model fallback (`FALLBACK_MODELS`).
- **Production Containerization:** Multi-container **Docker Compose** setup with a non-root application user (`appuser`), internal Docker networking (Redis port not exposed publicly), and Redis healthchecks (`depends_on: condition: service_healthy`).
- **Interactive Documentation:** Built-in OpenAPI Swagger UI (`/docs`) and ReDoc (`/redoc`).
- **Automated Test Suite:** Unit and integration tests with `pytest` and FastAPI's `TestClient`, covering edge cases, validation errors, and mocked external AI calls.

---

## Tech Stack

- **Framework:** [FastAPI](https://fastapi.tiangolo.com/)
- **ASGI Server:** [Uvicorn](https://www.uvicorn.org/)
- **Data Validation:** [Pydantic v2](https://docs.pydantic.dev/)
- **L1 Cache:** [Redis 7](https://redis.io/) (`redis.asyncio`)
- **L2 Persistence & Cache:** [Supabase](https://supabase.com/) (PostgreSQL)
- **AI / LLM:** [Google GenAI SDK](https://github.com/google-gemini/google-genai) (Gemini)
- **Infrastructure:** [Docker](https://www.docker.com/) & Docker Compose
- **Testing:** [pytest](https://docs.pytest.org/) & [httpx](https://www.python-httpx.org/)

---

## Project Structure

```text
fast_api/
├── app/
│   ├── api/
│   │   └── routes/
│   │       └── deals.py          # Analyze deal & history routes (L1/L2 caching)
│   ├── core/
│   │   ├── config.py             # Environment settings (python-dotenv + os.getenv)
│   │   └── security.py           # Timing-safe X-API-Key verification
│   ├── db/
│   │   ├── redis_client.py       # Shared async Redis singleton
│   │   └── supabase.py           # Shared Supabase client singleton
│   ├── schemas/
│   │   └── deal.py               # Request & response Pydantic models
│   ├── services/
│   │   └── ai_service.py         # Gemini structured output + fallback logic
│   └── main.py                   # FastAPI app entrypoint & healthcheck
├── docs/
│   └── db-benchmark.md           # PostgreSQL EXPLAIN ANALYZE benchmarks
├── Dockerfile                    # Non-root Python 3.12-slim container
├── docker-compose.yml            # FastAPI + Redis orchestration with healthcheck
├── requirements.txt              # Python dependencies
├── test_main.py                  # Automated unit & integration tests
├── .env.example                  # Template for environment variables
├── .dockerignore                 # Docker build context exclusions
├── .gitignore                    # Git ignore configuration
└── README.md                     # Project documentation
```

---

## Getting Started

### 1. Prerequisites

- [Docker](https://www.docker.com/) & Docker Compose (recommended), **or** Python 3.10+ (Docker uses Python 3.12)
- A [Google Gemini API Key](https://aistudio.google.com/app/apikey)
- A [Supabase](https://supabase.com/) project with an `analyzed_deals` table

### 2. Configure Environment Variables

Create a `.env` file in the project root (you can start from `.env.example`):

```bash
cp .env.example .env
```

Set the required variables:

```env
GEMINI_API_KEY=your_gemini_api_key
SUPABASE_URL=your_supabase_project_url
SUPABASE_KEY=your_supabase_anon_or_service_key
APP_API_KEY=your_secret_api_key
REDIS_URL=redis://redis:6379
```

*(When running with Docker Compose, `REDIS_URL=redis://redis:6379` is also injected automatically by `docker-compose.yml`.)*

### 3. Run with Docker Compose (Recommended)

Starts both the Redis L1 cache (with healthcheck) and the FastAPI service:

```bash
docker compose up --build
```

- **Interactive API Docs (Swagger UI):** `http://localhost:8000/docs`
- **ReDoc:** `http://localhost:8000/redoc`
- **Health Check:** `http://localhost:8000/health`

### 4. Run Locally (Without Docker)

```bash
python3 -m venv venv
source venv/bin/activate  # On Windows: venv\Scripts\activate
pip install -r requirements.txt
uvicorn app.main:app --reload
```

*(Ensure a local Redis instance is running on `localhost:6379`, or omit `REDIS_URL` to use the default `redis://localhost:6379`.)*

---

## Running Automated Tests

```bash
pytest -v
```

Tests cover:
- Health check endpoint verification
- Deterministic cheapest price selection among in-stock offers
- Out-of-stock error handling (`400 Bad Request`)
- Payload schema validation (`422 Unprocessable Entity`)
- Mocked AI model response parsing and latency recording

---

## API Reference

### 1. Health Check

- **Endpoint:** `GET /health`
- **Response (`200 OK`):**

```json
{
  "status": "ok"
}
```

### 2. Analyze Deal

- **Endpoint:** `POST /api/v1/analyze-deal`
- **Headers:**
  - `Content-Type: application/json`
  - `X-API-Key: <your_app_api_key>`

#### Request Body

```json
{
  "product_name": "Apple iPhone 15 (128 GB)",
  "offers": [
    { "store_name": "Amazon India", "price_inr": 69999.0, "in_stock": true },
    { "store_name": "Flipkart", "price_inr": 66999.0, "in_stock": true },
    { "store_name": "Croma", "price_inr": 65999.0, "in_stock": false }
  ]
}
```

#### Response Body (`200 OK`)

```json
{
  "product": "Apple iPhone 15 (128 GB)",
  "cheapest_store": "Flipkart",
  "lowest_price_inr": 66999.0,
  "ai_verdict": {
    "buy_score": 8,
    "headline": "Solid Deal on Base Flagship with Good Flipkart Pricing",
    "pros": [
      "Cheapest currently in-stock option across analyzed stores",
      "Noticeable price cut below standard Indian retail MRP"
    ],
    "cons": [
      "128 GB internal storage may feel restrictive without cloud storage",
      "Better bank card promotions may appear during seasonal sales"
    ]
  },
  "latency_ms": 18.42
}
```

#### Common Error Responses

- `400 Bad Request` — All submitted offers are out of stock
- `401 Unauthorized` — Missing or invalid `X-API-Key` header
- `422 Unprocessable Entity` — Request payload failed validation
- `502 Bad Gateway` — All configured Gemini models failed

### 3. Deal History

- **Endpoint:** `GET /api/v1/deals/history`
- **Headers:**
  - `X-API-Key: <your_app_api_key>`
- **Query Parameters:**
  - `product_name` *(optional)* — filter by exact product name
  - `limit` *(optional, default `10`, range `1–100`)* — max records returned
- **Description:** Returns previously analyzed deals ordered by recency using the `(product_name, created_at DESC)` composite B-Tree index — see [`docs/db-benchmark.md`](docs/db-benchmark.md).
