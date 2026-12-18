# Routes repository handover

## Integrated Test offline suite — 18 December 2026

- Local branch `codex/integrated-test-baseline` now includes test-only fix commit `8f717ff`. The earlier seven failures were outdated UI controls, mocks and verification setup; the full offline suite passed 139 tests and 4 subtests with 3 OR-Tools warnings. The original fake UI test was replaced by a durable journal regression; the real UI calculation and refresh remain covered separately. No live application code or data was changed.


## Integrated Test source baseline — 18 December 2026

- Local branch `codex/integrated-test-baseline`, commit `a41198c`, records Integrated Test source, tests, launchers and a private-data ignore file. It has not been pushed or merged. Existing unrelated changes remain uncommitted.
- Offline suite with temporary database and network blocking: 132 passed, 7 failed, 4 subtests passed; investigate failures before calling it green. No live application changes or paid requests were made.


## Integrated Test backup — 18 December 2026

- A separate timestamped archive in Dellboy Backups contains the Integrated Test application, launchers, a SQLite online snapshot of the outlet database and a separate snapshot of the request journal. Existing backups were preserved. Secrets, private runtime and large models are excluded; credentials and models require separate recovery.
- ZIP integrity and both SQLite integrity checks passed on extracted isolated copies. A separate local SHA-256 manifest records hashes for the archive and its 96 entries. A full application startup was not tested. Database and journal snapshots were sequential, not an atomic transaction.
- The archive was uploaded to the owner's unshared Google Drive; the remote SHA-256 matched the local archive.


Audit date: 2026-11-30. Scope: initial offline repository audit; no application functionality was changed and no Google API requests were made. Findings describe the checked-out source, not a verified live deployment.

## Current status and entry points

- The application code audited was commit `6f5225e` ("Fix live new-stop search and keep results contained"). GitHub `main` was at `60ec38f` when the deployment investigation began; application code was unchanged from `6f5225e`. The running cloud deployment was inspected subsequently and differs from this tracked source; see the deployment investigation below.
- The root `app.py` is a legacy Streamlit application. `.devcontainer/devcontainer.json` automatically starts this root file, not the later planner. `gui.py` and `Optimizer.py` are separate older prototypes.
- The more complete Routes 9.5 planner and its tests are tracked in `v3_staging/revision9_5_trial/routes_upgrade/`. Its README documents a separate Streamlit command and the `GOOGLE_MAPS_API_KEY`, `ROUTES_DB_PATH` and `ROUTES_REQUEST_JOURNAL_PATH` environment variables. The key must remain secret. The deployed source differs from this tracked copy; see the investigation below before making or deploying changes.
- The 9.5 code supports an outlet database, opening windows, round-trip optimisation, Maps export, traffic comparisons and a request journal intended to limit duplicate and excessive calculation requests. The original audit did not verify a live deployment or make Google requests; a later read-only deployment inspection is recorded below. No real-route validation has been performed.
- The original local checkout contains untracked user files and archives, and `.agents/skills/developing-with-streamlit` was already shown as deleted. Preserve these existing changes. Root `AGENTS.md` exists on GitHub and contains TXP-specific guidance; it requires this handover to be updated and synchronised to GitHub after substantial development sessions.

## Deployment investigation — 2026-11-30

