# Consumer Needs & Trend Radar — Simplified V3.2

## Product behavior
The user enters any keyword or phrase. No category is required, inferred, or used to gate the search. The workflow accepts a platform selector (all or one supported platform) and a time window (7, 30, or 90 days).

## Supported discovery domains
- Reddit
- Facebook
- TikTok
- Instagram
- Pinterest
- YouTube

These are Bing RSS public-index discovery queries restricted to platform domains, not native platform trending feeds or native APIs. A platform label means the URL host was validated; it does not imply complete platform coverage or proof of popularity. The collector does not log in, bypass access controls, or scrape private content/comments.

## Output contract
- output/consumer/tasks/<run_id>.json: immutable result for one run.
- output/consumer/latest_task.json: latest completed task.
- output/workbench/latest_consumer_keywords.json: phrase signals from that same task.

Schema 3.2 has no category field. It contains the original keyword, selected platform, period, evidence items, per-platform collection status, phrase signals, quality flags, and limitations. Empty results are valid results and must replace the current task view; historical task files remain untouched.

## Evidence quality
Bing redirect links are unwrapped before platform-host validation. URLs are canonicalized and deduplicated. Relevance uses exact phrase or whole-token matching. Parseable dates outside the requested window are rejected; missing dates are flagged as unverified. Results are public index snippets, not verified consumer experiences, purchase histories, comments, or native trend metrics. Do not label a phrase as rising solely because it occurs more than once. Rising-trend claims require comparable time-series evidence; otherwise report it as a recurring discovery signal.

## Product scope
This radar is intentionally limited to keyword discovery and AI analysis of trends, styles, consumer needs, scenarios, seasonality, and cross-platform recurrence. No product-opportunity library, project linking, category intake form, or automatic project creation is part of this workflow.

## CI
tests/test_consumer_search.py checks platform host validation, Bing redirect unwrapping, URL normalization, relevance, evidence deduplication, time filtering, category-free output, and empty-result behavior.

## Permissions
The workflow requires contents: write to commit result files. The workbench token needs Actions write to dispatch and Actions/Contents read to retrieve run metadata and result files. Keep the token local; never commit it.