# ClaimSense - A Multi-Agent Insurance Claim Auditing Crew System

ClaimSense is a multi-agent, AI-assisted insurance claim auditing platform built to help adjusters review claims with better structure, stronger evidence handling, and clearer decision support.

It combines document upload, OCR/text extraction, structured field extraction, policy retrieval, multi-agent reasoning, fraud/risk scoring, and report generation into one workflow.

> Disclaimer: ClaimSense is decision-support software. Final claim decisions should always remain with a qualified human reviewer.

## ✨ What ClaimSense Does

- Ingests claim, invoice, policy, extra docs, and evidence files.
- Extracts text from PDFs, images, and text uploads.
- Structures claim data into machine-readable JSON.
- Retrieves relevant policy clauses using hybrid RAG (graph-aware as primary, simple vector as fallback).
- Runs a multi-agent debate (Policy Analyst, Data Miner, Fraud Auditor, Judge) to produce decisions and scores.
- Computes fraud probability and risk scores.
- Generates PDF and DOCX reports and an audit trail for each processed claim.
- Serves a React dashboard for case review and workflow tracking.

## 🧱 Core Architecture

ClaimSense is organized as four cooperating layers: the user interface, the API and workflow layer, the intelligence layer, and the persistence/infrastructure layer. Each layer is intentionally narrow so the claim lifecycle stays traceable from upload to report output.

### 1) Layered architecture view

```mermaid
flowchart TB
  subgraph L1[Presentation Layer]
    UI[React + Vite UI]
    ROUTER[React Router Pages]
  end

  subgraph L2[Application Layer]
    FASTAPI[FastAPI]
    ROUTES[Auth + Claims Routes]
    SVC[Services: parsing, extraction, RAG, PDF, scoring]
    AGENTS[LangGraph Agent Workflow]
  end

  subgraph L3[Intelligence Layer]
    LLM[Gemini-assisted reasoning]
    RULES[Deterministic rules + thresholds]
    ML[Fraud/anomaly models]
  end

  subgraph L4[Data Layer]
    PG[(PostgreSQL)]
    FILES[(Uploads + Reports)]
    MIG[Alembic migrations]
  end

  UI --> ROUTER --> FASTAPI
  FASTAPI --> ROUTES --> SVC
  SVC --> AGENTS
  AGENTS --> LLM
  AGENTS --> RULES
  SVC --> ML
  SVC --> PG
  SVC --> FILES
  MIG --> PG
```

### 🎓 Policy Analyst (The Scholar)
- **Job**: Extract policy coverage details, exclusions, limits, deductibles, and clause relationships.
- **Tools**: Hybrid RAG (graph-aware: knowledge graph + vector + BM25 as primary; simple vector as fallback).
- **Output**: Coverage limits, exclusions, deductibles, clause_relationships, rag_method_used.
- **Example**: "This policy covers theft up to $10,000 with $500 deductible"

### 🔍 Data Miner (The Investigator)
- **Job**: Analyze customer history and patterns.
- **Tools**: Database queries for claims history, payment status.
- **Output**: Customer profile, frequency analysis, red flags.
- **Example**: "Customer has filed 0 claims in past 12 months, all payments current"

### 😼 Fraud Auditor (The Cynic)
- **Job**: Look for suspicious patterns and anomalies.
- **Tools**: Web search for market prices, vendor verification.
- **Output**: Suspicious flags, market analysis, risk assessment.
- **Example**: "Claimed $5,000 for item worth $1,200 (4.17x markup)"

### ⚖️ Judge (The Final Arbitrator)
- **Job**: Synthesize evidence and issue final verdict.
- **Tools**: LLM with structured output.
- **Output**: APPROVED/DENIED/ESCALATED with payout amount and risk score.
- **Example**: "APPROVED at fair market value ($1,700 after deductible)"

## 🧭 Navigation Tabs

The app nav is intentionally small. The table below lists each tab, what it is for, and whether it is needed today.

