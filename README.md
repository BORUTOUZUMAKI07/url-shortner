# LinkForge

LinkForge is a full-stack URL shortener with workspaces, analytics, QR codes, webhooks, and API keys.

## Live Demo

- Frontend: https://url-shortner-peay.vercel.app
- Backend API: https://linkforge-backend-v46v.onrender.com
- API docs (Swagger): https://linkforge-backend-v46v.onrender.com/docs
- Health check: https://linkforge-backend-v46v.onrender.com/health

## Engineering Highlights

- **Auth and access control:** JWT access/refresh flow, Google/GitHub OAuth, email verification/password reset, 2FA, and workspace roles.
- **Reliability and security:** Redis/Upstash-backed rate limiting with fallback, signed webhooks, input validation, and workspace RBAC.
- **Backend architecture:** FastAPI service with PostgreSQL, Redis, Kafka/Mongo analytics components, and background workers.
- **Product features:** Short links, custom aliases, QR codes, folders/tags, bulk operations, API keys, webhooks, and click analytics.
- **Frontend UX:** Responsive dashboard, PWA install support, and offline fallback for static app shell.
- **Delivery:** GitHub Actions CI checks and hook-gated deploys to Render/Vercel, with tests and lint/type checks.

## How It Works

```mermaid
graph TB
    subgraph Client [Client]
        UI[Next.js Frontend<br/>Vercel]
        API[Short link /r/:code]
    end

    subgraph Edge [Edge]
        Render[Render<br/>Backend + Workers]
    end

    subgraph Data [Data Stores]
        PG[(PostgreSQL)]
        MDB[(MongoDB)]
        Redis[(Redis)]
    end

    subgraph Events [Event Bus]
        Kafka[Apache Kafka]
        SR[Schema Registry]
    end

    UI -->|REST API| Render
    API --> Render
    Render --> PG
    Render --> MDB
    Render --> Redis
    Render --> Kafka
    Kafka --> SR
    Kafka -->|clicks, webhooks, metadata| Render
```

### Request Flow (Short Link)

1. User creates a URL in the frontend.
2. Backend validates input, stores the link in PostgreSQL, and returns the short code.
3. A visit to `/{short_code}` resolves the link and applies rules (active/password/expiry/device routing).
4. Click/analytics events are processed by backend workers/pipeline components.
5. Dashboard reads aggregated analytics and link data through API endpoints.

## Tech Stack

| Layer | Technology |
|---|---|
| Frontend | Next.js, React, TypeScript, Tailwind CSS, shadcn/ui |
| Backend | Python 3.13, FastAPI, SQLAlchemy 2, Alembic |
| Databases | PostgreSQL, MongoDB, Redis |
| Event Bus | Apache Kafka + Schema Registry (Avro) |
| Auth | JWT (access/refresh), OAuth 2.0 (Google, GitHub), Argon2 |
| Observability | OpenTelemetry + metrics/logging hooks |
| CI/CD | GitHub Actions |
| Deployment | Render (backend), Vercel (frontend) |

## Core Features

- URL shortening with custom aliases and generated codes
- QR code generation
- Password-protected, expiring, and device-targeted links
- Workspaces, roles, invites, folders, and tags
- API keys and signed webhooks
- Click analytics (summary/timeseries/device/referrer/UTM views)
- Bulk import/export/update operations
- Admin panel and audit logs
- PWA install support and offline fallback page

## API Overview

- Base API: `/api/v1`
- Redirect: `GET /{short_code}` (supports password/device/expiry rules)
- Health: `GET /health` returns service/database/redis/kafka status
- Docs: `/docs` (Swagger) and `/redoc`

Main route groups include auth, URLs, analytics, workspaces, webhooks, API keys, bulk operations, and admin.

## Project Structure

```text
url-shortner/
├── backend/                 # FastAPI backend, workers, tests
├── frontend/                # Next.js frontend, tests, e2e
├── docker/                  # Local data stores
├── docs/                    # Runbooks, SLO, alerts, interview prep
├── load-tests/              # Locust tests
└── .github/workflows/       # CI/CD workflows
```

## Local Development

### Prerequisites

- Python 3.13+
- Node.js 22+
- [uv](https://docs.astral.sh/uv/)
- Docker (for local data stores/testcontainers)

### 1. Start data stores

```bash
docker compose -f docker/docker-compose.yml up -d postgres mongodb redis
```

For local event pipeline work, also start Kafka and Schema Registry from the same compose file.

### 2. Backend

```bash
cd backend
uv venv
uv sync
cp .env.example .env
uv run alembic upgrade head
uv run uvicorn src.main:app --host 127.0.0.1 --port 8000
```

### 3. Frontend

```bash
cd frontend
npm ci
npm run dev
```

Frontend runs at `http://localhost:3000` and proxies API requests to the backend.

### 4. Workers (optional, separate terminals)

```bash
cd backend
uv run python run_worker_analytics.py
uv run python run_worker_metadata.py
uv run python run_worker_webhook_click.py
uv run python run_worker_webhook_retry.py
uv run python run_worker_dlq_replay.py
uv run python run_worker_aggregation.py
```

### 5. Admin panel (local/bootstrap)

Set `ADMIN_BOOTSTRAP_TOKEN` in `backend/.env` (random 32+ char value). Then call:

```bash
curl -X POST http://localhost:8000/api/v1/admin/seed   -H "Authorization: Bearer <your-access-token>"   -H "X-Admin-Bootstrap-Token: <ADMIN_BOOTSTRAP_TOKEN>"
```

The endpoint is intended for initial bootstrap only.

## Environment Variables

Copy `backend/.env.example` to `backend/.env` and set values for your environment.

Common variables:

| Variable | Purpose |
|---|---|
| `DATABASE_URL` | PostgreSQL connection string |
| `MONGODB_URI` / `MONGODB_DB` | MongoDB analytics storage |
| `REDIS_URL` / Upstash vars | Redis / rate limiting |
| `SECRET_KEY` | JWT signing key |
| `GOOGLE_*` / `GITHUB_*` | OAuth credentials |
| `GMAIL_*` / mail settings | Email delivery configuration |
| `KAFKA_*` | Kafka/Schema Registry configuration |

## Tests and Checks

### Backend

```bash
cd backend
uv run ruff check src tests
uv run mypy src
uv run pytest -q --use-testcontainers
```

### Frontend

```bash
cd frontend
npm run lint
npm run test -- --run
npm run build
```

## Deployment

- **Frontend:** Vercel
- **Backend/workers:** Render
- **CI/CD:** GitHub Actions (`.github/workflows/ci.yml`, `.github/workflows/production-deploy.yml`)

Production deploys are hook-gated through GitHub Actions. Configure required secrets in repository settings (do not commit secrets).

## Resume / Interview Prep

See `docs/INTERVIEW_PREP.md` for resume bullets, a 30-second pitch, demo script, and interview talking points.
