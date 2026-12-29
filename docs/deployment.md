# Deployment and verification

Use the existing Foundry project and model deployments. `azure.yaml` describes a Python 3.13 code-deployment path that serves intake and the sandbox marker demo only; it refuses assessments. Assessments require the [protected container path](#generated-code-deployment). Do not run `azd provision` to redeploy either path to this existing project.

| Environment setting | Value |
|---|---|
| `AZURE_AI_PROJECT_ID`, `AZURE_AI_PROJECT_ENDPOINT`, `AZURE_TENANT_ID` | Resolve from the selected Foundry project. Keep environment values in ignored `.azure` state. |
| `TPRM_MODEL` | An existing exact deployment: `claude-sonnet-5` (default) or `claude-opus-5-5`. Publish a new version to switch. |
| `TPRM_CLAUDE_EFFORT` | Optional Claude reasoning effort (`low`, `medium`, `high`, `xhigh`, or `max`). Unset preserves the SDK default; use an isolated, pinned candidate to measure the latency/quality trade-off before promotion. |
| `TPRM_AGENT_NAME` | Set to the deployed agent name when it differs from `tprm-claude`, so authenticated download links point to the correct agent. |
| `TPRM_SEARCH_ENDPOINT`, `TPRM_SEARCH_INDEX` | Azure AI Search HTTPS endpoint and the dedicated pinned policy index name. Grant the hosted identity Search Index Data Reader at index scope. |
| `TPRM_MCP_URL`, `TPRM_MCP_AUTH`, `TPRM_MCP_SCOPE` | HTTPS endpoint and auth mode: `anonymous` (the current gateway; no scope) or `entra` with its audience scope (default when unset). |
| `TPRM_REPORT_HOST` | Optional approved Azure Container Apps viewer HTTPS base URL. Empty disables publication. |

Use the hosted agent's own Entra identity. Claude Code calls the account-level Anthropic endpoint, so a project-level grant alone is not sufficient. The verified deployment uses `Foundry User` on the model account only. Grant separate read access to the policy index. The MCP backend's separate managed identity should only read authorized SQL views. Restrict service egress to the configured model, policy, identity, and MCP endpoints. Use a least-privilege invoker role that does not authorize cross-user session administration.

For Application Insights, grant `Monitoring Metrics Publisher` on the connected Application Insights resource to the deployed agent version's `instance_identity.principal_id`, not the caller or the Foundry account identity. Resolve the ingestion and Live Metrics hosts from that resource's connection string without logging the string. The enforced egress policy must allow `/v2.1/track` on the ingestion host and `/QuickPulseService.svc/ping` and `/QuickPulseService.svc/post` on the Live Metrics host. Preserve default-deny egress and credential masking. Missing publishing permission or blocked telemetry paths cause exporter `Forbidden` errors; do not hide those errors or enable key-based authentication to work around them. Verify fresh-session logs and ingestion under `cloud_RoleName == "tprm-claude"` after changes.

Claude Code runs in a subprocess, so the host emits its own child spans from SDK events. Each `chat` span covers an entire SDK turn, including tool time; `tprm.claude.api_duration_ms` is the SDK's aggregate API time. `execute_tool` spans show each reviewed tool call from dispatch to result, including Bash calls and reruns. `get_vendor_facts` is one SDK tool even though the connector makes several reads. Trace metadata excludes prompts, tool arguments and results, questionnaire data, and generated code. Do not enable message-content capture to fill the waterfall.

Completed Responses include the sum of SDK-reported token counts across intake and assessment or lookup. Input includes cache reads and writes, with both reported separately; Claude does not provide a separate reasoning-token count here. When any SDK turn lacks totals, omit response usage rather than report a partial total. To verify a release, run one fresh assessment on the pinned candidate and confirm that the completed response has usage and that its Foundry **Traces** entry displays token counts and `execute_tool` children. Historical traces will not be backfilled.

**Gateway access:** The current gateway is anonymous and deployments set `TPRM_MCP_AUTH=anonymous`. Anyone who can reach it can read its data, so keep it to demo data and read-only tools. For an Entra gateway, set `entra` and the scope, and verify unauthenticated requests are rejected; sending a token does not establish that the gateway validates it.

**Report exposure:** Setting `TPRM_REPORT_HOST` publishes the entire report to the viewer without authentication. Anyone with the link can read it; the viewer's memory-only links can disappear after a restart or eviction. Do not enable this for sensitive reports unless that exposure is acceptable. The authenticated Foundry session copy remains available, including if publication fails.

For hosted deployment, set `TPRM_MCP_AUTH` to match the gateway in the selected azd environment. With the project's existing ID, endpoint and tenant resolved into the azd environment, stage the settings above using `azd env set`. Preview, deploy only the new agent service, and verify its version:

```powershell
$env:AZURE_DEV_USER_AGENT = 'microsoft_foundry_skill'
azd deploy tprm-claude --preview --no-prompt
azd deploy tprm-claude --no-prompt
azd ai agent show --output json
```

If the directory is already adopted but has no azd environment, run `azd env new <name> --no-prompt` then populate the settings. Do not persist `AZURE_DEV_USER_AGENT` in configuration. Execute the README's `sandbox-test` and the [acceptance cases](acceptance.md) before calling assessment ready. For local F5 debugging, set `AZURE_AI_PROJECT_ENDPOINT` and the `TPRM_*` settings in the environment from which VS Code was launched. F5 uses the Azure CLI identity and `.local-session`; never use production questionnaires in that local directory.

## Generated-code deployment

The code-deploy steps above do not enable generated-code execution. For an isolated candidate, build `src\tprm\Dockerfile` in the approved registry and pin its digest. Register the candidate version with `TPRM_DYNAMIC_EXECUTION=1`, a deny-by-default egress policy, and model and Search credential masking in the same API operation. The installed agent CLI extension has omitted masking rules on deployment; verify the active version's digest, model, credential rules, and linked enforced policy through the Foundry and Azure APIs before invoking it.

Run [HOST-06](acceptance.md) using explicitly pinned sessions. Before creating a new production version, use the [endpoint update API](https://learn.microsoft.com/en-us/azure/foundry/reference/rest/agents-patch-agent-object) to pin all traffic to the known good version instead of `@latest`. Verify the pin, test the protected new version in a separate session, and only then change the traffic selector. Keep the prior version available for rollback.

Use the streaming Responses protocol for generated-code assessments, as `scripts\demo.py` does. A non-streaming request can reach the Foundry proxy timeout before the assessment finishes; increasing the client's timeout does not extend the proxy's limit.

The Foundry Playground can also stop a streaming request before the assessment finishes. In one v8 Playground run, the questionnaire reached Claude, but the request closed after about 120 seconds without a stored response or report. A blank reply after that cutoff is not an intake rejection; retry the demo through the direct streaming client above. Application Insights exporter `Forbidden` messages are separate from the assessment request.