| Tab | What it is for |
|---|---|
| Dashboard | Portfolio overview, recent claims, and risk posture. |
| Claims Mgmt. | Upload claim, invoice, policy, extra docs, and evidence files, then run the multi-agent workflow. |
| Results | Browse completed evaluations and export reports as PDF, JSON, or DOCX. |
| Reports | Search historical claims, compare cases, and open report detail pages. |
| Results (detail) | Claim-level multi-agent output and human decision buttons. Reached by clicking a claim ID. |

### Multi-modal ingestion flow

ClaimSense works with several input modalities at once:

```
Inputs
┌─────────────────────────┐
│ Claim Form              │──┐
│ (PDF/Image/Text)        │  |
├─────────────────────────┤  │
│ Invoice / Estimate      │  ├──► [Text Extraction] ──► [Normalize & Clean Text] ──► [Structured JavaScript Object Notation] 
│ (PDF/Image/Text)        |  |                                                                                       |              
├─────────────────────────┤  │                                                                                       |              
│ Policy Document         │  │                                                                                       |              
│ (PDF/Image/Text)        |  |                                                                                       |              
├─────────────────────────┤  │                                                                                       |              
│ Optional Extra Docs     │──┘
├─────────────────────────┤
│ Optional Evidence Files │──┘                                                                                       |              
└─────────────────────────┘                                                                                          ▼              
                                                               ┌─────────────────────────┐     ┌───────────────────────────────────┐
                                                               │    Hybrid RAG           │──►  │                                   |
                                                               │ Policy Retrieval        │     │    Agent Debate                   │ ──► ┌────────────────────────┐
                                                               └─────────────────────────┘     │    (Multi-Agent System)           │     │ Verdict / Risk Score   │
                                                                                                │                                   │     | Fraud Probability /    │
                                                               ┌─────────────────────────┐     └───────────────────────────────────┘     │ PDF Report             |
                                                               │   Past Claims           │──►                                            └────────────────────────┘
                                                               │  (CSV / History/        │
                                                               |  Behavioral Signals     │
                                                               └─────────────────────────┘


```

## 🧠 Detailed Data Flow

1. A user signs in and receives a JWT session token.
2. The UI submits the claim package to the backend through multipart upload.
3. The upload handler validates file size, type, and claim completeness.
4. Files are stored under a claim-specific directory for traceability.
5. Text extraction runs across claim, invoice, policy, and evidence inputs.
6. Structured extraction converts unstructured text into normalized JSON payloads.
7. Hybrid RAG retrieves policy context (primary: graph-aware with knowledge graph, BM25, and vectors; fallback: simple vector).
8. The multi-agent graph runs: Policy Analyst + Data Miner (parallel) -> Fraud Auditor -> Conditional Router -> Judge.
9. Fraud, anomaly, and risk scorers convert the raw signals into reviewable scores.
10. A report is rendered to PDF and linked back to the claim record.
11. The frontend refreshes status, logs, and downloadable report state.
12. The result stays auditable in PostgreSQL for later review and reporting.

For the full technical deep dive on agents, fraud detection, and architecture, see [MULTI_AGENT_ARCHITECTURE.md](MULTI_AGENT_ARCHITECTURE.md).

## 🛠 Tech Stack

### 🎨 Frontend Stack

| Component | Technology | Purpose |
|---|---|---|
| UI Framework | React 18 | Browser interface for adjusters and reviewers |
| Language | TypeScript | Typed UI logic and safer refactors |
| Build Tool | Vite | Fast local development and production builds |
| Routing | React Router DOM | Auth-gated navigation and page routing |
| Charting | Recharts | Interactive bar, pie, and gauge chart visualizations |

### 🧠 Backend Stack

| Component | Technology | Purpose |
|---|---|---|
| Runtime | Python 3.12 | Core application runtime |
| API Framework | FastAPI 0.115 | API server, validation, and OpenAPI docs |
| ASGI Server | Uvicorn | ASGI server for development and deployment |
| ORM | SQLAlchemy 2.0 | Database access and domain persistence |
| Settings | Pydantic v2 / Settings | Request models and environment config |
| Migrations | Alembic | Schema migrations |
| Auth | PyJWT | Token authentication |
| Rate Limiting | SlowAPI | Rate limiting and abuse control |
| Async Jobs | Celery + Redis | Optional async queue and worker support |

### 🧾 Document Processing Stack

