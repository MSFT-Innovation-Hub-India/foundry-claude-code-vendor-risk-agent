# Deployment and verification

The agent deploys as a container image with `azd`. Follow [README step 5](../README.md#5-deploy-to-foundry); see the [settings table](../README.md#settings) for value formats. Use the existing Foundry project and model deployments. This page covers what to check around a release.

Use an isolated, pinned candidate to measure the latency and quality trade-off before changing `TPRM_CLAUDE_EFFORT`.

## Access and network

Use the hosted agent's own Entra identity. Claude Code calls the account-level Anthropic endpoint, so a project-level grant alone is not sufficient. The verified deployment uses `Foundry User` on the model account only. For assessments, grant the hosted identity `Search Index Data Reader` at the policy index scope. The MCP backend's separate managed identity should only read authorized SQL views. The `azd provision` allow-list limits outbound traffic to the configured model, policy, MCP, report and telemetry endpoints. Use a least-privilege invoker role that does not authorize cross-user session administration.

## Telemetry

See [telemetry.md](telemetry.md) for what is traced and how to read it.

For Application Insights, grant `Monitoring Metrics Publisher` on the connected Application Insights resource to the deployed agent version's `instance_identity.principal_id`, not the caller or the Foundry account identity. Resolve the ingestion and Live Metrics hosts from that resource's connection string without logging the string. The enforced egress policy in `infra\main.bicep` allows `/v2.1/track` on the ingestion host and `/QuickPulseService.svc/*` on the Live Metrics host. Preserve default-deny egress. Missing publishing permission or blocked telemetry paths cause exporter `Forbidden` errors; do not hide those errors or enable key-based authentication to work around them. Verify fresh-session logs and ingestion under `cloud_RoleName == "tprm-claude"` after changes.

Claude Code runs in a subprocess, so the host emits its own child spans from SDK events. There is one `chat` span per model call, with its token counts taken from the response stream; if the per-call counts are incomplete or do not add up to the SDK's turn total, only the last span carries the turn total. `tprm.claude.api_duration_ms`, on that last span, is the SDK's aggregate API time for the turn. `execute_tool` spans show each reviewed tool call from dispatch to result, including Bash calls and reruns. `get_vendor_facts` is one SDK tool even though the connector makes several reads.

By default, traces exclude prompts, tool arguments and results, questionnaire data, and generated code. Setting `TPRM_TRACE_CONTENT=1` (dev and staging, synthetic data only) adds `gen_ai.system_instructions`, the new input and the output of each model call, tool arguments and results, and a nested `invoke_agent` span with the request and reply. Each text value is limited to 32,000 characters and each attribute to 200,000; inline base64 data and token-like strings are redacted. The setting controls only this container's spans, not spans Foundry emits itself.

Completed Responses include the sum of SDK-reported token counts across intake and assessment or lookup. Input includes cache reads and writes, with both reported separately; Claude does not provide a separate reasoning-token count here. When any SDK turn lacks totals, omit response usage rather than report a partial total. To verify a release, run one fresh assessment on the pinned candidate and confirm that the completed response has usage and that its Foundry **Traces** entry displays token counts and `execute_tool` children. Historical traces will not be backfilled.

## Data exposure

**Gateway access:** The current gateway is anonymous and deployments set `TPRM_MCP_AUTH=anonymous`. Anyone who can reach it can read its data, so keep it to demo data and read-only tools. For an Entra gateway, set `entra` and the scope, and verify unauthenticated requests are rejected; sending a token does not establish that the gateway validates it.

**Report exposure:** Setting `TPRM_REPORT_HOST` publishes the entire report to the viewer without authentication. Anyone with the link can read it; the viewer's memory-only links can disappear after a restart or eviction. Do not enable this for sensitive reports unless that exposure is acceptable. The authenticated Foundry session copy remains available, including if publication fails.

## Releasing safely

`azd provision` applies the registry and egress policy; `azd deploy` builds the image and registers a version that references the policy. Tokens are not masked, so protection rests on the nested sandbox and the outbound allow-list. For a production release, also verify the active version's image, model and linked enforced policy through the Foundry and Azure APIs before invoking it. Updating the policy affects every version that references it.

Run `python scripts\demo.py --endpoint <project-endpoint> --agent tprm-claude sandbox-test` (session write, read, isolation and stop/resume) and the [acceptance cases](acceptance.md) before calling assessment ready. Run [HOST-06](acceptance.md) using explicitly pinned sessions. Before creating a new production version, use the [endpoint update API](https://learn.microsoft.com/en-us/azure/foundry/reference/rest/agents-patch-agent-object) to pin all traffic to the known good version instead of `@latest`. Verify the pin, test the new version in a separate session, and only then change the traffic selector. Keep the prior version available for rollback.

Use the streaming Responses protocol for generated-code assessments, as `scripts\demo.py` does. A non-streaming request can reach the Foundry proxy timeout before the assessment finishes; increasing the client's timeout does not extend the proxy's limit.

The Foundry Playground can also stop a streaming request before the assessment finishes; this was seen once, on an early version, at about 120 seconds. A blank reply after that cutoff is not an intake rejection; retry the demo through the direct streaming client above. Application Insights exporter `Forbidden` messages are separate from the assessment request.

## Local debugging

[README step 4](../README.md#4-run-locally) covers F5. It uses the Azure CLI identity and `.local-session`; never use production questionnaires in that local directory.
