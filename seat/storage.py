from dataclasses import dataclass
import sqlite3


@dataclass(frozen=True)
class SeatTrial:
    trial_id: int
    take_id: int
    frame_id: int
    revision_id: int
    frame_sequence: int
    seat: str
    start_receipt_id: int
    max_step: int


@dataclass(frozen=True)
class SeatPlan:
    plan_id: int
    trial_id: int
    plan_index: int
    mode: str
    cue: int
    target_sample: int
    base_sample: int
    arrived: bool
    cutoff: bool


@dataclass(frozen=True)
class SeatStep:
    trial_id: int
    sequence: int
    plan_id: int
    sample: int
    request_id: int


def initialize_seat(database: sqlite3.Connection) -> None:
    database.executescript('''
        CREATE TABLE IF NOT EXISTS seat_trials (
            trial_id INTEGER PRIMARY KEY,
            take_id INTEGER NOT NULL,
            frame_id INTEGER NOT NULL,
            revision_id INTEGER NOT NULL,
            frame_sequence INTEGER NOT NULL,
            seat TEXT NOT NULL,
            start_receipt_id INTEGER NOT NULL,
            max_step INTEGER NOT NULL
        );
        CREATE TABLE IF NOT EXISTS seat_plans (
            plan_id INTEGER PRIMARY KEY,
            trial_id INTEGER NOT NULL REFERENCES seat_trials,
            plan_index INTEGER NOT NULL,
            mode TEXT NOT NULL CHECK (mode IN ('normal', 'no_self')),
            cue INTEGER NOT NULL CHECK (cue BETWEEN -128 AND 127),
            target_sample INTEGER NOT NULL CHECK (target_sample BETWEEN -128 AND 127),
            base_sample INTEGER NOT NULL CHECK (base_sample BETWEEN -128 AND 127),
            arrived INTEGER NOT NULL DEFAULT 0,
            cutoff INTEGER NOT NULL DEFAULT 0,
            UNIQUE (trial_id, plan_index)
        );
        CREATE TABLE IF NOT EXISTS seat_steps (
            trial_id INTEGER NOT NULL REFERENCES seat_trials,
            sequence INTEGER NOT NULL,
            plan_id INTEGER NOT NULL,
            sample INTEGER NOT NULL,
            request_id INTEGER NOT NULL,
            PRIMARY KEY (trial_id, sequence)
        );
        CREATE TABLE IF NOT EXISTS seat_step_requests (
            request_id INTEGER PRIMARY KEY,
            trial_id INTEGER NOT NULL,
            plan_id INTEGER NOT NULL,
            sequence INTEGER NOT NULL
        );
    ''')


def _trial(row: sqlite3.Row) -> SeatTrial:
    return SeatTrial(**dict(row))


def _plan(row: sqlite3.Row) -> SeatPlan:
    return SeatPlan(
        row['plan_id'], row['trial_id'], row['plan_index'], row['mode'], row['cue'],
        row['target_sample'], row['base_sample'], bool(row['arrived']), bool(row['cutoff']),
    )


def _step(row: sqlite3.Row) -> SeatStep:
    return SeatStep(**dict(row))


def insert_seat_trial(
    database: sqlite3.Connection,
    trial_id: int,
    take_id: int,
    frame_id: int,
    revision_id: int,
    frame_sequence: int,
    seat: str,
    start_receipt_id: int,
    max_step: int,
) -> None:
    database.execute('''
        INSERT INTO seat_trials
            (trial_id, take_id, frame_id, revision_id, frame_sequence, seat, start_receipt_id, max_step)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?)
    ''', (trial_id, take_id, frame_id, revision_id, frame_sequence, seat, start_receipt_id, max_step))


def get_seat_trial(database: sqlite3.Connection, trial_id: int) -> SeatTrial | None:
    row = database.execute('SELECT * FROM seat_trials WHERE trial_id = ?', (trial_id,)).fetchone()
    return None if row is None else _trial(row)