| Component | Technology | Purpose |
|---|---|---|
| PDF Parsing | PyMuPDF | PDF text extraction and page handling |
| OCR | RapidOCR + ONNX Runtime | CPU OCR for scanned PDF pages and images; DOCX is read directly |
| Image Handling | Pillow | Image loading and preprocessing |
| PDF Generation | ReportLab | Final claim PDF report rendering |
| DOCX Generation | python-docx | Final claim DOCX report rendering |

### 🤖 AI, Retrieval, and Agent Stack

| Component | Technology | Purpose |
|---|---|---|
| LLM Provider | Google Generative AI | Extraction and agent reasoning support |
| Prompt Utilities | LangChain Core | Prompt and chain utilities |
| Integrations | LangChain Community | Additional integrations and helpers |
| Orchestration | LangGraph | Multi-step agent workflow orchestration |
| Retrieval | Hybrid RAG service | Graph-aware hybrid RAG (vector + BM25 + knowledge graph) with simple fallback |

### 📊 Analytics and Fraud Stack

| Component | Technology | Purpose |
|---|---|---|
| Anomaly Detection | scikit-learn | Fraud/anomaly detection tooling |
| Gradient Boosting | xgboost / lightgbm | Optional model-based scoring support |
| Numeric Processing | numpy / pandas / scipy | Feature work and statistical processing |

### 🗄 Data and Storage Stack

| Component | Technology | Purpose |
|---|---|---|
| Primary Database | PostgreSQL | Persistent claims, logs, and report metadata |
| File Storage | Upload directory + reports directory | Claim inputs and generated artifacts |

### 🚢 Deployment and Operations Stack

| Component | Technology | Purpose |
|---|---|---|---|
| Containerization | Docker | Containerized runtime packaging |
| Configuration | Environment variables | Environment-specific configuration |
| Observability | Health endpoint | Service and database readiness checks |
| Local Dev | `.env` + Vite proxy | Fast local workflow with backend proxying |
| Backend Deployment | Render (free tier) | Python web service + PostgreSQL |
| Frontend Deployment | Vercel (free tier) | Static site + API rewrites |

### ✅ Quality and Testing Stack

| Component | Technology | Purpose |
|---|---|---|
| Testing | pytest | Unit, integration, and pipeline testing |
| API Testing | httpx | HTTP client utilities for tests |
| Coverage | pytest-cov | Coverage reporting |
| Linting / Formatting | black, flake8, isort | Style and code quality checks |
| Type Checking | mypy | Static typing validation |

## 📁 Project Structure

```text
ClaimSense/
├── app/
│   ├── api/             # Auth and claim endpoints
│   ├── agents/          # Multi-agent graph, nodes, state, tools
│   ├── db/              # SQLAlchemy models, CRUD, session helpers
│   ├── middleware/      # Rate limiting and request controls
│   ├── schemas/         # Pydantic request/response models
│   ├── services/        # Parsing, extraction, RAG, scoring, PDF generation
│   ├── config.py        # Environment settings
│   └── main.py          # FastAPI application entrypoint
├── web/
│   ├── src/
│   ├── package.json
│   └── vite.config.ts
├── alembic/             # Migration environment
├── samples/             # Example claim and policy documents
├── tests/               # Unit, integration, and e2e test scaffolding
├── requirements.txt     # Python dependencies
├── render.yaml           # Render Blueprint configuration
├── LICENSE              # MIT License
└── README.md            # You are here
```

## 🔍 Main Runtime Components

