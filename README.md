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

## Run the demo

Use the signed-in Azure CLI and the Python 3.13 environment. From the repository root in PowerShell:

```powershell
python -m venv src\tprm\.venv
$python = '.\src\tprm\.venv\Scripts\python.exe'
& $python -m pip install -r src\tprm\requirements-dev.txt
$env:PYTHONPATH = 'src\tprm'
& $python -m unittest discover -s tests
& $python scripts\demo.py --endpoint '<Foundry project endpoint>' sandbox-test
& $python scripts\demo.py --endpoint '<Foundry project endpoint>' assess 'V1007' '.\questionnaire.xlsx' --report '.\report-northwind.html'
```

In the hosted agent, ask for a vendor assessment in your own words and paste the completed questionnaire in the same message. No command or fixed questionnaire layout is required. If the questionnaire itself identifies the vendor, you can paste it alone. To use a file instead, upload it under **Files** in the session and mention the filename and vendor in your message. Direct chat attachments are not supported. Use VS Code **F5** for local Agent Inspector after setting the local environment variables in the [runbook](docs/deployment.md); the local directory is not a Foundry isolation boundary, and the dynamic execution path intentionally refuses local execution. For the demo marker, use `sandbox write blue heron 42` then `sandbox read`.

Set `TPRM_REPORT_HOST` to the approved Azure Container Apps viewer base URL to publish reports and return a clickable link. **Anyone with the link can view the entire report**, and links can expire on viewer restart or eviction. Leave the setting empty to keep reports in the session only. If publishing fails, the session copy remains available.

The vendor MCP gateway is built for anonymous access, so set `TPRM_MCP_AUTH=anonymous` locally and in hosted deployments; `entra` with a scope is still supported and is the default when unset. Anyone who can reach an anonymous gateway can read its data, so use it with demo data only.

See the [functional specification](docs/functional-spec.md), [acceptance cases](docs/acceptance.md), and [engineering log](docs/engineering-log.md).

The policy index contains searchable text chunks from a pinned upstream revision, not embeddings. To create the dedicated index on another Entra-enabled Search service, set `TPRM_SEARCH_ENDPOINT` and run `scripts\index_policies.py` with the project environment and `PYTHONPATH` above. The script refuses to overwrite an existing index and verifies every uploaded chunk.

## License

Original code and documentation in this repository are licensed under the [MIT License](LICENSE). This does not relicense third-party material, including policies retrieved from the upstream vendor-risk repository.
