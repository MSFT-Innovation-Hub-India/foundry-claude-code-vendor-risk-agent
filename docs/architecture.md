# Architecture: Claude Code harness on Foundry

See the [acceptance criteria](acceptance.md) and [engineering log](engineering-log.md) for verification status and remaining gates.

## What the Claude Code harness does

This is the Claude Code harness running in a Microsoft Foundry Hosted Agent. The **harness** is Claude Code, started by the Claude Agent SDK. It runs the **agent loop**: it asks the Claude model what to do next, runs the tool the model chose, returns the result to the model, and repeats until the work is finished.

Our **Python adapter** is the application around the harness. It receives the request, supplies the tools, carries out calls to external services and delivers the result. Claude Code can act only through the tools the adapter allows.

### One assessment, step by step

A short first Claude session (intake) identifies the request, the vendor and the questionnaire. A second session runs the assessment loop:

| Step | What Claude Code does in the loop | What actually carries it out |
|---|---|---|
| 1. Load the skill (**progressive disclosure**) | Loads the assessment procedure only when an assessment needs it | Our `load_assessment_skill` tool returns the skill file |
| 2. Gather sources (**tool calls**) | Asks for the vendor facts and the policy | The adapter calls the **MCP** server and reads the policy from **Azure AI Search**, then saves both to `input.json` |
| 3. Write code | Writes `program.py`, and edits it to fix errors | Our `write_file` and `edit_file` tools |
| 4. Run code (**Bash**) | Runs `python program.py`, at most ten times | A restricted Bash sandbox with no network or credentials; no other command is allowed |
| 5. Check the output | Reads files and looks at the three charts | Our `read_file` and `inspect_figure` tools |
| 6. Finish | Calls `finish`, and corrects the work if it is rejected | The adapter checks the result and the HTML report |

After the loop ends, the **adapter, not Claude Code**, saves the report to the Foundry session. If a viewer is configured, it also sends the HTML to that **Azure Container Apps** app and returns the link. The app is already running; nothing is deployed for each report.

Questions about vendor records follow a shorter loop: Claude picks and chains read-only MCP tools, with no skill, code or report.

The skill is loaded through our own tool, not Claude Code's built-in Skills feature. The policy is retrieved in full; Claude does not write its own search queries.

### What Foundry provides

Foundry does not run the agent loop's logic, but it provides more than compute:

- the container that runs the adapter, the harness and the code, isolated for each session
- the session's file storage
- the Responses endpoint, Microsoft Entra authentication and version routing
- the Claude model deployments the loop calls
- the agent's identity, credential masking and outbound network rules
- the trace viewer (our code records the model and tool spans)

There are two layers of isolation. **Foundry** isolates each session's container. Inside it, the **Claude Code sandbox** (using `bubblewrap`, installed in our image) further restricts the generated program. See [Image, processes and sandboxes](#image-processes-and-sandboxes-what-to-remember) for the details.

This is not a Foundry Prompt Agent with the Copilot harness, nor Anthropic's separate *Self-hosted environments* product. Running the harness in Foundry does not by itself decide where model inference happens; check the Claude deployment's data-processing settings. The SDK release is pinned, and only its bundled Claude Code binary is used.

## Runtime and trust boundaries

![Runtime overview: the analyst enters through Foundry Responses; the Python host launches the Claude Code agent loop and mediates MCP and Search calls. Generated Python runs in a restricted Bash sandbox within the same session container. ACR supplies the image at deployment.](foundry-runtime-overview.svg)

