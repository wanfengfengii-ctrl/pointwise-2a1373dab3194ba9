from dataclasses import dataclass
import json
import sqlite3

from takes.freeze import FrozenFrameRef


@dataclass(frozen=True)
class Trial:
    trial_id: int
    take_id: int
    frame_id: int
    revision_id: int
    frame_sequence: int
    seat: str
    start_receipt_id: int
    max_step: int


@dataclass(frozen=True)
class Plan:
    plan_id: int
    trial_id: int
    plan_index: int
    mode: str
    cue: int
    target_sample: int
    base_sample: int | None
    installed: bool
    arrived: bool
    cutoff: bool


@dataclass(frozen=True)
class Step:
    trial_id: int
    sequence: int
    plan_id: int
    sample: int


@dataclass(frozen=True)
class Request:
    endpoint: str
    request_id: int
    params: str
    state: str
    trial_id: int | None
    plan_id: int | None
    result: str | None
    http_status: int | None


def initialize_trials(database: sqlite3.Connection) -> None:
    database.executescript('''
        CREATE TABLE IF NOT EXISTS trials (
            trial_id INTEGER PRIMARY KEY AUTOINCREMENT,
            take_id INTEGER NOT NULL REFERENCES takes,
            frame_id INTEGER NOT NULL,
            revision_id INTEGER NOT NULL,
            frame_sequence INTEGER NOT NULL,
            seat TEXT NOT NULL,
            start_receipt_id INTEGER NOT NULL REFERENCES receipts,
            max_step INTEGER NOT NULL,
            UNIQUE (take_id, seat)
        );
        CREATE TABLE IF NOT EXISTS trial_plans (
            plan_id INTEGER PRIMARY KEY AUTOINCREMENT,
            trial_id INTEGER NOT NULL REFERENCES trials,
            plan_index INTEGER NOT NULL,
            mode TEXT NOT NULL CHECK (mode IN ('normal', 'no_self')),
            cue INTEGER NOT NULL CHECK (cue BETWEEN -128 AND 127),
            target_sample INTEGER NOT NULL CHECK (target_sample BETWEEN -128 AND 127),
            base_sample INTEGER CHECK (base_sample BETWEEN -128 AND 127),
            installed INTEGER NOT NULL DEFAULT 0,
            arrived INTEGER NOT NULL DEFAULT 0,
            cutoff INTEGER NOT NULL DEFAULT 0,
            UNIQUE (trial_id, plan_index)
        );
        CREATE TABLE IF NOT EXISTS trial_steps (
            trial_id INTEGER NOT NULL REFERENCES trials,
            sequence INTEGER NOT NULL,
            plan_id INTEGER NOT NULL,
            sample INTEGER NOT NULL,
            PRIMARY KEY (trial_id, sequence)
        );
        CREATE TABLE IF NOT EXISTS trial_requests (
            endpoint TEXT NOT NULL,
            request_id INTEGER NOT NULL,
            params TEXT NOT NULL,
            state TEXT NOT NULL CHECK (state IN ('pending', 'done')),
            trial_id INTEGER,
            plan_id INTEGER,
            result TEXT,
            http_status INTEGER,
            PRIMARY KEY (endpoint, request_id)
        );
    ''')


def _trial(row: sqlite3.Row) -> Trial:
    return Trial(**dict(row))


def _plan(row: sqlite3.Row) -> Plan:
    return Plan(
        row['plan_id'], row['trial_id'], row['plan_index'], row['mode'], row['cue'],
        row['target_sample'], row['base_sample'],
        bool(row['installed']), bool(row['arrived']), bool(row['cutoff']),
    )


def _step(row: sqlite3.Row) -> Step:
    return Step(**dict(row))


def _request(row: sqlite3.Row) -> Request:
    return Request(**dict(row))


def insert_trial(
    database: sqlite3.Connection, frame: FrozenFrameRef, seat: str, start_receipt_id: int, max_step: int,
) -> int:
    cursor = database.execute('''
        INSERT INTO trials (take_id, frame_id, revision_id, frame_sequence, seat, start_receipt_id, max_step)
        VALUES (?, ?, ?, ?, ?, ?, ?)
    ''', (frame.take_id, frame.frame_id, frame.revision_id, frame.sequence, seat, start_receipt_id, max_step))
    return cursor.lastrowid


def get_trial(database: sqlite3.Connection, trial_id: int) -> Trial | None:
    row = database.execute('SELECT * FROM trials WHERE trial_id = ?', (trial_id,)).fetchone()
    return None if row is None else _trial(row)


def find_trial_by_seat(database: sqlite3.Connection, take_id: int, seat: str) -> Trial | None:
    row = database.execute(
        'SELECT * FROM trials WHERE take_id = ? AND seat = ?', (take_id, seat),
    ).fetchone()
    return None if row is None else _trial(row)


