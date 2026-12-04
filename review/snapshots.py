from dataclasses import dataclass
import json
import sqlite3


@dataclass(frozen=True)
class CloseoutSnapshot:
    take_id: int
    receipt_cutoff: int
    frames: list[dict]
    seats: list[dict]
    trial: list[dict] | None = None

    def document(self) -> dict:
        result = {
            'take_id': self.take_id,
            'receipt_cutoff': self.receipt_cutoff,
            'frames': self.frames,
            'seats': self.seats,
        }
        if self.trial is not None:
            result['trial'] = self.trial
        return result


def initialize_snapshots(database: sqlite3.Connection) -> None:
    database.executescript('''
        CREATE TABLE IF NOT EXISTS closeouts (
            take_id INTEGER PRIMARY KEY REFERENCES takes,
            receipt_cutoff INTEGER NOT NULL,
            frames TEXT NOT NULL,
            seats TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS closeout_trials (
            take_id INTEGER PRIMARY KEY REFERENCES takes,
            trial TEXT NOT NULL
        );
    ''')


def store_closeout_snapshot(database: sqlite3.Connection, snapshot: CloseoutSnapshot) -> None:
    database.execute('''
        INSERT INTO closeouts (take_id, receipt_cutoff, frames, seats) VALUES (?, ?, ?, ?)
    ''', (snapshot.take_id, snapshot.receipt_cutoff, json.dumps(snapshot.frames), json.dumps(snapshot.seats)))
    if snapshot.trial is not None:
        database.execute('''
            INSERT INTO closeout_trials (take_id, trial) VALUES (?, ?)
        ''', (snapshot.take_id, json.dumps(snapshot.trial)))


def get_closeout_snapshot(database: sqlite3.Connection, take_id: int) -> CloseoutSnapshot | None:
    row = database.execute('SELECT * FROM closeouts WHERE take_id = ?', (take_id,)).fetchone()
    if row is None:
        return None
    trial_row = database.execute(
        'SELECT trial FROM closeout_trials WHERE take_id = ?', (take_id,),
    ).fetchone()
    trial = None if trial_row is None else json.loads(trial_row['trial'])
    return CloseoutSnapshot(
        take_id, row['receipt_cutoff'], json.loads(row['frames']), json.loads(row['seats']), trial,
    )