- **Live service:** On 2026-11-30, read-only inspection through an approved Google Cloud browser SSH connection identified instance `routes-95` in project `unique-bebop-513905-q2`, zone `us-central1-f`. `routes95.service` is enabled and was active/running as user `djdavidrogers`, PID 137265, started at 17:49:32 UTC (18:49:32 Malta time). It uses `/etc/systemd/system/routes95.service`, `Restart=on-failure`, working directory `/home/djdavidrogers/routes95-app` and entry point `/home/djdavidrogers/routes95-app/app.py`, listening on port 8520. The deployed README identifies **Routes 9.5**.
- **Production data paths:** The running process explicitly sets `ROUTES_DB_PATH=/home/djdavidrogers/routes95-data/routes.db` and `ROUTES_REQUEST_JOURNAL_PATH=/home/djdavidrogers/routes95-data/request-journal.db`; both existed during inspection. These are separate from the local verification files below. The SQLite headers indicated rollback-journal mode, with no WAL/SHM sidecars at inspection; recheck the active state before any backup or recovery.
- **Exact deployed Git commit unknown:** `/home/djdavidrogers/routes95-app` has no `.git` directory, and `git` was unavailable on the VM. The on-disk deployed `app.py` SHA-256 was `275d66278668c8eb662390a4637b0640950183195dff7c9097cf6932888e8216`. Comparison to the exact Git blobs at `60ec38f` found that `app.py`, `database.py`, `google_maps.py`, `route_optimizer.py`, and `request_guard.py` differ; `calculation_journal.py` matches. The README version label and on-disk hashes do not establish an exact commit or prove every in-memory module version. Preserve the deployed source and investigate its provenance before deploying from GitHub.
- **Health:** `http://10.77.95.1:8520/_stcore/health` returned HTTP 200 `ok` at 20:24 Malta time. This establishes that the private Streamlit health endpoint responded, not which code is loaded.
- **Backups on the VM:** The latest inspected directory, `/home/djdavidrogers/routes95-backups/new-stop-20261130-174918/`, contains `app.py` and an outlet database snapshot whose `PRAGMA integrity_check` returned `ok`; it does not contain a request journal or the other application source files. The live database was modified at 17:52:01 UTC, after that snapshot. No Routes-specific systemd timer, user crontab, or backup-named script in the app root was found; other backup automation and off-host copies were not verified. Do not treat this one directory as a complete current recovery set.
- **A separate local verification instance was observed.** PID 22068 was listening only on `127.0.0.1:18732` and running `streamlit run app.py` from a temporary `routes-github-check/v3_staging/revision9_5_trial/routes_upgrade` checkout. The checkout reports commit `6f5225e`; its tracked Routes 9.5 source currently matches that commit, including `app.py`. This is a local verification process, not proof of the production deployment or of code loaded before inspection. Its explicit process environment points to `%LOCALAPPDATA%/Temp/routes-browser-verification-20261130.db` and `%LOCALAPPDATA%/Temp/routes-browser-journal-20261130.db`; both files existed when inspected. These are temporary local files, not confirmed production data.
- **Streamlit skill link:** `.agents/skills/developing-with-streamlit` is absent locally and is recorded by Git as a symlink added in commit `54cb0c6`. Its stored relative target resolves to a nonexistent path on this Windows machine, while the actual installed Streamlit skill exists in the Python package. Git does not establish who or what removed the link or when. Restoring the recorded link unchanged would still leave it pointing at a missing target; no repair was made.

## Backup and recovery procedure

The production paths above were observed on 2026-11-30. This is a proposed procedure, not a completed or tested live backup or restore; verify the paths and running state again before use.

1. Identify the running process, its working directory and environment, both actual SQLite paths, the service configuration and a protected backup destination. Avoid printing keys or credentials. Verify that there is enough storage and that backup files can only be accessed by authorized users.
2. Arrange a coordinated quiet window with no outlet edits or route calculations and wait for any in-flight requests to finish. If a truly consistent pair cannot otherwise be obtained, obtain explicit approval before stopping the service. Two independent database snapshots are not automatically an atomic pair.
3. Use SQLite's online backup API to create separate, timestamped snapshots of the outlet database and request journal. Open existing sources read-only and use separate destination files; do not make a raw copy of an active database while ignoring WAL or shared-memory state. Do not overwrite any existing backup.
4. Preserve a complete copy of the deployed application source and service configuration, excluding secret environment files, credentials, data files and temporary caches; document how deployment secrets are supplied without recording their values. Run `PRAGMA integrity_check` on each SQLite backup, record its source and snapshot time without secrets, and securely retain encrypted off-host copies. Test recovery of the source and both snapshots in isolated paths without connecting the test process to live Google services. Integrity checks alone do not prove that the correct or latest data was captured.
5. For a live recovery, obtain explicit approval; stop or quiesce all writers, preserve the current database, journal and associated WAL/SHM files, and restore the verified matching pair. Validate the restored copies and configuration before any separately approved service restart. An old journal may omit later requests, so block paid calculations until the missing request history and duplicate-request safeguards have been reconciled. The UI outlet CSV is not a full database or journal backup.

Two historical archives under the local `Backups` directory were inspected without extraction: `revision9_4_pre_release_20261112_071244.zip` contains an outlet database and request journal, while `revision9_4_stable_20261112_071800.zip` contains an outlet database but not a journal database. The three archived SQLite files passed `PRAGMA integrity_check` in memory. They are old snapshots, not evidence that current production data is backed up or that recovery has been rehearsed.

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

1. Establish a coordinated, tested backup of the verified live database, request journal and deployed source before changing live data. Determine deployed source provenance and whether any off-host backups exist. The exact deployed Git commit remains unknown. Avoid exposing credentials during checks.
2. In the intended planner, fix the opening-hours parsing and data-preservation defects, with focused offline regression tests for overnight/24-hour schedules and editing legacy outlets. Review any already imported hours before correcting data.
3. Make the offline pytest setup reproducible for future development; add meaningful coverage for the legacy root app if it is still intended for use. Separate automated tests from any explicitly approved, potentially billable live Google validation.
4. Confirm the desired search behavior, then address the four-character threshold and outstanding search/edit-flow requirements. Google Places alone cannot guarantee an exhaustive list of matching towns.
5. Review authentication/exposure and make date handling and concurrent route updates reliable for the actual hosting model.
6. Profile real-sized offline workloads, reuse ranked route results where appropriate, and measure the impact without weakening route correctness or request safeguards.

Do not deploy, install dependencies, modify live data, restart services, or make billable Google calls without the applicable authorization.
