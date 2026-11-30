# AGENTS.md — TXP Routes

## Mission
Maintain a reliable, fast, mobile-friendly delivery route planner for Malta. Prioritise correctness, data integrity, predictable API expenditure and maintainability over superficial simplicity.

## Start every session
- Inspect the repository, current branch, git status, README, existing instructions, tests and recent commits. Identify the actual active application and database schema; do not assume historical staging paths are current.
- Preserve uncommitted user changes. Establish a baseline with existing tests before modifying code where practical.
- Treat historical project notes as context, not proof of current implementation. Never invent test results, deployment status or API usage.

## Architecture and data
- Preserve the existing Streamlit/Python/SQLite architecture unless a justified migration is approved.
- Keep UI, persistence, Google API access, request guards and calculation journals separated where supported by the current architecture.
- Search the local delivery database before requesting Google Places. Reuse verified cached data where permitted by provider terms.
- Preserve stable stop identifiers, addresses, opening hours, depot flags and existing records. Default service duration is five minutes unless explicitly overridden.
- Respect opening hours, departure time, service duration, depot constraints and user-selected stop ordering. Flag infeasible schedules rather than silently dropping stops.
- Use Europe/Malta timezone and handle daylight saving, overnight hours and missing opening hours explicitly.
- Use parameterised SQL, transactions, appropriate indexes and backward-compatible migrations. Back up persistent data before destructive migrations; never overwrite a production database with a test fixture.

## Google API and cost safeguards
- Only use approved Google Places and Routes services. Do not enable additional APIs or increase quotas without approval.
- All outbound billable requests must pass through the central request guard; avoid bypasses, duplicate calls, automatic retry storms and requests on Streamlit reruns.
- Use explicit user actions for expensive calculations; deduplicate requests, apply bounded retries and timeouts, and record request outcomes without exposing secrets.
- Keep tests offline by default using mocks or fixtures. Do not make live billable calls without explicit approval.
- Never commit API keys, credentials, personal delivery data or secrets. Use environment variables or deployment secrets. Budget alerts are not hard spending caps.

## User experience
- Design for iPhone and desktop; keep the interface responsive and preserve scroll position and user input across reruns where feasible.
- New-stop autocomplete must not search or display matches until at least three trimmed characters have been entered. Never automatically scroll the page to results. Users choose when to scroll.
- Debounce or otherwise control search updates where supported; prioritise local results, bound result counts, and handle no-match/error states clearly.
- Preserve existing useful features. Avoid unnecessary clicks, full-page reloads and duplicated controls. Show actionable errors instead of silent failures.

## Engineering workflow
- Implement complete, robust changes rather than leaving partial patches or TODOs. Prefer the best maintainable solution, even if it requires more work.
- Keep changes focused; avoid unrelated refactors. Follow existing conventions and pin or document new dependencies.
- Add regression tests for every bug fix and tests for new behaviour, including edge cases and failure paths. Test API guards, database integrity, route constraints and UI state as relevant.
- Run the existing suite plus new tests, lint/type checks if configured, and a local smoke test where possible. Report exact commands and observed results; distinguish passed, failed, skipped and not run.
- Do not claim browser/mobile behaviour was verified unless it was actually tested. Do not claim a deployment succeeded without checking it.
- Never silently delete records, reset databases, rewrite git history, force-push, or deploy to production. Obtain approval for destructive operations, live paid API calls and production changes.
- Use a focused branch or pull request when appropriate. Do not push or merge unless authorised by the user or the explicit task workflow.

## Session handover
At the end of each substantial task, update a repository handover file (use the existing one if present; otherwise create `HANDOVER.md`) with:
- Current branch and relevant commit, active application path and version if known.
- What changed and why, files affected, tests run and actual results.
- Remaining bugs, blockers, risks, and the next concrete action.
- Deployment state and any required manual steps, without secrets.

Keep the handover concise and current. This is the cross-device source of truth for resuming work, not a substitute for inspecting the repository.

At the end of every substantial development session, update `HANDOVER.md` and synchronise it to the root of the main branch on GitHub. Commit only the handover for this purpose unless other changes are explicitly authorised; preserve unrelated work and never force-push or merge unfinished code.

## Final report
Summarise the outcome, changed files, verification evidence, remaining limitations and any decisions made without explicit guidance. Be direct. Never present an assumption as a verified fact.
