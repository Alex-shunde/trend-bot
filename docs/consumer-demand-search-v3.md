# Consumer Demand Search — V3

## Purpose
Run a one-off search when the Workbench submits a keyword. This workflow is separate from the weekly trend collection workflow.

## Workflow
- Trigger: `workflow_dispatch`
- Inputs: `keyword`, `platform` (all/reddit/facebook/tiktok/youtube), `period` (7/30/90 days)
- Script: `search_consumer_task.py`
- Per-run result: `output/consumer/tasks/<run_id>.json`
- Latest result pointer: `output/consumer/latest_task.json`

## Search method and limitations
The first version queries Bing RSS for publicly indexed pages using `site:` restrictions. It returns only search-result titles, snippets, dates when indexed, and original URLs. It does not log into social platforms, bypass access controls, scrape private content, or harvest comments.

Search engine indexing is incomplete and may be stale. A result is a discovery lead, not proof of demand or a complete platform search. Open the original page and verify the context before analysis.

Personal-interest use does not automatically override platform terms or API policies. Future direct platform integrations must be reviewed individually and use permitted access methods.

## Permissions
The workflow declares `contents: write` so it can commit result JSON. The token used by the Workbench to dispatch the workflow needs repository Actions write permission. Reading results through the GitHub Contents API also requires repository Contents read permission.
