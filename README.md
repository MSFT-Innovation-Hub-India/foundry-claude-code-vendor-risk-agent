# TPRM Risk Assessor: Claude Code on Microsoft Foundry

A **Foundry Hosted Agent** that reviews vendor security questionnaires. Claude Code (Claude Agent SDK) reads the questionnaire, looks up vendor records and policy, writes and runs Python in a sandbox, and returns an **Approve / Approve with Conditions / Reject** risk memo.

![Foundry hosts the Claude Code agent in a per-session container that reaches vendor data over MCP and policy over Azure AI Search.](docs/foundry-runtime-overview.svg)

More detail: [architecture](docs/architecture.md) · [high-resolution diagram](docs/foundry-runtime-overview-8k.png)

## Video demos

| Vendor assessment flow | Assessment reports and telemetry |
|---|---|
| [![Watch the vendor assessment flow](https://img.youtube.com/vi/yhsbXEbTnmA/hqdefault.jpg)](https://youtu.be/yhsbXEbTnmA) | [![Watch the assessment reports and telemetry review](https://img.youtube.com/vi/_SXOhoALtvY/hqdefault.jpg)](https://youtu.be/_SXOhoALtvY) |
| **Developing the agent in VS Code: Part 1** | **Developing the agent in VS Code: Part 2** |
| [![Watch agent development in VS Code, part 1](https://img.youtube.com/vi/aUIP3paZ8Vo/hqdefault.jpg)](https://youtu.be/aUIP3paZ8Vo) | [![Watch agent development in VS Code, part 2](https://img.youtube.com/vi/1-v4Lev6Osw/hqdefault.jpg)](https://youtu.be/1-v4Lev6Osw) |

## Sample output

[![Top of the report: a red Reject verdict for Acme Analytics, the main reason, and tiles for residual risk, inherent risk, control effectiveness, open gaps and trend.](docs/images/report-preview.png)](docs/samples/vendor-risk-memo-acme-analytics.pdf)

**[Vendor Risk Memo: Acme Analytics](docs/samples/vendor-risk-memo-acme-analytics.pdf)** (PDF, 5 pages) is the result of one full assessment of a synthetic vendor. It shows:

- the verdict, main reason and key figures on the first screen
- how inherent risk, controls and history led to the rating, with policy references
- an action list, hard stops first
- three charts, and every mandatory control with the vendor's answer quoted
- the vendor's record: contract, incidents, SLA breaches and spend
- the agent's own written notes

**How it is made:** Claude writes and runs the analysis in the sandbox. After the host has validated it, a fixed template ([`src/tprm/presentation`](src/tprm/presentation/report.py)) lays it out. The template takes figures from the validated results and vendor records, escapes all text, and uses no model call.

The agent delivers this report as a web page; this copy was printed to PDF.

## The steps

| Step | What you get |
|---|---|
| [1. Get the code and fill in settings](#1-get-the-code-and-fill-in-settings) | A configured `.env` file |
| [2. Create the policy search index](#2-create-the-policy-search-index) | Policies searchable in Azure AI Search |
| [3. Set up the database and MCP server](#3-set-up-the-database-and-mcp-server) | Vendor records the agent can query |
| [4. Run locally](#4-run-locally) | The agent in VS Code Agent Inspector |
| [5. Deploy to Foundry](#5-deploy-to-foundry) | With `azd`: full assessments in the Foundry Playground |
| [6. Turn on tracing](#6-turn-on-tracing) | Each run visible step by step |

| Can it do this? | Local | Deployed to Foundry |
|---|---|---|
| Answer questions about vendor records | Yes | Yes |
| Run a full assessment | **No**: it needs a Linux shell sandbox that exists only in the deployed container | Yes |

## Before you start

All commands are for **PowerShell on Windows**, run from the repository root.

**Install**

- Python 3.13, Git, [Azure CLI](https://learn.microsoft.com/cli/azure/install-azure-cli), [GitHub CLI](https://cli.github.com/)
- [Azure Developer CLI](https://learn.microsoft.com/azure/developer/azure-developer-cli/install-azd) (`azd`) with the Foundry extension: `azd extension install microsoft.foundry`
- VS Code with the **Foundry Toolkit** and **Python Debugger** extensions

**Azure resources**

| Resource | Used for |
|---|---|
| Foundry resource and project, with a model deployment named `claude-sonnet-5` (or `claude-opus-5-5`) | Running the agent |
| Azure AI Search | Policy documents |
| Azure SQL Database and Azure Container Apps | Vendor records and the MCP server |
| Azure Container Registry | The agent's container image (created for you in step 5) |
| Application Insights | Traces of the deployed agent (optional) |

**Your permissions** (for setup and deployment)

- **Foundry Project Manager** on the Foundry project
- **Contributor** on the Foundry resource and on the resource groups you use
- **Owner** or **User Access Administrator**, to assign roles

## 1. Get the code and fill in settings

```powershell
git clone https://github.com/MSFT-Innovation-Hub-India/foundry-claude-code-vendor-risk-agent.git
cd foundry-claude-code-vendor-risk-agent

python -m venv src\tprm\.venv
.\src\tprm\.venv\Scripts\Activate.ps1
pip install -r src\tprm\requirements-dev.txt

az login --tenant <tenant-id>
az account set --subscription <subscription-id>

Copy-Item .env.example .env
```

### Settings

Open `.env` and replace every `<placeholder>`. Git ignores this file. The only setting kept elsewhere is one line in `azure.yaml`, needed for deployment ([step 5.2](#52-create-the-registry-and-allow-list)).

| Setting | Format | Needed for |
|---|---|---|
| `AZURE_AI_PROJECT_ENDPOINT` | `https://<foundry-resource>.services.ai.azure.com/api/projects/<project>` | Local, deploy |
| `AZURE_AI_PROJECT_ID` | `/subscriptions/<subscription-id>/resourceGroups/<resource-group>/providers/Microsoft.CognitiveServices/accounts/<foundry-resource>/projects/<project>` | Local setup, deploy |
| `AZURE_SUBSCRIPTION_ID`, `AZURE_TENANT_ID` | GUIDs | Deploy |
| `AZURE_RESOURCE_GROUP` | Resource group of your Foundry resource | Deploy |
| `AZURE_LOCATION` | Azure region, such as `eastus2` | Deploy |
| `TPRM_MODEL` | `claude-sonnet-5` (your deployment name) | Local, deploy |
| `TPRM_MCP_URL` | `https://<mcp-app>.<environment-id>.<region>.azurecontainerapps.io/mcp` | Local, deploy |
| `TPRM_MCP_AUTH` | `anonymous` | Local, deploy |
| `TPRM_SEARCH_ENDPOINT` | `https://<search-service>.search.windows.net` | Index, deploy |
| `TPRM_SEARCH_INDEX` | `tprm-claude-policies-8c4fb573` (keep as is) | Deploy |
| `TPRM_CLAUDE_EFFORT` | `low` (faster) | Deploy |
| `TPRM_APPINSIGHTS_RESOURCE_ID` | `/subscriptions/<subscription-id>/resourceGroups/<resource-group>/providers/Microsoft.Insights/components/<app-insights-name>` | Tracing (optional) |
| `TPRM_REPORT_HOST` | `https://<report-app>.<environment-id>.<region>.azurecontainerapps.io` | Public report link (optional) |
| `TPRM_TRACE_CONTENT` | `1` records [message content in traces](#record-message-content-dev-and-staging-only) | Dev and staging (optional) |

No API keys are needed. The model endpoint is worked out from the project endpoint.

### Load the settings into your terminal

The app does not read `.env` by itself. **Run this in every new terminal**, and again after editing `.env`:

```powershell
.\src\tprm\.venv\Scripts\Activate.ps1
Get-Content .env | Where-Object { $_ -match '^[A-Z_]+=' } | ForEach-Object {
    $name, $value = $_ -split '=', 2
    Set-Item "env:$name" $value.Trim()
}
```

## 2. Create the policy search index

A script downloads the seven policy documents (Markdown) from the [companion repository](https://github.com/MSFT-Innovation-Hub-India/foundry-vendor-risk-agent/tree/main/knowledge) and loads them into Azure AI Search.

**Prerequisites**

- An Azure AI Search service with **role-based access control** enabled (the first command below does this)
- `TPRM_SEARCH_ENDPOINT` filled in and loaded
- The Search service does not need a managed identity: the script uploads using your sign-in

```powershell
$search   = "<search-service>"
$searchRg = "<search-resource-group>"

az search service update -n $search -g $searchRg --auth-options aadOrApiKey --aad-auth-failure-mode http401WithBearerChallenge

$searchId = az search service show -n $search -g $searchRg --query id -o tsv
$me = az ad signed-in-user show --query id -o tsv
az role assignment create --assignee $me --role "Search Service Contributor" --scope $searchId
az role assignment create --assignee $me --role "Search Index Data Contributor" --scope $searchId

gh auth login
$env:PYTHONPATH = "src\tprm"
python scripts\index_policies.py
```

Success looks like: `Indexed and verified ... chunks from 7 documents in tprm-claude-policies-8c4fb573.`

If you get `403`, wait a few minutes for the roles to apply. The script never overwrites an existing index.

## 3. Set up the database and MCP server

Both come from the companion repository, [foundry-vendor-risk-agent](https://github.com/MSFT-Innovation-Hub-India/foundry-vendor-risk-agent). Follow its [deployment guide](https://github.com/MSFT-Innovation-Hub-India/foundry-vendor-risk-agent/blob/main/DEPLOYMENT.md). Its commands are written for Bash, so use Azure Cloud Shell, WSL or Git Bash.

| Part of that guide | Do it? |
|---|---|
| 1. Azure SQL database (schema and sample vendors) | Yes |
| 2. MCP server on Container Apps | Yes |
| 2b. Report viewer | Optional, for a shareable report link |
| 3. Foundry Copilot-harness agent | **No**: this repository replaces it |

Then set these in `.env` and load it again:

```
TPRM_MCP_URL=https://<mcp-app>.<environment-id>.<region>.azurecontainerapps.io/mcp
TPRM_MCP_AUTH=anonymous
```

> **Demo data only.** This MCP server has no sign-in, so anyone with the URL can read it. A report viewer link is also public.

## 4. Run locally

First give yourself access to the model (once):

```powershell
$accountId = $env:AZURE_AI_PROJECT_ID -replace '/projects/.*$'
$me = az ad signed-in-user show --query id -o tsv
az role assignment create --assignee $me --role "53ca6127-db72-4b80-b1b0-d745d6d5456d" --scope $accountId   # Foundry User
```

Then choose **A** or **B**.

### A. VS Code with Agent Inspector (recommended)

1. Close all VS Code windows, so VS Code picks up your settings.
2. In the terminal where you loaded `.env`, run `code .`
3. Open **Run and Debug**, choose **Debug local TPRM Hosted Agent**, and press **F5**.
4. **Agent Inspector** opens. If it does not, press `Ctrl+Shift+P` and run **Foundry Toolkit: Open Agent Inspector** (port `8088`).

You know it works when:

- The terminal task **Run TPRM Responses server** is running.
- Agent Inspector is connected to the local agent on port `8088`.
- Sending `help` returns a short description of what the agent accepts.

### B. Terminal only

Start the agent:

```powershell
$env:TPRM_LOCAL_ROOT = "$PWD\.local-session"
python src\tprm\main.py
```

In a second terminal, send a question:

```powershell
$body = @{ input = "What security incidents has Acme Analytics had?" } | ConvertTo-Json
$reply = Invoke-RestMethod -Method Post -Uri http://127.0.0.1:8088/responses -ContentType application/json -Body $body
$reply.output.content.text
```

### Questions to try

| Ask | You should see (sample data) |
|---|---|
| What security incidents has Acme Analytics had? | A data breach (2026) and a compliance incident (2025) |
| Show SLA breaches for vendor 1003. | Two breaches from 2026: availability and resolution time |
| How has spend with Contoso Cloud changed year over year? | 2024 to 2026, rising from about $131K to $150K |
| Find vendors with Logistics in their name. | Northwind Logistics (1007) and Wonka Logistics (1011) |
| What did the last risk assessment for Acme Analytics recommend? | Approve with Conditions (2025) |

If you see `Unable to retrieve vendor facts`, send the question again. If it keeps failing, check `TPRM_MCP_URL`.

A pasted questionnaire returns `Dynamic execution is not enabled` locally. That is expected; full assessments need step 5.

## 5. Deploy to Foundry

The agent is deployed as a container using the Azure Developer CLI (`azd`). All outbound traffic from it is blocked except an allow-list.

Run these from the repository root. You do not need to load `.env` first.

### 5.1 Give `azd` your settings (once)

```powershell
azd auth login --tenant-id <tenant-id>
azd env new tprm
azd env set --file .env
```

#### Where `azd` gets the values

`azd` does **not** read your `.env` when it deploys. `azd env set` copies it into a file that `azd` owns:

```
.env  →  azd env set --file .env  →  .azure\tprm\.env  →  ${...} in azure.yaml
```

| In [`azure.yaml`](azure.yaml) | Value comes from |
|---|---|
| `${TPRM_MCP_URL}` and other `${...}` | The same name in `.azure\tprm\.env`. Empty if it is not there |
| `'1'` and other fixed values | `azure.yaml` itself |

- `tprm` is the current `azd` environment, recorded in `.azure\config.json`. If you have several, switch with `azd env select <name>`.
- `azd provision` adds its own results, such as the registry address, to the same file.
- To see what `azd` will use, run `azd env get-values`.
- The `.azure` folder is git-ignored.

**Changed a setting later?** The running agent does not change until you deploy again:

```powershell
azd env set --file .env
azd provision   # needed if a URL, search index or Application Insights setting changed
azd deploy
```

### 5.2 Create the registry and allow-list

First, edit [`azure.yaml`](azure.yaml): in `raiPolicyName`, replace `<subscription-id>`, `<resource-group>` and `<foundry-resource>` with your values (`azd` cannot fill these in). Do this once and keep the edit on your machine. Don't commit it, because it contains your subscription ID.

Leave the `${...}` values as they are: `azd` fills them in, as described above.

```powershell
azd provision
```

This applies [`infra\main.bicep`](infra/main.bicep), which creates:

- A container registry that your Foundry project can pull from
- An outbound allow-list: the Claude model, the policy index and the MCP server (plus the report viewer and tracing, if set)

### 5.3 Build and deploy

```powershell
azd deploy
```

This builds [`src\tprm\Dockerfile`](src/tprm/Dockerfile) in Azure, so Docker is not needed. **That image is what your hosted agent runs from.** Run `azd deploy` again to release a new version. If the agent's traffic is pinned to an older version, switch it in the portal.

### 5.4 Give the agent access (once)

The deployed agent has its own identity.

```powershell
$agentId   = azd env get-value AGENT_TPRM_CLAUDE_INSTANCE_IDENTITY_PRINCIPAL_ID
$accountId = (azd env get-value AZURE_AI_PROJECT_ID) -replace '/projects/.*$'
$searchId  = az search service show -n <search-service> -g <search-resource-group> --query id -o tsv
$index     = azd env get-value TPRM_SEARCH_INDEX
$insights  = azd env get-value TPRM_APPINSIGHTS_RESOURCE_ID

function Grant($role, $scope) {
    az role assignment create --assignee-object-id $agentId --assignee-principal-type ServicePrincipal --role $role --scope $scope
}
Grant "53ca6127-db72-4b80-b1b0-d745d6d5456d" $accountId             # Foundry User: call the model
Grant "Search Index Data Reader" "$searchId/indexes/$index"        # read the policies
if ($insights) { Grant "Monitoring Metrics Publisher" $insights }  # send traces
```

Wait a few minutes for the roles to apply.

### The container at a glance

**What is in the image** ([`src\tprm\Dockerfile`](src/tprm/Dockerfile)):

| Item | Choice |
|---|---|
| Base | Python 3.13 (Debian slim) |
| Sandbox tools | `bubblewrap` and `socat`, to isolate the code Claude writes |
| Application | The agent code and its packages, including Claude Code (via the Claude Agent SDK) |
| User | Runs as a non-root user ([`entrypoint.sh`](src/tprm/entrypoint.sh)) |
| Port | `8088` |

**What is set at deployment** ([`azure.yaml`](azure.yaml)):

| Setting | Value |
|---|---|
| CPU and memory | 1 vCPU, 2 GiB |
| Idle timeout | 5 minutes |
| Protocol | Responses 2.0.0 |
| Outbound network | Blocked, except the allow-list from 5.2 |

To change the size, edit `container.resources` in `azure.yaml`, using a [supported sandbox size](https://learn.microsoft.com/azure/foundry/agents/concepts/hosted-agents#sandbox-sizes).

### 5.5 Run a full assessment in the Playground

1. In the [Foundry portal](https://ai.azure.com), open your project, then **Agents** > **tprm-claude** > **Playground**.
2. Open a [sample questionnaire](https://github.com/MSFT-Innovation-Hub-India/foundry-vendor-risk-agent/tree/main/samples), for example `questionnaire_acme_analytics.md`, and click **Raw**.
3. Copy all of it, paste it into the chat, and send. Do not attach it as a file.
4. Wait. An assessment takes a few minutes.

| Sample | Expected result |
|---|---|
| `questionnaire_acme_analytics.md` | **Reject / escalate to CISO**, Critical risk |
| `questionnaire_northwind_logistics.md` | **Approve**, Low risk |

The reply contains a summary and the HTML report, as a link or in the session's files.

If the Playground returns a blank reply on a long run, use the streaming client instead. Download the matching `.xlsx` sample first, and use a terminal with `.env` loaded:

```powershell
python scripts\demo.py --endpoint $env:AZURE_AI_PROJECT_ENDPOINT --agent tprm-claude assess 1003 .\questionnaire_acme_analytics.xlsx --report .\report-acme.html
```

## 6. Turn on tracing

Traces use OpenTelemetry (OTEL). They show model calls, tool calls, timings and token counts. They leave out prompts and vendor data unless you [turn content on](#record-message-content-dev-and-staging-only).

### Local runs: view traces in VS Code

1. Press `Ctrl+Shift+P` and run **Foundry Toolkit: Start OpenTelemetry Tracing Collector**, then **Foundry Toolkit: Open Tracing**.
2. In `.env`, uncomment this line:
   ```
   OTEL_EXPORTER_OTLP_ENDPOINT=http://localhost:4318
   ```
3. Load `.env` again and restart the agent (step 4). For F5, close VS Code and reopen it from that terminal, then start the collector again.
4. Ask a question and refresh the Tracing view. Look for `chat claude-sonnet-5` and `execute_tool` entries.

### Deployed agent: view traces in Foundry

1. In the Foundry portal, connect an **Application Insights** resource to your project (open the agent's **Traces** tab and connect).
2. Set `TPRM_APPINSIGHTS_RESOURCE_ID` in `.env` **before** step 5. Already deployed? Then run:
   ```powershell
   azd env set --file .env
   azd provision
   ```
   and run the role commands in 5.4 again.
3. Start a new chat, then open the agent's **Traces** tab.

Do not set `APPLICATIONINSIGHTS_CONNECTION_STRING` yourself. Foundry supplies it.

### Record message content (dev and staging only)

By default, traces hold no prompts or vendor data. To check accuracy, turn content on:

1. Add `TPRM_TRACE_CONTENT=1` to `.env`.
2. Run `azd env set --file .env`, then `azd deploy`.

Traces then also show:

- your request and the agent's reply, on the `invoke_agent tprm-claude` span (the **User view** tab [shows something else](docs/telemetry.md#5-user-view))
- the system instructions, and each model call's new input and output
- every tool call's arguments and result

Anyone who can read Application Insights can read this content, so use synthetic data only. Long values are cut off, and text that looks like a token is redacted. Redaction is a safety net, not a guarantee.

To turn it off, **leave the line in `.env` with no value** (`TPRM_TRACE_CONTENT=`), then repeat step 2. Deleting the line leaves the old value in `azd`. Use a separate Application Insights resource for production.

If the agent's traffic is set to a specific version, `azd deploy` creates the new version but leaves traffic where it was. Switch it in the Foundry portal.

## If something goes wrong

| Symptom | Check |
|---|---|
| `Operation not completed` locally | Settings loaded in this terminal, endpoint format, `az login` tenant, Foundry User role |
| `Configure the vendor gateway` | `TPRM_MCP_URL` is set and loaded |
| F5 ignores your settings | Close **all** VS Code windows and run `code .` from the loaded terminal |
| Port `8088` already in use | Stop the other copy of the agent |
| Error mentions `rai_policy_name` or the policy is not found | The three values in `azure.yaml` (5.2) |
| `azd` asks for a setting or says one is missing | Run `azd env set --file .env` again |
| `Unable to retrieve vendor facts` | Send the request again; the gateway sometimes fails once |
| Agent version status is `failed` (`ImageError`) | `azd provision` succeeded: it lets the project pull the image |
| Deployed agent cannot reach the model or policy library | Roles from 5.4, index name, and a few minutes' wait |

## Repository layout

| Path | Contents |
|---|---|
| `src\tprm\main.py` | Foundry Responses adapter and routing |
| `src\tprm\workflows` | One module per request type |
| `src\tprm\tools` | Everything Claude can call ([tool catalog](src/tprm/tools/README.md)) |
| `src\tprm\skills` | Procedures Claude loads on demand |
| `src\tprm\connectors` | MCP, policy search and report viewer clients |
| `src\tprm\runtime` | Claude Code process and session storage |
| `src\tprm\validation` | Checks on model output |
| `src\tprm\presentation` | Lays out the validated assessment as the delivered report |
| `azure.yaml`, `infra` | `azd` deployment: agent definition, registry and allow-list |
| `scripts` | Policy indexing, command-line client, memo evaluation |
| `evals`, `tests` | Offline evaluation and tests |

Further reading: [telemetry and evaluations](docs/telemetry.md) · [deployment and verification notes](docs/deployment.md) · [functional specification](docs/functional-spec.md) · [acceptance cases](docs/acceptance.md) · [engineering log](docs/engineering-log.md)

## License

Original code and documentation are licensed under the [MIT License](LICENSE). This does not relicense third-party material, including policies retrieved from the companion repository.
