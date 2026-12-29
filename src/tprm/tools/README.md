# Tool catalog

Each request gets only the tools for its route. These are in-process tools; the host binds the vendor, endpoints and credentials, so the model cannot change them.

| Route | Tool | File | What it does |
|---|---|---|---|
| Intake | `submit_intake` | `intake.py` | Records the intent, vendor and evidence source, checked against the analyst's own words. |
| Vendor record question | the gateway's six read-only tools | `vendor_lookup.py` | Uses the gateway's own descriptions and schemas; only names in `READ_ONLY` are exposed. |
| Assessment | `load_assessment_skill` | `assessment_sources.py` | Returns `skills\assessment.skill.md`. Must be called first. |
| Assessment | `get_vendor_facts` | `assessment_sources.py` | Reads the vendor profile, incidents, breaches, prior assessments and spend. |
| Assessment | `get_assessment_policy` | `assessment_sources.py` | Reads the approved policy library. |
| Assessment | `read_file`, `write_file`, `edit_file` | `sandbox.py` | Works on the assessment program and its inputs and outputs. |
| Assessment | `inspect_figure` | `sandbox.py` | Shows one generated chart for visual checking. |
| Assessment | `finish` | `sandbox.py` | Runs host checks and accepts the result. |
| Demo | `session_marker` | `session_marker.py` | Proves session file isolation. |

Assessment may also run exactly `python program.py` in the sandbox; `sandbox.py` enforces that.

Add a tool here, not in a workflow. Clients for external services belong in `..\connectors`.
The vendor gateway is called in the mode set by `TPRM_MCP_AUTH` (currently anonymous; Entra supported).
