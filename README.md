# LUCAS

LUCAS answers questions using a team's documents. Select a site in **Documents**, upload a file, wait for **Ready**, then open **Chat**. LUCAS searches that site's documents and asks the model to cite source filenames as it streams the answer.

**Access model** — LUCAS is for one trusted organization. Nginx requires a login. Every authenticated user can read, upload, replace, and delete documents across all configured sites. The site selector scopes search and storage. Teams that need per-user permissions must add authorization before sharing this deployment.

[Architecture](#system-architecture) · [Hosting](#host-lucas) · [Development](#develop-locally) · [Tests](#run-the-tests) · [Operations](#scale-and-operate)

## System architecture

```mermaid
flowchart LR
    Browser["Browser · React"] -->|HTTPS| Ingress["TLS ingress"]
    Ingress --> Web["Nginx · login and static files"]
    Web -->|"/api/*"| API["FastAPI replicas"]
    API -->|metadata and search| DB[("PostgreSQL + pgvector")]
    API -->|upload and download| Storage["Azure Data Lake"]
    Worker["Worker replicas"] -->|claim jobs and publish chunks| DB
    Worker -->|read and delete objects| Storage
    Worker -->|parse files| Parser["LlamaCloud"]
    Worker -->|embed chunks| Embeddings["Azure OpenAI"]
    API -->|embed question| Embeddings
    API -. optional reranking .-> Cohere
    API -->|question and excerpts| Chat["OpenAI"]
```

Compose runs three services. The **web** container serves the compiled React app and proxies API requests without buffering answers. The **API** handles short database operations, file transfers, and streamed chat. The **worker** handles parsing, embedding, and storage cleanup. API and worker use the same Python image with different entry points. Slow indexing jobs can run independently of interactive requests, and each service can scale separately.

PostgreSQL and Azure storage hold all durable application data. PostgreSQL doubles as the job queue so publishing a file and queuing its indexing work can commit together. Adding another API or worker replica requires no shared application filesystem. The [schema](backend/schema.sql) has three tables.

| Table | What it stores | Why |
| --- | --- | --- |
| `documents` | One row per site and filename, including the Azure path, content hash, status, retry count, and lease | Listing a page reads one database index. The worker claims work directly from these rows. |
| `document_chunks` | Ordered passages and 1,536-dimensional vectors keyed by site, filename, and position | A foreign key removes a document's passages when the document is deleted or replaced. |
| `storage_cleanup` | Object paths due for deletion and their next attempt time | Azure operations can fail independently of a database transaction. The worker can retry them safely. |

### From upload to answer

1. **Upload.** The API validates the batch, hashes each file, reserves a random Azure path, and writes the bytes. Each file is published in its own transaction. Identical content under the same site and filename reuses its current job or index. Uploading different content replaces that file and removes the old passages immediately.
2. **Index.** A worker claims one due row with `FOR UPDATE SKIP LOCKED`. It releases the database connection while it reads the object, parses it, and requests embeddings. UTF-8 text and Markdown are read locally. Other supported formats go to LlamaCloud. The worker splits pages into 512-token passages with 72 tokens of overlap and embeds batches of up to 64.
3. **Publish.** A worker can publish only while it owns the current 15-minute lease. All chunks and the **Ready** status commit together. An expired, replaced, or deleted job cannot publish stale results. Transient failures retry after 15 and 30 seconds, with three attempts total. Unsupported or empty documents fail immediately. Re-upload a failed file to retry after correcting the cause.
4. **Ask.** The API embeds the question and searches the selected site's passages by cosine distance. It uses up to 15 passages. With Cohere enabled, the API reranks 30 candidates and falls back to vector order on error. OpenAI receives the question and excerpts. The browser renders the reply as Markdown from server-sent events. Chat history lives in the current view. Each request sends just the new question.
5. **Delete.** The document and its passages disappear from PostgreSQL together. Azure deletion waits one hour so already-started downloads can finish. Unpublished upload reservations become eligible after two hours. Interrupted cleanup can retry after five minutes.

**Data handling** — Review provider access before uploading sensitive material. Azure stores files and receives text for embeddings. LlamaCloud receives files that require remote parsing. OpenAI and optional Cohere receive questions and retrieved text. PostgreSQL stores readable passages alongside the vectors. Upload through LUCAS. Copying a file directly into Azure creates no directory entry or indexing job.

## Repository map

| Path | Responsibility |
| --- | --- |
| [compose.yaml](compose.yaml), [.env.example](.env.example) | Configure services, credentials, limits, or health checks. |
| [backend/schema.sql](backend/schema.sql) | Initialize an empty PostgreSQL database. |
| [backend/app/config.py](backend/app/config.py) | Edit sites and input limits. Site IDs are persistent keys. Change the label to rename a site. |
| [backend/app/main.py](backend/app/main.py), [routers/](backend/app/routers/) | Change application startup, validation, chat streaming, or file endpoints. |
| [documents.py](backend/app/documents.py), [database.py](backend/app/database.py) | Change SQL, job state transitions, search, or connection pooling. |
| [worker.py](backend/app/worker.py), [ingestion.py](backend/app/ingestion.py) | Change worker scheduling, parsing, chunking, or cleanup. |
| [storage.py](backend/app/storage.py), [ai.py](backend/app/ai.py) | Change provider clients or embedding validation. |
| [frontend/src/App.tsx](frontend/src/App.tsx) | Change navigation and site selection. Site logos live in `frontend/public/sites/<site_id>.png`. |
| [chat/](frontend/src/chat/), [documents/](frontend/src/documents/) | Change a screen, its API calls, or its tests. |
| [frontend/nginx.conf](frontend/nginx.conf) | Change gateway authentication, proxy settings, or asset caching. |

## Host LUCAS

You need Docker Compose, `psql`, `htpasswd`, an empty PostgreSQL database with pgvector available, and an Azure Data Lake Storage Gen2 filesystem. Provision the database and filesystem outside the application containers. The Azure identity needs read, write, and delete access.

### 1. Create the database tables once

Run the SQL as the database owner from the repository root. Set `DB_OWNER_URL` in your shell to the connection URL for the empty database. The application's runtime account needs only data access.

```sh
psql "$DB_OWNER_URL" -X --set ON_ERROR_STOP=1 --single-transaction --file backend/schema.sql
```

If using a separate runtime role, replace `lucas_runtime` below with its name and run these grants as the owner.

```sql
GRANT USAGE ON SCHEMA public TO lucas_runtime;
GRANT SELECT, INSERT, UPDATE, DELETE ON public.documents, public.storage_cleanup TO lucas_runtime;
GRANT SELECT, INSERT ON public.document_chunks TO lucas_runtime;
```

### 2. Configure the services

```sh
cp .env.example .env
chmod 0600 .env
htpasswd -cB .htpasswd yourname
chmod 0644 .htpasswd
```

Edit `.env` using fresh credentials. Keep the directory restricted to operators. Nginx needs read access to the mounted password file. To add another user, run `htpasswd -B .htpasswd anothername` without the file creation flag.

| Setting | Value |
| --- | --- |
| `DATABASE_URL` | Runtime connection URL for the initialized database. |
| `AZURE_ADLS_STORAGE_URL`, `AZURE_ADLS_CONTAINER` | Azure DFS endpoint and filesystem name. Leave the three service principal values blank for Azure identity, or supply all three. |
| `AZURE_OPENAI_ENDPOINT`, `AZURE_OPENAI_API_KEY`, `AZURE_OPENAI_EMBEDDING_DEPLOYMENT` | Azure OpenAI embedding deployment returning 1,536 dimensions. Use the same model for indexing and querying. |
| `OPENAI_API_KEY`, `OPENAI_CHAT_MODEL` | Chat provider credentials and model. |
| `LLAMA_CLOUD_API_KEY` | Required by the worker for document parsing. |
| `COHERE_API_KEY` | Optional reranking. Leave blank for vector search alone. |

### 3. Start and verify

```sh
docker compose up --build --wait
docker compose ps
```

Sign in at [127.0.0.1:8080](http://127.0.0.1:8080). Upload a small PDF with a distinctive phrase. Confirm it reaches **Ready**, ask about it, download the ZIP, then delete the file. This checks the cloud connections that health probes deliberately skip.

For remote access, terminate HTTPS in front of the web service and preserve the original Host header. Disable proxy buffering for chat and allow at least 155 seconds for upstream reads. Only expose the web service. The API trusts the gateway. Keep database backups and Azure retention enabled.

## Develop locally

Use Python 3.12 or 3.13 with Poetry and Node.js 22.12+ with npm. Use the same root `.env` and initialized database described above. Run each process in a separate terminal.

```sh
# Terminal 1
cd backend
poetry sync
poetry run uvicorn app.main:app --reload --no-access-log

# Terminal 2
cd backend
poetry run python -m app.worker

# Terminal 3
cd frontend
npm ci
npm run dev
```

Open [localhost:5173](http://localhost:5173). Vite proxies `/api` to the local API on port 8000. Keep development servers local since this path bypasses gateway authentication. The [interactive API reference](http://127.0.0.1:8000/api/docs) is also available at `/api/docs` through the deployed gateway.

| HTTP endpoint | Request |
| --- | --- |
| `GET /api/sites` | Lists configured site IDs and labels. |
| `GET /api/sites/{site_id}/files` | Supply `limit` from 1 to 100 and use the last displayed name as `after` for the next page. |
| `POST /api/sites/{site_id}/files/upload` | Multipart form with one or more `uploaded_files` fields. HTTP 202 means accepted for indexing. |
| `POST /api/sites/{site_id}/files/download` | Send `{"selected_files":["menu.pdf"]}` to receive a ZIP. |
| `POST /api/sites/{site_id}/files/delete` | Send `{"selected_files":["menu.pdf"]}` to remove the selection from the directory and search. |
| `POST /api/sites/{site_id}/chat` | Send `{"message":"When does lunch service start?"}`. The answer streams as events ending with `[DONE]` on success. |

## Run the tests

The backend test stack loads the same schema into an isolated, temporary pgvector database. Cloud calls are simulated. No credentials or running application are needed.

```sh
docker compose -f backend/compose.test.yaml up --build --exit-code-from tests
docker compose -f backend/compose.test.yaml down
cd frontend
npm ci
npm test
npm run build
```

## Scale and operate

```sh
docker compose up -d --scale api=2 --scale worker=2
docker compose logs -f api worker
```

- **API capacity** — Nginx discovers API replicas through Docker DNS. Each replica defaults to 16 simultaneous chats and four file transfers. Overload returns HTTP 429 with `Retry-After`. Increase replicas when requests queue and provider quotas allow.
- **Worker capacity** — Each worker processes one file at a time. Add workers when due jobs accumulate. A processing row whose lease has expired can be reclaimed by the next worker.
- **Database capacity** — Reserve up to `(API replicas + worker replicas) × DB_POOL_SIZE` connections plus administrative headroom. The example above allows 20 application connections at the default pool size of five. Exact vector search cost grows with the largest site's chunk count. Measure query latency before choosing an approximate index.
- **Storage limits** — Uploads accept up to 20 files, 32 MiB per file and 64 MiB total. ZIP downloads accept 20 files and 256 MiB total. Budget temporary disk space on both the gateway and API hosts. Indexing caps each document at 500 chunks and each parsed page at one million characters.
- **Health checks** — `/health/live` checks Nginx. `/api/health/live` checks FastAPI. `/api/health/ready` checks database connectivity and the three tables. Worker health requires a successful queue poll within 16 minutes. Investigate unhealthy containers and repeated failures in the logs.

Check the queue in PostgreSQL. A past `next_due_or_expiry` indicates work available to a worker.

```sql
SELECT state, count(*) AS files, min(uploaded_at) AS oldest_upload,
       min(run_at) FILTER (WHERE state <> 'failed') AS next_due_or_expiry
FROM public.documents
WHERE state IN ('pending', 'processing', 'failed')
GROUP BY state;
```
