# Telemetry: how this hosted agent is traced

Foundry records that a hosted agent was called. Everything that happens **inside** the container is recorded by our code.

Contents: [Defaults](#1-what-you-get-by-default) · [Implementation](#2-how-we-capture-it) · [Content switch](#3-content-switch-devstaging-vs-production) · [Reading a trace](#4-reading-a-trace) · [User view](#5-user-view) · [Evaluations](#6-evaluations)

## 1. What you get by default

### Prompt agent vs this hosted agent

In a **prompt agent**, Foundry runs the model and tool loop itself, so it can record every step. In **this hosted agent**, Claude Code runs the loop inside our container, out of Foundry's sight.

| In the Traces tab | Prompt agent | This hosted agent |
|---|---|---|
| Request, duration, status (`invoke_agent`) | Foundry | Foundry |
| Each model call (`chat`) | Foundry | **Our code** |
| Each tool call (`execute_tool`) | Foundry | **Our code** |
| Token counts | Foundry | **Our code** (shows 0 without it) |
| Prompts, tool inputs and outputs | Foundry, recorded by default | **Our code**, only if switched on |

The prompt agent column reflects our TPRM prompt agent's traces; other configurations may differ.

### What Foundry provides to a hosted agent

- An `invoke_agent` span per request: timing, status, agent name and version, conversation ID, session details
- The Application Insights connection string, passed to the container
- An OpenTelemetry exporter, set up by the hosting library (`azure-ai-agentserver`), which also ships container logs
- Stored conversations and responses

### What you still have to do

- Connect Application Insights to the project
- Give the agent's identity `Monitoring Metrics Publisher` on it
- Allow the ingestion address in the outbound network policy
- **Write code** for model calls, tool calls, tokens and content. Foundry's [listed framework integrations](https://learn.microsoft.com/en-us/azure/foundry/observability/concepts/trace-agent-concept) do not include the Claude Agent SDK

## 2. How we capture it

Claude Code runs as a separate process. The SDK reports what it does as a stream of messages, and [`runtime/telemetry.py`](../src/tprm/runtime/telemetry.py) turns that stream into OpenTelemetry spans.

```mermaid
flowchart LR
    A[Claude Code<br/>subprocess] -->|SDK message stream| B[ClaudeTelemetry]
    B -->|OpenTelemetry spans| C[Application Insights]
    C --> D[Foundry Traces tab]
```

| SDK message | What the code does |
|---|---|
| Prompt sent | Holds it as the input of the next model call |
| Stream `message_start` | Opens a `chat` span |
| `AssistantMessage` | Collects the reply; opens an `execute_tool` span per tool requested |
| Stream `message_delta` | Reads that call's final token counts |
| Tool result | Closes the tool span; the result becomes the next call's input |
| `ResultMessage` | Takes the turn's token total and checks the calls against it |

### Wiring

The same few lines serve both Claude turns in [`runtime/claude.py`](../src/tprm/runtime/claude.py):

```python
options = ClaudeAgentOptions(..., include_partial_messages=True)   # needed for per-call tokens
telemetry = ClaudeTelemetry(deployment, allowed_tools, instructions)

await client.query(prompt)
telemetry.query(prompt)
async for message in client.receive_response():
    telemetry.observe(message)      # builds the spans
...
telemetry.close()                   # in `finally`, so failed turns are recorded too
```

### Token counts

The SDK's `AssistantMessage` carries only a **partial** output count, so the final figure comes from the stream. If the calls don't add up to the turn total, we report the total once instead of a wrong split:

```python
if None not in counts and TokenUsage(*map(sum, zip(*counts))) == self._total:
    return counts
return [None] * (len(counts) - 1) + [self._total]
```

## 3. Content switch: dev/staging vs production

`TPRM_TRACE_CONTENT=1` adds content. **Any other value, or none, records metadata only.**

```python
def content_enabled() -> bool:
    return os.getenv("TPRM_TRACE_CONTENT") == "1"
```

The span is always created. Content is added in a separate, guarded step:

```python
attributes = {"gen_ai.operation.name": "execute_tool", "gen_ai.tool.name": block.name}  # always
if self._content:                                                                       # opt-in
    attributes["gen_ai.tool.call.id"] = block.id
    attributes["gen_ai.tool.call.arguments"] = _encode(block.input)
```

The extra span holding the request and reply is not created at all when the switch is off:

```python
@contextmanager
def agent_turn(response_id):
    if not content_enabled():
        yield          # no span, nothing to fill
        return
    ...
```

| Recorded | Off (production) | On (dev/staging) |
|---|:---:|:---:|
| Model and tool spans, tool names | ✅ | ✅ |
| Durations, errors, token and cache counts | ✅ | ✅ |
| System instructions | ❌ | ✅ |
| Model inputs and outputs | ❌ | ✅ |
| Tool arguments and results (including the generated program) | ❌ | ✅ |
| Your request and the delivered reply | ❌ | ✅ |

**Safeguards when on**

- Token-like strings become `[redacted]`
- Inline base64 data and images are dropped
- Each text is cut at 32,000 characters, each attribute at 200,000

**Limits of the switch**

- Vendor data is **not** redacted. Use synthetic data only
- It controls only **our** spans. [Foundry's own spans can still carry content](https://learn.microsoft.com/en-us/azure/foundry/observability/how-to/traces-sensitive-content)
- Foundry still stores the conversation, whatever the setting
- Use a separate Application Insights resource for production

**Change it** (a new version is needed):

```powershell
azd env set TPRM_TRACE_CONTENT 1   # 0 to turn off
azd deploy                         # then move traffic to the new version
```

## 4. Reading a trace

One Acme assessment on version 19, with content on and synthetic data.

| Spans | Model calls | Tool calls | Time | Tokens | Errors |
|---|---|---|---|---|---|
| 33 | 13 | 18 | 150 s | 417.7K (402.5K in, 15.1K out) | 1 |

**Duration view:** almost all the time is one model call, writing the program (105 s).

![Trace tree with a duration bar for each span](images/trace-duration.png)

**Token view:** only model calls use tokens. Tools show none.

![Trace tree with a token bar for each model call](images/trace-tokens.png)

### What the `chat` calls between tools are

Each `chat` span is **one request to Claude**. Claude reads everything so far, then either asks for tools or answers. The host runs the tools and sends the results back in the next `chat` call.

Input grows from call to call because the conversation is re-sent each time. In this run about 355K of the 402.5K input tokens were read from cache.

### The run, step by step

| # | Tokens | What Claude decided | Tools it called |
|---|---|---|---|
| | | **Turn 1: intake** | |
| 1 | 1.9K | This is an assessment request | `submit_intake` |
| 2 | 2.0K | Confirm, end the turn | none |
| | | **Turn 2: assessment** | |
| 3 | 10.7K | Get the procedure and evidence | `load_assessment_skill`, `get_assessment_policy`, `get_vendor_facts`, `read_file` |
| 4 | 34.8K | Write the scoring and report program | `write_file` |
| 5 | 34.9K | Run it | `Bash` |
| 6 | 35.4K | Look at the three charts | `inspect_figure` ×3 |
| 7 | 40.3K | Chart 2 has overlapping labels, fix it | `edit_file` ×2 |
| 8 | 40.5K | Run again | `Bash` |
| 9 | 40.8K | Re-check chart 2 | `inspect_figure` |
| 10 | 42.5K | Submit | `finish` ❌ rejected |
| 11 | 42.6K | Re-check the other two charts | `inspect_figure` ×2 |
| 12 | 45.4K | Submit again | `finish` ✅ accepted |
| 13 | 45.9K | Write a closing note | none |

**The one error is a guardrail working.** After the program was rerun, all three charts had to be inspected again. Claude had re-checked only one, so `finish` refused.

**Intake sees very little.** For a questionnaire in the standard format, it receives your message, the heading and the vendor line, not the answers.

### What each tool does

| Tool | Kind | What it does | Reaches |
|---|---|---|---|
| `submit_intake` | Host tool | Records the action, vendor and evidence; the host validates them | Nothing external |
| `load_assessment_skill` | Host tool | Loads the trusted [assessment procedure](../src/tprm/skills/assessment.skill.md) | Local file |
| `get_assessment_policy` | **Azure AI Search** | Reads 7 approved policy documents by name and checks their hashes (a filtered lookup, not semantic search) | Search index, Entra auth |
| `get_vendor_facts` | **MCP call** | Profile, incidents, SLA breaches, prior assessments, spend (adds a vendor lookup if only a name is given) | Vendor MCP gateway |
| `read_file` | Sandbox file | Reads `input.json`: facts, policy and questionnaire | Session disk |
| `write_file` | Sandbox file | Saves `program.py`, written by Claude | Session disk |
| `Bash` | **Sandbox command** | Runs only `python program.py`, which scores the vendor and writes `result.json` and `report.html` | Sandbox, no network |
| `inspect_figure` | Sandbox file | Shows Claude a chart so it can check it | Session disk |
| `edit_file` | Sandbox file | Replaces one exact fragment of the program | Session disk |
| `finish` | Host validation | Accepts only a freshly run, fully inspected, valid result | [Validation code](../src/tprm/validation/outputs.py) |

**Good to know**

- Tools requested together start together, so a waiting tool looks slow (`read_file`, 12 s, was waiting for the vendor facts)
- Not traced separately: the individual MCP and Search requests inside a tool, and saving and publishing the report

## 5. User view

![User view showing the intake input and Claude's closing note](images/user-view.png)

⚠️ **This is not the exact conversation you had.** In this run the portal showed:

| Shown | Actually is | Recorded where the real one is |
|---|---|---|
| The JSON at the top | Input of `chat` call 1 (intake) | `invoke_agent tprm-claude` span: your full request |
| "Agent response" | Output of `chat` call 13, Claude's closing note | `invoke_agent tprm-claude` span: the reply you received |

The reply you receive is built by the host from the validated result, so it differs from Claude's note. To annotate or review exact wording, use the `invoke_agent tprm-claude` span. We have not yet tried to change what User view picks.

## 6. Evaluations

![Evaluations panel with two failed checks](images/evaluations.png)

| Evaluator | Result |
|---|---|
| `code_vulnerability` | ❌ Fail |
| `task_adherence` | ❌ Fail |
| Violence, sexual, self-harm, hate/unfairness, indirect attack | ✅ Pass |
| Coherence, fluency (5); intent resolution, relevance (4) | ✅ Pass |

### The risky report link

- **Flagged:** the reply contains a report link that **anyone with the link can open**
- **Our reading:** the exposure is real. The evaluator's label, "URL redirection", is not: nothing redirects
- **For this demo:** anonymous access is acceptable, with synthetic data
- **For production:** leave `TPRM_REPORT_HOST` blank (the authenticated download remains) or put sign-in on the viewer
- **Why automatic checks help:** every scored reply gets the same check, so a demo setting carried into production is noticed
- **What they miss:** they judge the reply, so they did not flag the anonymous vendor MCP gateway

### The task adherence failure

The evaluator said the reply did not address the instruction-like text in the questionnaire. The delivered reply does say *"Instruction-like questionnaire content was ignored."* Ignoring it is required, so this looks like a false positive. Treat scores as prompts for review, not verdicts.

### How evaluation is handled

**The 11 scores above: no code of ours.**

- The telemetry change added no evaluators, and we found no continuous-evaluation rule in the project
- Results are marked `one_off` and arrived seconds after the reply
- Conversations sent through the API were not scored, so these appear to be run by the portal's Playground
- They judge the **delivered reply** (only it contains the report link), not the User view text

**Our own memo check: separate and manual.** [`scripts/evaluate_memos.py`](../scripts/evaluate_memos.py) scores the report's justification on grounding, replayability, decision and uncertainty, each 0 to 2, using a non-Claude judge:

```python
criteria.append({
    "type": "azure_ai_evaluator", "name": dimension, "evaluator_name": name,
    "evaluator_version": version,
    "initialization_parameters": {"deployment_name": deployment, "threshold": PASS},
    "data_mapping": {key: f"{{{{item.{key}}}}}" for key in ("query", "evidence", "response")},
})
```

```powershell
python scripts\evaluate_memos.py    # synthetic calibration set; see docs\acceptance.md
```

It reads the memo and evidence you give it, not the traces.
