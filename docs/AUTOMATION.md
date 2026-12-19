# Automate Jobs and scenarios

Launch approved project versions from an orchestrator, wait for their results, cancel
them and collect their logs, one Job at a time or as a [scenario](JOBS.md#scenarios)
that runs several Jobs in order. To schedule them inside Duckpad instead, use a
scenario's schedules; to start one when an event occurs elsewhere, its
[webhook](#trigger-a-scenario-with-a-webhook). The `duckpad run` command does all of
this in one line and exits with a code schedulers act on. It is a client of the
stable `/api/v1` API, which Airflow, Control-M, cron and CI can also call directly.
The authenticated OpenAPI description is available at `/api/v1/openapi.json`; every
request and response in it has a typed schema. Other API routes serve Duckpad's
interface and are internal contracts.

## Prepare a Job and a token

1. Create an accepted tag from project history or a successful run. A project admin
   opens **Jobs**, creates a Job with a stable slug, selects its environment and
   chooses that tag. A tag Job keeps the commit recorded at creation or promotion,
   even if the tag later moves. A branch target resolves its head at each launch
   and is useful for acceptance runs.
2. For a shared scheduler, an instance admin creates a service account in
   **Instance settings → Users and permissions**, then gives it **Operator** access
   in the project's settings.
3. Create a named token for that service account in its account administration.
   People can create their own tokens in **User settings → API tokens**. Copy the
   token when it is shown: only its hash is stored. Set an expiration if needed,
   store it in the orchestrator's secret store and revoke it when no longer used.

Tokens use the account's current project permissions, so revocation or an access
change applies to subsequent requests. Send tokens in `Authorization: Bearer …`;
session authentication is also supported.

Jobs execute in internal read-only worktrees. Creating or promoting a Job confirms
its environment for API launches; the browser's run confirmation is not needed.
See [Version control](GIT.md) and the
[access matrix](INSTALLATION.md#accounts-and-project-access).

## Run a Job or a scenario from the command line

`duckpad run` launches a Job or a scenario, prints its progress, waits for the
outcome and exits with a code your scheduler can act on. It ships with the
`duckpad` package and uses only the Python standard library, without loading
DuckDB or the server.

```bash
export DUCKPAD_SERVER=https://duckpad.example.com
# DUCKPAD_TOKEN is supplied by your secret store.
duckpad run sales-daily-prod --timeout 2h
duckpad run --scenario nightly-sales --value business_date='"2026-11-17"' --timeout 3h
```

Without `DUCKPAD_SERVER` or `--server`, the command targets the local instance at
`http://127.0.0.1:8765`: on the machine that runs `duckpad start`, a token is enough.

| Option | Effect |
| --- | --- |
| `JOB` | Slug of the Job to launch; give either a Job or `--scenario` |
| `--scenario SCENARIO` | Slug of the [scenario](#launch-and-follow-a-scenario-run) to launch instead of a Job |
| `--value NAME=JSON` | A launch value of the scenario, repeatable; `JSON` is typed like the variable |
| `--server URL` | Duckpad address, instead of `DUCKPAD_SERVER` |
| `--token-file PATH` | Read the token from a file, instead of `DUCKPAD_TOKEN` |
| `--insecure` | Allow plain HTTP to another computer, which sends the token unencrypted |
| `--detach` | Print the run ID as soon as the run is accepted, then exit with 0 |
| `--timeout DURATION` | Cancel the run after a duration such as `45s`, `90m`, `2h` or `1h30m` |
| `--source`, `--reference` | Trigger recorded on the run; `cli` and no reference by default |
| `--idempotency-key KEY` | Launch key; by default, a new key for each invocation |

Partition options, described in [partitions](PARTITIONS.md#jobs-api-and-cli), apply
to Job launches only. A launch value is JSON: `amount=5`, `enabled=true`,
`regions='["EU","US"]'`, and text or a date in JSON quotes, such as
`region='"EU"'`.

The token is never accepted as an argument, because process lists show arguments to
other users of the machine. It must be an [API token](#prepare-a-job-and-a-token),
which starts with `dpk_`. The server address must use `https://`, or `http://` to
the same machine (`127.0.0.1`, `::1` or `localhost`): plain HTTP to another computer
would send the token unencrypted, so it needs `--insecure`, on a network you trust.
An address with credentials, a query or a fragment is refused. These rules apply to
[`duckpad validate` and `duckpad mcp`](MCP.md) too. The token is never printed, and
a refused address is not quoted back.

The command prints the run ID, its tag, commit and environment, a line each time the
run status or node counts change, then the run's
[text log](#wait-cancel-and-read-logs). For a scenario, it prints the status of each
step, then the log of each step's Job run, each step's outcome and the scenario's.
Errors and retries go to standard error.

### Exit codes

`duckpad run`, `duckpad validate` and `duckpad mcp` share one table; each command
uses the codes that apply to it, and its `--help` lists them.

| Exit code | `duckpad run` | `duckpad validate` | `duckpad mcp` |
| --- | --- | --- | --- |
| 0 | Success, or accepted with `--detach` | Valid definitions | The MCP client closed the connection |
| 1 | Failed | Invalid definitions | |
| 2 | Partial failure of a Job | | |
| 3 | Canceled or interrupted, including by SIGTERM or SIGINT | | |
| 4 | Refused because the Job or scenario, or a Job of the scenario, is already running; retrying later is safe | | |
| 5 | Refused: invalid usage, server address or token, authentication, permission, unknown Job or scenario, or invalid input | Refused: invalid usage, server address or token, authentication, permission or unknown worktree | Invalid usage, server address or token |
| 6 | Timeout reached; the run was canceled | | |
| 7 | Server unreachable | Server unreachable or failing | |

A scenario has no partial failure: a scenario run with a failed step exits with 1.

- **Network errors** and 5xx responses are retried for two minutes. A launch retry
  reuses the idempotency key, so a lost response never starts a second run. After a
  launch, exit code 7 means the run may still be running.
- **SIGTERM and SIGINT** (a Control-M kill, an Airflow timeout, Ctrl+C) make the
  command request cancellation, wait up to two minutes for the run to stop, print
  its log and exit with 3. A signal received before Duckpad confirmed the launch
  waits for its answer, or between retries resends the idempotency key, so the run
  Duckpad accepted is canceled too. An expired `--timeout` does the same and exits
  with 6. A run that finished before the cancellation reached it keeps its own exit
  code. A second signal stops the wait.
- **Redirects are refused**, so the token is never sent to another address: use the
  final HTTPS address. `HTTPS_PROXY`, `NO_PROXY` and `SSL_CERT_FILE` are honored.

### Scenarios

`--scenario` launches a scenario through
[its API](#launch-and-follow-a-scenario-run) and follows it like a Job: same
progress, timeout, signals and retries. Cancellation stops the active step and skips
the others. The scenario run records the trigger as
`{"source": "api", "client": "airflow", "reference": "…"}`, with the `--source`
and `--reference` you passed, and the token's account as its requester.

```bash
duckpad run --scenario nightly-sales --source airflow --reference 'nightly/2026-11-17' \
  --value business_date='"2026-11-17"' --idempotency-key 'nightly:2026-11-17:1'
```

### Airflow

Store the token as the password of an Airflow connection, here `duckpad_prod`; Airflow
masks it in task logs. The key includes the attempt number, so an Airflow retry
starts a new run, while the command's own retries reuse the key.

```python
from datetime import timedelta

from airflow.providers.standard.operators.bash import BashOperator  # Airflow 2: airflow.operators.bash

sales_daily = BashOperator(
    task_id="sales_daily",
    bash_command=(
        "duckpad run sales-daily-prod --source airflow"
        " --reference '{{ dag.dag_id }}/{{ run_id }}'"
        " --idempotency-key '{{ dag.dag_id }}:{{ task.task_id }}:{{ run_id }}:{{ ti.try_number }}'"
    ),
    env={"DUCKPAD_SERVER": "https://duckpad.example.com", "DUCKPAD_TOKEN": "{{ conn.duckpad_prod.password }}"},
    append_env=True,
    execution_timeout=timedelta(hours=2),
)
```

When `execution_timeout` expires, Airflow sends SIGTERM: the command cancels the run
before the task fails. Use `max_active_runs=1` on the DAG, since a Job admits one
run at a time.

### Control-M

Run the command in an OS job with a token file that only the agent's user can read
(`chmod 600`). Control-M variables fill the trigger and the key; `%%RUNCOUNT` changes
on each rerun, so a rerun starts a new run. The job's command line:

```bash
duckpad run sales-daily-prod --timeout 2h --server https://duckpad.example.com --token-file /opt/controlm/duckpad/sales.token --source control-m --reference '%%JOBNAME/%%ORDERID' --idempotency-key 'ctm:%%ORDERID:%%RUNCOUNT'
```

Add an **On/Do** action for `COMPSTAT=4` (Job or scenario already running) that
reruns the job after a delay. Other non-zero codes end the job as Not OK.

### cron

cron starts commands with a minimal `PATH`: call the command by its full path, and
keep its output for diagnosis.

```text
0 2 * * * DUCKPAD_SERVER=https://duckpad.example.com /opt/duckpad/bin/duckpad run sales-daily-prod --token-file /etc/duckpad/sales.token --source cron --timeout 2h >> /var/log/duckpad/sales-daily.log 2>&1
```

## Trigger a scenario with a webhook

A [scenario](JOBS.md#scenarios) whose **Accept webhook deliveries** trigger is on
accepts deliveries at `POST /api/v1/scenarios/{scenario}/webhook`. Authenticate
with the token of an account with Operator access, as for Jobs, and identify the
event with a `Webhook-Id` header of 1 to 256 characters, such as the sender's
event or delivery identifier.

```bash
printf 'header = "Authorization: Bearer %s"\n' "$DUCKPAD_TOKEN" |
  curl --silent --show-error --fail-with-body --config - \
  -H 'Content-Type: application/json' \
  -H 'Webhook-Id: orders-uploaded-2026-11-17' \
  -d '{"parameters":{"business_date":"2026-11-17"}}' \
  "$DUCKPAD_SERVER/api/v1/scenarios/nightly-sales/webhook"
```

The optional body accepts only `parameters`: values for the scenario's launch
values, typed like their variables. Text and dates are JSON strings, numbers JSON
numbers, booleans `true` or `false`, and lists arrays of text or of numbers. An
unknown name or field, or a value of the wrong type, returns **422**
`invalid_request`. A delivery carries no SQL,
connection settings or credentials; each accepted one runs the scenario, its
Jobs and their versions as they are at that moment.

An accepted delivery returns **202** with the scenario run:

```json
{
  "id": "scn_example",
  "scenario": "nightly-sales",
  "status": "running",
  "duplicate": false,
  "trigger": {"source": "webhook", "delivery": "orders-uploaded-2026-11-17"},
  "requester": {"id": "user_example", "username": "uploader", "token_name": "Storage events"},
  "parameters": {"business_date": "2026-11-17"},
  "started": "2026-11-17T06:00:01.204518+00:00",
  "finished": null,
  "error": null,
  "steps": [
    {"job": "load-orders", "status": "running", "run": "run_example", "error": null},
    {"job": "publish-report", "status": "pending", "run": null, "error": null}
  ],
  "links": {
    "self": "/api/v1/scenario-runs/scn_example",
    "cancel": "/api/v1/scenario-runs/scn_example/cancel"
  }
}
```

Follow it as any [scenario run](#launch-and-follow-a-scenario-run).

- **Duplicates.** A `Webhook-Id` follows the [replay rule](#retry-safely) of
  idempotency keys: for seven days, the same identifier with the same body
  returns the run it started, with `"duplicate": true` and its current status,
  and starts nothing; with another body, it returns **422** `invalid_request`.
- **Refusals.** While the scenario or one of its Jobs runs, a delivery returns
  **409** `scenario_busy` or `job_busy` with the active run's ID; a disabled
  scenario returns `scenario_disabled`, and one whose webhook trigger is off
  returns `webhook_disabled`. Duckpad records the delivery as **Rejected** in
  the scenario's history and never queues or replays it. Retries of a refused
  `Webhook-Id` update that record, which counts the attempts, and notify only
  once. A refused delivery starts no run, so a sender that retries later with
  the same `Webhook-Id` can start one.

## Without installing Duckpad

A scheduler can also call the API directly: see the `curl` examples below. It then
takes on what `duckpad run` does: wait after the **202** response, cancel the run
when the task is killed (otherwise the run continues and its exports write), retry
with the same idempotency key, and tell **409** `job_busy` and `scenario_busy`
apart from refusals.

With PowerShell, for example in the Windows Task Scheduler:

```powershell
$ErrorActionPreference = "Stop"
$auth = @{ Authorization = "Bearer $env:DUCKPAD_TOKEN" }
$run = Invoke-RestMethod -Method Post -Uri "$env:DUCKPAD_SERVER/api/v1/jobs/sales-daily-prod/runs" `
  -Headers ($auth + @{ "Idempotency-Key" = "sales-daily:$(Get-Date -Format yyyy-MM-dd)" }) `
  -ContentType "application/json" -Body '{"trigger":{"source":"task-scheduler"}}'
do {
  $run = Invoke-RestMethod -Uri "$env:DUCKPAD_SERVER/api/v1/runs/$($run.id)?wait=30" -Headers $auth
} while ($run.status -in "preparing", "running", "canceling")
Invoke-RestMethod -Uri "$env:DUCKPAD_SERVER/api/v1/runs/$($run.id)/log" -Headers $auth
if ($run.status -ne "success") { exit 1 }
```

## Launch and follow a run

These examples use `curl` and `jq`. Load `DUCKPAD_TOKEN` from your secret store;
never put a literal credential in a script, source control or a log. The examples
pass the header through standard input to keep it out of process arguments.

```bash
export DUCKPAD_SERVER=https://duckpad.example.com
# DUCKPAD_TOKEN is supplied by your secret store.
duckpad_api() {
  printf 'header = "Authorization: Bearer %s"\n' "$DUCKPAD_TOKEN" |
    curl --silent --show-error --fail-with-body --config - "$@"
}

duckpad_api "$DUCKPAD_SERVER/api/v1/jobs"
duckpad_api "$DUCKPAD_SERVER/api/v1/jobs/sales-daily-prod"

run=$(duckpad_api \
  -H 'Content-Type: application/json' \
  -H 'Idempotency-Key: sales-daily:2026-10-31:attempt-1' \
  -d '{"trigger":{"source":"airflow","reference":"sales_daily/scheduled-2026-10-31"}}' \
  "$DUCKPAD_SERVER/api/v1/jobs/sales-daily-prod/runs")
id=$(printf '%s' "$run" | jq -r .id)

duckpad_api "$DUCKPAD_SERVER/api/v1/runs/$id?wait=30"
duckpad_api "$DUCKPAD_SERVER/api/v1/runs/$id/log"
```

A launch returns **202 Accepted**, including when a retry retrieves an existing
run. A run may already be finished when the response arrives. Its representation
includes resolved variables and partition metadata, but excludes captured SQL
and connection settings:

```json
{
  "id": "run_example",
  "job": "sales-daily-prod",
  "status": "preparing",
  "tag": "sales/2026.10.31",
  "commit": "9f3c…",
  "environment": "prod",
  "started": "2026-10-31T02:00:04.318207+00:00",
  "finished": null,
  "nodes": {
    "total": 12, "success": 0, "failed": 0, "running": 0,
    "pending": 12, "blocked": 0, "canceled": 0, "interrupted": 0
  },
  "variables": {},
  "partitions": null,
  "trigger": {"source": "airflow", "reference": "sales_daily/scheduled-2026-10-31"},
  "requester": {"id": "user_example", "username": "scheduler", "token_name": "Airflow"},
  "links": {
    "self": "/api/v1/runs/run_example",
    "log": "/api/v1/runs/run_example/log",
    "cancel": "/api/v1/runs/run_example/cancel"
  }
}
```

The optional launch body accepts `trigger`, `partitions` and `partition_execution`.
Use `{}` for the default full run. For example, to retry failed partition keys:

```json
{
  "trigger": {"source": "airflow", "reference": "sales_daily/retry-2"},
  "partitions": {"mode": "failed"},
  "partition_execution": {"parallelism": 2, "on_error": "continue"}
}
```

Timestamps are ISO 8601 in UTC with microseconds, such as
`2026-10-31T02:00:04.318207+00:00`.

Partition modes are `all`, `failed`, `missing` and `selected`. `selected` requires
a `keys` array of typed values; other modes omit it. `parallelism` is a positive
integer and `on_error` is `stop` or `continue`. These fields require a partitioned
flow; otherwise the launch returns 422 with `invalid_project`. See
[partitions](PARTITIONS.md#jobs-api-and-cli) for CLI flags and partition evidence.

`source` is required when a trigger is supplied (1–128 characters); `reference`
is optional (up to 2048 characters). The trigger is caller-declared metadata, while
`requester` records the authenticated account and token name. Unknown fields are
rejected: a Job launch cannot select a version or set variable values; a scenario
launch accepts its launch values. `tag` and `trigger` can be `null`, and so can
`finished` while the run is active.

A Job response contains its `slug`, `name`, `description`, `project`, `target`
(`{"kind": "tag", "tag": …, "commit": …}` or `{"kind": "branch", "branch": …}`),
`environment`, `scope` and `last_run` (the run representation above, or `null`).
The list route returns an array of only the Jobs visible to the caller.

A partitioned run's `partitions` reports its progress: `phase` (`values` while
Duckpad calculates the partition list, `consumers`, then `finished` or `failed`),
the `total` keys in the list, the `selected` keys this run executes, how many
`completed`, `failed` or are `not_started`, and a `reason` when no key ran or an
`error` when the list could not be calculated.

## Launch and follow a scenario run

A scenario runs its Jobs one after the other, as described in
[scenarios](JOBS.md#scenarios). Readers list and read scenarios and their runs;
Operators launch and cancel them.

```bash
duckpad_api "$DUCKPAD_SERVER/api/v1/scenarios"
duckpad_api "$DUCKPAD_SERVER/api/v1/scenarios/nightly-sales"

run=$(duckpad_api \
  -H 'Content-Type: application/json' \
  -H 'Idempotency-Key: nightly-sales:2026-11-17:attempt-1' \
  -d '{"trigger":{"source":"airflow","reference":"nightly/2026-11-17"},"parameters":{"business_date":"2026-11-17"}}' \
  "$DUCKPAD_SERVER/api/v1/scenarios/nightly-sales/runs")
id=$(printf '%s' "$run" | jq -r .id)

duckpad_api "$DUCKPAD_SERVER/api/v1/scenario-runs/$id?wait=30"
duckpad_api -X POST "$DUCKPAD_SERVER/api/v1/scenario-runs/$id/cancel"
```

A scenario response contains its `slug`, `name`, `description`, `project`,
`enabled`, `webhook` (whether it accepts webhook deliveries), `steps` (each `job`
and its `run_if`: `success`, `failure` or `always`), `parameters` (the launch values
it accepts, each with its `name` and `type`), `schedules` (each `cron`, `timezone`
and `next` occurrence) and `last_run`, the scenario run below or `null`.

The optional launch body accepts `trigger`, as for Jobs, and `parameters`, as for
[webhooks](#trigger-a-scenario-with-a-webhook). A launch returns **202** with the
scenario run, like the webhook response above, whose trigger records what the
caller declared:

```json
{"source": "api", "client": "airflow", "reference": "nightly/2026-11-17"}
```

`client` and `reference` are `null` without a trigger in the body. Other triggers
are `{"source": "manual"}` from the interface, `{"source": "webhook", "delivery":
…}` and `{"source": "schedule", "cron": …, "timezone": …, "occurrence": …}`, with
`missed` for an entry that counts occurrences missed while Duckpad was stopped.

- **Statuses.** Active statuses are `running` and `canceling`. Terminal statuses
  are `success`, `failed`, `canceled` and `interrupted`; the history also records
  `rejected` for a refused schedule occurrence or webhook delivery, and `missed`
  for occurrences missed while Duckpad was stopped.
- **Steps.** Each step has its `job`, its `status` (`pending`, `running`,
  `skipped`, `refused`, `success`, `failed`, `partial_failure`, `canceled` or
  `interrupted`), its `error` and its `run`: an ordinary Job run, which you follow
  with `GET /api/v1/runs/{run}` and whose `/log` you read.
- **Waiting and cancellation** work as for [Job runs](#wait-cancel-and-read-logs).
  Cancellation stops the active step and skips the remaining ones.
- **Confirmation.** As for Job launches, the API never asks for the confirmation
  that a person gives in the interface before running a step in a protected
  environment: creating the scenario and its Jobs confirmed their environments.
- **Admission.** A launch is refused with **409** `scenario_busy` or `job_busy`
  while the scenario or one of its Jobs runs, and starts nothing. Unlike a
  webhook delivery, a refused launch is not recorded in the history. A disabled
  scenario can still be launched, as Operators can run it from the interface.

## Wait, cancel and read logs

`GET /api/v1/runs/{id}?wait=N` returns immediately for a terminal run. Otherwise it
waits up to N seconds, returning early when execution finishes; N must be between
0 and 60. Omit it for an immediate snapshot. Waiting releases server worker
threads between reads. A timeout returns **200** with the current active status;
it does not cancel execution. Repeat until a terminal status appears:

```bash
while :; do
  run=$(duckpad_api "$DUCKPAD_SERVER/api/v1/runs/$id?wait=30") || exit 1
  status=$(printf '%s' "$run" | jq -r .status)
  case "$status" in
    preparing|running|canceling) ;;
    success) break ;;
    *) duckpad_api "$DUCKPAD_SERVER/api/v1/runs/$id/log"; exit 1 ;;
  esac
done
```

Active statuses are `preparing`, `running` and `canceling`. Terminal statuses are
`success`, `failed`, `partial_failure`, `canceled` and `interrupted`. An instance
restart marks unfinished runs `interrupted`; Duckpad does not retry them.
`GET /api/v1/scenario-runs/{id}?wait=N` waits the same way for a scenario run.

The run's `variables` map records the constants used by its nodes: each entry's
declared `type`, its `value` and the `source` of that value (`environment`,
`default`, `launch` or `node`), or an `error`. Computed entries also include their
normalized `from` descriptor (`node`, `port` and `column`), `state` (`ready`,
`pending` or `unavailable`) with a diagnostic `code`, `resolution` (`calculated` or
`retained`), and the `producer_run` and `producer_commit`. Each Job
recalculates the producers in its scope; a scoped Job cannot borrow retained values
from an editor or another Job. These values never change the versioned declarations.
See [Project variables](VARIABLES.md).

```bash
duckpad_api -X POST "$DUCKPAD_SERVER/api/v1/runs/$id/cancel"
duckpad_api "$DUCKPAD_SERVER/api/v1/runs/$id?wait=30"
```

Cancellation returns **200** with the run's current state, for a Job run or, at
`POST /api/v1/scenario-runs/{id}/cancel`, a scenario run. Repeating it, including
after completion, is harmless. Cancellation is a request, not proof that an
external write was undone: an export can have a partial or unknown outcome.

The `/log` route returns a **text/plain** snapshot, available while active and after
completion. It includes node statuses and timing, retained execution messages,
errors, export outcomes (`completed`, `failed`, `partial or unknown` or `unknown`)
and the current run outcome. Re-read it for progress; it
is not a streaming endpoint. It uses the persisted, secret-redacted run data and
retains the execution service's message limits. Historical Job runs stay readable
after the Job is deleted. Ad hoc interface runs are outside the v1 API.

`GET /api/v1/runs/{id}/partitions` pages through a partitioned run's keys, with
`limit` (1 to 200, 50 by default), the `next_cursor` of the previous page as
`cursor`, and optional `node`, `port`, `search` and `status` (`valid`, `stale`,
`missing` or `failed`) filters. A page has the `total` number of matching keys and
its `entries`: each key's opaque `partition_id`, typed `key` and `attributes`,
`validity`, and, for each partitioned node, its attempt's `status`, `validity`,
`rows`, `duration`, `error` and whether it was `skipped` because the export was
already written. `/log?partition_id=…` filters the text log to one key.

## Retry safely

Provide an optional `Idempotency-Key` header (1–256 characters) for any Job or
scenario launch that might be retried after a network failure. A webhook's
`Webhook-Id` follows the same rule. Keys are scoped to a Job, or to a scenario and
the kind of request, so a launch key never matches a `Webhook-Id`. They are
retained for **seven days after acceptance**. Within that period:

- The same key and body return the original run with its current status and
  original requester, even if it finished, another run is now active, or it left
  a scenario's 500 most recent runs. A replayed scenario run has
  `"duplicate": true`.
- The same key with a different body returns **422** / `invalid_request`.
- Object property order does not matter; omitted optional fields and their
  default values are equivalent.
- A refused launch does not consume the key. After a **409** / `job_busy` or
  `scenario_busy`, wait for the active run to finish and retry with that key. A
  refused webhook delivery is recorded as **Rejected**, and its retries update
  that record, but its `Webhook-Id` can still start a run later.

Concurrent identical retries admit one run. The run and key are committed together
before execution starts, so a lost HTTP response does not cause a second export.
After seven days, the key can start a new run. Deliberate reruns use a new key,
for example the scheduler's execution ID plus attempt number. A Job or a scenario
admits one active run at a time and never queues requests; different Jobs and
scenarios can run in parallel.

## Handle errors

Errors use `{"error":"Human-readable explanation","detail":{"code":"…"}}`.
Use the HTTP status and `detail.code` in automation rather than matching the
message. `detail` has at most two other fields: `run`, the active run's ID for
`job_busy` and `scenario_busy`, and `errors`, a list of reasons for
`invalid_request` and `invalid_project`, each with its `message` and, when known,
the request field as `location` (such as `body.trigger.source`), the project `file`
and the `node`.

| HTTP status | `detail.code` | Meaning |
| --- | --- | --- |
| 401 | `unauthenticated` | Missing, invalid, expired or revoked credentials |
| 403 | `forbidden` | Insufficient project role, or a cross-origin browser write |
| 403 | `python_disabled` | The Job runs Python nodes, and Python execution is disabled for its project |
| 404 | `job_not_found`, `run_not_found`, `scenario_not_found`, `scenario_run_not_found` | Unknown resource or one the caller cannot see |
| 404 | `partition_not_found` | The run holds no such partition key or partition list |
| 404 | `not_found` | Unknown route |
| 405 | `method_not_allowed` | The route does not accept this method |
| 409 | `job_busy` | An execution is active; `detail.run` contains its ID |
| 409 | `scenario_busy` | A run of the scenario is active; `detail.run` contains its ID |
| 409 | `scenario_disabled`, `webhook_disabled` | The scenario, or its webhook trigger, is off |
| 409 | `target_unavailable` | The target commit or branch, or required environment, is unavailable |
| 413 | `request_too_large` | The request body exceeds the server's limit |
| 422 | `invalid_project` | The Job's project version or execution scope is invalid |
| 422 | `invalid_request` | Invalid input, wait value or idempotency key reuse |
| 500 | `internal_error` | An unexpected server error; the server log has the details |
| 503 | `service_unavailable` | Duckpad is starting or shutting down; retry later |

Refused Job and scenario launches create no run record; busy refusals appear in the
server log. Refused webhook deliveries appear in the scenario's history.
Check a failed run's `/log` before scheduling another attempt, especially when it
contains exports to external systems.
