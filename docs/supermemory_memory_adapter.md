## Supermemory Memory Adapter Example

[supermemory](https://supermemory.ai) is a hosted memory API. It turns what a
user says into facts, keeps those facts up to date, and maintains a profile of
each user.

`example/supermemory_memory_adapter.py` connects it to LightAgent's
`store(data, user_id)` / `retrieve(query, user_id)` protocol. It is optional:
importing it needs no SDK and makes no network call, and LightAgent's core and
default install are unchanged.

The adapter is written and maintained by the supermemory team.

- [How each person's memory stays separate](#how-each-persons-memory-stays-separate)
- [Install and run](#install-and-run)
- [Sign in, or use an API key](#sign-in-or-use-an-api-key)
- [What the agent recalls](#what-the-agent-recalls)
- [Profile buckets](#profile-buckets)
- [Metadata filters](#metadata-filters)
- [All options](#all-options)
- [Delete one person's memory](#delete-one-persons-memory)
- [What leaves your machine](#what-leaves-your-machine)
- [When something goes wrong](#when-something-goes-wrong)
- [Tests](#tests)

### How each person's memory stays separate

A supermemory [namespace](https://supermemory.ai/docs/concepts/container-tags)
is an isolated memory. Every save, search, profile and delete names exactly one
namespace.

**The adapter gives each person their own namespace.** Nothing is shared, even
when two people use the same agent, in the same project, with the same account.

```mermaid
flowchart LR
    maya["Maya<br/>user_id='maya'"] --> agent["One LightAgent<br/>namespace='acme'"]
    omar["Omar<br/>user_id='omar'"] --> agent
    agent -->|acme:maya| nsMaya[("Maya's namespace<br/>Vegetarian<br/>Likes short answers")]
    agent -->|acme:omar| nsOmar[("Omar's namespace<br/>Allergic to peanuts<br/>Likes long answers")]
```

#### From `user_id` to namespace

`MemoryPolicy(namespace="acme")` puts your app or tenant name in front of the
user id. The result is the person's namespace:

| `agent.run(user_id=...)` | LightAgent's scoped id | supermemory namespace |
| --- | --- | --- |
| `"maya"` | `acme:maya` | `acme:maya` |
| `"omar"` | `acme:omar` | `acme:omar` |
| `"maya"`, in an app with `namespace="globex"` | `globex:maya` | `globex:maya` |
| `"maya@example.com"` | `acme:maya@example.com` | `lightagent-sha256-5244eef6…` |
| blank, `None`, or left out | | refused before any request |

An id made only of letters, numbers, `-` and `:`, up to 80 characters, is used as
it is. Any other id, such as an email address, is replaced by its SHA-256 hash.
Characters are never swapped or dropped, because that could merge two people
into one memory.

LightAgent uses `default_user` when `user_id` is left out, so the adapter refuses
that too. Otherwise, everyone who isn't signed in would share one memory.

#### Two people in one project

```python
agent.run("I'm vegetarian", user_id="maya")
agent.run("I'm allergic to peanuts", user_id="omar")

agent.run("Order lunch for me", user_id="maya")
agent.run("Order lunch for me", user_id="omar")
```

| | Maya's lunch request | Omar's lunch request |
| --- | --- | --- |
| Namespace read | `acme:maya` | `acme:omar` |
| Memory added to the prompt | Vegetarian | Allergic to peanuts |
| Never in the prompt | Omar's allergy | Maya's diet |

#### Four checks on every read

1. **Identity.** A blank user id raises `ValueError` before any request is sent.
2. **Namespace.** Every request names one person's namespace.
3. **Owner filter.** Each memory is saved with the person's id as a label, and
   every search and profile request asks only for memories with that label.
   Buckets are part of the profile, so this covers them too.
4. **Result check.** A search result with a missing or different owner is
   dropped. `MemoryPolicy(allow_unattributed_results=False)` then checks the
   remaining results before they reach the model.

supermemory returns profile facts without their labels, so check 4 can't be
repeated on them. Checks 1 to 3 protect those. Each memory says which case it is
in `metadata["attribution_source"]`: `memory_label` when its own label was
checked, or `user_namespace` for a profile fact. To use only memories with a
checked label, set `mode="query"`.

Always take `user_id` from your signed-in session, never from the message or the
request body. LightAgent and supermemory can only separate the people you tell
them apart.

#### One memory or one per project

By default, a person has one memory across your app. To keep projects apart as
well, put the project in the policy namespace:

```python
MemoryPolicy(namespace="acme-launch", allow_unattributed_results=False)
```

Maya now has a separate memory in `acme-launch:maya`. Don't put `:` in the policy
namespace if your user ids can contain it. Otherwise, user `launch:maya` in `acme`
and user `maya` in `acme:launch` would be the same person.

To keep one memory and narrow it by project instead, use
[metadata filters](#metadata-filters).

#### Self-learning

LightAgent's `self_learning=True` is a shared memory by design. If your app
approves those memories, messages from every user are saved under the agent's
name. `allowed_sources=("user",)`, used in the example below, keeps them out of
other people's prompts.

### Install and run

```bash
pip install "supermemory>=5.0.1"
python example/supermemory_sign_in.py
```

The second command signs you in with your browser. You can also
[use an API key](#sign-in-or-use-an-api-key).

To use the adapter outside this repository, copy
`example/supermemory_memory_adapter.py` and `example/supermemory_sign_in.py` into
your project.

```python
from LightAgent import LightAgent, MemoryPolicy
from example.supermemory_memory_adapter import SupermemoryMemoryAdapter

agent = LightAgent(
    model="gpt-4.1",
    api_key="your_model_api_key",
    base_url="your_model_base_url",
    memory=SupermemoryMemoryAdapter(),
    memory_policy=MemoryPolicy(
        namespace="acme",
        allow_unattributed_results=False,
        allowed_sources=("user",),
        allowed_scopes=("user",),
    ),
)

agent.run("I'm vegetarian and I like short answers", user_id="maya")
```

LightAgent looks up memory first, then saves the user's message, then calls the
model. New facts take a while to appear: with the default `dreaming="dynamic"`,
supermemory learns from related messages together, which can take several
minutes. `dreaming="instant"` starts learning from each message right away and
uses one extra [operation](https://supermemory.ai/docs/overview/billing) per save.

### Sign in, or use an API key

The adapter uses the first of these that it finds:

1. **A client you pass in**, `SupermemoryMemoryAdapter(client)`.
2. **Your browser sign-in.** Run `python example/supermemory_sign_in.py` once.
   Choose your workspace, **Read and write** and **All namespaces**. Best on your
   own computer.
3. **`SUPERMEMORY_API_KEY`.** Create a key in the
   [supermemory console](https://console.supermemory.ai). Best for servers and CI,
   where there is no browser.

With none of them, creating the adapter fails and tells you what to do. The
choice is made once, when the adapter is created, so a running app never switches
to another workspace.

**You** sign in, as the app's developer. Your users never do. The sign-in decides
which workspace is used, and `user_id` decides which person, so everything above
about separate memories works the same either way.

The sign-in uses OAuth with PKCE. It is saved in
`~/.supermemory-lightagent/sign-in.json`, which on macOS and Linux only your
account can read, and it renews itself. To sign out:

```bash
python example/supermemory_sign_in.py logout
```

The adapter waits up to 5 seconds for each answer and doesn't retry. For other
limits or a self-hosted URL, pass your own client:

```python
from supermemory import Supermemory

memory = SupermemoryMemoryAdapter(Supermemory(timeout=2, max_retries=1))
```

### What the agent recalls

| `mode` | What it reads | Good for |
| --- | --- | --- |
| `"profile"` | The [profile](https://supermemory.ai/docs/concepts/user-profiles): lasting facts and what is going on now | Knowing the person, even when the message doesn't mention it |
| `"query"` | A [search](https://supermemory.ai/docs/recall/search) with the user's message | Looking up something specific |
| `"full"` (default) | Both, at the same time | Most assistants |

When a fact changes, supermemory updates it. After "I live in Berlin" and then "I
moved to Lisbon", the agent recalls Lisbon.

### Profile buckets

[Buckets](https://supermemory.ai/docs/user-profiles/buckets) are named sections
of the profile. Describe what belongs in each one, and supermemory sorts new
facts into them:

```python
memory = SupermemoryMemoryAdapter(
    buckets={
        "work": "Role, projects and deadlines",
        "style": "How this person likes answers",
    },
)
```

The agent sees the section name with the fact, such as `style: Wants short
answers`. Every person has their own buckets inside their own namespace.

Names use lowercase letters, numbers, `-` and `_`. If your organization already
has a bucket with one of these names, rename yours. supermemory would otherwise
refuse all of them, and the adapter logs a warning.

### Metadata filters

`metadata` labels everything the adapter saves. `filter` limits what it recalls,
in the profile, the buckets and the search:

```python
memory = SupermemoryMemoryAdapter(
    metadata={"project": "launch"},
    filter={"field": "project", "operator": "eq", "value": "launch"},
)
```

Filters can be combined with `and` and `or`, and can compare numbers or match
part of a text. See
[filtering](https://supermemory.ai/docs/concepts/filtering) for every operator.

Your filter is always combined with the owner filter using `and`, so it can
narrow a person's memory but never reach into someone else's. The adapter sets
`user_id`, `source`, `scope` and `agent_name` itself and refuses `metadata` that
tries to change them.

### All options

| Option | Default | What it does |
| --- | --- | --- |
| `client` | your sign-in, or else `SUPERMEMORY_API_KEY` | A supermemory client with your own settings |
| `mode` | `"full"` | `"profile"`, `"query"` or `"full"` |
| `buckets` | none | Named profile sections |
| `profile_limit` | `20` | Most facts from each part of the profile |
| `filter` | none | Recall only matching memories |
| `metadata` | none | Labels for everything saved |
| `agent_name` | none | Recall only what this agent saved. Without it, a person's memory is shared by all agents that use the same scoped id |
| `search_mode` | `"memories"` | `"memories"` for learned facts, `"chunks"` for the original words, `"hybrid"` for both |
| `limit` | `5` | Most search results, up to 100 |
| `threshold` | service default | Lowest similarity to accept, from 0 to 1 |
| `rerank` | `False` | Sort results by relevance a second time |
| `rewrite_query` | service default | Clarify vague messages before searching |
| `supporting_context` | none | Tell supermemory what your app is and what is worth remembering |
| `dreaming` | `"dynamic"` | `"instant"` starts learning from each message right away |
| `on_error` | `"continue"` | `"raise"` stops the run when supermemory fails |

`agent_name` must match the `name` of your `LightAgent`. `rerank` and
`rewrite_query` can each use an extra operation per search.

supermemory can also merge overlapping results into a summary. The adapter
doesn't offer that, because a merged summary has no owner label to check.

### Delete one person's memory

These are methods on the adapter. `MemoryProtocol` is unchanged.

```python
maya = agent.memory_policy.scoped_user_id("maya")
memory.delete_user(maya)
```

Always build the id this way, so that it includes the policy namespace. A plain
`"maya"` is a different id, and nothing would be deleted.

This deletes Maya's namespace: the messages, the facts and the profile. Omar's
namespace isn't touched. It returns `False` if there was nothing to delete, and
a failed deletion always raises, whatever `on_error` is set to. You need to be an
owner or admin of the supermemory organization, and an API key needs full access.

To forget single facts, use the ids that `retrieve` returns:

```python
facts = memory.retrieve("food", maya)["results"]
memory.forget(maya, [fact["id"] for fact in facts if "vegetarian" in fact["memory"].lower()])
```

Forgetting hides a learned fact from search and the profile, but the original
message stays stored. With `search_mode="chunks"` or `"hybrid"` it can still be
recalled. Use `delete_user` for an erasure request, and delete your own session
history, logs and traces as well.

### What leaves your machine

| When | Sent to supermemory |
| --- | --- |
| Saving | The user's message, the scoped and original user id, the agent name, LightAgent's trace and run ids, the source and scope, and your `metadata`, `supporting_context` and bucket descriptions |
| Recalling | The user's message, the scoped user id, the agent name if you set `agent_name`, the bucket names, and your filter |
| Signing in | Your approval in the browser, and the tokens that keep you signed in |

The adapter doesn't send the model's replies, system prompts, tool calls or
session history. In a LightFlow, a step's message can include the replies of
earlier steps, and that message is saved like any other.

Messages stay in supermemory until you delete them. supermemory can drop a
learned fact earlier, when it was only true for a while. For encryption, data use
and self-hosting, see
[Security and compliance](https://supermemory.ai/docs/overview/security).

Recalled memory is text a user once wrote, so treat it as untrusted. The adapter
turns each memory into one list item, so it can't start a new section of the
prompt. See also [Memory Security Guidance](memory_security.md).

### When something goes wrong

| Situation | What happens |
| --- | --- |
| supermemory is down or slow | The agent answers without memory and logs a warning with no user content. Use `on_error="raise"` to stop the run instead |
| Your sign-in has ended | Same as above, and the log tells you to sign in again. After a restart, the adapter uses `SUPERMEMORY_API_KEY` instead, if it is set |
| Writes are turned off in `MemoryPolicy` | Nothing is sent to be saved. Recall still works |
| A search result has no owner or the wrong one | It is dropped |
| A save names a different owner in its metadata | `ValueError`, and no request is sent |
| The person is blank or unknown | `ValueError`, and no request is sent |

Profile facts carry only their user, source and scope, and no score. So
`MemoryPolicy` settings that need more, such as `min_confidence` or
`allowed_trust_levels`, drop the ones that the search didn't also find. The same
goes for `allowed_agent_names`, unless you set `agent_name`.

### Tests

The offline tests use a fake client and a fake sign-in server, need no account,
and run in the default CI:

```bash
PYTHONPATH=. python -m pytest -q tests/test_supermemory_memory_adapter_example.py tests/test_supermemory_sign_in_example.py
```

The live check runs separately. It creates two throwaway people, checks that
each recalls only their own memory, deletes one, confirms the other is intact,
and then deletes both:

```bash
python example/supermemory_memory_adapter.py
```

### Learn more

- [Namespaces](https://supermemory.ai/docs/concepts/container-tags) and
  [multi-tenancy](https://supermemory.ai/docs/concepts/multi-tenancy)
- [Profiles](https://supermemory.ai/docs/concepts/user-profiles) and
  [buckets](https://supermemory.ai/docs/user-profiles/buckets)
- [Filtering](https://supermemory.ai/docs/concepts/filtering)
- [API keys](https://supermemory.ai/docs/authentication)
- [API reference](https://supermemory.ai/docs/v5/api-reference/overview) and
  [Python SDK](https://github.com/supermemoryai/python-sdk)
