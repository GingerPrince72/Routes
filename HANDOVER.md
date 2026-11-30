# Routes repository handover

Audit date: 2026-11-30. Scope: initial offline repository audit; no application functionality was changed and no Google API requests were made. Findings describe the checked-out source, not a verified live deployment.

## Current status and entry points

- The application code audited was commit `6f5225e` ("Fix live new-stop search and keep results contained"). At the documentation review on 2026-11-30, GitHub `main` was at `a508a47`, two documentation-only commits ahead of the local checkout; no application files differed across those commits. The live deployment has not been verified.
- The root `app.py` is a legacy Streamlit application. `.devcontainer/devcontainer.json` automatically starts this root file, not the later planner. `gui.py` and `Optimizer.py` are separate older prototypes.
- The more complete Routes 9.5 planner and its tests are tracked in `v3_staging/revision9_5_trial/routes_upgrade/`. Its README documents a separate Streamlit command and the `GOOGLE_MAPS_API_KEY`, `ROUTES_DB_PATH` and `ROUTES_REQUEST_JOURNAL_PATH` environment variables. The key must remain secret. Do not assume this staging copy is what the live server currently runs: verify its deployed path, commit and configuration before making or deploying changes.
- The 9.5 code supports an outlet database, opening windows, round-trip optimisation, Maps export, traffic comparisons and a request journal intended to limit duplicate and excessive calculation requests. No live Google, browser, real-route or deployment verification was performed in this audit.
- The original local checkout contains untracked user files and archives, and `.agents/skills/developing-with-streamlit` was already shown as deleted. Preserve these existing changes. Root `AGENTS.md` exists on GitHub and contains TXP-specific guidance; it requires this handover to be updated and synchronised to GitHub after substantial development sessions.

## Validation performed

- Python 3.13 has Streamlit, OR-Tools and requests installed. With the user's approval, pytest 9.2.0 was installed into a temporary virtual environment using the existing application packages; no application requirements were changed.
- The complete tracked 9.5 suite passed: **66 pytest cases passed**, with three OR-Tools SWIG deprecation warnings, in 5.36 seconds. The suite contains 58 named test functions across 13 files; parametrization produces additional cases. No tracked tests were found for the legacy root app.
- The full run used `pytest.main(['-q', '-p', 'no:cacheprovider', '--basetemp', <temporary test directory>, 'tests'])` from the 9.5 directory with plugin autoload disabled. The harness removed `GOOGLE_MAPS_API_KEY` and proxy settings, blocked HTTP requests and external DNS and socket connections, and allowed loopback only for the local asyncio event loop. Database, journal and pytest files used temporary paths. No Google requests were made. An initial run blocked asyncio loopback too, causing one harness-induced failure; the corrected full run passed.
- The temporary test environment is not a permanent development setup. Future test runs should use an approved test environment and retain equivalent network and data isolation.

## Confirmed issues in the tracked 9.5 source

1. **Opening hours can be incorrectly saved as closed.** `google_maps.py:62-80` initially marks every day `CLOSED` and skips overnight periods and periods without a close time. An overnight-only period or open-only period can therefore become seven closed days. The search result can be saved (`app.py:128-134`, `app.py:350-357`), and `route_optimizer.py:29-45` treats explicit `CLOSED` as infeasible. Preserve unsupported hours as unverified until correctly handled; cover overnight and 24-hour data with offline tests.
2. **Editing an outlet clears legacy opening-time columns.** `app.py:267-269` omits `open_time` and `close_time`, while `database.py:23-30` updates every listed field from `data.get`, setting omitted values to NULL. The current optimizer uses `weekly_hours`; assess whether the legacy values are needed for migration or other consumers before deciding the fix.
3. **Search threshold differs from the requested four characters.** Local outlet matching starts at three (`app.py:309`), and the explicit Google search button accepts a nonempty query (`app.py:329-331`). The GitHub `AGENTS.md` currently specifies three trimmed characters; a prior request specified four. Confirm the desired threshold separately for local and paid searches, including numeric addresses, before changing behavior.
4. **Date default depends on server timezone.** `app.py:411` uses server-local `date.today()`, while departure validation uses Malta time (`app.py:574-578`). A UTC server can default to the previous date around midnight in Malta.
5. **Concurrent sessions can lose route changes.** Ordinary active-route additions read and write a shared setting in separate transactions (`app.py:108-120`). Two sessions modifying it simultaneously can overwrite each other. This risk depends on concurrent use; Google-result insertion has a separate transaction path.

## Legacy root application issues

- `app.py:68-69,93` can save the last listed location's closing time instead of the value just entered, because `close_t` is already bound by the display loop.
- `app.py:99-110` labels the result an optimized route but builds a navigation link in database order, without optimizing, enforcing hours, or explicitly setting the depot, origin and return. It omits the first database row from the waypoints. `gui.py:38-54` is also a prototype using synthetic travel times and fixed windows.
- `app.py:116-122` immediately drops the locations table when reset is clicked, with no confirmation. Do not exercise this control during an audit.

These are findings in the tracked legacy source, not proof that the live app has these bugs. Determine the intended entry point before investing in fixes to the old code.

## Performance and operating risks

- For up to seven outlets, `route_optimizer.py:52-59` ranks every feasible permutation. `app.py:600-608` then asks `route_analysis.py:140-160` to rank the same orders again for the snapshot report. Seven outlets mean up to 5,040 permutations per pass. A synthetic local offline example took about 0.32 seconds for optimisation and another 0.30 seconds for the report; this is illustrative, not a production benchmark. Reusing the ranking could reduce duplicate CPU work without changing route selection or Google request counts. Profile realistic cases first; comparison of traffic candidates can add further enumeration for smaller routes (`traffic_candidates.py:32-48`).
- `database.py:4` defaults to relative `routes.db`, so the launch working directory determines the database. `calculation_journal.py:35-46` uses a separate user-home default. Configure and back up both persistent paths together; replacing the journal with an empty one loses its previous request history. The Settings CSV export (`app.py:834-839`) covers outlet fields, not the complete settings, saved route/depot state or request journal.
- Two root SQLite databases are tracked in Git. Assess whether their data belongs in version control and how to protect the live database before taking any action. The staging `.gitignore` does not retroactively untrack root files.
- The development container disables Streamlit CORS and XSRF protections (`.devcontainer/devcontainer.json:22`); the 9.5 README's example listens on `0.0.0.0`. The repository does not establish hosting authentication or exposure. Review the actual deployment and access controls before any remotely exposed launch. The devcontainer also specifies automatic package installation and system upgrade commands; this audit did not execute them.

## Recommended development priorities

1. Identify the actual deployed entry point, commit, database and journal paths; establish a tested backup and restore procedure before changing live data. Avoid exposing credentials during checks.
2. In the intended planner, fix the opening-hours parsing and data-preservation defects, with focused offline regression tests for overnight/24-hour schedules and editing legacy outlets. Review any already imported hours before correcting data.
3. Make the offline pytest setup reproducible for future development; add meaningful coverage for the legacy root app if it is still intended for use. Separate automated tests from any explicitly approved, potentially billable live Google validation.
4. Confirm the desired search behavior, then address the four-character threshold and outstanding search/edit-flow requirements. Google Places alone cannot guarantee an exhaustive list of matching towns.
5. Review authentication/exposure and make date handling and concurrent route updates reliable for the actual hosting model.
6. Profile real-sized offline workloads, reuse ranked route results where appropriate, and measure the impact without weakening route correctness or request safeguards.

Do not deploy, install dependencies, modify live data, restart services, or make billable Google calls without the applicable authorization.