def insert_seat_plan(
    database: sqlite3.Connection,
    plan_id: int,
    trial_id: int,
    plan_index: int,
    mode: str,
    cue: int,
    target_sample: int,
    base_sample: int,
    arrived: bool,
) -> None:
    database.execute('''
        INSERT INTO seat_plans
            (plan_id, trial_id, plan_index, mode, cue, target_sample, base_sample, arrived)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?)
    ''', (plan_id, trial_id, plan_index, mode, cue, target_sample, base_sample, int(arrived)))


def get_seat_plan(database: sqlite3.Connection, plan_id: int) -> SeatPlan | None:
    row = database.execute('SELECT * FROM seat_plans WHERE plan_id = ?', (plan_id,)).fetchone()
    return None if row is None else _plan(row)


def get_seat_plan_by_index(database: sqlite3.Connection, trial_id: int, plan_index: int) -> SeatPlan | None:
    row = database.execute(
        'SELECT * FROM seat_plans WHERE trial_id = ? AND plan_index = ?', (trial_id, plan_index),
    ).fetchone()
    return None if row is None else _plan(row)


def list_seat_plans(database: sqlite3.Connection, trial_id: int) -> list[SeatPlan]:
    rows = database.execute(
        'SELECT * FROM seat_plans WHERE trial_id = ? ORDER BY plan_index', (trial_id,),
    )
    return [_plan(row) for row in rows]


def mark_seat_plan(
    database: sqlite3.Connection, plan_id: int, *, arrived: bool | None = None, cutoff: bool | None = None,
) -> None:
    if arrived is not None:
        database.execute('UPDATE seat_plans SET arrived = ? WHERE plan_id = ?', (int(arrived), plan_id))
    if cutoff is not None:
        database.execute('UPDATE seat_plans SET cutoff = ? WHERE plan_id = ?', (int(cutoff), plan_id))


def insert_seat_step(
    database: sqlite3.Connection, trial_id: int, sequence: int, plan_id: int, sample: int, request_id: int,
) -> None:
    database.execute('''
        INSERT INTO seat_steps (trial_id, sequence, plan_id, sample, request_id)
        VALUES (?, ?, ?, ?, ?)
    ''', (trial_id, sequence, plan_id, sample, request_id))


def get_seat_step(database: sqlite3.Connection, trial_id: int, sequence: int) -> SeatStep | None:
    row = database.execute(
        'SELECT * FROM seat_steps WHERE trial_id = ? AND sequence = ?', (trial_id, sequence),
    ).fetchone()
    return None if row is None else _step(row)


def list_seat_steps(database: sqlite3.Connection, trial_id: int) -> list[SeatStep]:
    rows = database.execute(
        'SELECT * FROM seat_steps WHERE trial_id = ? ORDER BY sequence', (trial_id,),
    )
    return [_step(row) for row in rows]


def last_step_of_trial(database: sqlite3.Connection, trial_id: int) -> SeatStep | None:
    row = database.execute('''
        SELECT * FROM seat_steps WHERE trial_id = ? ORDER BY sequence DESC LIMIT 1
    ''', (trial_id,)).fetchone()
    return None if row is None else _step(row)


def last_step_of_plan(database: sqlite3.Connection, plan_id: int) -> SeatStep | None:
    row = database.execute('''
        SELECT * FROM seat_steps WHERE plan_id = ? ORDER BY sequence DESC LIMIT 1
    ''', (plan_id,)).fetchone()
    return None if row is None else _step(row)


def get_step_request(database: sqlite3.Connection, request_id: int) -> sqlite3.Row | None:
    return database.execute(
        'SELECT * FROM seat_step_requests WHERE request_id = ?', (request_id,),
    ).fetchone()


def insert_step_request(
    database: sqlite3.Connection, request_id: int, trial_id: int, plan_id: int, sequence: int,
) -> None:
    database.execute('''
        INSERT INTO seat_step_requests (request_id, trial_id, plan_id, sequence) VALUES (?, ?, ?, ?)
    ''', (request_id, trial_id, plan_id, sequence))
