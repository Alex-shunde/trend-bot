# Consumer Demand Search — V3.1

## Scope
V3.1 hardens the one-off keyword search and its result contract. It does not change the existing weekly trend workflow and does not add a scheduled consumer search.

## Task contract
A workbench request supplies `keyword`, `category`, `platform`, and `period`. The workflow writes:

- `output/consumer/tasks/<run_id>.json`: immutable per-run result.
- `output/consumer/latest_task.json`: pointer to the most recently completed task.
- `output/workbench/latest_consumer_keywords.json`: keyword signals for that same task only.

The result contains `schema_version`, `task_id`, exact input values, `generated_at`, `items`, per-platform `sources`, `keyword_signals`, and `quality_summary`. The workbench must validate task ID and every input before importing. A zero-result task is a valid completed task and must replace the current-task view with zero rows; historical evidence is retained separately.

## Discovery method and limitations
The collector currently queries Bing RSS public index pages with `site:` restrictions. It does not call native Reddit, Facebook, TikTok, or YouTube search APIs. It does not log into social platforms, bypass access controls, scrape private content, or harvest comments. A platform-domain match proves only that the result URL belongs to that domain; it does not prove author identity, genuine use, purchase history, or sentiment.

Results are deduplicated globally by canonical URL. Lookalike domains are rejected. Relevance matching uses phrase match or whole-token matching. Publication dates outside the requested period are rejected when parseable; missing/unparseable dates are retained with `publication_date_unverified` because the search-engine `after:` filter is not independent verification. No retailer/manufacturer pages are substituted when social-platform results are unavailable.

## Keyword signals
Phrase counts are based on distinct evidence IDs, not repeated occurrences within a single title/snippet. `signal_strength` values:

- `single_evidence`: one independent record.
- `repeated_evidence`: at least two independent records.
- `cross_platform_evidence`: at least two independent records from at least two platforms.

These labels are discovery prioritization only, not proof of demand.

## Workbench behavior
- The current task view is isolated from the historical evidence archive.
- A new task replaces the current-task ID set, including when it returns zero records.
- The history archive is not deleted by a new task.
- The workbench matches the run created after dispatch, then validates `task_id`, `keyword`, `category`, `platform`, and `period_days` before importing.
- Analysis is category-aware, deduplicates evidence URLs, and carries source-quality flags into the model prompt.

## Tests
`tests/test_consumer_search.py` covers platform host validation, URL canonicalization, whole-token relevance, unique-evidence keyword counts, date filtering, and zero-result output behavior. `consumer-demand-ci.yml` runs these checks on relevant pushes and pull requests.

## Permissions
The workflow requires `contents: write` to commit result files. The workbench's GitHub token needs Actions write to dispatch the workflow and Actions/Contents read to read the run and result. Keep the token in the local workbench settings; never commit it to this repository.