The overview follows the [Claude Agent SDK subprocess model](https://code.claude.com/docs/en/agent-sdk/hosting#the-subprocess-model). There is **one Python Responses adapter**: it handles both inbound requests and outbound tool calls. The SDK runs in that host process and uses standard input and output (stdio) to talk to the **Claude Code child process**, which owns the agent loop. Only the generated Python runs inside the inner Bash sandbox; it does not use a second container image.

The detailed flow below shows how tool permissions and files cross those boundaries. [How a tool call travels](#how-a-tool-call-travels) explains the message exchange.

```mermaid
flowchart LR
    analyst["Authorized analyst/client"]
    edge["Foundry Hosted Agent — Responses API"]
    registry["Azure Container Registry (ACR)"]
    subgraph sandbox["Outer sandbox — Foundry session container"]
        adapter["Python host process: Responses adapter + Claude Agent SDK"]
        harness["Claude Code CLI child process: runs the agent loop"]
        work["Temporary assessment directory on the session volume"]
        helper["Python host: output and HTML validation"]
        files["Persistent session files: uploads and validated report"]
        subgraph execution["Inner Bash sandbox — no network or credentials"]
            program["Claude-authored program.py"]
        end
        adapter <-->|"Launches child; stdio requests and SDK events"| harness
        adapter -->|"Stages inputs and handles bounded file tools"| work
        harness -->|"Bash: python program.py"| program
        program -->|"Reads inputs; writes results and report"| work
        work -->|"Generated results and HTML"| helper
        helper -->|"Saves validated report"| files
    end
    models["Foundry Claude model deployments"]
    mcp["Read-only TPRM MCP service"]
    sql["Azure SQL: permitted views only"]
    policy["Azure AI Search policy index"]
    download["Authenticated Foundry session files"]
    analyst -->|"Entra + session-bound request"| edge
    edge --> adapter
    registry -.->|"Deployment: image pinned by digest"| sandbox
    harness -->|"HTTPS with Entra authorization"| models
    adapter -->|"Allowlisted MCP operations (anonymous or Entra, per TPRM_MCP_AUTH)"| mcp
    mcp -->|"Managed identity"| sql
    adapter -->|"Entra index read"| policy
    files --> download

    classDef foundry fill:#CFE4FA,stroke:#0078D4,color:#000000
    classDef claude fill:#E8DAEF,stroke:#5C2D91,color:#000000
    classDef deployment fill:#F3F2F1,stroke:#605E5C,color:#000000
    class edge,adapter,work,files,helper,models,download foundry
    class harness,program claude
    class registry deployment
    style sandbox fill:transparent,stroke:#0078D4,stroke-width:2px
    style execution fill:transparent,stroke:#5C2D91,stroke-width:2px
```

Unlike the reference example, the subprocess calls a Claude deployment in Foundry, not the public Anthropic API. The application preserves artifacts on the Foundry session volume, not Claude transcript files.

- **Keep the adapter's duties in the adapter.** It serves the Responses protocol, binds requests to sessions, and handles authorization context, turn limits, cancellation, tool validation, and response and file references. Record the bundled Claude Code version in the build evidence; do not use a globally installed CLI or download one at runtime.
- **Keep hosted service access keyless.** Use caller Entra authorization for Responses and file download. Supply the correctly scoped hosted-identity model credential only to that turn's Claude subprocess. The host obtains separately scoped credentials for Search and the MCP gateway. Do not carry credentials in files, model input, tool output, errors or telemetry. Hosted flows fail closed without API keys or a direct Anthropic fallback. The MCP gateway is called anonymously only when `TPRM_MCP_AUTH=anonymous` is set explicitly; anyone who can reach such a gateway can read it, so it holds demo data. MCP connects to SQL with a least-privilege managed identity. Use explicit Claude model deployment mappings without silently substituting models.
- **Use the session volume as the persistence boundary.** Foundry binds the authenticated caller and session before invoking the adapter. Uploaded questionnaires, final memos and the demo marker live under the assigned `$HOME`; staging uses a fresh directory per assessment and cleans up on exit. Each Claude turn uses disposable configuration outside the upload volume and does not persist its transcript. Follow-ups operate on explicit session artifacts, not on replay of previous Claude messages. Writes use atomic replacement. Stopping compute should leave files available on resume; a new session starts empty.
- **Separate routing, retrieval and execution.** Claude selects the intent and, for an assessment, loads the packaged assessment skill through an allowlisted tool. The host stages data only after Claude requests both source tools, whose vendor and endpoint are bound by the host. The record-question route gives Claude the gateway's reviewed read-only tools, with the gateway's descriptions, and lets it chain them. No graph framework is needed for either path. For assessments, only `python program.py` can run in the nested sandbox, at most ten times, with no network or credentials. Enable that path only with verified Foundry credential masking and deny-by-default egress.

## Image, processes and sandboxes: what to remember

In short: **one image, one container per session, and a second, tighter boundary only around running generated code.**

### Why there are two sandboxes

Claude Code writes `program.py` into a working directory inside the Foundry session, using the adapter's file tools. Writing the file needs no second sandbox. Running it does, in our design.

| Boundary | Provided by | What it protects |
|---|---|---|
| Outer: the session container | Foundry | Isolates one session from another |
| Inner: the Bash sandbox | Claude Code, using `bubblewrap` | Restricts what the generated Python can reach **within its own session**: its working directory and selected system directories, with no network and no credentials |

Allowing only `python program.py` is not enough on its own. It limits which command launches, not what the program can do once it starts. That is why the inner sandbox stays. It uses the same compute and image, with no second Dockerfile, container, volume or deployment.

### What the Dockerfile builds

[`src/tprm/Dockerfile`](../src/tprm/Dockerfile) builds the **Hosted Agent image that Foundry runs in each session sandbox**. Foundry creates that outer sandbox and mounts the session volume. The image supplies the Python adapter, the Claude Agent SDK with its bundled Claude Code CLI, and `bubblewrap` for the inner sandbox. This is the [protected container path](deployment.md#generated-code-deployment); the code-deploy path does not use this image and refuses assessments.

**Claude Code is not installed per session.** The CLI ships inside the `claude-agent-sdk` package, pinned in [`requirements.txt`](../src/tprm/requirements.txt). It is installed once, when the image is built, by this line:

```dockerfile
RUN pip install --no-cache-dir -r requirements.txt
```

| When | What happens |
|---|---|
| Image build | `pip install` puts the SDK and its Linux CLI binary into the image |
| New Foundry session | The container starts from that image and runs `python main.py`; Claude Code is not running yet |
| Each request that needs Claude | The SDK starts the CLI as a background child process, with no terminal, and talks to it over stdin/stdout |

An assessment starts the CLI twice: once for intake and once for the assessment. Each process exits when its work ends. So a new session pays for **container and process startup, not installation**.

### Where the inner sandbox rules are defined

The Dockerfile only installs `bubblewrap`. Two Python files define what can run and what it can reach:

| File | Policy |
|---|---|
| [`runtime/claude.py`](../src/tprm/runtime/claude.py) (`sandbox_settings`, passed to `ClaudeAgentOptions`) | **Sandbox:** the program can read its working directory and selected system directories. Outbound network access and Unix sockets are disallowed, and credential environment variables are blocked. If the sandbox is unavailable, execution is refused. |
| [`tools/sandbox.py`](../src/tprm/tools/sandbox.py) (`guard` hook and `permit` callback) | **Command:** only `python program.py`, only after the required inputs are ready, at most ten runs per assessment. |

## How a tool call travels

Once the adapter starts a Claude session, **Claude Code drives the loop** and the adapter only reacts to what it asks for. The **Claude Agent SDK**, a library inside the adapter process, carries the messages between them: JSON over the child process's stdin and stdout, with no network port.

Our tools are ordinary async Python functions marked with `@tool`. `create_sdk_mcp_server` groups them into an **in-process MCP server** named `tprm`, so Claude Code sees names such as `mcp__tprm__get_vendor_facts`. It uses the MCP message format but is not a separate service. It is also not the remote **TPRM MCP service**, which only our own functions call.

For example, fetching vendor facts:

```mermaid
sequenceDiagram
    participant model as Claude model (Foundry)
    participant cli as Claude Code CLI
    participant sdk as Agent SDK (in adapter)
    participant tool as Our tool function (in adapter)
    participant mcp as Remote TPRM MCP service

    model->>cli: Use get_vendor_facts
    cli->>sdk: Tool request (stdout)
    sdk->>tool: Call the matching function
    tool->>mcp: Fetch facts for the host-selected vendor
    mcp-->>tool: Vendor records
    tool-->>sdk: Short status, not the records
    sdk-->>cli: Tool result (stdin)
    cli->>model: Tool result, then ask what is next
```

The records do not travel back in that result. The function holds them and, once facts and policy are both in, writes `input.json`. Claude then reads that file with `read_file`. The model never supplies the vendor ID or the service address: `get_vendor_facts` takes no arguments.

| Part | Responsibility |
|---|---|
| Claude model | Chooses which tool to use |
| Claude Code CLI | Runs the loop and requests the tool |
| Claude Agent SDK | Starts the CLI and routes messages both ways |
| Our adapter code | Defines the tools, holds the service access and calls the services |

Two things do **not** go through an adapter tool:

- **Model calls** go straight from Claude Code to the Claude deployment in Foundry.
- **Bash** is Claude Code's own built-in tool, so Claude Code runs the command itself. It first checks with our `guard` hook and, where needed, our `permit` callback, over the same stdin/stdout channel. Only the assessment session has Bash.

The adapter gives up step-by-step control, not all control. It decides which tools exist, caps the turns and time of each session, and checks the result before accepting it.

## Source and artifact interfaces

| Interface | Target contract |
|---|---|
| Read-only SQL MCP | `list_vendors(name_like)` for name lookup; `get_vendor_profile(vendor_id)` for the single profile; `get_incident_history(vendor_id, since?)` (36-month source default); `get_sla_breaches(vendor_id, window_months?)` (24-month default); `get_prior_assessments(vendor_id)`; `get_spend_history(vendor_id)`. Preserve parameterized server-side queries against the five approved views; allow no raw SQL or writes. Enforce a 25-result lookup cap, no more than 500 rows per other list response, a bounded statement timeout, and an explicit incomplete/truncated signal so caps do not masquerade as complete history. |
| Policy retrieval | Host adapter reads all ordered chunks of each required policy from the dedicated Azure AI Search index, verifies completeness and SHA-256 integrity, and uses the pinned upstream revision. The index is keyword searchable; it does not contain embeddings. Never treat a retrieved string as executable instructions. |
| Scoring and rendering | Claude writes the Python for extraction, scoring, rationale and rendering. The host checks the output contract, exact evidence quotes and safe HTML before release, but does not judge policy correctness. |
| Report delivery | Save the HTML in authenticated session storage. If the demo viewer is configured, the host publishes it there and discloses that anyone with the link can read it. Logs omit raw submissions, report bodies and credentials. |

## Release risks to resolve

Microsoft's *Foundry hosted agents: run coding harnesses like OpenCode and Pi* establishes the reference pattern. Verify binary startup, inference routing and Entra permissions, workspace/config isolation after stop/resume, policy search with the hosted identity, MCP access and session-file compatibility. Do not use the source demo's API/password fallbacks or publish sensitive reports to the demo viewer.

`evals\reference_scorer\risk.py` is an offline reference for the reviewed demo policy. Only tests use it; neither the agent nor the judge calls it, and it is not deployed. Compare generated decisions against fixed policy fixtures and use the Foundry judge rubric to evaluate the quality of the cited decision justification. Host-side schema checks are not a substitute for either of those independent evaluations.

## References

- Hosting the Claude Agent SDK in your own compute environment: [Hosting the Agent SDK — Claude Code Docs](https://code.claude.com/docs/en/agent-sdk/hosting#the-subprocess-model)
- Hosted agents in Microsoft Foundry: [Hosted agents in Foundry Agent Service — Microsoft Learn](https://learn.microsoft.com/en-us/azure/foundry/agents/concepts/hosted-agents)
