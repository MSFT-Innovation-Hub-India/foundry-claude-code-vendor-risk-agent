<#
.SYNOPSIS
    Deploys the protected hosted agent to Microsoft Foundry (README steps 5.1 to 5.5).
.DESCRIPTION
    Reads the repository's .env, uses your Azure CLI sign-in, and:
    creates the container registry if needed, builds the image, saves the outbound allow-list,
    registers a new agent version, and assigns the agent's roles. Safe to run again for a new release.
.EXAMPLE
    .\scripts\deploy.ps1
#>
$ErrorActionPreference = 'Stop'
$root = Split-Path $PSScriptRoot -Parent

# ---------- Settings ----------
$envFile = Join-Path $root '.env'
if (-not (Test-Path $envFile)) { throw 'No .env file. Copy .env.example to .env and fill it in.' }
$s = @{}
Get-Content $envFile | Where-Object { $_ -match '^[A-Z_]+=' } | ForEach-Object {
    $name, $value = $_ -split '=', 2
    $s[$name] = $value.Trim()
}
$required = 'AZURE_AI_PROJECT_ENDPOINT', 'AZURE_AI_PROJECT_ID', 'TPRM_MCP_URL', 'TPRM_MCP_AUTH',
            'TPRM_SEARCH_ENDPOINT', 'TPRM_SEARCH_INDEX', 'TPRM_AGENT_NAME', 'TPRM_ACR_NAME'
$missing = @($required | Where-Object { -not $s[$_] })
$unfilled = @($s.Keys | Where-Object { $s[$_] -match '[<>]' })
if ($missing -or $unfilled) { throw "Fill in these settings in .env: $(($missing + $unfilled) -join ', ')" }
if ($s.TPRM_MCP_AUTH -notin 'anonymous', 'entra') { throw 'TPRM_MCP_AUTH must be anonymous or entra.' }
if ($s.TPRM_MCP_AUTH -eq 'entra' -and -not $s.TPRM_MCP_SCOPE) { throw 'TPRM_MCP_AUTH=entra needs TPRM_MCP_SCOPE.' }

$projectId = $s.AZURE_AI_PROJECT_ID.TrimEnd('/')
if ($projectId -notmatch '^/subscriptions/([^/]+)/resourceGroups/([^/]+)/providers/Microsoft\.CognitiveServices/accounts/[^/]+/projects/[^/]+$') {
    throw 'AZURE_AI_PROJECT_ID does not have the format shown in .env.example.'
}
$sub, $rg = $Matches[1], $Matches[2]
$accountId = $projectId -replace '/projects/[^/]+$'
$projectEndpoint = $s.AZURE_AI_PROJECT_ENDPOINT.TrimEnd('/')
$agent = $s.TPRM_AGENT_NAME
$acr = $s.TPRM_ACR_NAME
$foundryUser = '53ca6127-db72-4b80-b1b0-d745d6d5456d'

function Step($text) { Write-Host "`n==> $text" -ForegroundColor Cyan }

function Invoke-Az {
    $output = & az @args --subscription $sub
    if ($LASTEXITCODE -ne 0) { throw "Azure CLI failed: az $($args[0]) $($args[1]) $($args[2])" }
    $output
}

