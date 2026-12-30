## Claude-Mem Memory Adapter (Opt-In)

LightAgent provides an opt-in, pure-stdlib `MemoryProtocol` adapter
(`LightAgent.ClaudeMemMemory` and `LightAgent.ClaudeMemClient`) backed by a
local [Claude-Mem](https://github.com/thedotmack/claude-mem) worker HTTP API.

It adds no required runtime dependencies, makes no network calls unless
explicitly configured, and defaults to read-only `MemoryProtocol.store()`
(`auto_save=False`).

### Supported Worker Version

- **Pinned worker HTTP contract:** `claude-mem@17.18.1`
- **Default local endpoint:** `http://127.0.0.1:37777` (loopback-only unless
  `allow_remote=True` is explicitly passed as a `bool`)
- **Optional external MCP command (not started by LightAgent):**
  `npx -y claude-mem@17.18.1 mcp`

### Data Sent to the Worker

The adapter communicates only with the configured loopback worker URL using
Python's standard library `http.client` (no redirects, no `.netrc`, no browser
`Origin`/`Referer`/`Sec-Fetch-*` headers, bounded response reads):

| Operation | Endpoint | Data sent |
| --- | --- | --- |
| Health check | `GET /api/health` | No auth token, no body |
| Index search (`retrieve`) | `GET /api/search?format=json&project=<scoped>&limit=<n>&query=<q>` | Query string, isolated per-user `project` namespace, limit |
| Semantic fallback (`retrieve`, only when index is empty and `len(query) >= 3`) | `POST /api/context/semantic` | JSON `{"q", "project": "<scoped>", "limit", "format": "index"}` |
| Observation hydration (`retrieve`) | `POST /api/observations/batch` | JSON `{"ids", "project": "<scoped>", "countAccess": false, "limit"}` |
| Explicit save (`save_memory`, or `store` only when `auto_save=True`) | `POST /api/memory/save` | JSON `{"text", "project": "<scoped>", "title"?, "metadata"?, "cwd"?}` after recursive redaction of nested/unclosed `<private>` blocks, `Bearer` tokens, private keys, and common API-key prefixes |

`MemoryProtocol.retrieve()` does **not** fetch `/api/timeline` and does **not**
return raw `observations` or `timeline` blobs in its result dict; it returns
only verified `results` entries.

### User and Project Isolation Contract (and Worker Limitation)

Stock `claude-mem@17.18.1` stores observations scoped by a `project` string and
does not expose a native per-user ownership column on `/api/search` or
`/api/observations/batch`.

To prevent cross-user leakage when multiple users share a LightAgent `project`:

1. **Isolated per-user namespace:** Every read and write maps `(project, user_id)`
   to a canonical, percent-encoded worker `project` namespace via
   `scoped_user_project(project, user_id)`:
   - With `project` set: `project:<url-encoded-project>:user:<url-encoded-user_id>`
   - Without `project`: `user:<url-encoded-user_id>`
   - Because `:` and `%` are percent-encoded (`safe=""`), distinct
     `(project, user_id)` pairs cannot collide on delimiter characters.
2. **Fail-closed read verification:** Both `ClaudeMemClient` and
   `ClaudeMemMemory.retrieve()` reject records whose `project` is missing,
   `None`, non-string, un-namespaced, or mismatched. `ClaudeMemMemory` also
   rejects any record with malformed `metadata` or conflicting `user_id`,
   `userId`, `project`, or `scoped_project` attribution, and never stamps
   caller-supplied `user_id` onto unverified records.
3. **Write-time ownership & opt-in checks:** `store()` and `save_memory()`
   reject conflicting `user_id`/`userId`/`project`/`scoped_project` values in
   caller-supplied `metadata` before issuing any HTTP request. `auto_save`
   requires a real Python `bool` (`type(auto_save) is bool and auto_save is True`);
   default is `False` (0 HTTP calls on `store()`).
4. **Limitation:** Against stock `claude-mem@17.18.1`, record ownership on
   read is established by the worker preserving the isolated per-user `project`
   namespace (`metadata["attribution_source"] == "isolated_project_namespace"`).
   The local worker itself does not enforce per-user authentication between
   local callers that have direct access to `127.0.0.1:37777` or its SQLite
   database. If you run a custom worker that returns verified per-record
   `user_id` fields, pass `require_explicit_user_id=True` to reject
   namespace-only records.

### Minimal Usage

```python
from LightAgent import ClaudeMemMemory, LightAgent, MemoryPolicy

memory = ClaudeMemMemory(
    base_url="http://127.0.0.1:37777",
    project="my-app",
    auto_save=False,  # explicit real boolean opt-in required for store() writes
)

agent = LightAgent(
    model="gpt-4o-mini",
    api_key="your_api_key",
    base_url="your_base_url",
    memory=memory,
    memory_policy=MemoryPolicy(allow_unattributed_results=False),
)

# Reads only from project:my-app:user:alice; does not auto-save turns
reply = agent.run("What architecture decision did we make?", user_id="alice")

# Explicit durable write to project:my-app:user:alice (redacted before POST)
memory.save_memory(
    "Keep memory adapters opt-in and isolated per user.",
    user_id="alice",
    title="Memory isolation ADR",
)
```

### Validating the Isolation Contract Against a Disposable Backend

CI and local verification require **no live credentials, no real Claude-Mem
database, and no private data**.

1. **Run the offline loopback contract suite (zero external services):**

   ```bash
   python3 -m unittest tests/test_claude_mem.py
   # or, when pytest is installed:
   pytest tests/test_claude_mem.py
   ```

   This spins up an ephemeral `127.0.0.1:0` HTTP server in-process and verifies:
   - two users (`alice` and `bob`) sharing a `project` stay isolated even if the
     backend ignores the query `project` parameter;
   - unscoped (`project` missing/`None`), un-namespaced, mismatched, and
     conflicting-attribution records are rejected;
   - raw `observations` and `timeline` payloads are omitted from `retrieve()`;
   - conflicting write ownership metadata and non-boolean `auto_save` values
     fail closed with zero HTTP requests;
   - disabled writes (`auto_save=False`) perform zero HTTP requests.

2. **Optional manual check against a disposable local `claude-mem@17.18.1` worker:**
   Start a throwaway worker with an isolated temporary data directory (never
   pointing at `~/.claude-mem/claude-mem.db`) on a disposable loopback port,
   call `memory.save_memory(...)` for `user_id="user-a"` and `user_id="user-b"`
   under the same `project`, confirm `memory.retrieve(..., user_id="user-a")`
   returns only `user-a`'s record, and delete the temporary directory afterward.
