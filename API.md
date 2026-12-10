# HTTP API

The app at `http://127.0.0.1:8080` answers JSON. Start it with `docker compose up -d` before calling anything. These are the same routes the page and the MCP server use. A program can call them directly. The MCP server does not add a second API: it posts to these routes and shortens the passage text before it returns the result to the model.

There is no authentication. The server does not send CORS headers, so call it from a script or another process on this machine. A page served from a different origin cannot call it from the browser.

POST bodies are JSON objects. The largest accepted body is 1 MB. Send `Content-Type: application/json`. An empty body, a body that is not JSON, or a JSON value that is not an object is rejected.

A failed call returns an object with one field:

```json
{"error": "Enter a question"}
```

| Status | When |
| --- | --- |
| 200 | The call finished. |
| 202 | An ingest was accepted and is running in the background. |
| 400 | The body or a query parameter was rejected. `error` is the reason. |
| 404 | The path is unknown, or GitHub could not be read for a branch lookup. |
| 409 | An ingest is already running. The body also includes `ingest`. |
| 500 | The call failed while running. |
| 502 | File history could not be read from git. |
| 503 | Postgres could not be reached. `GET /api/status` also includes `ingest` and `started`. |

A written answer waits on the language model. With Ollama that wait can run to `OLLAMA_TIMEOUT`, which defaults to 600 seconds. With Claude it can run to `ANTHROPIC_TIMEOUT`, which defaults to 180 seconds. Give `query`, `features`, `testing`, and `impact` at least that long when `answer` is left on. `search` does not call the model.

`answer` defaults to true on these routes. Set it to false when you only want the passages. The MCP tools default the other way and leave the app's written answer off unless you ask for it.

`repo` accepts `owner/name`, an `https://github.com/owner/name` URL, or `git@github.com:owner/name.git`. Omit it to use every indexed repository. A name that is not indexed returns 400 and lists the ones that are.

## Contents