function Grant($principal, $role, $scope) {
    Invoke-Az role assignment create --assignee-object-id $principal --assignee-principal-type ServicePrincipal `
        --role $role --scope $scope --output none
}

$searchName = ([uri]$s.TPRM_SEARCH_ENDPOINT).Host.Split('.')[0]
$searchId = Invoke-Az resource list --resource-type Microsoft.Search/searchServices --name $searchName --query '[0].id' -o tsv
if (-not $searchId) { throw "Search service '$searchName' was not found in subscription $sub." }

# ---------- 5.1 Container registry ----------
Step 'Container registry'
$acrId = Invoke-Az resource list --resource-type Microsoft.ContainerRegistry/registries --name $acr --query '[0].id' -o tsv
if (-not $acrId) {
    Invoke-Az acr create -n $acr -g $rg --sku Basic --output none
    $acrId = Invoke-Az acr show -n $acr --query id -o tsv
}
$pullRole = 'AcrPull'
if ((Invoke-Az acr show -n $acr --query roleAssignmentMode -o tsv) -like 'Abac*') {
    $pullRole = 'Container Registry Repository Reader'
}
$projectPrincipal = Invoke-Az resource show --ids $projectId --query identity.principalId -o tsv
Grant $projectPrincipal $pullRole $acrId

# ---------- 5.2 Image ----------
Step 'Building the image in Azure (a few minutes)'
$tag = "tprm-claude:v$(Get-Date -Format 'yyyyMMddHHmmss')"
Invoke-Az acr build -r $acr -t $tag --platform linux/amd64 --no-logs (Join-Path $root 'src\tprm') --output none
$digest = Invoke-Az acr repository show -n $acr --image $tag --query digest -o tsv
$image = "$acr.azurecr.io/tprm-claude@$digest"

# ---------- 5.3 Outbound allow-list ----------
Step 'Outbound allow-list'
$modelHost = ([uri]$projectEndpoint).Host
$searchHost = ([uri]$s.TPRM_SEARCH_ENDPOINT).Host
$searchPath = "/indexes/$($s.TPRM_SEARCH_INDEX)/docs/search"
$mcp = [uri]$s.TPRM_MCP_URL

function Allow($name, $hostName, $path) {
    @{ name = $name; ruleType = 'Fqdn'; match = @{ host = $hostName; path = $path }; action = @{ actionType = 'Allow' } }
}
$rules = @(
    (Allow 'allow-model' $modelHost '/anthropic/*'),
    (Allow 'allow-policy-index' $searchHost $searchPath),
    (Allow 'allow-vendor-mcp' $mcp.Host $mcp.AbsolutePath)
)
if ($s.TPRM_REPORT_HOST) {
    $rules += Allow 'allow-report-publish' ([uri]$s.TPRM_REPORT_HOST).Host '/reports'
}
if ($s.TPRM_APPINSIGHTS_RESOURCE_ID) {
    $connection = Invoke-Az resource show --ids $s.TPRM_APPINSIGHTS_RESOURCE_ID --query properties.ConnectionString -o tsv
    $ingest = ([uri][regex]::Match($connection, 'IngestionEndpoint=([^;]+)').Groups[1].Value).Host
    $live = ([uri][regex]::Match($connection, 'LiveEndpoint=([^;]+)').Groups[1].Value).Host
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
$policyId = "$accountId/raiPolicies/$agent-egress"
$armToken = Invoke-Az account get-access-token --resource https://management.azure.com --query accessToken -o tsv
Invoke-RestMethod -Method Put -Uri "https://management.azure.com$($policyId)?api-version=2025-10-01-preview" `
    -Headers @{ Authorization = "Bearer $armToken" } -ContentType 'application/json' `
    -Body ($policy | ConvertTo-Json -Depth 10) | Out-Null

# ---------- 5.4 Register the agent ----------
Step "Registering agent '$agent'"
$settings = @{ PYTHONNOUSERSITE = '1'; TPRM_DYNAMIC_EXECUTION = '1' }
foreach ($name in 'TPRM_AGENT_NAME', 'TPRM_MODEL', 'TPRM_CLAUDE_EFFORT', 'TPRM_MCP_URL', 'TPRM_MCP_AUTH',
                  'TPRM_MCP_SCOPE', 'TPRM_SEARCH_ENDPOINT', 'TPRM_SEARCH_INDEX', 'TPRM_REPORT_HOST') {
    if ($s[$name]) { $settings[$name] = $s[$name] }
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
$token = Invoke-Az account get-access-token --resource https://ai.azure.com --query accessToken -o tsv
$headers = @{ Authorization = "Bearer $token"; 'Foundry-Features' = 'EgressCredentialRules=V1Preview' }
$agentUri = "$projectEndpoint/agents/$agent"

$exists = $true
try { Invoke-RestMethod -Uri "$($agentUri)?api-version=v1" -Headers $headers | Out-Null }
catch {
    if ([int]$_.Exception.Response.StatusCode -ne 404) { throw }
    $exists = $false
}
if ($exists) {
    $uri = "$agentUri/versions?api-version=v1"
    $body = @{ definition = $definition }
} else {
    $uri = "$projectEndpoint/agents?api-version=v1"
    $body = @{ name = $agent; definition = $definition }
}
Invoke-RestMethod -Method Post -Uri $uri -Headers $headers -ContentType 'application/json' `
    -Body ($body | ConvertTo-Json -Depth 10) | Out-Null

$latest = (Invoke-RestMethod -Uri "$($agentUri)?api-version=v1" -Headers $headers).versions.latest.version
Write-Host "Waiting for version $latest to start..."
foreach ($attempt in 1..120) {
    $result = Invoke-RestMethod -Uri "$agentUri/versions/$($latest)?api-version=v1" -Headers $headers
    if ($result.status -in 'active', 'failed') { break }
    Start-Sleep -Seconds 10
}
if ($result.status -ne 'active') {
    throw "Version $latest is '$($result.status)': $($result.error | ConvertTo-Json -Compress)"
}
$masked = @($result.definition.egress_policy.credential_rules | Where-Object mode -eq 'mask').name | Sort-Object
if (($masked -join ',') -ne 'claude-model,policy-search') {
    throw "Version $latest is missing credential masking. Do not use it."
}

# ---------- 5.5 Roles for the agent's identity ----------
Step 'Agent roles'
$agentPrincipal = $result.instance_identity.principal_id
Grant $agentPrincipal $foundryUser $accountId
Grant $agentPrincipal 'Search Index Data Reader' "$searchId/indexes/$($s.TPRM_SEARCH_INDEX)"
if ($s.TPRM_APPINSIGHTS_RESOURCE_ID) {
    Grant $agentPrincipal 'Monitoring Metrics Publisher' $s.TPRM_APPINSIGHTS_RESOURCE_ID
}

Write-Host "`nDone. '$agent' version $latest is active with credential masking." -ForegroundColor Green
Write-Host 'Wait a few minutes for the roles to apply, then test in the Foundry Playground (README step 5.6).'

$routing = (Invoke-RestMethod -Uri "$($agentUri)?api-version=v1" -Headers $headers).agent_endpoint
$pinned = @($routing.version_selector.version_selection_rules.agent_version |
    Where-Object { $_ -and $_ -notin "$latest", '@latest' })
if ($pinned) { Write-Warning "Traffic is still pinned to version $($pinned -join ', '). Switch it in the Foundry portal." }
