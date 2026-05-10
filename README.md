# AI Code Review Bot 🤖

A production-grade GitHub bot that automatically reviews Pull Requests using GPT-4 and Claude. Catches bugs, security vulnerabilities, performance issues, and style violations — posted as inline PR comments within 60 seconds.

---

## Features

- **Instant AI reviews** on every PR open, push, or re-open
- **Multi-model**: GPT-4 primary, Claude automatic fallback
- **Inline comments** attached to exact diff lines
- **Per-repo config** via `.ai-review.yml` or REST API
- **Rate limiting + deduplication** to prevent runaway costs
- **Async pipeline** — FastAPI + Celery + Redis
- **Fully tested** — unit, integration, and self-review workflows

---

## Architecture

```
GitHub PR Event
      │
      ▼
 FastAPI /webhooks/github
   ├─ HMAC signature check
   ├─ Deduplication (Redis)
   ├─ Rate limit check (Redis)
   └─ Enqueue Celery job
            │
            ▼
       Celery Worker
   ├─ Fetch PR diff (GitHub API)
   ├─ Chunk diff into segments
   ├─ Review each chunk in parallel
   │    ├─ GPT-4 (primary)
   │    └─ Claude (fallback)
   ├─ Deduplicate comments
   ├─ Post review to GitHub
   └─ Persist to PostgreSQL
```

---

## Quick Start

### Prerequisites

- Python 3.11+
- Docker & Docker Compose
- A GitHub App (see setup below)
- OpenAI API key
- Anthropic API key

### 1. Clone and configure

```bash
git clone https://github.com/your-org/ai-code-review-bot
cd ai-code-review-bot
cp .env.example .env
# Edit .env with your credentials
```

### 2. Register a GitHub App

1. Go to **GitHub Settings → Developer Settings → GitHub Apps → New GitHub App**
2. Set **Webhook URL** to `https://<your-domain>/webhooks/github`
3. Set **Webhook secret** (copy to `GITHUB_WEBHOOK_SECRET` in `.env`)
4. Grant permissions:
   - Pull Requests: **Read & Write**
   - Contents: **Read**
   - Checks: **Read & Write**
5. Subscribe to events: `pull_request`
6. Download the **private key** → base64-encode it:
   ```bash
   base64 -i your-private-key.pem | tr -d '\n'
   ```
   Paste the result into `GITHUB_PRIVATE_KEY` in `.env`

### 3. Start with Docker Compose

```bash
docker compose up -d
```

This starts:
- `api` — FastAPI on port 8000
- `worker` — Celery review worker
- `postgres` — PostgreSQL on port 5432
- `redis` — Redis on port 6379
- `flower` — Celery monitoring UI on port 5555

### 4. Run database migrations

```bash
docker compose exec api alembic upgrade head
```

### 5. Install the GitHub App

Go to your GitHub App settings → **Install App** → select your repositories.

Open any PR — the bot will post a review within 60 seconds. ✅

---

## Configuration

Add a `.ai-review.yml` to the root of any repository:

```yaml
enabled: true
model: gpt-4o              # gpt-4o | claude-3-5-sonnet-20241022
review_level: detailed     # minimal | standard | detailed

ignore_paths:
  - "tests/**"
  - "**/*.generated.ts"
  - "migrations/**"

severity_threshold: warning   # Only show warning+ comments

custom_rules:
  - "Never use print() in production code"
  - "All SQL queries must use parameterised statements"

post_summary: true
block_merge_on: error         # never | error | warning
```

Or use the REST API:

```bash
curl -X PUT https://<your-domain>/repos/myorg/myrepo/config \
  -H "Authorization: Bearer <token>" \
  -H "Content-Type: application/json" \
  -d '{"enabled": true, "custom_rules": ["No print statements"]}'
```

---

## API Reference

| Method | Endpoint | Description |
|--------|----------|-------------|
| `POST` | `/webhooks/github` | GitHub webhook receiver |
| `GET` | `/reviews/{id}` | Fetch a review by ID |
| `GET` | `/reviews/pr/{owner}/{repo}/{pr}` | All reviews for a PR |
| `POST` | `/reviews/{id}/retry` | Re-trigger a review |
| `GET` | `/repos/{owner}/{repo}/config` | Get repo config |
| `PUT` | `/repos/{owner}/{repo}/config` | Update repo config |
| `GET` | `/health` | Liveness probe |
| `GET` | `/ready` | Readiness probe (checks DB + Redis) |
| `GET` | `/metrics` | Prometheus metrics |

Interactive docs available at `/docs` (development only).

---

## Development

```bash
# Install dependencies
pip install -r requirements.txt

# Run tests
pytest tests/unit/ -v
pytest tests/integration/ -v

# Lint
ruff check app/ tests/
ruff format app/ tests/

# Type check
mypy app/ --ignore-missing-imports

# Start dev server
uvicorn app.main:app --reload

# Start Celery worker
celery -A app.tasks.review_jobs.celery_app worker --loglevel=debug
```

---

## Deployment

### Fly.io (recommended)

```bash
# Install flyctl
curl -L https://fly.io/install.sh | sh

# Create the app
fly apps create ai-code-review-bot

# Set secrets
fly secrets set \
  GITHUB_APP_ID=123456 \
  GITHUB_PRIVATE_KEY="<base64-pem>" \
  GITHUB_WEBHOOK_SECRET="<secret>" \
  OPENAI_API_KEY="sk-..." \
  ANTHROPIC_API_KEY="sk-ant-..." \
  DATABASE_URL="postgresql://..." \
  REDIS_URL="redis://..."

# Deploy
fly deploy
```

### AWS ECS

See [docs/deploy-ecs.md](docs/deploy-ecs.md) for a full Terraform-based ECS deployment.

---

## Monitoring

- **Prometheus metrics**: `GET /metrics`
- **Celery tasks**: Flower UI at port 5555
- **Structured logs**: JSON via stdout, compatible with Datadog / CloudWatch

Key metrics:
- `http_requests_total` — request count by endpoint and status
- `http_request_duration_seconds` — latency histogram
- Celery task metrics via `celery_tasks_total`

---

## License

MIT — see [LICENSE](LICENSE).
