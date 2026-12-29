# TPRM Risk Assessor — Claude Code on Foundry

This demo reimplements the [vendor-risk workflow](https://github.com/MSFT-Innovation-Hub-India/foundry-vendor-risk-agent) as a **Microsoft Foundry Hosted Agent**, not a Prompt agent. The pinned Claude Agent SDK launches its bundled Claude Code process inside the Foundry sandbox. The same agent can use `claude-sonnet-5` or `claude-opus-5-5`, selected at deployment. It opens vendor questionnaires, retrieves policy and read-only vendor facts, and produces an auditable recommendation and standalone HTML memo.

The deployed demo uses Claude Sonnet 5 to write and run a per-assessment Python program in the Foundry session. Assessments run only on the protected container path; without it they fail closed. Foundry owns session lifetime and isolation; Anthropic cloud runners are not used.

In the current source, Claude loads the assessment skill on demand, requests vendor facts and policy through scoped tools, and computes the decision and cited justification in the sandbox. Before publishing, the host checks the output contract, evidence quotes and HTML safety. It does not independently recompute the scores; the reference scorer is used offline. A standalone question such as “Has Vendor X had incidents, and how has spend changed?” lets Claude chain the gateway's read-only tools without an assessment or memo. Assessments still require the protected image, deny-by-default egress and verified credential masking; see the [deployment runbook](docs/deployment.md).

## Architecture

![Foundry hosts the Responses adapter and Claude Code agent loop in a per-session container. The host mediates MCP and Search access, and generated Python runs in a restricted Bash sandbox.](docs/foundry-runtime-overview.svg)

[High-resolution PNG (7,920 × 3,840)](docs/foundry-runtime-overview-8k.png) · [Architecture and trust boundaries](docs/architecture.md#runtime-and-trust-boundaries)

## Code layout

| Path | Contents |
|---|---|
| `src\tprm\main.py` | Foundry Responses adapter and routing |
| `src\tprm\workflows` | One module per route |
| `src\tprm\tools` | Everything Claude can call; see the [tool catalog](src/tprm/tools/README.md) |
| `src\tprm\skills` | Procedures Claude loads on demand |
| `src\tprm\connectors` | Vendor MCP, policy search and report viewer clients |
| `src\tprm\runtime` | Claude Code process and session storage |
| `src\tprm\validation` | Host checks on model output |
| `evals` | Offline judge and reference scorer; not deployed |

## Getting started

**Start with the offline tests.** You don't need an Azure subscription, an app registration, API keys, or any Azure settings to run them.

### 1. Clone and run the offline tests

Install Git and Python 3.13, then run these commands in PowerShell. Use a GitHub account with access if the repository is private.

```powershell
git clone https://github.com/MSFT-Innovation-Hub-India/foundry-claude-code-vendor-risk-agent.git
Set-Location foundry-claude-code-vendor-risk-agent
python -m venv src\tprm\.venv
$python = '.\src\tprm\.venv\Scripts\python.exe'
& $python -m pip install -r src\tprm\requirements-dev.txt
$env:PYTHONPATH = 'src\tprm'
& $python -m unittest discover -s tests
```

### 2. Try the marker demo before wiring up data sources

**If you already have a deployed agent:** install Azure CLI and sign in to the project's tenant with `az login`. Use the **project endpoint** from Foundry (the URL ending in `/api/projects/<project>`), not the model or agent endpoint. Your signed-in identity needs permission to invoke the agent and create, stop, and delete its own test sessions. In the same PowerShell session as step 1:

```powershell
$projectEndpoint = '<Foundry project endpoint>'
$agent = 'tprm-claude' # Change this if your deployed agent has a different name.
& $python scripts\demo.py --endpoint $projectEndpoint --agent $agent sandbox-test
```

**If you have a project and Claude deployment but no hosted agent:** install the Foundry Toolkit extension in VS Code. Set `$env:AZURE_AI_PROJECT_ENDPOINT = '<Foundry project endpoint>'` in the shell that launches VS Code and set `TPRM_MODEL` only if you need to change the default. Sign in with `az login` using an identity that can call the Claude deployment. Press **F5** to open Agent Inspector, then send `sandbox write blue heron 42` followed by `sandbox read`. F5 sets up `.local-session` automatically. This tests the local harness, not Foundry isolation, and cannot run assessments.

Neither marker demo needs an MCP gateway, Search index, or report viewer.

### 3. Run a full assessment

Use an existing [protected Hosted Agent deployment](docs/deployment.md#generated-code-deployment), or follow the runbook to deploy one in your Foundry project. The protected path requires an approved container registry, a read-only vendor MCP gateway, the pinned policy index in Azure AI Search, verified credential masking, and deny-by-default egress. The basic `azd` code deployment refuses assessments.

Use a demo vendor and matching questionnaire. Paste the questionnaire into the hosted chat or upload it under **Files** and mention the filename and vendor; direct chat attachments are not supported. To run the streaming CLI demo and download the report instead:

```powershell
& $python scripts\demo.py --endpoint $projectEndpoint --agent $agent assess '<vendor ID>' '.\questionnaire.xlsx' --report '.\report-demo.html'
```

### Configuration: what to set and when

**A fresh clone is not missing a configuration file.** The table below is the checklist; each developer supplies values for their own project. Where you enter them depends on what you're running:

| What you're running | Where to enter the values |
|---|---|
| Offline tests | Nowhere. No Azure configuration is needed. |
| Local F5 or CLI demo | Set PowerShell variables such as `$env:AZURE_AI_PROJECT_ENDPOINT` before launching VS Code for F5, or pass `--endpoint` and `--agent` to the demo script. The Python app does not load a `.env` file. |
| Basic hosted deployment with `azd` | After selecting or creating an environment as described in the [runbook](docs/deployment.md), run `azd env set <NAME> <VALUE>` from the repository root, for example `azd env set TPRM_MODEL claude-sonnet-5`. `azd` manages `.azure/<environment>/.env` locally. Don't create or commit it by hand. |
| Protected hosted assessment | Set the runtime values on the Foundry agent version when registering the [protected container](docs/deployment.md#generated-code-deployment). Values in your shell or `.azure` do not automatically reach that deployment. |

| Setting | When to set it | Where the value comes from |
|---|---|---|
| `AZURE_AI_PROJECT_ENDPOINT` | Local F5 and azd configuration. For CLI demos, use `--endpoint` instead. | Foundry project endpoint. Hosted runtime prefers `FOUNDRY_PROJECT_ENDPOINT` when supplied by the platform. |
| `AZURE_AI_PROJECT_ID`, `AZURE_TENANT_ID` | azd deployment setup only; not needed by the tests or demo script. | The project's Azure resource ID and its Microsoft Entra directory (tenant) ID. Neither is an application ID. |
| `TPRM_MODEL` | Set only to override the runtime default, `claude-sonnet-5`. | Exact supported deployment name in Foundry: `claude-sonnet-5` or `claude-opus-5-5`. Switching a hosted model requires a new agent version. |
| `TPRM_MCP_URL`, `TPRM_MCP_AUTH`, `TPRM_MCP_SCOPE` | Vendor lookup and assessments. | The approved gateway's HTTPS MCP endpoint. Use `anonymous` explicitly for the demo gateway and omit the scope. For Entra, use `entra` (the default) and the scope supplied by the gateway owner, not a bare app/client ID. Anonymous access is for demo data only. |
| `TPRM_SEARCH_ENDPOINT`, `TPRM_SEARCH_INDEX` | Hosted assessments only. | The Azure AI Search service's HTTPS endpoint and the pinned policy index name, not a resource ID. See [policy indexing](#policy-indexing). |
| `TPRM_DYNAMIC_EXECUTION` | Set to `1` only on a protected hosted agent version. | An opt-in flag, not a substitute for verified sandboxing, credential masking, or egress controls. Leave it unset locally and on the basic code deployment. |
| `TPRM_AGENT_NAME` | Set only if the deployed agent is not named `tprm-claude`. | The deployed agent name; used to build authenticated report links. The demo script uses its own `--agent` flag. |
| `TPRM_CLAUDE_EFFORT` | Optional. Leave unset for the SDK default. | `low`, `medium`, `high`, `xhigh`, or `max`. |
| `TPRM_REPORT_HOST` | Optional. Leave unset for authenticated session downloads only. | The approved Azure Container Apps viewer's HTTPS base URL. Anyone with a viewer link can read the entire report; use only for demo data. |

**Which identity needs access?** Local F5 and the demo script use your Azure CLI sign-in. The hosted app uses the agent's Entra runtime identity for the Claude model and Search, and for MCP only in `entra` mode. No app/client ID, client secret, or API key is required for either app path. For role assignments, use the relevant identity's **principal (object) ID**, not a client/application ID. The [runbook](docs/deployment.md) lists the role scopes and identifies the deployed version's principal for optional Application Insights publishing. The MCP service's SQL identity is separate and is managed by the gateway operator.

**What not to set:** `FOUNDRY_AGENT_SESSION_ID` and hosted `HOME` are platform-provided; `TPRM_LOCAL_ROOT` is set by the F5 task. The adapter configures Claude Code's Foundry routing and credentials for the child process. Don't export `ANTHROPIC_*` credentials or copy resource identifiers from someone else's environment.

See the [functional specification](docs/functional-spec.md), [acceptance cases](docs/acceptance.md), and [engineering log](docs/engineering-log.md).

### Policy indexing

Reuse a verified index if one already exists. Otherwise, sign in with GitHub CLI to read the pinned upstream policy files and with Azure CLI as an operator authorized to create the Search index and upload documents. Set `TPRM_SEARCH_ENDPOINT` to the target service, then run `& $python scripts\index_policies.py` from the repository root with `PYTHONPATH` set as above. The script refuses to overwrite an existing index and verifies every uploaded chunk. Set `TPRM_SEARCH_INDEX` on the hosted agent to the resulting index name. The index contains searchable text chunks, not embeddings.

## License

Original code and documentation in this repository are licensed under the [MIT License](LICENSE). This does not relicense third-party material, including policies retrieved from the upstream vendor-risk repository.
