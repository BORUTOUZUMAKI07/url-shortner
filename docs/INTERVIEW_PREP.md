# LinkForge Interview Prep

## 30-Second Pitch

I built LinkForge, a full-stack URL shortener using Next.js and FastAPI. It supports workspaces, QR codes, API keys, webhooks, and click analytics. I implemented JWT/OAuth authentication, Redis-backed rate limiting, and a CI/CD pipeline with GitHub Actions deploying to Vercel and Render. The most interesting parts were handling auth/session edge cases safely, making rate limiting reliable, and debugging production integration issues like email delivery and deployment flow.

## Resume Bullets (Pick 3-4)

- Built LinkForge, a full-stack URL shortener (Next.js + FastAPI) with custom short links, QR codes, workspaces, API keys, webhooks, and click analytics.
- Implemented auth and access control with JWT access/refresh flows, Google/GitHub OAuth, email verification/password reset, 2FA, and workspace-based permissions.
- Designed backend reliability/security features including Redis/Upstash-backed rate limiting with safe fallback, signed webhook delivery, validation, and structured API/error handling.
- Set up CI/CD and deployment using GitHub Actions checks and hook-gated deploys to Render/Vercel; added tests, lint/type checks, and production environment configuration.

## Honest AI-Use Answer (If Asked)

"I used AI tools to speed up implementation and debugging, but I owned the requirements, architecture decisions, testing, fixes, and deployment decisions."

## 5-Minute Demo Script

1. **Landing/auth**: Show landing page, sign in (or register), and mention OAuth/email verification support.
2. **Create link**: Create a short URL (custom alias/expiry/password/device option if available) and copy the result.
3. **Redirect + analytics**: Open the short link, then show click analytics/summary/timeseries.
4. **Workspace/collaboration**: Show workspace, members/invite flow, folders/tags.
5. **Developer features**: Show API key creation and webhook setup/receiver.
6. **Ops/quality**: Mention CI checks, hook-gated deploys, and tests.

## Interview Topics (Problem -> Decision -> Tradeoff)

### 1. Architecture / Stack
- **Why FastAPI + Next.js:** FastAPI for typed APIs and Python ecosystem; Next.js for frontend routing/UI and Vercel deployment.
- **How frontend talks to backend:** Frontend API client calls backend endpoints; env/config controls API base URL; auth uses cookie/token flow.
- **Tradeoff:** Separate services add deploy/config complexity but keep concerns clear.

### 2. Auth Flow
- **Login/register:** Standard credentials auth with JWT access/refresh tokens.
- **Session expiry:** Frontend handles 401 refresh/recovery and redirects expired sessions safely.
- **OAuth:** Google/GitHub login; backend handles provider callback and frontend consumes result.
- **Email/password reset:** Verification/reset emails sent via Gmail API (HTTPS) because SMTP can be unreliable on hosted platforms.
- **Tradeoff:** More auth cases means more edge-case handling, but better UX/security.

### 3. Rate Limiting & Redis
- **Why:** Protect auth/API endpoints from abuse.
- **Design:** Upstash/Redis-backed limiter preferred in production; in-process fallback when needed.
- **Correctness:** Atomic operations/Lua scripts for counters where race conditions matter.
- **Tradeoff:** Distributed limits are more reliable but add infra/config complexity.

### 4. Data / Analytics Pipeline
- **Postgres:** Core entities (users, links, workspaces, etc.).
- **Redis:** Rate limiting/cache/supporting fast operations.
- **Kafka/Mongo/workers:** Event/analytics processing components.
- **Tradeoff:** Event pipeline adds moving parts; good for scaling analytics separately from request path.

### 5. Webhooks & Integrations
- **Webhooks:** Signed webhook delivery/receiver flow for event integrations.
- **Email integration:** Gmail API over HTTPS with OAuth credentials stored in env/secret manager.
- **Tradeoff:** OAuth setup is more work than SMTP, but more reliable on Render.

### 6. CI/CD and Debugging
- **CI:** Lint, tests, type checks, security checks.
- **Deploy:** GitHub Actions triggers Render/Vercel deploy hooks after CI (gated deploy flow).
- **Real bugs fixed:** PWA install button `matchMedia` test crash, encoding/BOM text issues, expired-session redirect handling, CI `pip-audit` dependency issue.
- **10x scale improvements:** Better observability/alerts, idempotent event processing, queue backpressure, DB indexing/pagination, stronger caching, and canary/rollback automation.
