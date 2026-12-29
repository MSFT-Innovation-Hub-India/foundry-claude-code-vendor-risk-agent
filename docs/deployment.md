# Deployment and verification

The agent deploys as a protected container image. Follow [README step 5](../README.md#5-deploy-to-foundry) (`scripts\deploy.ps1`); see the [settings table](../README.md#settings) for value formats. Use the existing Foundry project and model deployments. This page covers what to check around a release.

Use an isolated, pinned candidate to measure the latency and quality trade-off before changing `TPRM_CLAUDE_EFFORT`.

## Access and network

Use the hosted agent's own Entra identity. Claude Code calls the account-level Anthropic endpoint, so a project-level grant alone is not sufficient. The verified deployment uses `Foundry User` on the model account only. For assessments, grant the hosted identity `Search Index Data Reader` at the policy index scope. The MCP backend's separate managed identity should only read authorized SQL views. Restrict service egress to the configured model, policy, identity, and MCP endpoints. Use a least-privilege invoker role that does not authorize cross-user session administration.

## Telemetry

For Application Insights, grant `Monitoring Metrics Publisher` on the connected Application Insights resource to the deployed agent version's `instance_identity.principal_id`, not the caller or the Foundry account identity. Resolve the ingestion and Live Metrics hosts from that resource's connection string without logging the string. The enforced egress policy must allow `/v2.1/track` on the ingestion host and `/QuickPulseService.svc/ping` and `/QuickPulseService.svc/post` on the Live Metrics host. Preserve default-deny egress and credential masking. Missing publishing permission or blocked telemetry paths cause exporter `Forbidden` errors; do not hide those errors or enable key-based authentication to work around them. Verify fresh-session logs and ingestion under `cloud_RoleName == "tprm-claude"` after changes.

Claude Code runs in a subprocess, so the host emits its own child spans from SDK events. Each `chat` span covers an entire SDK turn, including tool time; `tprm.claude.api_duration_ms` is the SDK's aggregate API time. `execute_tool` spans show each reviewed tool call from dispatch to result, including Bash calls and reruns. `get_vendor_facts` is one SDK tool even though the connector makes several reads. Trace metadata excludes prompts, tool arguments and results, questionnaire data, and generated code. Do not enable message-content capture to fill the waterfall.

Completed Responses include the sum of SDK-reported token counts across intake and assessment or lookup. Input includes cache reads and writes, with both reported separately; Claude does not provide a separate reasoning-token count here. When any SDK turn lacks totals, omit response usage rather than report a partial total. To verify a release, run one fresh assessment on the pinned candidate and confirm that the completed response has usage and that its Foundry **Traces** entry displays token counts and `execute_tool` children. Historical traces will not be backfilled.

## Data exposure

**Gateway access:** The current gateway is anonymous and deployments set `TPRM_MCP_AUTH=anonymous`. Anyone who can reach it can read its data, so keep it to demo data and read-only tools. For an Entra gateway, set `entra` and the scope, and verify unauthenticated requests are rejected; sending a token does not establish that the gateway validates it.

**Report exposure:** Setting `TPRM_REPORT_HOST` publishes the entire report to the viewer without authentication. Anyone with the link can read it; the viewer's memory-only links can disappear after a restart or eviction. Do not enable this for sensitive reports unless that exposure is acceptable. The authenticated Foundry session copy remains available, including if publication fails.

## Releasing safely

`scripts\deploy.ps1` pins the image by digest, registers the egress policy and credential masking with the version, and stops if masking is missing. For a production release, also verify the active version's digest, model and linked enforced policy through the Foundry and Azure APIs before invoking it.

Run `python scripts\demo.py --endpoint <project-endpoint> --agent tprm-claude sandbox-test` (session write, read, isolation and stop/resume) and the [acceptance cases](acceptance.md) before calling assessment ready. Run [HOST-06](acceptance.md) using explicitly pinned sessions. Before creating a new production version, use the [endpoint update API](https://learn.microsoft.com/en-us/azure/foundry/reference/rest/agents-patch-agent-object) to pin all traffic to the known good version instead of `@latest`. Verify the pin, test the protected new version in a separate session, and only then change the traffic selector. Keep the prior version available for rollback.

Use the streaming Responses protocol for generated-code assessments, as `scripts\demo.py` does. A non-streaming request can reach the Foundry proxy timeout before the assessment finishes; increasing the client's timeout does not extend the proxy's limit.

The Foundry Playground can also stop a streaming request before the assessment finishes. In one v8 Playground run, the questionnaire reached Claude, but the request closed after about 120 seconds without a stored response or report. A blank reply after that cutoff is not an intake rejection; retry the demo through the direct streaming client above. Application Insights exporter `Forbidden` messages are separate from the assessment request.

## Local debugging

[README step 4](../README.md#4-run-locally) covers F5. It uses the Azure CLI identity and `.local-session`; never use production questionnaires in that local directory.
