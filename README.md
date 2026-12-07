# DH Enterprise Chatbot

[![tests](https://github.com/Yuhod/dh-enterprise-chatbot/actions/workflows/tests.yml/badge.svg)](../../actions/workflows/tests.yml)
![Python](https://img.shields.io/badge/python-3.12-blue)
![FastAPI](https://img.shields.io/badge/FastAPI-backend-009688)
![PostgreSQL](https://img.shields.io/badge/PostgreSQL-16-336791)
![MCP](https://img.shields.io/badge/MCP-tools-black)
![License](https://img.shields.io/badge/license-MIT-green)

An enterprise data assistant that lets business users ask questions about a data warehouse in plain Vietnamese. The answers come back as text, tables and charts, and every SQL query the LLM triggers is **governed**: it is validated against a whitelist and parameterized before it runs.

The repo ships with **DH Media**, a fictional digital-music company. Its demo warehouse has 49 tables and about 165k synthetic rows covering production, YouTube and distribution revenue, purchasing and team usage.

> **Why "governed"?** The LLM never writes raw SQL. It only proposes a structured *query plan* (source, dimensions, metrics, filters, order, limit). The backend validates that plan against a semantic catalog, compiles it into parameterized `SELECT`s, and runs it with a read-only database role.

---

## Highlights

| Area | What it does |
|---|---|
| **Governed Text-to-SQL** | Plans are checked by `BusinessPlanValidator` and compiled by `MartQueryCompiler` and `WarehouseQueryCompiler`. Joins only follow registered Dim–Fact paths. Facts are pre-aggregated before joining to prevent fan-out. |
| **MCP tool layer** | 10 tools are exposed over the Model Context Protocol (streamable HTTP). Gemini and OpenAI share the same tool layer. |
| **Advanced analytics** | 11 versioned SQL templates: Pareto, percentile, cohort, anomaly, contribution, SLA and multi-fact ROI. |
| **RAG over business knowledge** | Lexical BM25 retrieval over KPI definitions, business rules, relationships and the full schema manifest (110 chunks). |
| **Schema Sync (admin)** | Scan the live database, then diff, review, test manual joins (match rate, uniqueness, row explosion), stage the change, `EXPLAIN` every dataset, and hot-reload metadata in both backend and MCP without a restart. |
| **Auth & multi-user** | Single bootstrapped admin, no public sign-up, `scrypt` password hashes, SHA-256-hashed bearer tokens, lockout, forced password change, per-user chat history, audit log. |
| **Result quality** | NULL, range and time-coverage checks plus automatic chart metadata. Vague answers trigger one rewrite pass. |
| **Evaluation** | 99 unit tests, a 120-case business eval workbook and a failure-regression suite. |

## Architecture

```mermaid
flowchart LR
    UI["Streamlit UI<br/>login · chat · admin"] -->|Bearer token| API["FastAPI<br/>auth · agent · admin"]
    API --> LLM["Gemini / OpenAI<br/>tool calling"]
    API -->|MCP| MCP["MCP server<br/>10 governed tools"]
    API --> APPDB[("dh_app<br/>auth · chat")]
    MCP --> META["Metadata<br/>RAG index · semantic model"]
    MCP -->|read-only role| DW[("dh_demo<br/>dw · mart")]
```

**How a question is answered**

1. `OnlinePolicy` blocks write and secret requests and asks for clarification on ambiguous questions.
2. The LLM picks a tool: knowledge search, `execute_query_plan`, advanced analytics or forecast.
3. The plan is validated (source, fields, filters, NULL policy), then compiled into a parameterized `SELECT`.
4. PostgreSQL runs it as `dh_demo_reader` (`default_transaction_read_only = on`, statement timeout).
5. Results are quality-checked and then explained by the LLM. The SQL, sources and trace are returned alongside the answer.
6. The exchange is stored in `dh_app.chat` under the authenticated user.

## Tech stack

Python 3.12 · FastAPI · Streamlit · PostgreSQL 16 · psycopg 3 · MCP (FastMCP) · OpenAI SDK (Gemini through its OpenAI-compatible endpoint) · Plotly · Docker Compose

## Quickstart

Requirements: Docker Desktop and a **Gemini or OpenAI API key**. A free Gemini key is enough.

```bash
cp .env.example .env        # PowerShell: Copy-Item .env.example .env
# edit .env: set GEMINI_API_KEY (or OPENAI_API_KEY),
#            ADMIN_EMAIL (a @gmail.com address) and ADMIN_INITIAL_PASSWORD
docker compose up -d --build
```

| Service | URL |
|---|---|
| Web UI | http://localhost:8501 |
| API docs (OpenAPI) | http://localhost:8000/docs |
| MCP endpoint | http://localhost:8001/mcp |
| PostgreSQL | `localhost:55432` (`dh_demo`, `dh_app`) |

Sign in with `ADMIN_USERNAME` / `ADMIN_INITIAL_PASSWORD`. You will be asked to change the password on first login, and then you can create users from the **Admin** tab.

Example questions (the demo data is in Vietnamese):

- *Top 5 tài nguyên theo doanh thu*: top 5 resources by revenue
- *Xu hướng doanh thu Deep House 6 tháng gần nhất*: Deep House revenue trend over the last 6 months
- *Team nào có tỷ lệ sử dụng thấp nhất tháng 8/2026?*: which team had the lowest usage rate in Aug 2026
- *ROI được định nghĩa như thế nào?*: how is ROI defined (answered from the knowledge base)

`docker compose down` keeps your data. `docker compose down -v` wipes both databases.

## Project structure

```text
backend/
  app/          FastAPI app, agents (Gemini/OpenAI), MCP server & client, tools, auth, schema sync
  semantic/     semantic_model.json, warehouse_model.json, kpi_catalog.json, plan validator, compilers
  knowledge/    business rules, KPI definitions, relationships, schema manifest (RAG sources)
  rag/          ingest + BM25 retriever + prebuilt index
  web/          Streamlit UI
  tests/        unit tests, eval runner, smoke tests, eval workbook
sql/
  01_DDL.sql        warehouse + mart tables, read-only role, dh_app (auth/chat), idempotent
  02_SEED_DATA.sql  deterministic synthetic data for DH Media
docs/           architecture notes (Vietnamese)
```

## Adapting it to your own data

The engine is driven by metadata files, so pointing it at another warehouse mostly means editing configuration rather than code:

1. **Schema:** replace `sql/01_DDL.sql` and `sql/02_SEED_DATA.sql`, or point `DATABASE_URL` at your warehouse and grant a read-only role.
2. **Semantic layer:** describe your marts and governed Dim–Fact datasets in `backend/semantic/semantic_model.json` and `warehouse_model.json`. Only what you register is queryable.
3. **Knowledge:** put your KPI definitions and business rules in `backend/knowledge/*.md`, then rebuild the index:
   ```bash
   cd backend
   python -m rag.ingest --knowledge-dir knowledge --semantic-dir semantic \
       --output rag/index/chunks.json --embedding-provider lexical
   ```
4. **Schema changes later:** use **Admin → Data Model → Scan** instead of editing JSON by hand.

Domain-specific shortcuts such as `get_top_resources` and the advanced-analytics SQL templates live in `backend/app/tools.py`. Replace or remove them for a new domain.

## Testing

```bash
# unit tests (no database or API key needed)
cd backend && python -m unittest discover -s tests -v

# against the running stack
docker compose exec -T backend python -m tests.smoke_mcp
docker compose exec -T backend python -m tests.run_eval --priority P0 --limit 20 \
    --auth-identifier <user> --auth-password <password>
docker compose exec -T backend python -m tests.run_failure_regression \
    --auth-identifier <user> --auth-password <password>
```

`tests.smoke_http` creates two temporary users, checks forced password change and history isolation, and then deletes them. It needs the current admin password in `DH_SMOKE_ADMIN_PASSWORD`.

## Security notes

- The analytics role is read-only at the role level, and every query has a timeout and a row cap (`QUERY_TIMEOUT_MS`, `MAX_ROWS`).
- Clients never send a `user_id`. Ownership always comes from the session token on the server.
- There is no email verification or MFA yet. Before exposing the app publicly, put it behind HTTPS or a reverse proxy and change every password in `.env`.

## Limitations

- An online LLM (Gemini or OpenAI) is required. There is no offline mode.
- Account emails must currently be `@gmail.com` addresses.
- Schema Sync never invents KPIs or joins. New tables become queryable as physical datasets only, and joins require an admin to confirm them.
- Schema Sync backups are file-level timestamps, not full version history.

## License

[MIT](LICENSE) © 2026 Do Huy
