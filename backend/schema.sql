-- Apply once to an empty PostgreSQL database, with pgvector installed on the server.
CREATE EXTENSION IF NOT EXISTS vector;

-- A document is also its indexing job. run_at is either the next retry time
-- or the deadline of the worker that currently owns it.
CREATE TABLE public.documents (
    site_id text NOT NULL,
    name text NOT NULL,
    object_path text NOT NULL UNIQUE,
    content_hash text NOT NULL,
    size bigint NOT NULL CHECK (size > 0),
    uploaded_at timestamptz NOT NULL DEFAULT now(),
    state text NOT NULL DEFAULT 'pending' CHECK (state IN ('pending', 'processing', 'indexed', 'failed')),
    run_at timestamptz NOT NULL DEFAULT now(),
    attempts integer NOT NULL DEFAULT 0,
    claim_id uuid,
    PRIMARY KEY (site_id, name),
    CHECK ((state = 'processing') = (claim_id IS NOT NULL))
);

CREATE INDEX documents_directory ON public.documents (site_id, lower(name), name);
CREATE INDEX documents_queue ON public.documents (run_at, site_id, name)
    WHERE state IN ('pending', 'processing');

-- The leading site key scopes retrieval. Deleting or replacing the parent
-- also removes all of its search results in the same transaction.
CREATE TABLE public.document_chunks (
    site_id text NOT NULL,
    name text NOT NULL,
    position integer NOT NULL,
    content text NOT NULL,
    embedding vector(1536) NOT NULL,
    PRIMARY KEY (site_id, name, position),
    FOREIGN KEY (site_id, name) REFERENCES public.documents (site_id, name) ON DELETE CASCADE
);

-- These paths outlive their document, or belong to an upload still in progress.
CREATE TABLE public.storage_cleanup (
    object_path text PRIMARY KEY,
    run_at timestamptz NOT NULL,
    claim_id uuid
);

CREATE INDEX storage_cleanup_queue ON public.storage_cleanup (run_at);
