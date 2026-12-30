# HyperLearn

An adaptive tutor that uses your own Obsidian notes. It serves practice questions, gives hints, grades answers, explains them from your notes with citations, and brings a skill back later with a fresh question.

Two tracks:
- **SQL window functions.** 20 questions on ties, partitions, gaps, frames and offsets. You see sample tables; your query runs in a sandbox and is also checked against hidden test data.
- **RAG system design.** Written answers are graded against a rubric. The model rates each criterion, and code computes the score and checks that each quote really comes from your answer.

Any other subject can be practised too, from your own notes (see below).

Live demo: https://hyperlearn-eight.vercel.app (sign in with GitHub)

## How it works

```
Obsidian folder ──tutor-sync──▶ FastAPI ──▶ Postgres + pgvector (Neon)
                                  │  ├─ LangGraph session workflow (resumable)
Browser ─────────────────────────▶│  ├─ SQLite sandbox subprocess (grading)
                                  │  ├─ LLM: Groq, or your own key (explanations, grading, note questions)
MCP client ──────────────▶ /mcp ──┘  └─ read-only question catalog
GitHub Actions ── Playwright importer ──▶ catalog
```

- **Sessions** pause for a hint or an answer and resume after a restart. Each event carries an ID, so a retried request never counts twice.
- **Grading** runs each query in a separate process with no environment. A read-only allowlist, time and memory limits, and row and value caps apply. Datasets are graded concurrently.
- **Notes** are synced by content hash. A re-sync uploads only changed files, and the live index is swapped in one transaction, so a failed sync leaves the previous index in place.
- **Search** fuses Postgres full-text and vector rankings with reciprocal rank fusion. Results are always filtered to your own notes before ranking.
- **Review scheduling:** a wrong or hinted answer comes back sooner; an independent correct answer doubles the interval (3 to 60 days). "Suggested" picks an overdue skill first, then one you have not tried, then the one due soonest.
- **Voice answers** (written questions): speech is turned into text in your browser with [TinyASR](https://github.com/dkaraush/tinyasr), so audio never leaves your device. The first use downloads the speech model (35 MB) from Hugging Face, checks its hash and keeps it in the browser.
- **Logs** record the request ID, stage and latency for grading, retrieval and model calls, never notes or answers.
- **Security:** GitHub OAuth, signed HTTP-only cookies, Origin checks on cookie writes, hashed API tokens, strict CSP, request size limits, and notes and answers treated as untrusted model input.

## Run locally

Requires [uv](https://docs.astral.sh/uv/). PostgreSQL with pgvector is optional: without `DATABASE_URL` the app keeps data in memory, and note sync is disabled.

```sh
uv sync
cp .env.example .env    # set TUTOR_DEBUG=true and TUTOR_DEV_LOGIN=true for a local login button
uv run tutor-migrate    # only when DATABASE_URL is set
uv run uvicorn --factory tutor.api.app:create_app --reload
```

## Sync your notes

Create an API token in the app, then:

```sh
export HYPERLEARN_TOKEN=hl_...  HYPERLEARN_API=https://hyperlearn-eight.vercel.app
uv run tutor-sync preview ~/Vault/SQL           # shows what would be shared
uv run tutor-sync push ~/Vault/SQL --vault sql  # uploads only changed notes
uv run tutor-sync review ~/Vault/SQL            # writes Review.md into the folder
```

Only `.md` files are shared. Hidden folders, attachments, symlinks and files over 256 KB are skipped.

## Questions from your notes

After a sync, pick a vault and a folder, or type a topic, and press **Make questions**. Each request makes a *deck* of up to 5 written questions, graded and scheduled like the built-in ones. You can practise a deck, add more to it or delete it.

**The note text used (at most 12,000 characters per request) is sent to the AI provider in use** to write the questions: Groq by default, or your own (see below). Grading a written answer also sends the question, its rubric and your answer.

The model is not trusted. Code keeps a question only if it quotes its source note word for word, has 2 to 5 criteria and at least one hint, repeats nothing already in the deck, and does not give the answer away. The quote and the reference answer are never returned to the browser. A question whose note has since changed is marked and asked last. Decks are private and never appear in the catalog or `/mcp`.

Limits per account: 20 decks, 200 questions, 5 generations a minute. On the shared model, explanations, written grading and generation share one daily AI allowance: 20 calls per user within 90 for everyone.

## Your own API key

Under **AI model** you can save a key for Groq (`openai/gpt-oss-120b`), OpenAI (`gpt-6-luna`), Google Gemini (`gemini-3.5-flash-lite`) or Anthropic (`claude-haiku-5-5`). Then:

- Explanations, written grading and question writing send their text (note excerpts, questions, rubrics and your answers) to that provider under your account. You pay the provider, and its data terms apply. Some free tiers use what you send to improve their products.
- The shared daily allowance does not apply. The per-minute limits still do.
- If the provider refuses the key, runs out of quota or is down, you are told, nothing is recorded and nothing is sent to the shared model instead. Remove the key to go back.

The key is checked with a free model-list request, then stored encrypted (AES-256-GCM, bound to your account and the provider). Only its last four characters are ever shown. Saving or removing it needs a browser login, not an API token. Hosts and models are fixed in code; there is no custom URL.

To enable this on a server (Postgres only), set `TUTOR_KEY_ENCRYPTION_KEY` to 32 random bytes in base64 and keep it secret and stable. Changing it makes saved keys unreadable, and their owners have to add them again.

```sh
python -c "import base64, secrets; print(base64.b64encode(secrets.token_bytes(32)).decode())"
```

## Question catalog

`/mcp` is a read-only MCP server (streamable HTTP, bearer token) with one tool, `find_questions(topic, difficulty, limit)`. It returns public metadata and provenance only. `tutor-import --source URL` uses Playwright to scrape a question page, checks every reference query in the sandbox, and upserts by provider ID. A scheduled GitHub Action runs it weekly.

## Tests and evaluation

```sh
uv run pytest                                                   # Postgres tests need TEST_DATABASE_URL
uv run ruff check . && uv run ruff format --check .
TEST_DATABASE_URL=postgresql://localhost/test uv run python -m evals.run all
```

Results on the bundled data:

| Retrieval (20 labelled queries, 6 notes) | Recall@1 | Recall@5 | MRR |
|---|---|---|---|
| Keyword | 0.85 | 1.00 | 0.93 |
| Dense | 0.85 | 1.00 | 0.91 |
| Hybrid | 0.85 | 1.00 | 0.93 |

The vault is too small to separate the three modes. A larger labelled set is needed before choosing a reranker.

| Workflow (50 sessions) | p50 | p95 |
|---|---|---|
| Grade an answer | 217 ms | 235 ms |
| Replay the same answer | 2 ms | 2 ms |

Each answer was sent twice, and exactly one attempt was recorded per answer.

## Deploy

The app runs as one Python function on Vercel (Hobby) with Neon Postgres from the Vercel Marketplace. Set `TUTOR_SECRET_KEY`, `TUTOR_PUBLIC_URL`, `TUTOR_ALLOWED_HOSTS`, `TUTOR_GITHUB_CLIENT_ID`, `TUTOR_GITHUB_CLIENT_SECRET` and `GROQ_API_KEY`, plus `TUTOR_KEY_ENCRYPTION_KEY` to allow users their own keys. Then run `tutor-migrate` against `DATABASE_URL_UNPOOLED` and deploy.
