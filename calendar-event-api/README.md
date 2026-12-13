# Calendar Event API (BE-041)
FastAPI + SQLite service that validates time ranges and detects conflicts. Fictional scenario, synthetic data only.

## Run
    pip install -r requirements.txt
    uvicorn app.main:app --reload     # booking page at http://127.0.0.1:8000, API docs at /docs
    pytest

## Endpoints
| Method | Path | Success | Errors |
|---|---|---|---|
| POST | /events | 201 | 401, 409, 422 |
| POST | /events/check | 200 (nothing saved) | 422 |
| POST | /events/suggest | 200 (next free slot) | 422 |
| GET | /events?calendar_id=&limit= | 200 | 422 |
| GET | /events/{id} | 200 | 404 |
| PUT | /events/{id} | 200 | 401, 404, 409, 422 |
| DELETE | /events/{id} | 204 | 401, 404 |

## Example
    curl -X POST http://127.0.0.1:8000/events -H "Content-Type: application/json" \
      -d '{"calendar_id":"room-a","title":"Demo","start":"2027-01-10T10:00:00+05:30","end":"2027-01-10T11:00:00+05:30"}'

Sending it again returns:

    {"error":{"code":"time_conflict","message":"Event overlaps an existing event","details":[...]}}

## Rules
- Times need a UTC offset, are stored as UTC, years 2000-2100.
- `end` after `start`, maximum 7 days.
- Overlap means `old.start < new.end AND old.end > new.start`, within one `calendar_id`.
- Repeated POST: first 201, then 409 (no duplicates). Repeated DELETE: 204, then 404.

## Configuration
`DATABASE_PATH` and optional `API_KEY` (writes then need the `X-API-Key` header). No secrets are committed.