- `app/main.py`: boots FastAPI, configures CORS, health checks, SPA fallback routing, and startup initialization.
- `app/api/router.py`: mounts the `/api/auth` and `/api` claim routes.
- `app/api/claims.py`: handles uploads, processing, status, claim retrieval, comparison, PDF download, and DOCX download.
- `app/services/document_parser.py`: extracts text from different file types.
- `app/services/extraction.py`: converts raw text into structured claim data.
- `app/services/rag_service.py`: vector and hybrid (vector+BM25) policy retrieval.
- `app/services/policy_graph.py`: knowledge graph for clause extraction and relationship inference.
- `app/services/hybrid_rag_service.py`: orchestrator that chooses graph-aware hybrid RAG (primary) or fallback methods.
- `app/agents/graph.py`: runs the LangGraph debate (Policy Analyst, Data Miner, Fraud Auditor, Judge) with reflection routing.
- `app/services/risk_scoring.py`: turns the debate/mediator output into risk and fraud scores.
- `app/services/document_parser.py`: extracts per-page text with source, RapidOCR confidence, latency, and quality flags; digital text pages keep `ocr_confidence=None`.
- `app/services/decision_signals.py`: computes deterministic evidence (policy/dates/amounts, invoice arithmetic, missing critical fields, exclusion hints).
- `app/services/claim_pipeline.py`: orchestrates extraction, hybrid RAG, agent debate, deterministic decision guardrails, and the ingestion quality gate that forces `REVIEW` with explicit rule evidence when extraction is incomplete or low-confidence. Hard violations force `REJECT`, missing critical fields force `REVIEW`, and complete consistent claims with no relevant exclusion evidence are promoted from LLM-default `REVIEW` to `APPROVE`.
- `app/services/report_pdf.py`: renders the final PDF report.
- `app/services/report_docx.py`: renders the final DOCX report.

## 🚪 API Surface

### Authentication

- `POST /api/auth/login` - log in with the demo or configured user.
- `POST /api/auth/signup` - create a new user account.
- `GET /api/auth/me` - return the authenticated user profile.
- `GET /api/auth/profile`, `PUT /api/auth/profile` - read/update display name.
- `POST /api/auth/profile/avatar`, `DELETE /api/auth/profile/avatar` - manage avatar upload.

### Claims

- `POST /api/upload-claim` - upload claim, invoice, policy, extra docs, and evidence files (multipart).
- `POST /api/claims/{claim_id}/process` - start async analysis.
- `POST /api/process-claim/{claim_id}` - alias for starting claim analysis.
- `GET /api/claims` - list recent claims.
- `GET /api/claims/{claim_id}` - fetch full claim details.
- `GET /api/claims/{claim_id}/status` - retrieve processing state and logs.
- `GET /api/claims/{claim_id}/pdf` - download the generated PDF report.
- `GET /api/claims/{claim_id}/docx` - download the generated DOCX report.
- `GET /api/get-report/{claim_id}` (and `/pdf`) - report download aliases.
- `GET /api/claims/compare?ids=...` - compare multiple claims.
- `POST /api/claims/{claim_id}/adjuster-action` - record a human reviewer decision.

### Multi-agent audit (API-only)

These routes back the LangGraph workflow and are not yet wired into `web/src/`:

- `POST /api/v2/audit/trigger?claim_id=...` - queue an audit run.
- `GET /api/v2/audit/status/{claim_id}` - poll audit state and processing logs.
- `GET /api/v2/audit/result/{claim_id}` - fetch a completed audit result.
- `POST /api/v2/audit/compare/{claim_id}/with/{reference_claim_id}` - compare two audits.

### Health

- `GET /health` - service and database health check.
- `GET /api/health/gemini` - Gemini provider/fallback status.

## 🚀 Installation

### Prerequisites

- Python 3.12 or newer
- Node.js 20 or newer
- PostgreSQL 16 or a compatible PostgreSQL database
- RapidOCR/ONNX models are installed through `app/requirements.txt`; no separate Tesseract system binary is required
- Render free web services have only 512 MB RAM: use the 30-page PDF limit (`OCR_PAGE_LIMIT`), lazy RapidOCR initialization, and 2500px image resize; benchmark/package memory before larger OCR workloads
- OCR thresholds (`MIN_TEXT_CHARS_PER_PAGE`, `OCR_MIN_CONFIDENCE`, `OCR_MIN_TEXT_CHARS`) are configurable in `.env.example`; low-confidence or missing labeled totals route the claim to `REVIEW` with explicit rule evidence
- A Gemini API key if you want the LLM-backed extraction and agent reasoning path enabled

### 1) Clone the repository

```bash
git clone <repo-url>
cd ClaimSense
```

### 2) Create the Python environment

```bash
python -m venv .venv
source .venv/bin/activate
python -m pip install --upgrade pip
pip install -r requirements.txt
```