- [Calling it](#calling-it)
- [Objects](#objects)
- [GET /api/status](#get-apistatus)
- [GET /api/branches](#get-apibranches)
- [GET /api/default-branch](#get-apidefault-branch)
- [GET /api/freshness](#get-apifreshness)
- [POST /api/query](#post-apiquery)
- [POST /api/search](#post-apisearch)
- [POST /api/features](#post-apifeatures)
- [POST /api/testing](#post-apitesting)
- [POST /api/impact](#post-apiimpact)
- [POST /api/flow](#post-apiflow)
- [POST /api/sequence](#post-apisequence)
- [POST /api/erd](#post-apierd)
- [POST /api/audit](#post-apiaudit)
- [POST /api/rails](#post-apirails)
- [POST /api/model](#post-apimodel)
- [POST /api/supported](#post-apisupported)
- [POST /api/used](#post-apiused)
- [POST /api/history](#post-apihistory)
- [POST /api/ingest](#post-apiingest)
- [POST /api/remove](#post-apiremove)

## Calling it

```powershell
Invoke-RestMethod http://127.0.0.1:8080/api/status
```

```powershell
$body = @{
    question = "where is the application submitted"
    repo = "hmcts/hwf-publicapp"
    answer = $false
} | ConvertTo-Json
Invoke-RestMethod -Method Post -Uri http://127.0.0.1:8080/api/query -ContentType "application/json" -Body $body
```

The same call in Python, using only the standard library:

```python
import json
import urllib.request

def call(method, path, body=None):
    data = None if body is None else json.dumps(body).encode("utf-8")
    request = urllib.request.Request(
        "http://127.0.0.1:8080" + path,
        data=data,
        headers={} if data is None else {"Content-Type": "application/json"},
        method=method,
    )
    with urllib.request.urlopen(request, timeout=600) as response:
        return json.load(response)

passages = call("POST", "/api/query", {
    "question": "where is the application submitted",
    "repo": "hmcts/hwf-publicapp",
    "answer": False,
})
```

`urllib` raises on a status other than 200. Read the response body of that error for the `error` string. `202` from ingest is a success for this purpose.

## Objects

These objects appear on more than one route.

### Repository

Returned by status, freshness is separate, and by remove.

| Field | Type | Meaning |
| --- | --- | --- |
| `name` | string | `owner/name`. |
| `branch` | string | Branch that was indexed. |
| `commit_sha` | string | First 12 characters of the indexed commit. |
| `ingested_at` | string | ISO-8601 time the index was stored. |
| `files` | integer | Files stored for this repository. |
| `chunks` | integer | Chunks stored for this repository. |

A retrieval response uses a shorter repository object: `name`, `branch`, and `commit_sha` only.

### Model

| Field | Type | Meaning |
| --- | --- | --- |
| `configured` | boolean | A language model is available to write answers. |
| `provider` | string | `openai`, `anthropic`, or `ollama`. |
| `name` | string or null | Model that writes the answer. Null when none is configured. |
| `retrieval` | string or null | Model that turns a question into searches. |
| `hint` | string or null | How to configure a model, when none is configured. |

### Hit

One retrieved passage. The HTTP response includes the full chunk. The MCP server cuts `content` at 1500 characters.

| Field | Type | Meaning |
| --- | --- | --- |
| `repo` | string | `owner/name`. |
| `path` | string | Path inside the repository. |
| `start_line` | integer | First line of the chunk, 1-based. |
| `end_line` | integer | Last line of the chunk. |
| `symbol` | string or null | Method, class, or scenario name when the chunk has one. |
| `kind` | string | What the chunk is, such as a class, method, or scenario. |
| `content` | string | The chunk text. |
| `score` | number | Closeness to the question, rounded to 4 decimal places. |
| `url` | string | Link to those lines on the indexed commit. Present when the commit and path can form a GitHub URL. |
| `via` | string | Call path, on an impact reference that was reached through other names. A `⇢` in the path is an uncertain hop. |
| `possible` | boolean | True when `via` contains an uncertain hop. |

### Usage

Present on a finished query, search, features, testing, impact, flow, or history response.

| Field | Type | Meaning |
| --- | --- | --- |
| `seconds` | number | Total of the stages. |
| `prompt_tokens` | integer | Language-model prompt tokens. Embedding adds none. |
| `completion_tokens` | integer | Language-model completion tokens. |
| `total_tokens` | integer | Sum of the two token counts. |
| `stages` | array | One object per stage: `name`, `seconds`, `prompt_tokens`, `completion_tokens`, `total_tokens`, `model`, `note`. A count is null when that stage did not call a model. |

### Ingest

| Field | Type | Meaning |
| --- | --- | --- |
| `running` | boolean | This server is building an index. |
| `elsewhere` | boolean | Another process holds the ingest lock. The page shows this as "Another process is building an index". |
| `repo` | string or null | Repository the running ingest was given. |
| `log` | string | Tail of the ingest log, kept after it finishes. At most 20000 characters. |
| `error` | string or null | Why the last ingest failed. |
| `progress` | object or null | `phase` is `clone`, `index`, or `done`. `done` and `total` count files. `chunks` is how many chunks are stored. `label` is the line the page shows. `percent` is 0 to 100, or null while `total` is 0. |

Only one index is built at a time. A second ingest is refused whether it came from this API, the page, or the command line.

## GET /api/status

What is indexed, which model is configured, and whether an ingest is running. This does not ask GitHub. Poll it while an ingest runs.

```powershell
Invoke-RestMethod http://127.0.0.1:8080/api/status
```

```json
{
  "repositories": [
    {
      "name": "hmcts/hwf-publicapp",
      "branch": "master",
      "commit_sha": "abc123def456",
      "ingested_at": "2026-11-21T12:00:00+00:00",
      "files": 420,
      "chunks": 3100
    }
  ],
  "model": {
    "configured": true,
    "provider": "ollama",
    "name": "qwen2.5-coder:32b-instruct-q5_K_M",
    "retrieval": "qwen2.5-coder:7b",
    "hint": null
  },
  "ingest": {
    "running": false,
    "elsewhere": false,
    "repo": null,
    "log": "",
    "error": null,
    "progress": null
  },
  "started": "2026-11-23 17:00 UTC"
}
```

`started` is when this process began, in `YYYY-MM-DD HH:MM UTC`.

## GET /api/branches

Branch names on GitHub for a repository that may not be indexed yet. The default branch is first. The lookup runs `git ls-remote`.

Query parameter `repo` is required.

```powershell
Invoke-RestMethod "http://127.0.0.1:8080/api/branches?repo=hmcts/hwf-publicapp"
```

```json
{
  "default": "master",
  "branches": ["master", "develop"]
}
```

400 when `repo` is missing or not `owner/name` or a GitHub URL. 404 when the remote cannot be read, with `error` set to `The branches could not be read`.

## GET /api/default-branch

The default branch only. Same `repo` parameter and same failure cases as `/api/branches`. A 404 here says `The default branch could not be read`.

```json
{"branch": "master"}
```

## GET /api/freshness

Compares each indexed commit with the commit that branch points at on GitHub. An answer is reused for ten minutes. `?refresh=1` asks GitHub again. Each remote lookup waits up to 20 seconds. A branch that cannot be read has `remote` null and `stale` false.

```powershell
Invoke-RestMethod "http://127.0.0.1:8080/api/freshness?refresh=1"
```

```json
{
  "repositories": [
    {
      "name": "hmcts/hwf-publicapp",
      "branch": "master",
      "indexed": "abc123def456",
      "remote": "def456abc123",
      "stale": true
    }
  ]
}
```

`indexed` and `remote` are the first 12 characters of the commit. `stale` is true when the remote commit was read and is not the indexed commit.

## POST /api/query

Nearest passages for a question, and a written answer when `answer` is true and a model is configured.

```json
{
  "question": "where is the application submitted",
  "repo": "hmcts/hwf-publicapp",
  "k": 12,
  "answer": false,
  "index": "code",
  "fusion": "rrf",
  "paths": ["app/controllers/submissions_controller.rb"]
}
```

| Field | Required | Meaning |
| --- | --- | --- |
| `question` | yes | The question. |
| `repo` | no | Limit the search to one repository. |
| `k` | no | How many passages to return. An integer from 1 to 30. The default is 12, or `RAG_K` when that is set. |
| `answer` | no | Write a reply from the passages. Default true. Set false to skip the model. |
| `index` | no | `text`, `code`, or `both`. Default `code`, or `RAG_INDEX`. `code` uses the code embedding model. `text` uses the general-English model. `both` searches both and merges the rankings. |
| `fusion` | no | `rrf` or `score`. Default `rrf`, or `RAG_FUSION`. `rrf` is reciprocal rank fusion. `score` adds the cosine similarity to the keyword rank. Use `score` with `index` `both`. |
| `paths` | no | Files or directories to search. Other files are left out. At most 400 paths are kept. |
| `nodes`, `edges` | no | A flow chart already returned by `/api/flow`. See [Asking about a journey](#asking-about-a-journey). |

```json
{
  "repositories": [
    {"name": "hmcts/hwf-publicapp", "branch": "master", "commit_sha": "abc123def456"}
  ],
  "queries": ["application submitted", "submissions controller"],
  "index": "code",
  "fusion": "rrf",
  "truncated": false,
  "passage_limit": 12,
  "hits": [],
  "matches": [],
  "answer": null,
  "answer_error": null,
  "usage": {"seconds": 1.2, "prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0, "stages": []},
  "model": {"configured": true, "provider": "ollama", "name": "qwen2.5-coder:7b", "retrieval": "qwen2.5-coder:7b", "hint": null}
}
```

`queries` is the list of searches the retrieval model produced, or the question itself when that step is skipped. `truncated` is true when more matches exist than `k`. `hits` is the passages, closest first. `matches` is lines inside those passages that match the question: `{path, line, text}`.

`answer` is the written reply, or null when `answer` was false, no passages were found, or no model is configured. `answer_error` is set when a reply was requested and the model failed. The reply is Markdown and cites paths and line numbers. It is written only from the passages.

A question that asks what calls a class or method is answered as an impact lookup. The body is the [impact](#post-apiimpact) shape, with two extra fields: `routed` is `"impact"` and `target` is the name that was looked up. That routing is skipped when `nodes` are sent.

400 messages you will see: `Enter a question`, `Passages must be a number from 1 to 30`, `Index must be text, code, or both`, `Fusion must be rrf or score`, `Paths must be a list`, and `Repository <name> is not indexed. Indexed repositories: ...`.

### Asking about a journey

Send the chart's `nodes` and `edges` back with the question, and send the same `repo`. A question that names a step and an answer on an arrow returns that arrow and does not search:

```json
{
  "journey": true,
  "branches": [
    {
      "from_id": "fee",
      "from": "Fee",
      "label": "yes",
      "to_id": "income",
      "to": "Income",
      "path": "app/models/forms/income.rb",
      "url": "https://github.com/hmcts/hwf-publicapp/blob/abc123def456/app/models/forms/income.rb#L1"
    }
  ],
  "hits": [],
  "queries": [],
  "usage": {}
}
```

Any other question is searched only in the files for the steps on that chart. The response then has `journey` true and `scoped` true, plus the usual `hits`. When the chart has no files, `hits` is empty and `message` is `This journey has no files to search.`

`paths` is the same restriction without sending the chart. Each entry is a file or directory relative to the repository root. `..` is dropped.

A chart is rejected with `Journey must be a chart` when `nodes` or `edges` is not a list, and with `Journey is too large` when there are more than 400 nodes or 800 edges.

## POST /api/search

Passages that contain the text. A quoted phrase is matched exactly. A regular expression inside quotes is used as written. This route does not write an answer.

```json
{
  "question": "look under /features for \"with income '8000' and average\"",
  "repo": "hmcts/hwf-publicapp",
  "k": 12
}
```

`question` is required. `repo` and `k` match query. `index` and `fusion` are accepted and behave as they do on query; omit them to use the defaults. The response has the same fields as query. `answer` and `answer_error` are null.

400 when `question` is blank: `Enter a search`.

## POST /api/features

Cucumber steps already in the suite. A pasted Gherkin line is matched as that line, including its step definition. A request to write a feature is searched as the behaviour. The question planner is not used. The search stays on the code index with `rrf`.

```json
{
  "question": "When I submit the application",
  "repo": "hmcts/hwf-publicapp",
  "k": 12,
  "answer": true
}
```

The response matches query, with `index` `"code"`, `fusion` `"rrf"`, and one extra field: `drafting` is true when the question was treated as a feature to write. When `drafting` is true and `answer` is true, the written answer quotes only steps that appear in the passages.

400 when `question` is blank: `Enter a feature or a step`.

## POST /api/testing

How to run the Cucumber suite under `features/`, a group of scenarios, or one scenario, and how to debug a scenario that is being written. Commands are quoted from that repository. RSpec and Minitest are left out. The search stays on the code index with `rrf`.

```json
{
  "question": "how do I run the fee scenario",
  "repo": "hmcts/hwf-publicapp",
  "answer": true
}
```

The response matches features, with `testing` true instead of `drafting`.

400 when `question` is blank: `Enter a test to run or debug`.

## POST /api/impact

Definitions, callers, and a diagram for a class, method, file, or FactoryBot call such as `FactoryBot.create(:claim)`.

```json
{
  "target": "OnlineApplication",
  "repo": "hmcts/hwf-publicapp",
  "answer": false
}
```

`target` is required. `repo` is optional. `answer` defaults to true. There is no `k`; the lookup returns the definitions and references it found, and the written answer reads a short sample of them.

```json
{
  "repositories": [],
  "definitions": [],
  "references": [],
  "related": [],
  "gaps": [],
  "definition_count": 1,
  "reference_count": 4,
  "truncated": false,
  "callers_omitted": 0,
  "callers_capped": false,
  "possible_count": 0,
  "diagram": {"nodes": [], "edges": []},
  "answer": null,
  "answer_error": null,
  "usage": {},
  "model": {}
}
```

`definitions`, `references`, `related`, and `gaps` are [hits](#hit). A reference reached through a call has `via`. `possible_count` is how many of those hops are uncertain. `callers_omitted` is callers left out of the list, and `callers_capped` is true when that list was cut. `truncated` is true when the result was cut. `definition_count` and `reference_count` count what was found, including omitted callers.

Each diagram node is `{id, label, kind, depth, path}`. `kind` is `definition` or `caller`. `depth` is 0 on the definition and increases back along the callers. `path` is the file, when one is known. Each edge is `{from, to}` and points toward the definition. An uncertain edge also has `possible` true. A mention with no call path is left off the diagram.

400 when `target` is blank: `Enter a class, method, or file`.

## POST /api/flow

Journeys found in the indexed checkout. Help with Fees comes from the application's question list or its redirects. A test suite comes from its page objects and the journey that clicks through them. A start path such as `/steps/opening/start_or_continue` draws the journey an application chooses in its decision tree.

```json
{
  "repo": "ministryofjustice/c100-application",
  "start": "/steps/opening/start_or_continue"
}
```

Both fields are optional. Omit `repo` to read every indexed repository. Omit `start` to use a question list, redirects, page objects, or, when none of those exist, the opening step of a decision tree. Set `start` to begin at another step.

```json
{
  "repositories": [],
  "charts": [
    {
      "title": "Apply for help with fees",
      "repository": "hmcts/hwf-publicapp",
      "note": "Each box opens the file for that step.",
      "nodes": [
        {
          "id": "fee",
          "label": "Fee",
          "kind": "step",
          "path": "app/models/forms/fee.rb",
          "start_line": 1,
          "end_line": 1,
          "url": "https://github.com/hmcts/hwf-publicapp/blob/abc123def456/app/models/forms/fee.rb#L1"
        }
      ],
      "edges": [
        {"from": "fee", "to": "income", "label": "yes"}
      ]
    }
  ],
  "message": "",
  "usage": {}
}
```

When more than one repository is drawn, each `title` is prefixed with `owner/name — `. An arrow label is the answer that chooses it. An empty label follows the question list.

`nodes` and `edges` are the spine drawing: the main path in one column. `crossings` is how many of those arrows cross. When another drawing crosses less and moves a branch into another column, `layouts.spread` is present. Its `nodes` give each step a `row` and `column`, its `edges` give each arrow a `route` (`straight`, `side`, or `lane`), and a lane may name a `lane` and a `channel`. A lane that stays on the main path sets `gutter` to `left`. `layouts.spread.crossings` is the lower count. The page offers Spine and Spread only then. A short journey that stays in one column has no second drawing.

A node may include `visited` true, `visit_count`, and `visits` (up to four feature or step-definition paths) when a feature names that step. `kind` is `step` or `end`.

When the branch has commits newer than the index, a chart includes `changes`:

| Field | Meaning |
| --- | --- |
| `remote` | First 12 characters of the branch tip. |
| `added` | Step labels present at the tip and not in the index. At most 12. |
| `removed` | Step labels in the index and not at the tip. At most 12. |
| `rewired` | Steps whose outgoing arrows differ. Each item has `id`, `label`, `before`, and `after`. |
| `added_count`, `removed_count`, `rewired_count` | Totals before the lists were cut. |
| `unchanged` | True when nothing was added, removed, or rewired. |
| `unavailable` | True when the tip could not be compared. |

`message` is empty when every selected repository produced a chart. Otherwise it says the checkout is missing, the start path was not found, or no journey was found. A missing checkout asks you to index that repository again.

## POST /api/sequence

The calls in one flow step, in the order its file writes them. The page calls this when Open a box in is Sequence diagram and a box is chosen.

```json
{
  "repo": "hmcts/hwf-publicapp",
  "path": "app/controllers/applications/process/partner_informations_controller.rb",
  "line": 4,
  "label": "Partner"
}
```

| Field | Required | Meaning |
| --- | --- | --- |
| `repo` | yes | One indexed repository. |
| `path` | yes | The file the box points at. |
| `line` | no | A line in that file. The method that contains it is drawn. Omit it to draw every instance method. |
| `label` | no | The box label, used as the diagram title. |

```json
{
  "title": "Partner",
  "symbol": "Partner#create",
  "path": "app/controllers/applications/process/partner_informations_controller.rb",
  "participants": ["Partner", "Browser"],
  "messages": [
    {"from": "Partner", "to": "Browser", "label": "redirect_to application_details_path", "line": 5}
  ],
  "note": "Calls in Partner#create, in the order that file writes them.",
  "start_line": 4,
  "end_line": 6,
  "url": "https://github.com/hmcts/hwf-publicapp/blob/abc123def456/app/controllers/applications/process/partner_informations_controller.rb#L4-L6"
}
```

`participants` are the class and each receiver, left to right. `Request` is the caller when more than one method is drawn. `Browser` receives `redirect_to` and `render`. `Routes` receives a path helper. A call to another method in the same class is followed one level, and so is a call into one other class in the checkout. `messages` keeps source order, including both arms of a branch. At most 24 messages are returned. `note` says when the file is not Ruby, has no calls, or was cut short.

400 when the repository, path, or line is missing or invalid. 404 when the checkout or the file is not on disk.

## POST /api/erd

The ActiveRecord tables and the associations that stay in the database. A flow chart is one request. This is the model that outlives that request. The page calls this from the ERD tab.

```json
{
  "repo": "hmcts/hwf-staffapp",
  "focus": "Application"
}
```

| Field | Required | Meaning |
| --- | --- | --- |
| `repo` | yes | One indexed repository. |
| `focus` | no | A table or model name. Omit it to draw every application table. A name draws that table and the tables it joins. |

```json
{
  "repositories": [],
  "tables": [
    {
      "name": "appeals",
      "models": ["Appeal"],
      "subtitle": "Appeal",
      "polymorphic": false,
      "path": "app/models/appeal.rb",
      "line": 1,
      "columns": [
        {"name": "id", "type": "bigint", "primary": true, "null": false},
        {"name": "application_id", "type": "bigint", "primary": false, "null": false, "references": "applications"}
      ],
      "more": 2,
      "focused": true,
      "url": "https://github.com/hmcts/hwf-staffapp/blob/abc123def456/app/models/appeal.rb#L1"
    }
  ],
  "associations": [
    {
      "from": "appeals",
      "to": "applications",
      "kind": "one",
      "label": "application",
      "inverse": "appeal",
      "column": "application_id",
      "optional": false,
      "path": "app/models/appeal.rb",
      "line": 2
    }
  ],
  "note": "Appeal and the tables it joins. 3 of 20 tables. Tables come from db/schema.rb and the ActiveRecord models. Framework tables are left out.",
  "message": "",
  "focus": "appeals",
  "table_count": 20,
  "usage": {}
}
```

`tables` are the boxes. `models` lists the ActiveRecord classes stored in that table, so a single-table inheritance hierarchy shares one box. `columns` are the ones to draw: the primary key, the foreign keys, and a short list of other columns. `more` is how many further columns were left out. A focused table keeps a longer list than its neighbours. A column that is a foreign key has `references`. `polymorphic` is true for an interface such as `notable`, and its `name` is `poly:` plus that association.

`associations` are the lines. `from` is the table that holds the foreign key. `kind` is `many` (many of `from` belong to one `to`), `one` (one to one), `many_to_many`, `through`, or `polymorphic`. `label` is the `belongs_to` name. `inverse` is the `has_many` or `has_one` name when the model declares it. A `through` association also has `through`. `optional` is true when the `belongs_to` is optional.

Framework tables such as `active_storage`, `action_text`, `schema_migrations`, and `ar_internal_metadata` are left out. A `belongs_to` whose table is not in the checkout is counted in `note` and is not drawn. `message` is set when `focus` names nothing. `table_count` is the number of application tables before a focus is applied.

`join: true` with `from` and `to` returns `join` instead of the diagram. `join.sql` is `SELECT *` plus an `INNER JOIN` for each foreign key between the two tables. When the tables are not directly linked, the statement joins the tables in between. `join.note` names those tables, an optional foreign key, and another foreign key that was not used. `join.message` is set when a name matches nothing, the two names are the same table, or no association connects them.

`names: true` returns `tables` instead of the diagram. Each entry has `name` and `models`. Polymorphic names are left out. The page uses this list for the From and To fields, and narrows it as you type.

`models` lists every application model and the table it stores, whether or not the diagram is focused. Each entry has `model`, `table`, `path`, and `line`. A form object that reuses a model name does not replace the ActiveRecord class.

400 when the repository is missing, a name is not text, or `join` is set without both tables. 404 when the checkout is not on disk.

## POST /api/audit

Created and updated times for one row and every table a foreign key links to it. The page calls this from the Audit tab. The result is one SQL statement. This app reads the schema from the checkout and does not run the statement against the application database.

```json
{
  "repo": "hmcts/hwf-staffapp",
  "focus": "Application",
  "id": "42"
}
```

| Field | Required | Meaning |
| --- | --- | --- |
| `repo` | yes | One indexed repository. |
| `focus` | yes | A table or model name, such as `Application` or `applications`. |
| `id` | yes | The primary key of that row. An integer or a UUID. |

```json
{
  "repositories": [],
  "sql": "SELECT applications.id, 'applications' AS tablename, 'created' AS action, applications.created_at AS Date_Time\nFROM applications\nWHERE applications.id = 42\nUNION ALL\nSELECT users.id, 'users(user_id)' AS tablename, 'created' AS action, users.created_at AS Date_Time\nFROM users\nINNER JOIN applications ON applications.user_id = users.id\nWHERE applications.id = 42\nORDER BY Date_Time",
  "note": "Times for applications 42 and the tables linked to it by a foreign key. Each part reads created_at, and updated_at when it differs. users is reached by user_id, completed_by_id, and deleted_by_id, so each link is named.",
  "message": "",
  "table": "applications",
  "id": "42",
  "usage": {}
}
```

`sql` is a `UNION ALL`. The row itself is one part. Each linked table is another. A part reads `created_at`. A second part reads `updated_at` when that column exists, and only where it differs from `created_at`. Each other datetime or timestamp, such as `deleted_at`, `completed_at`, or `decision_date`, is a further part, and only where the value is not null. A trailing `_at` is removed from the action, so `completed_at` is `completed` and `confirmation_sent_at` is `confirmation_sent`. `decision_date` stays `decision_date`. A `date` column such as `date_of_birth` is left out, unless that column is stored as a datetime or timestamp. The statement ends with `ORDER BY Date_Time`.

A table linked by one foreign key is named on its own, as in `applicants`. A table linked by more than one is named with the column, as in `users(user_id)`, `users(completed_by_id)`, and `users(deleted_by_id)`. A polymorphic link also matches the type column, such as `notable_type = 'Application'`. A `has_many :through` is left out. A linked table with no `created_at` is left out, and `note` says so.

`message` is set when the name matches nothing, or the id is not an integer or a UUID. `id` is accepted as a JSON string or a JSON integer.

400 when the repository, the name, or the id is missing, or a field is not text. 404 when the checkout is not on disk.

## POST /api/rails

Ruby that loads one row and the models a foreign key links to it. The page calls this from the Rails tab. The result is code for the Rails console. This app reads the schema from the checkout and does not run the code.

```json
{
  "repo": "hmcts/hwf-staffapp",
  "focus": "Application",
  "reference": "PA26-000723"
}
```

| Field | Required | Meaning |
| --- | --- | --- |
| `repo` | yes | One indexed repository. |
| `focus` | yes | A table or model name, such as `Application` or `applications`. |
| `reference` | yes | The `reference` of that row, such as `PA26-000723`. |

```json
{
  "repositories": [],
  "code": "application = Application.find_by(reference: \"PA26-000723\")\napplicant = Applicant.find_by(application_id: application.id)",
  "note": "Console code for Application PA26-000723 and the models a foreign key links to it. find_by loads one row. where loads every row of a has_many.",
  "message": "",
  "table": "applications",
  "reference": "PA26-000723",
  "usage": {}
}
```

The script starts with `format_md_value`, `print_md_vertical`, `print_csv`, `print_text`, and `print_text_rows`. `format_md_value` keeps each value to 25 characters, so a long field such as `encrypted_password` or `current_sign_in_ip` is cut short. A decimal such as `0.16e5` is written as `16,000`. `print_text` writes one variable as aligned text that stays lined up inside a code block. `print_text_rows` writes a header and one spaced line per record. `print_md_vertical` writes a markdown table, and `print_csv` writes CSV. All of them keep the `=== APPLICATION ===` heading and format values with `format_md_value`. Each printer prints every column when called with the name and the record. Pass a column list to print only those columns, as in `print_text(name, data, %w[id reference])`. Both calls are commented inside each printer. The next lines load the row with `find_by(reference:)`, then each linked model. A linked model still uses the row's id, as in `application.id`. A `belongs_to` or `has_one` uses `find_by`. A `has_many` uses `where`. A polymorphic link also matches the type column, such as `notable_type: "Application"`. A second link to the same model uses the association name, such as `completed_by` and `user`. A `has_many :through` is left out, and `note` names it. The script ends by calling `print_text` for every variable it assigned. The `print_md_vertical`, `print_csv`, and `print_text_rows` calls are commented out. A comment there says that markdown formats in a Jira comment after the console text is copied into a text file and copied again.

`message` is set when the name matches nothing, or the reference is empty or not a single line of text. `reference` is a JSON string.

400 when the repository, the name, or the reference is missing, or a field is not text. 404 when the checkout is not on disk.

## POST /api/model

Columns from `db/schema.rb`. The page calls this from the Data Model tab. A name matches any column that contains it, so `children` finds `applications.children` and `applications.children_age_band`. A type matches the schema type. `timestamp` matches `datetime`, which is how schema.rb writes a timestamp.

```json
{
  "repo": "hmcts/hwf-staffapp",
  "query": "children"
}
```

| Field | Required | Meaning |
| --- | --- | --- |
| `repo` | yes | One indexed repository. |
| `query` | no | Part of a column name, or a type such as `integer` or `timestamp`. Omit it and the result asks for one. |

```json
{
  "repositories": [],
  "columns": [
    {
      "table": "applications",
      "column": "children",
      "type": "integer",
      "path": "db/schema.rb",
      "line": 101,
      "url": "https://github.com/hmcts/hwf-staffapp/blob/abc123def456/db/schema.rb#L101"
    },
    {
      "table": "applications",
      "column": "children_age_band",
      "type": "text",
      "path": "db/schema.rb",
      "line": 102,
      "url": "https://github.com/hmcts/hwf-staffapp/blob/abc123def456/db/schema.rb#L102"
    }
  ],
  "query": "children",
  "count": 2,
  "message": "",
  "note": "Columns come from db/schema.rb. Framework tables are left out.",
  "usage": {}
}
```

`columns` is every match. An exact column name comes before a name that only contains the query, and a type match comes after those. `url` opens that line of `db/schema.rb` on the indexed commit. Framework tables such as `active_storage` are left out. `message` is set when `query` is blank or nothing matches. `note` says when `timestamp` was read as `datetime`.

400 when the repository is missing or `query` is not text. 404 when the checkout is not on disk.

## POST /api/supported

The APIs this application serves. A route counts when its path is under `api` or it is declared as JSON. HTML form steps are left out. The page calls this from the APIs supported tab.

```json
{
  "repo": "hmcts/hwf-staffapp",
  "name": "submissions"
}
```

| Field | Required | Meaning |
| --- | --- | --- |
| `repo` | yes | One indexed repository. |
| `name` | no | An API name or path. Omit it to list every supported API. A name returns that API and its request and response fields. |

```json
{
  "repositories": [],
  "apis": [
    {
      "name": "submissions",
      "verb": "POST",
      "path": "/api/submissions",
      "host": "",
      "auth": "HTTP token",
      "request": [
        {
          "name": "online_application",
          "required": true,
          "children": [{"name": "married", "required": false, "children": []}]
        }
      ],
      "response": [{"name": "result", "required": false, "children": []}],
      "summary": "online_application, married",
      "file": "app/controllers/api/submissions_controller.rb",
      "line": 4,
      "url": "https://github.com/hmcts/hwf-staffapp/blob/abc123def456/app/controllers/api/submissions_controller.rb#L4",
      "route_file": "config/routes.rb",
      "route_line": 3,
      "route_url": "https://github.com/hmcts/hwf-staffapp/blob/abc123def456/config/routes.rb#L3"
    }
  ],
  "detail": true,
  "note": "APIs this application supports. A route counts when its path is under api or it is declared as JSON. HTML form steps are left out.",
  "message": "",
  "count": 4,
  "usage": {}
}
```

`detail` is false for a blank name, and the page then shows the verb, path, auth, and a short `summary` of the request fields. `detail` is true when `name` matches, and the page shows the request tree and the response keys. `message` is set when the name matches nothing. `count` is the number of APIs before the name is applied. A request field comes from `params.require` and `permit`. A response field comes from `render json:`.

400 when the repository is missing or the name is not text. 404 when the checkout is not on disk.

## POST /api/used

The HTTP calls this application makes. The page calls this from the APIs used tab. The body is the same as [POST /api/supported](#post-apisupported): `repo` is required and `name` is optional.

A call counts when the code builds it with `Net::HTTP`, Faraday, or `connection.get` and the other verbs. The request fields are the ones the code puts in the body, the query, or the form, followed one step to the method that builds the hash. A path that is a method argument is filled in from each caller that passes a literal, a constant, or an interpolation. `host` is a URL, a `Settings` path, or the name of an environment variable, never a secret. `auth` is `client credentials` when the form sends `grant_type` or `client_secret`.

`detail`, `message`, and `count` mean the same as for a supported API. A blank name lists every call. A name such as `benefit_checks` returns that call.

400 when the repository is missing or the name is not text. 404 when the checkout is not on disk.

## POST /api/history

Recent versions of one file on the indexed repository's branch. The versions come from a local git clone. The indexed checkout stays on the commit that was embedded. At most twelve versions are returned, oldest of that window first. This route is not exposed by MCP.

```json
{
  "repo": "hmcts/hwf-publicapp",
  "path": "app/helpers/application_helper.rb",
  "block": "address_lookup_access_token"
}
```

| Field | Required | Meaning |
| --- | --- | --- |
| `repo` | yes | One indexed repository. |
| `path` | yes | File path inside the repository, or a GitHub blob URL for that file. |
| `block` | no | A method, class, or scenario. Blank means the whole file. When set, only commits that change that block are kept, and each version's text is the block alone. |

```json
{
  "repositories": [],
  "repo": "hmcts/hwf-publicapp",
  "branch": "master",
  "path": "app/helpers/application_helper.rb",
  "block": "address_lookup_access_token",
  "symbol": "address_lookup_access_token",
  "truncated": true,
  "versions": [
    {
      "sha": "0123456789abcdef0123456789abcdef01234567",
      "short": "0123456",
      "date": "2026-11-01T09:00:00+00:00",
      "author": "A Developer",
      "message": "Look up the address token",
      "url": "https://github.com/hmcts/hwf-publicapp/commit/0123456789abcdef0123456789abcdef01234567",
      "indexed": false,
      "text": "def address_lookup_access_token\nend\n",
      "omitted": null,
      "start_line": 40,
      "symbol": "address_lookup_access_token"
    }
  ],
  "usage": {}
}
```

`indexed` is true on the version that is the indexed commit. `text` is the file or the block. `omitted` is `deleted`, `too large`, or `binary` when the text is left out, and null otherwise. `truncated` is true when older commits exist beyond the twelve shown, or the clone is still shallow. `start_line` and `symbol` are present on a block version.

400 when the repository is missing (`Choose one repository`), the path is missing (`Enter a file path`), or the block name is not a single method, class, or scenario. 502 when git cannot produce the history. The first call for a repository clones it, so that call can take a few minutes.

## POST /api/ingest

Start an index build. The call returns as soon as the build has started. Poll `GET /api/status` until `ingest.running` is false, then read `ingest.error` and `ingest.progress`.

```json
{
  "repo": "https://github.com/hmcts/hwf-publicapp",
  "branch": "master",
  "force": false
}
```

| Field | Required | Meaning |
| --- | --- | --- |
| `repo` | yes | Repository to index. |
| `branch` | no | Branch to check out. Omit it to use the remote default. |
| `force` | no | Build again even when this commit is already indexed. Default false. |

202:

```json
{"ingest": {"running": true, "elsewhere": false, "repo": "hmcts/hwf-publicapp", "log": "", "error": null, "progress": null}}
```

409 when this server is already ingesting (`An ingest is already running`) or another process holds the lock (`Another process is building an index`). The body includes `ingest`.

Do not restart the container while `ingest.running` is true.

## POST /api/remove

Delete one repository index and its checkout. Other repositories stay. The page asks before it calls this. The HTTP route does not: a successful POST deletes the index. The MCP tool adds its own `confirm` check before it calls this route.

```json
{"repo": "hmcts/hwf-publicapp"}
```

```json
{
  "removed": {
    "name": "hmcts/hwf-publicapp",
    "branch": "master",
    "commit_sha": "abc123def456",
    "ingested_at": "2026-11-21T12:00:00+00:00",
    "files": 420,
    "chunks": 3100
  },
  "repositories": []
}
```

`repositories` is the list that remains. 400 when `repo` is blank (`Choose a repository`) or that name is not indexed (`<name> is not indexed`). 409 when this server is ingesting.
