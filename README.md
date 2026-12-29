# TPRM Risk Assessor: Claude Code on Microsoft Foundry

A **Foundry Hosted Agent** that reviews vendor security questionnaires. Claude Code (Claude Agent SDK) reads the questionnaire, looks up vendor records and policy, writes and runs Python in a sandbox, and returns an **Approve / Approve with Conditions / Reject** risk memo.

![Foundry hosts the Claude Code agent in a per-session container that reaches vendor data over MCP and policy over Azure AI Search.](docs/foundry-runtime-overview.svg)

More detail: [architecture](docs/architecture.md) · [high-resolution diagram](docs/foundry-runtime-overview-8k.png)

## The steps

| Step | What you get |
|---|---|
| [1. Get the code and fill in settings](#1-get-the-code-and-fill-in-settings) | A configured `.env` file |
| [2. Create the policy search index](#2-create-the-policy-search-index) | Policies searchable in Azure AI Search |
| [3. Set up the database and MCP server](#3-set-up-the-database-and-mcp-server) | Vendor records the agent can query |
| [4. Run locally](#4-run-locally) | The agent in VS Code Agent Inspector |
| [5. Deploy to Foundry](#5-deploy-to-foundry) | Run `.\scripts\deploy.ps1`, then full assessments work in the Foundry Playground |
| [6. Turn on tracing](#6-turn-on-tracing) | Each run visible step by step |

| Can it do this? | Local | Deployed to Foundry |
|---|---|---|
| Answer questions about vendor records | Yes | Yes |
| Run a full assessment | **No**: it needs a Linux shell sandbox that exists only in the deployed container | Yes |

## Before you start

All commands are for **PowerShell on Windows**, run from the repository root.

**Install**

- Python 3.13, Git, [Azure CLI](https://learn.microsoft.com/cli/azure/install-azure-cli), [GitHub CLI](https://cli.github.com/)
- VS Code with the **Foundry Toolkit** and **Python Debugger** extensions

**Azure resources**

| Resource | Used for |
|---|---|
| Foundry resource and project, with a model deployment named `claude-sonnet-5` (or `claude-opus-5-5`) | Running the agent |
| Azure AI Search | Policy documents |
| Azure SQL Database and Azure Container Apps | Vendor records and the MCP server |
| Azure Container Registry | The agent's container image (deployment only) |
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

Open `.env` and replace every `<placeholder>`. This one file in the repository root is the only place for settings. Git ignores it.

| Setting | Format | Needed for |
|---|---|---|
| `AZURE_AI_PROJECT_ENDPOINT` | `https://<foundry-resource>.services.ai.azure.com/api/projects/<project>` | Local, deploy |
| `AZURE_AI_PROJECT_ID` | `/subscriptions/<subscription-id>/resourceGroups/<resource-group>/providers/Microsoft.CognitiveServices/accounts/<foundry-resource>/projects/<project>` | Local setup, deploy |
| `TPRM_MODEL` | `claude-sonnet-5` (your deployment name) | Local, deploy |
| `TPRM_MCP_URL` | `https://<mcp-app>.<environment-id>.<region>.azurecontainerapps.io/mcp` | Local, deploy |
| `TPRM_MCP_AUTH` | `anonymous` | Local, deploy |
| `TPRM_SEARCH_ENDPOINT` | `https://<search-service>.search.windows.net` | Index, deploy |
| `TPRM_SEARCH_INDEX` | `tprm-claude-policies-8c4fb573` (keep as is) | Deploy |
| `TPRM_AGENT_NAME` | `tprm-claude` | Deploy |
| `TPRM_ACR_NAME` | `<registry-name>`, letters and digits only | Deploy script |
| `TPRM_CLAUDE_EFFORT` | `low` (faster) | Deploy |
| `TPRM_APPINSIGHTS_RESOURCE_ID` | `/subscriptions/<subscription-id>/resourceGroups/<resource-group>/providers/Microsoft.Insights/components/<app-insights-name>` | Tracing (optional) |
| `TPRM_REPORT_HOST` | `https://<report-app>.<environment-id>.<region>.azurecontainerapps.io` | Public report link (optional) |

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

Full assessments run only in a **protected container**: all outbound traffic is blocked except an allow-list, and the generated code never sees real tokens.

### Run the deployment script

**One script, [`scripts\deploy.ps1`](scripts/deploy.ps1), does the whole deployment.** It reads your `.env` file.

1. In `.env`, set `TPRM_ACR_NAME` to a registry name (letters and digits). An existing registry is reused; otherwise it is created in the Foundry resource group.
2. From the repository root, run:

   ```powershell
   az login --tenant <tenant-id>
   .\scripts\deploy.ps1
   ```

3. When it prints `Done`, wait a few minutes, then [run a full assessment](#56-run-a-full-assessment-in-the-playground).

Run it again to release a new version. It stops at the first error; fix the cause and rerun.

### What the script does

Read 5.1 to 5.5 to understand each step. **You do not need to run them if you used the script.**

| Step | What happens |
|---|---|
| [5.1](#51-create-the-container-registry) | Creates the registry and lets the Foundry project pull from it |
| [5.2](#52-build-the-image) | Builds, in Azure, the container image the hosted agent runs from |
| [5.3](#53-create-the-outbound-allow-list) | Saves the outbound allow-list |
| [5.4](#54-register-the-hosted-agent) | Registers the agent and checks that tokens are masked |
| [5.5](#55-give-the-agent-access) | Gives the agent its roles, including tracing if `TPRM_APPINSIGHTS_RESOURCE_ID` is set |

To run them by hand instead, use **one terminal** with `.env` loaded.

#### 5.1 Create the container registry

```powershell
$rg  = "<resource-group>"    # for the registry
$acr = "<registry-name>"     # globally unique, letters and digits only

$projectId       = $env:AZURE_AI_PROJECT_ID
$accountId       = $projectId -replace '/projects/.*$'
$projectEndpoint = $env:AZURE_AI_PROJECT_ENDPOINT

az acr create -n $acr -g $rg --sku Basic
$acrId = az acr show -n $acr --query id -o tsv

# Lets the Foundry project pull the image
$projectPrincipal = az resource show --ids $projectId --query identity.principalId -o tsv
az role assignment create --assignee-object-id $projectPrincipal --assignee-principal-type ServicePrincipal --role AcrPull --scope $acrId
```

If your registry uses repository-level (ABAC) permissions, use the role `Container Registry Repository Reader` instead of `AcrPull`.

#### 5.2 Build the image

**This is the container image your hosted Foundry agent is based on.** Each agent session runs in a container started from it.

- [`src\tprm\Dockerfile`](src/tprm/Dockerfile) defines what is **inside** the image: Python, the sandbox tools and the agent code.
- **CPU and memory are not part of the image.** They are set when the agent is registered in [5.4](#54-register-the-hosted-agent) (`cpu = '1'; memory = '2Gi'`). To change them, edit that line, or the same line in `scripts\deploy.ps1`.

The build runs in Azure, so Docker is not needed on your machine.

```powershell
az acr build -r $acr -t tprm-claude:v1 --platform linux/amd64 --no-logs src\tprm
$digest = az acr repository show -n $acr --image tprm-claude:v1 --query digest -o tsv
$image  = "$acr.azurecr.io/tprm-claude@$digest"
```

#### 5.3 Create the outbound allow-list

```powershell
$modelHost  = ([uri]$projectEndpoint).Host
$searchHost = ([uri]$env:TPRM_SEARCH_ENDPOINT).Host
$searchPath = "/indexes/$($env:TPRM_SEARCH_INDEX)/docs/search"
$mcp        = [uri]$env:TPRM_MCP_URL

function Allow($name, $hostName, $path) {
    @{ name = $name; ruleType = 'Fqdn'; match = @{ host = $hostName; path = $path }; action = @{ actionType = 'Allow' } }
}
$rules = @(
    (Allow 'allow-model' $modelHost '/anthropic/*'),
    (Allow 'allow-policy-index' $searchHost $searchPath),
    (Allow 'allow-vendor-mcp' $mcp.Host $mcp.AbsolutePath)
)
if ($env:TPRM_REPORT_HOST) {
    $rules += Allow 'allow-report-publish' ([uri]$env:TPRM_REPORT_HOST).Host '/reports'
}
if ($env:TPRM_APPINSIGHTS_RESOURCE_ID) {
    $connection = az resource show --ids $env:TPRM_APPINSIGHTS_RESOURCE_ID --query properties.ConnectionString -o tsv
    $ingest = ([uri][regex]::Match($connection, 'IngestionEndpoint=([^;]+)').Groups[1].Value).Host
    $live   = ([uri][regex]::Match($connection, 'LiveEndpoint=([^;]+)').Groups[1].Value).Host
    $rules += Allow 'allow-telemetry-ingest' $ingest '/v2.1/track'
    $rules += Allow 'allow-live-metrics-ping' $live '/QuickPulseService.svc/ping'
    $rules += Allow 'allow-live-metrics-post' $live '/QuickPulseService.svc/post'
}

$filters = @(foreach ($source in 'Prompt', 'Completion') {
    foreach ($category in 'Hate', 'Sexual', 'Violence', 'Selfharm') {
        @{ name = $category; severityThreshold = 'Medium'; blocking = $true; enabled = $true; source = $source }
    }
})
$filters += @{ name = 'Jailbreak'; blocking = $true; enabled = $true; source = 'Prompt' }

$policy = @{ properties = @{
    mode = 'Blocking'; basePolicyName = 'Microsoft.DefaultV2'; contentFilters = $filters
    egressPolicy = @{ mode = 'Enforced'; defaultAction = 'Deny'; rules = $rules }
} }

$policyId = "$accountId/raiPolicies/$($env:TPRM_AGENT_NAME)-egress"
$armToken = az account get-access-token --resource https://management.azure.com --query accessToken -o tsv
Invoke-RestMethod -Method Put -Uri "https://management.azure.com$($policyId)?api-version=2025-10-01-preview" `
    -Headers @{ Authorization = "Bearer $armToken" } -ContentType application/json -Body ($policy | ConvertTo-Json -Depth 10)
```

#### 5.4 Register the hosted agent

```powershell
$settings = @{ PYTHONNOUSERSITE = '1'; TPRM_DYNAMIC_EXECUTION = '1' }
foreach ($name in 'TPRM_AGENT_NAME', 'TPRM_MODEL', 'TPRM_CLAUDE_EFFORT', 'TPRM_MCP_URL', 'TPRM_MCP_AUTH',
                  'TPRM_MCP_SCOPE', 'TPRM_SEARCH_ENDPOINT', 'TPRM_SEARCH_INDEX', 'TPRM_REPORT_HOST') {
    $value = [Environment]::GetEnvironmentVariable($name)
    if ($value) { $settings[$name] = $value }
}

# The container gets placeholder tokens; Foundry adds the real ones only for these two calls
function Mask($name, $resource, $hostName, $path) {
    @{ name = $name; type = 'entra'; identity = 'agent'; resource = $resource; mode = 'mask'
       destinations = @(@{ match = @(@{ host = $hostName; path = $path; methods = @('POST') }) }) }
}

$definition = @{
    kind = 'hosted'; cpu = '1'; memory = '2Gi'
    container_configuration = @{ image = $image }
    protocol_versions       = @(@{ protocol = 'responses'; version = '2.0.0' })
    session_configuration   = @{ idle_timeout_seconds = 300 }
    environment_variables   = $settings
    rai_config              = @{ rai_policy_name = $policyId }
    egress_policy           = @{ credential_rules = @(
        (Mask 'claude-model' 'https://cognitiveservices.azure.com' $modelHost '/anthropic/v1/messages'),
        (Mask 'policy-search' 'https://search.azure.com' $searchHost $searchPath)
    ) }
}

$agent = $env:TPRM_AGENT_NAME
$token = az account get-access-token --resource https://ai.azure.com --query accessToken -o tsv
$headers = @{ Authorization = "Bearer $token"; 'Foundry-Features' = 'EgressCredentialRules=V1Preview' }

# FIRST deployment
Invoke-RestMethod -Method Post -Uri "$projectEndpoint/agents?api-version=v1" -Headers $headers `
    -ContentType application/json -Body (@{ name = $agent; definition = $definition } | ConvertTo-Json -Depth 10)

# LATER releases: run this instead of the command above
# Invoke-RestMethod -Method Post -Uri "$projectEndpoint/agents/$agent/versions?api-version=v1" -Headers $headers `
#     -ContentType application/json -Body (@{ definition = $definition } | ConvertTo-Json -Depth 10)
```

Check the new version. Repeat until the status is `active`:

```powershell
$latest = (Invoke-RestMethod -Uri "$projectEndpoint/agents/$($agent)?api-version=v1" -Headers $headers).versions.latest.version
$result = Invoke-RestMethod -Uri "$projectEndpoint/agents/$agent/versions/$($latest)?api-version=v1" -Headers $headers
$result.status
$result.definition.egress_policy.credential_rules | Select-Object name, mode
```

You **must** see `claude-model` and `policy-search`, both with mode `mask`. If not, do not use that version.

#### 5.5 Give the agent access

The deployed agent has its own identity. Do this once per agent, then wait a few minutes.

```powershell
$agentPrincipal = $result.instance_identity.principal_id
$searchId = az search service show -n <search-service> -g <search-resource-group> --query id -o tsv

# Foundry User: call the Claude model
az role assignment create --assignee-object-id $agentPrincipal --assignee-principal-type ServicePrincipal `
    --role "53ca6127-db72-4b80-b1b0-d745d6d5456d" --scope $accountId

# Read the policy index
az role assignment create --assignee-object-id $agentPrincipal --assignee-principal-type ServicePrincipal `
    --role "Search Index Data Reader" --scope "$searchId/indexes/$($env:TPRM_SEARCH_INDEX)"
```

### 5.6 Run a full assessment in the Playground

1. In the [Foundry portal](https://ai.azure.com), open your project, then **Agents** > **tprm-claude** > **Playground**.
2. Open a [sample questionnaire](https://github.com/MSFT-Innovation-Hub-India/foundry-vendor-risk-agent/tree/main/samples), for example `questionnaire_acme_analytics.md`, and click **Raw**.
3. Copy all of it, paste it into the chat, and send. Do not attach it as a file.
4. Wait. An assessment takes a few minutes.

| Sample | Expected result |
|---|---|
| `questionnaire_acme_analytics.md` | **Reject / escalate to CISO**, Critical risk |
| `questionnaire_northwind_logistics.md` | **Approve**, Low risk |

The reply contains a summary and the HTML report, as a link or in the session's files.

If the Playground returns a blank reply on a long run, use the streaming client instead. Download the matching `.xlsx` sample first:

```powershell
python scripts\demo.py --endpoint $env:AZURE_AI_PROJECT_ENDPOINT --agent $env:TPRM_AGENT_NAME assess 1003 .\questionnaire_acme_analytics.xlsx --report .\report-acme.html
```

## 6. Turn on tracing

Traces use OpenTelemetry (OTEL). They show model calls, tool calls, timings and token counts, but not prompts or vendor data.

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
2. Set `TPRM_APPINSIGHTS_RESOURCE_ID` in `.env`, then deploy:
   - **With the script:** run `.\scripts\deploy.ps1`. It also assigns the telemetry role, so skip to 4.
   - **By hand:** load `.env` before step 5.3. Already deployed? Load `.env`, then re-run 5.3 in a terminal that still has its variables.
3. By hand only: after 5.5, let the agent publish telemetry:
   ```powershell
   az role assignment create --assignee-object-id $agentPrincipal --assignee-principal-type ServicePrincipal `
       --role "Monitoring Metrics Publisher" --scope $env:TPRM_APPINSIGHTS_RESOURCE_ID
   ```
4. Start a new chat, then open the agent's **Traces** tab.

Do not set `APPLICATIONINSIGHTS_CONNECTION_STRING` yourself. Foundry supplies it.

## If something goes wrong

| Symptom | Check |
|---|---|
| `Operation not completed` locally | Settings loaded in this terminal, endpoint format, `az login` tenant, Foundry User role |
| `Configure the vendor gateway` | `TPRM_MCP_URL` is set and loaded |
| F5 ignores your settings | Close **all** VS Code windows and run `code .` from the loaded terminal |
| Port `8088` already in use | Stop the other copy of the agent |
| Agent version status is `failed` (`ImageError`) | The project identity has `AcrPull` on the registry |
| Deployed agent cannot reach the model or policy library | Roles from 5.5, index name, and a few minutes' wait |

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
| `scripts` | Deployment, policy indexing, command-line client, memo evaluation |
| `evals`, `tests` | Offline evaluation and tests |

Further reading: [deployment and verification notes](docs/deployment.md) · [functional specification](docs/functional-spec.md) · [acceptance cases](docs/acceptance.md) · [engineering log](docs/engineering-log.md)

## License

Original code and documentation are licensed under the [MIT License](LICENSE). This does not relicense third-party material, including policies retrieved from the companion repository.