### 3) Install frontend dependencies

```bash
cd web
npm install
cd ..
```

### 4) Configure environment variables

Copy the example file and edit it for your environment:

```bash
cp .env.example .env
```

Minimum required values for a real deployment:

```bash
ENVIRONMENT=development
DATABASE_URL=postgresql+psycopg2://username:password@localhost:5432/claimsense
CLAIMSENSE_AUTH_SECRET=generate_a_strong_32_plus_character_secret
CLAIMSENSE_DEMO_PASSWORD=choose_a_strong_demo_password
GEMINI_API_KEY=your_gemini_key
```

Useful optional values:

```bash
CORS_ORIGINS=http://localhost:3000,http://localhost:8000
UPLOAD_DIR=./uploads
REPORTS_DIR=./reports
JWT_EXPIRATION_HOURS=168
TAVILY_API_KEY=
```

You can generate a secure auth secret with:

```bash
python -c "import secrets; print(secrets.token_urlsafe(32))"
```

## ▶️ Run Guide

### Backend in development

```bash
source .venv/bin/activate
uvicorn app.main:app --reload --host 0.0.0.0 --port 8000
```

### Frontend in development

```bash
cd web
npm run dev
```

The frontend runs on Vite and proxies API requests to the backend on `http://127.0.0.1:8000`.

### Open the app

- Web UI: `http://localhost:5173`
- API health: `http://localhost:8000/health`
- Interactive docs: `http://localhost:8000/api/docs`

### Production-style local run

If you want to run the backend without hot reload:

```bash
source .venv/bin/activate
uvicorn app.main:app --host 0.0.0.0 --port 8000
```

Then build and preview the frontend:

```bash
cd web
npm run build
npm run preview
```

## 🧪 Testing

Run the Python test suite:

```bash
pytest
```

Tests cover deterministic decision signals and guardrails, parser/quality metadata, ingestion quality gate, benchmark metrics, API/agent tools, fraud detection, and orchestration. For coverage or focused checks, use the files under `tests/unit` and `tests/integration`.

### Synthetic dataset and benchmark

`samples/case_001`–`case_005` are example 4-file case packages (`claim.pdf`, `invoice.pdf`, `policy.pdf`, `ground_truth.json`). The offline benchmark uses 30 generated PDF cases under the gitignored `benchmarks/cases/`:

```bash
python scripts/generate_eval_dataset.py        # regenerate cases 006-030 and sample cases
python scripts/verify_eval_dataset.py          # verify schema, frozen cases 001-005, and parsed text facts
python benchmarks/run_benchmark.py --case-id EV-026  # smoke run
python benchmarks/run_benchmark.py                   # all 30 cases (uses Gemini quota)
```

Reports are written to the gitignored `benchmarks/results/`. Benchmark cases 001–005 are kept byte-for-byte (hashes in `scripts/frozen_cases_001_005.sha256`). The latest full 30-case `llm`-only run reached `decision_agreement=0.9667` (29/30), `policy_match_proxy_agreement=0.8667`, and `field_accuracy=0.9569` with zero generation/embedding fallbacks. See [benchmarks/README.md](benchmarks/README.md) for metric definitions, validation caveats, and expected OCR degradation on severe noisy scans.

## 🧰 Useful Commands

```bash
# Format / lint toolchain is available through requirements.txt
pytest tests/unit/test_api_endpoints.py
pytest tests/unit/test_fraud_detection.py
```

## 🔐 Security and Safety Notes

- JWT authentication is required for protected routes.
- File uploads are limited in size and validated by type.
- CORS is environment-configurable.
- Rate limiting is enabled to reduce abuse.
- Production deployments should use a strong `CLAIMSENSE_AUTH_SECRET` and a secure `DATABASE_URL`.
- Gemini-backed reasoning is assistive, not authoritative.

## 🚀 Deploy on Render (Backend) + Vercel (Frontend) — Free Tier

Deploy ClaimSense for free on Render (backend + PostgreSQL) and Vercel (frontend). No credit card required at signup.

### Prerequisites

