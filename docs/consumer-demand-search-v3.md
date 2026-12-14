# Consumer Demand Search — V3

## Purpose
Run a one-off search when the Workbench submits a keyword. This workflow is separate from the weekly trend collection workflow.

## Workflow
- Trigger: `workflow_dispatch`
- Inputs: `keyword`, `platform` (all/reddit/facebook/tiktok/youtube), `period` (7/30/90 days)
- Script: `search_consumer_task.py`
- Per-run result: `output/consumer/tasks/<run_id>.json`
- Latest result pointer: `output/consumer/latest_task.json`

## Search method and quality controls
The script queries Bing RSS for publicly indexed pages using `site:` restrictions. It then applies additional checks before accepting a result:

- Verify that the result URL host belongs to the requested platform (including valid subdomains).
- Filter results that do not sufficiently match the submitted keyword.
- Deduplicate canonical URLs globally across platforms.
- Exclude results with a parseable publication date outside the selected period.
- Record source domain, platform verification, evidence type, quality flags, candidate counts, and rejection counts.

The workflow returns only search-result titles, snippets, indexed dates when available, and original URLs. It does not log into social platforms, bypass access controls, scrape private content, or harvest comments.

## Interpreting the evidence
A verified platform domain means only that the URL belongs to that platform. It does not prove the author's identity, purchase history, authenticity of an experience, or that a snippet contains a genuine user complaint. Treat records as discovery leads, not validated customer evidence. Open the original page and verify context before using it in JTBD, pain-point frequency, or product-opportunity analysis.

Search engine indexing is incomplete and may be stale. Results may be fewer than ten per platform, including zero. Missing publication dates cannot be independently checked against the selected period. Do not fill gaps with retailer, manufacturer, or home-improvement pages and label them as social-platform content.

Personal-interest use does not automatically override platform terms or API policies. Future direct platform integrations must be reviewed individually and use permitted access methods.

## Permissions
The workflow declares `contents: write` so it can commit result JSON. The token used by the Workbench to dispatch the workflow needs repository Actions write permission. Reading results through the GitHub Contents API also requires repository Contents read permission.
