# Tomato Live — Food Order Dispatch & Real-Time Tracking System

A production-quality backend system for **Tomato Live**, built with **FastAPI**, **SQLAlchemy 2.0**, **PostgreSQL**, **Redis (GEO + Pub/Sub)**, and **Celery + Celery Beat**. It supports the complete food delivery lifecycle from idempotent order creation and HMAC-signed payment webhooks to concurrency-safe asynchronous rider dispatch, Server-Sent Events (SSE) live tracking, and tool-grounded AI customer support.

---

## 1. Problem Statement

Modern food delivery platforms require:
- Strict order state transitions enforced with payment verification before restaurant acceptance.
- Low-latency rider GPS ingestion (every 5 seconds) without saturating relational storage.
- Asynchronous, proximity-based rider dispatch with 30-second offer windows and automatic reassignment.
- Zero double assignments and zero rider capacity violations under concurrent load.
- Real-time order status, rider location, and ETA streaming to customers.
- Verifiable payment webhooks and hallucination-free customer support grounded in live database state.

---

## 2. Architecture Overview

```
                    +-----------------------+
                    |   FastAPI (API + SSE) |
                    +-----------+-----------+
                                |
          +---------------------+---------------------+
          |                                           |
          v                                           v
+-------------------+                       +-------------------+
|    PostgreSQL     |                       |       Redis       |
| - ACID Orders     |                       | - GEO Rider Index |
| - Row Locks (FOR  |                       | - Pub/Sub Streams |
|   UPDATE)         |                       | - Dispatch Locks  |
| - Unique & Check  |                       | - Rate Limiting   |
|   Constraints     |                       | - Celery Broker   |
+-------------------+                       +---------+---------+
                                                      |
                                    +-----------------+-----------------+
                                    |                                   |
                                    v                                   v
                          +-------------------+               +-------------------+
                          |   Celery Worker   |               |    Celery Beat    |
                          | - Async Dispatch  |               | - Offline Sweep   |
                          | - Offer Timeout   |               | - Stale Offer     |
                          +-------------------+               +-------------------+
```

---

## 3. Technology Stack

- **Backend**: Python 3.12+, FastAPI, Pydantic v2, SQLAlchemy 2.0, Alembic
- **Database**: PostgreSQL 16 (with SQLite WAL support for local/isolated tests)
- **Cache, GEO & Pub/Sub**: Redis 7 (`GEOADD`/`GEORADIUS`, `Pub/Sub`, distributed locks)
- **Task Queue & Scheduler**: Celery 5 + Celery Beat
- **Auth & Security**: JWT (`PyJWT`), Argon2id (`pwdlib[argon2]`), RBAC (`CUSTOMER`, `RESTAURANT`, `RIDER`, `ADMIN`)
- **Real-Time**: Server-Sent Events (`StreamingResponse` + async Redis Pub/Sub)
- **Testing**: Pytest, HTTPX, `fakeredis`, multi-threaded race-condition tests
- **Deployment**: Docker, Docker Compose, Render (`render.yaml`)

---

## 4. Project Folder Structure

```
tomato-live/
├── app/
│   ├── main.py
│   ├── config.py
│   ├── database.py
│   ├── dependencies.py
│   ├── models/         # SQLAlchemy 2.0 relational models & constraints
│   ├── schemas/        # Pydantic request/response contracts
│   ├── api/            # FastAPI routers (auth, orders, riders, tracking, payments, support, eval)
│   ├── services/       # Domain services (dispatch, order, location, eta, payment, support, tracking)
│   ├── workers/        # Celery app, dispatch worker, offer timeout worker, offline sweeper
│   ├── core/           # Security, permissions, exceptions, rate-limit middleware
│   └── utils/          # Haversine geo math, coordinate validators, HMAC signatures
├── migrations/         # Alembic migration scripts
├── scripts/            # Admin creation, seed data, and 200-order load simulator
├── tests/              # Unit, integration, SSE, webhook, AI, and 100-rider race tests
├── Dockerfile
├── docker-compose.yml
├── render.yaml
├── requirements.txt
├── pytest.ini
├── .env.example
└── README.md
```

---

## 5. Installation & Environment Configuration

```bash
python -m venv .venv
# Windows
.\.venv\Scripts\Activate.ps1
# Linux / macOS
source .venv/bin/activate

pip install -r requirements.txt
cp .env.example .env
```

Key environment variables in `.env.example`:
- `DATABASE_URL`: PostgreSQL connection string (`postgresql+psycopg://postgres:postgres@localhost:5432/tomato_live`)
- `REDIS_URL`: Redis URL (`redis://localhost:6379/0`)
- `CELERY_BROKER_URL` / `CELERY_RESULT_BACKEND`: Redis DBs `1` and `2`
- `PAYMENT_WEBHOOK_SECRET`: `whsec_aiopen_r2_test`
- `ENABLE_EVAL_ENDPOINTS`: `true` (set `false` in production when evaluation hooks should be disabled)
- `DISPATCH_RADIUS_KM=5`, `MAX_DISPATCH_RADIUS_KM=15`, `OFFER_TIMEOUT_SECONDS=30`, `RIDER_OFFLINE_SECONDS=60`
- `AI_API_KEY` / `AI_MODEL`: Optional OpenAI-compatible key; deterministic database-tool fallback runs automatically when unset.