- A [Render](https://render.com/) account (sign in with GitHub)
- A [Vercel](https://vercel.com/) account (sign in with GitHub)
- Your repo pushed to GitHub
- A [Gemini API key](https://aistudio.google.com/app/apikey)

### Step-by-step

#### 1. Deploy the backend on Render

1. Go to [Render dashboard](https://dashboard.render.com/) → **New** → **Blueprint**
2. Connect your GitHub repo
3. Render will auto-detect `render.yaml` and create:
   - A **Web Service** (`claimsense-backend`) — Python FastAPI app
   - A **PostgreSQL database** (`claimsense-db`) — free 1GB tier
4. After creation, go to the web service **Environment** tab and set these **secret** env vars:

   | Variable | Value |
   |----------|-------|
   | `CLAIMSENSE_AUTH_SECRET` | Generate with `python -c "import secrets; print(secrets.token_urlsafe(32))"` |
   | `CLAIMSENSE_DEMO_PASSWORD` | Choose a strong demo password |
   | `GEMINI_API_KEY` | Your Gemini API key |

5. After setting the secrets, Render will automatically redeploy
6. `render.yaml` already sets the non-secret defaults (including `DATABASE_URL` from the managed Postgres database and `OCR_*` thresholds). Note that Render does **not** import `.env` — use the keys in `.env.example` as your checklist when editing Environment variables in the dashboard.

#### 2. Deploy the frontend on Vercel

1. Go to [Vercel dashboard](https://vercel.com/dashboard) → **Add New** → **Project**
2. Import your GitHub repo
3. Configure the project:
   - **Root Directory**: `web`
   - **Framework Preset**: Vite (auto-detected)
   - **Build Command**: `npm run build`
   - **Output Directory**: `dist`
4. Click **Deploy**

#### 3. Connect frontend to backend

1. After both deploy, copy your Render backend URL (e.g. `https://claimsense-backend.onrender.com`)
2. Update `web/vercel.json` in your repo to point to your Render URL:

   ```json
   {
     "rewrites": [
       { "source": "/api/(.*)", "destination": "https://YOUR_RENDER_URL.onrender.com/api/$1" },
       { "source": "/(.*)", "destination": "/index.html" }
     ]
   }
   ```

3. Update the `CORS_ORIGINS` env var on Render to include your Vercel frontend URL (e.g. `https://claimsense.vercel.app`)
4. Push the changes — Vercel will auto-redeploy

### Architecture on Render + Vercel

```
User ──► https://claimsense.vercel.app
                    │
           Vercel static SPA
           │            │
        static      /api/* ──► https://claimsense-backend.onrender.com/api/*
        SPA                              │
                                          ├── Async processing (inline fallback — no Celery)
                                          └── PostgreSQL (Render managed)
```

The frontend runs as a static SPA on Vercel. API requests under `/api/*` are rewritten to the Render backend URL via `vercel.json`. Celery is not used on free tier — claim processing runs synchronously via `BackgroundTasks` with automatic fallback.

### Important notes

- **Sleep policy**: Render free web services spin down after 15 minutes of inactivity. The first request after idle takes ~30 seconds to wake up. This is normal.
- **PostgreSQL persistence**: Render PostgreSQL free tier provides 1GB storage and persists data across restarts.
- **No Celery**: Render free tier cannot run background workers. The app automatically detects when Celery/Redis is unavailable and processes claims synchronously.
- **Logs**: View backend logs in Render dashboard under your web service → **Logs**.
- **Custom domains**: Both Render and Vercel support custom domains on free tier.

## 🤝 Contributing

Contributions are welcome. If you want to improve ClaimSense, the most useful areas are:

- claim extraction quality
- multi-agent reasoning prompts
- fraud and anomaly scoring
- UI polish and workflow clarity
- tests and observability
- documentation improvements

Please keep changes focused, well-tested, and consistent with the existing architecture.

## ⭐ If You Like ClaimSense

If this project helps you or you find it useful, drop a star on the repository.

It genuinely helps the project get noticed and motivates further improvements.

## 📝 License

This project is licensed under the MIT License. See [LICENSE](/home/obito84r/Documents/Code/Projects/ClaimSense/LICENSE) for the full text.
