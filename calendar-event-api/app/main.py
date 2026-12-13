"""Calendar Event API: validates time ranges and rejects overlapping events."""
import os
import secrets
import sqlite3
from pathlib import Path
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone

from fastapi import Depends, FastAPI, Header, Query, Request
from fastapi.encoders import jsonable_encoder
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse, Response
from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, field_validator, model_validator
from starlette.exceptions import HTTPException

MAX_DURATION = timedelta(days=7)


class EventIn(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    calendar_id: str = Field(min_length=1, max_length=50, examples=["room-a"])
    title: str = Field(min_length=1, max_length=100, examples=["Sprint planning"])
    start: AwareDatetime = Field(examples=["2027-01-10T10:00:00+05:30"])
    end: AwareDatetime = Field(examples=["2027-01-10T11:00:00+05:30"])

    @field_validator("start", "end")
    @classmethod
    def to_utc(cls, v: datetime) -> datetime:
        if not 2000 <= v.year <= 2100:
            raise ValueError("year must be between 2000 and 2100")
        return v.astimezone(timezone.utc)

    @model_validator(mode="after")
    def check_range(self):
        if self.end <= self.start:
            raise ValueError("end must be after start")
        if self.end - self.start > MAX_DURATION:
            raise ValueError("event cannot be longer than 7 days")
        return self


class Event(BaseModel):
    id: int
    calendar_id: str
    title: str
    start: datetime
    end: datetime


class Availability(BaseModel):
    available: bool
    conflicts: list[Event]


class ApiError(Exception):
    def __init__(self, status: int, code: str, message: str, details=None):
        self.status, self.code, self.message, self.details = status, code, message, details


def error(status, code, message, details=None):
    body = {"error": {"code": code, "message": message, "details": details or []}}
    return JSONResponse(jsonable_encoder(body), status_code=status)


@contextmanager
def db(write: bool = False):
    conn = sqlite3.connect(os.getenv("DATABASE_PATH", "events.db"), timeout=10, isolation_level=None)
    conn.row_factory = sqlite3.Row
    try:
        conn.execute("""CREATE TABLE IF NOT EXISTS events(
            id INTEGER PRIMARY KEY AUTOINCREMENT, calendar_id TEXT NOT NULL,
            title TEXT NOT NULL, start TEXT NOT NULL, "end" TEXT NOT NULL)""")
        # BEGIN IMMEDIATE takes the write lock first, so two requests cannot both pass the conflict check
        conn.execute("BEGIN IMMEDIATE" if write else "BEGIN")
        yield conn
        conn.execute("COMMIT")
    except BaseException:
        if conn.in_transaction:
            conn.execute("ROLLBACK")
        raise
    finally:
        conn.close()


def iso(v: datetime) -> str:
    # fixed-width UTC text, so string order equals time order
    return v.isoformat(timespec="microseconds")


def find_conflicts(conn, e: EventIn, ignore_id: int = 0) -> list[dict]:
    rows = conn.execute(
        'SELECT * FROM events WHERE calendar_id=? AND id!=? AND start<? AND "end">? ORDER BY start',
        (e.calendar_id, ignore_id, iso(e.end), iso(e.start)))
    return [dict(r) for r in rows]


def get_or_404(conn, event_id: int) -> dict:
    row = conn.execute("SELECT * FROM events WHERE id=?", (event_id,)).fetchone()
    if not row:
        raise ApiError(404, "not_found", "Event not found")
    return dict(row)


def require_key(x_api_key: str | None = Header(default=None)):
    """Writes need X-API-Key only when the API_KEY environment variable is set."""
    key = os.getenv("API_KEY")
    if key and not secrets.compare_digest((x_api_key or "").encode(), key.encode()):
        raise ApiError(401, "unauthorized", "Missing or invalid API key")


app = FastAPI(title="Calendar Event API", version="1.0.0",
              description="Times need a UTC offset and are returned in UTC. "
                          "Events in the same calendar_id cannot overlap; back-to-back is allowed.")


@app.exception_handler(ApiError)
def api_error(_: Request, e: ApiError):
    return error(e.status, e.code, e.message, e.details)


@app.exception_handler(RequestValidationError)
def invalid(_: Request, e: RequestValidationError):
    details = [{"field": ".".join(map(str, x["loc"])), "message": x["msg"]} for x in e.errors()]
    return error(422, "validation_error", "Request is invalid", details)


@app.exception_handler(HTTPException)
def http_error(_: Request, e: HTTPException):
    return error(e.status_code, "http_error", str(e.detail))


@app.get("/", include_in_schema=False)
def root():
    return FileResponse(Path(__file__).parent.parent / "static" / "index.html")


def save(e: EventIn, event_id: int | None = None) -> dict:
    with db(write=True) as conn:
        if event_id is not None:
            get_or_404(conn, event_id)
        clashes = find_conflicts(conn, e, event_id or 0)
        if clashes:
            raise ApiError(409, "time_conflict", "Event overlaps an existing event", clashes)
        values = (e.calendar_id, e.title, iso(e.start), iso(e.end))
        if event_id is None:
            event_id = conn.execute(
                'INSERT INTO events(calendar_id,title,start,"end") VALUES(?,?,?,?)', values).lastrowid
        else:
            conn.execute('UPDATE events SET calendar_id=?,title=?,start=?,"end"=? WHERE id=?',
                         (*values, event_id))
        return get_or_404(conn, event_id)


@app.post("/events", status_code=201, response_model=Event, dependencies=[Depends(require_key)])
def create_event(e: EventIn):
    return save(e)


@app.post("/events/check", response_model=Availability)
def check_availability(e: EventIn):
    """Dry run: report conflicts without saving."""
    with db() as conn:
        clashes = find_conflicts(conn, e)
    return {"available": not clashes, "conflicts": clashes}


class Slot(BaseModel):
    start: datetime
    end: datetime


@app.post("/events/suggest", response_model=Slot)
def suggest_slot(e: EventIn):
    """Earliest free slot of the same length, at or after the requested start."""
    length, cursor = e.end - e.start, e.start
    with db() as conn:
        rows = conn.execute('SELECT start, "end" FROM events WHERE calendar_id=? AND "end">? ORDER BY start',
                            (e.calendar_id, iso(cursor)))
        for row in rows:
            if datetime.fromisoformat(row["start"]) >= cursor + length:
                break
            cursor = max(cursor, datetime.fromisoformat(row["end"]))
    return {"start": cursor, "end": cursor + length}


@app.get("/events", response_model=list[Event])
def list_events(calendar_id: str | None = None, limit: int = Query(100, ge=1, le=500)):
    with db() as conn:
        rows = conn.execute("SELECT * FROM events WHERE (:cal IS NULL OR calendar_id=:cal) ORDER BY start LIMIT :lim",
                            {"cal": calendar_id, "lim": limit})
        return [dict(r) for r in rows]


@app.get("/events/{event_id}", response_model=Event)
def get_event(event_id: int):
    with db() as conn:
        return get_or_404(conn, event_id)


@app.put("/events/{event_id}", response_model=Event, dependencies=[Depends(require_key)])
def update_event(event_id: int, e: EventIn):
    return save(e, event_id)


@app.delete("/events/{event_id}", status_code=204, dependencies=[Depends(require_key)])
def delete_event(event_id: int):
    with db(write=True) as conn:
        get_or_404(conn, event_id)
        conn.execute("DELETE FROM events WHERE id=?", (event_id,))
    return Response(status_code=204)