---

## 6. Docker Setup

Start all 5 services (PostgreSQL, Redis, FastAPI API, Celery Worker, Celery Beat):

```bash
docker compose up --build -d
```

Check health:
```bash
curl http://localhost:8000/api/health
```

---

## 7. Database Migrations & Seeding

Run Alembic migrations:
```bash
alembic upgrade head
```

Create an admin user and seed sample data:
```bash
python scripts/create_admin.py
python scripts/seed_data.py
```

---

## 8. Running Services Locally

Start FastAPI:
```bash
uvicorn app.main:app --host 0.0.0.0 --port 8000 --reload
```

Start Celery Worker:
```bash
celery -A app.workers.celery_app worker --loglevel=info --concurrency=4
```

Start Celery Beat:
```bash
celery -A app.workers.celery_app beat --loglevel=info
```

Interactive Swagger docs: `http://localhost:8000/docs`

---

## 9. API Endpoints

### Authentication (`/api/auth`)
- `POST /api/auth/register` — Register `CUSTOMER`, `RESTAURANT`, `RIDER`, or `ADMIN`
- `POST /api/auth/login` — Authenticate and receive JWT token
- `GET /api/auth/me` — Inspect current authenticated user

### Orders (`/api/orders`, `/api/restaurants`)
- `POST /api/orders` — Create order (Customer JWT + `Idempotency-Key` header required)
- `POST /api/orders/{id}/status` — Transition state (`ACCEPTED`, `READY`, `PICKED_UP`, `DELIVERED`, `CANCELLED`)
- `GET /api/orders/{id}` — Retrieve order (`id`, `status`, `total`, items, ETA)
- `GET /api/restaurants/{id}/orders` — List orders for a restaurant

### Riders (`/api/riders`)
- `POST /api/riders/{id}/location` — Ingest 5s rider GPS ping into Redis GEO & selective DB checkpoints
- `GET /api/riders/{id}/offers` — List active non-expired offers (`{"offers": [{"offer_id", "order_id"}]}`)
- `POST /api/riders/{id}/offers/{offerId}/accept` — Atomically accept offer
- `POST /api/riders/{id}/offers/{offerId}/reject` — Reject offer and immediately trigger next-rider dispatch

### Tracking, Payments, AI Support & Ops
- `GET /api/orders/{id}/track` — Real-time Server-Sent Events (SSE) stream
- `POST /api/payments/webhook` — HMAC-SHA256 signed, idempotent payment webhook
- `POST /api/support/ask` — Tool-backed AI support with delay classification
- `POST /api/eval/actors` — Automated evaluation actor/token provisioning (gated by `ENABLE_EVAL_ENDPOINTS`)
- `GET /api/health` — Service liveness
- `GET /api/admin/metrics` — Admin operational metrics

---

## 10. Example Usage & Signature Generation

### Register & Place Order
```bash
curl -X POST http://localhost:8000/api/auth/register \
  -H "Content-Type: application/json" \
  -d '{"email":"alice@example.com","password":"Password123!","full_name":"Alice","role":"CUSTOMER"}'

curl -X POST http://localhost:8000/api/orders \
  -H "Authorization: Bearer <CUSTOMER_JWT>" \
  -H "Idempotency-Key: order-req-001" \
  -H "Content-Type: application/json" \
  -d '{"restaurant_id":"<RESTAURANT_UUID>","items":[{"name":"Tomato Signature Bowl","quantity":2}]}'
```

### Payment Webhook Signature (`HMAC-SHA256`)
```python
import hashlib, hmac, json, time

secret = "whsec_aiopen_r2_test"
body = json.dumps({
    "id": "payment_event_123",
    "type": "payment.succeeded",
    "data": {"order_id": "<ORDER_UUID>", "amount": 500.00}
}).encode("utf-8")
ts = int(time.time())
sig = hmac.new(secret.encode(), f"{ts}.".encode() + body, hashlib.sha256).hexdigest()
header = f"t={ts},v1={sig}"
```

```bash
curl -X POST http://localhost:8000/api/payments/webhook \
  -H "Content-Type: application/json" \
  -H "X-Signature: t=1735200000,v1=<hex_digest>" \
  -d '{"id":"payment_event_123","type":"payment.succeeded","data":{"order_id":"<ORDER_UUID>","amount":500.00}}'
```

---

## 11. Real-Time SSE Tracking (`GET /api/orders/{id}/track`)

```bash
curl -N -H "Authorization: Bearer <CUSTOMER_JWT>" http://localhost:8000/api/orders/<ORDER_UUID>/track
```

Example event-stream output:
```text
event: order_status
data: {"order_id": "123", "status": "PICKED_UP"}

event: rider_location
data: {"lat": 17.3850, "lng": 78.4867}

event: eta_update
data: {"eta_minutes": 12}

event: heartbeat
data: {"order_id": "123"}
```