def list_take_trials(database: sqlite3.Connection, take_id: int) -> list[Trial]:
    rows = database.execute('SELECT * FROM trials WHERE take_id = ? ORDER BY trial_id', (take_id,))
    return [_trial(row) for row in rows]


def insert_plan(
    database: sqlite3.Connection,
    trial_id: int,
    plan_index: int,
    mode: str,
    cue: int,
    target_sample: int,
    base_sample: int | None,
    arrived: bool,
) -> int:
    cursor = database.execute('''
        INSERT INTO trial_plans (trial_id, plan_index, mode, cue, target_sample, base_sample, arrived)
        VALUES (?, ?, ?, ?, ?, ?, ?)
    ''', (trial_id, plan_index, mode, cue, target_sample, base_sample, int(arrived)))
    return cursor.lastrowid


def get_plan(database: sqlite3.Connection, plan_id: int) -> Plan | None:
    row = database.execute('SELECT * FROM trial_plans WHERE plan_id = ?', (plan_id,)).fetchone()
    return None if row is None else _plan(row)


def get_plan_by_index(database: sqlite3.Connection, trial_id: int, plan_index: int) -> Plan | None:
    row = database.execute(
        'SELECT * FROM trial_plans WHERE trial_id = ? AND plan_index = ?', (trial_id, plan_index),
    ).fetchone()
    return None if row is None else _plan(row)


def list_plans(database: sqlite3.Connection, trial_id: int) -> list[Plan]:
    rows = database.execute(
        'SELECT * FROM trial_plans WHERE trial_id = ? ORDER BY plan_index', (trial_id,),
    )
    return [_plan(row) for row in rows]


def mark_plan_installed(
    database: sqlite3.Connection, plan_id: int, arrived: bool, cutoff: bool, base_sample: int,
) -> None:
    database.execute('''
        UPDATE trial_plans SET installed = 1, arrived = ?, cutoff = ?, base_sample = ? WHERE plan_id = ?
    ''', (int(arrived), int(cutoff), base_sample, plan_id))


def insert_step_if_absent(
    database: sqlite3.Connection, trial_id: int, sequence: int, plan_id: int, sample: int,
) -> None:
    row = database.execute(
        'SELECT plan_id, sample FROM trial_steps WHERE trial_id = ? AND sequence = ?',
        (trial_id, sequence),
    ).fetchone()
    if row is None:
        database.execute('''
            INSERT INTO trial_steps (trial_id, sequence, plan_id, sample) VALUES (?, ?, ?, ?)
        ''', (trial_id, sequence, plan_id, sample))
    elif row['plan_id'] != plan_id or row['sample'] != sample:
        raise RuntimeError('the seat reported a step that disagrees with the verified record')


def list_steps(database: sqlite3.Connection, trial_id: int) -> list[Step]:
    rows = database.execute(
        'SELECT * FROM trial_steps WHERE trial_id = ? ORDER BY sequence', (trial_id,),
    )
    return [_step(row) for row in rows]


def get_request(database: sqlite3.Connection, endpoint: str, request_id: int) -> Request | None:
    row = database.execute(
        'SELECT * FROM trial_requests WHERE endpoint = ? AND request_id = ?', (endpoint, request_id),
    ).fetchone()
    return None if row is None else _request(row)


def insert_request(
    database: sqlite3.Connection, endpoint: str, request_id: int, params: str, trial_id: int, plan_id: int,
) -> None:
    database.execute('''
        INSERT INTO trial_requests (endpoint, request_id, params, state, trial_id, plan_id)
        VALUES (?, ?, ?, 'pending', ?, ?)
    ''', (endpoint, request_id, params, trial_id, plan_id))


def complete_request(
    database: sqlite3.Connection, endpoint: str, request_id: int, result: dict, http_status: int,
) -> None:
    database.execute('''
        UPDATE trial_requests SET state = 'done', result = ?, http_status = ?
        WHERE endpoint = ? AND request_id = ?
    ''', (json.dumps(result, sort_keys=True), http_status, endpoint, request_id))


def retarget_request_for_trial(database: sqlite3.Connection, trial_id: int) -> Request | None:
    row = database.execute('''
        SELECT * FROM trial_requests WHERE endpoint = 'retarget' AND trial_id = ? LIMIT 1
    ''', (trial_id,)).fetchone()
    return None if row is None else _request(row)


def pending_requests_for_trial(database: sqlite3.Connection, trial_id: int) -> list[Request]:
    rows = database.execute('''
        SELECT * FROM trial_requests WHERE trial_id = ? AND state = 'pending' ORDER BY request_id
    ''', (trial_id,))
    return [_request(row) for row in rows]
