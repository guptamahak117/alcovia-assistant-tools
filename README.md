# Alcovia Assistant Tools

A small FastAPI service implementing the eight tools in the take-home. It uses the supplied JSON files as its source of truth and writes successful actions to `actions_log.jsonl`.

## Run

Python 3.10+ recommended.

**Windows (PowerShell):**

```bash
python -m venv .venv
.venv\Scripts\activate
pip install -r requirements.txt
uvicorn app.main:app --reload
```

**macOS / Linux:**

```bash
python -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
uvicorn app.main:app --reload
```

The service listens on `http://127.0.0.1:8000`.

Run tests:

```bash
pytest -q
```

`POST /reset` restores the bundled JSON data and clears the action log.
## Data observations and decisions

- `meta.json` is the only clock: its `now` value is `2026-12-21T10:00:00+05:30`. The host clock is never consulted.
- There are 15 students, 15 parents, 3 coaches, 14 roadmaps, 69 session rows, 57 progress entries and 24 FAQs. ST015 has no roadmap; `get_roadmap` returns `not_found` rather than inventing one.
- Parent P004 is linked to two children. Student ST008 has two linked parents. Both relationships are honoured. Coach/student links are consistent in the supplied files.
- ST011's name has leading whitespace and unusual capitalization. Search normalizes whitespace and case but preserves the source display name.
- Session S057 occurs twice with identical content. Read operations deduplicate by `session_id`; rescheduling updates both copies so the duplicate cannot restore the old time.
- Two public FAQs with the same question disagree on rescheduling terms. F017 is newer than F002, so the service follows F017: 12 hours' notice and up to 3 reschedules per student per month. This is a documented data-driven choice, not a claim that the source is unambiguous.
- F016 says there are no sessions from 30 December through 3 January; new bookings in that inclusive date range are rejected.
- Session summaries returned to families come only from `summary_for_family`. `internal_note`, phone numbers, parent contact details and progress-log `logged_by` values are not exposed by read tools.
- FAQ search is deliberately conservative and returns an empty list when it cannot find a meaningful word overlap. Internal FAQs are visible only to coaches.
- `upcoming` means scheduled sessions at/after the supplied program time; `past` means completed sessions or sessions whose start is before that time. Cancelled sessions are excluded.
- Rescheduling requires a future, timezone-aware timestamp, at least 12 hours before the old session, no overlapping scheduled session for that student, and a date outside the winter break. Only scheduled sessions can be moved.
- `caller_id` and `role` are accepted in the request body because that is the contract in the assignment. In production, the HTTP layer must populate/verify these fields from a trusted login token or gateway; they must never be accepted from free-form model text. The tool layer then checks the identity against the dataset and enforces student-level access on every call.
- Errors use only the four specified codes. Unknown or inaccessible student IDs are not returned through list operations; direct access to a known but unrelated student is forbidden.

## API

- `GET /tools` returns model-facing tool descriptions and JSON argument schemas.
- `POST /tools/{tool_name}` accepts `{ "caller_id": "...", "role": "...", "args": {} }`.
- `POST /reset` restores the original data and truncates `actions_log.jsonl`.

All three action tools append an audit record. Rescheduled session times are persisted to `data/sessions.json`, so subsequent reads see the change. No action sends a notification or message.