---

## 12. Dispatch Workflow, Concurrency & Offline Detection

### Dispatch Workflow
1. Restaurant transitions order `ACCEPTED -> READY`.
2. FastAPI commits the state transition and enqueues `dispatch_order_task.delay(order_id)` without executing assignment inside the HTTP handler.
3. Celery worker acquires a Redis distributed lock (`dispatch_lock:{order_id}`) and queries Redis GEO (`GEORADIUS`) starting at `5 km`, expanding up to `15 km`.
4. Nearest online rider with `active_orders_count < capacity` receives a `PENDING` `RiderOffer` valid for `30 seconds`, and a delayed timeout task (`expire_offer_task`) is scheduled.
5. Rejection immediately re-dispatches; timeout expires the offer and assigns the next nearest rider.

### How Double Assignment & Late Acceptance Are Prevented
1. **Row-level locking**: PostgreSQL `SELECT ... FOR UPDATE` locks the `orders`, `riders`, and `rider_offers` rows inside an ACID transaction.
2. **Expiration guard**: If `offer.expires_at <= now`, the offer is marked `EXPIRED`, committed, and rejected with `HTTP 409 (OFFER_EXPIRED)`.
3. **Atomic conditional updates**:
   - `UPDATE riders SET active_orders_count = active_orders_count + 1 WHERE id = :id AND active_orders_count < capacity AND is_online = true`
   - `UPDATE orders SET rider_id = :rider_id WHERE id = :order_id AND rider_id IS NULL AND status = 'READY'`
   - `UPDATE rider_offers SET status = 'ACCEPTED' WHERE id = :offer_id AND status = 'PENDING'`
4. **Database constraints**:
   - `rider_assignments.order_id` has a `UNIQUE` constraint — physically impossible for two riders to hold an active assignment for the same order.
   - `riders` enforces `CHECK (active_orders_count >= 0 AND active_orders_count <= capacity)`.
   - `rider_offers` has a partial unique index on `(order_id, rider_id) WHERE status = 'PENDING'` to block duplicate active offers.

### Rider Offline Detection
- Riders ping `POST /api/riders/{id}/location` every 5 seconds, updating Redis GEO (`riders:geo`), Redis metadata hash, and `riders.last_seen` (while only inserting persistent `rider_locations` checkpoints every >= 60s or >= 200m moved).
- Celery Beat runs `mark_offline_riders_task` every 15 seconds, marking any rider with `last_seen < now - 60s` as `is_online = False` and removing them from Redis GEO (`ZREM`).

---

## 13. AI Customer Support

`POST /api/support/ask` always invokes database tools:
- `get_order_details(order_id)`
- `get_rider_location(order_id)`
- `get_order_status_history(order_id)`
- `calculate_order_delay(order_id)` -> classifies into `PAYMENT_DELAY`, `RESTAURANT_PREPARATION_DELAY`, `RIDER_ASSIGNMENT_DELAY`, `RIDER_TRAVEL_DELAY`, or `UNKNOWN`.

If `AI_API_KEY` is configured, responses are phrased by the LLM strictly from tool outputs; otherwise, a deterministic database-backed response engine answers accurately without ever inventing status, location, or ETA.

---

## 14. Load Simulator

Run the 200-order, 100-moving-rider simulation against a running server:

```bash
python scripts/simulator.py --base-url http://localhost:8000 --orders 200 --riders 100 --ping-interval 5
```

It prints dispatch latency (avg & p95), assignment success rate, and confirms `duplicate_assignments: 0`.

---

## 15. Running Tests

```bash
pytest -v
```

Includes tests for auth/RBAC, order state machine & idempotency, rider locations & 60s offline detection, dispatch & offer expiration/rejection, **100-concurrent-rider race conditions**, SSE Pub/Sub tracking, HMAC payment webhooks, AI support delay classification, and automated evaluation hooks.

---

## 16. Deployment (Render)

`render.yaml` defines the complete Blueprint:
- `tomato-live-api` (FastAPI web service with `alembic upgrade head`)
- `tomato-live-worker` (Celery worker)
- `tomato-live-beat` (Celery Beat scheduler)
- `tomato-live-db` (Managed PostgreSQL)
- `tomato-live-redis` (Managed Redis)

---

## 17. Architecture Decisions & Limitations

- **Redis GEO vs PostGIS**: Hot rider GPS queries (every 5s) are served from Redis GEO (`GEORADIUS`) to keep PostgreSQL write load low, while `riders.current_lat/lng` and selective `rider_locations` checkpoints provide durable recovery if Redis restarts.
- **SQLite WAL local dev/test support**: All concurrency guards (atomic conditional `UPDATE ... WHERE`, `UNIQUE` constraints, `CHECK` constraints) work identically on PostgreSQL (`SELECT FOR UPDATE`) and SQLite WAL for effortless local testing without external containers.
- **Single active offer per order**: By default, dispatch sends one active offer at a time to the nearest eligible rider to avoid noisy multi-rider contention, falling back to the next nearest rider on rejection or 30-second timeout.
