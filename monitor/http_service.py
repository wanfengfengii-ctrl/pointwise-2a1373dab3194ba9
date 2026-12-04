import argparse
from contextlib import closing
from dataclasses import asdict
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import subprocess
import sys
import time

from mix.audition import audition
from monitor.delivery import monitor_get
from monitor.receipts import initialize_receipts, receipt_get
from review.closeout import finish_take
from review.snapshots import initialize_snapshots
from routing.builtin_routes import initialize_builtin_routes, list_workspace_routes
from routing.revisions import get_route_revision, initialize_revisions, route_save
from routing.storage import BusinessError, open_database, positive_id, read_transaction
from takes.frames import frame_submit, initialize_frames
from takes.freeze import frame_freeze, initialize_frozen_frames
from takes.sessions import initialize_takes, open_take
from trial.console import open_trial, query_trial, retarget_trial
from trial.seat_client import SeatClient
from trial.storage import initialize_trials


MAX_BODY_BYTES = 65536
ERROR_STATUS = {'invalid': 400, 'not_found': 404, 'waiting': 409, 'frozen': 409}


def _fields(body: dict, *names: str) -> list:
    missing = [name for name in names if name not in body]
    if missing:
        raise BusinessError('invalid', 'missing fields: ' + ', '.join(missing))
    return [body[name] for name in names]


def _save_route(database, body, seat):
    return 201, {'revision_id': route_save(database, body).revision_id}


def _audition(database, body, seat):
    revision_id, samples = _fields(body, 'revision_id', 'samples')
    return 200, {'revision_id': revision_id, 'outputs': audition(database, revision_id, samples)}


def _open_take(database, body, seat):
    take = open_take(database, *_fields(body, 'revision_id'))
    return 201, {'take_id': take.take_id, 'revision_id': take.revision_id}


def _submit(database, body, seat):
    fields = _fields(body, 'take_id', 'frame_id', 'source', 'sample')
    return 200, asdict(frame_submit(database, *fields))


def _freeze(database, body, seat):
    frame = frame_freeze(database, *_fields(body, 'take_id', 'frame_id'))
    return 200, {'frame': asdict(frame)}


def _monitor(database, body, seat):
    return 201, asdict(monitor_get(database, body, seat))


def _finish(database, body, seat):
    (take_id,) = _fields(body, 'take_id')
    return 200, finish_take(database, seat, take_id).document()


def _monitor_trial(database, body, seat):
    return open_trial(database, seat, body)


def _monitor_takeover(database, body, seat):
    return retarget_trial(database, seat, body)


POST_OPERATIONS = {
    '/route_save': _save_route,
    '/audition': _audition,
    '/open_take': _open_take,
    '/frame_submit': _submit,
    '/frame_freeze': _freeze,
    '/monitor_get': _monitor,
    '/finish_take': _finish,
    '/monitor_trial': _monitor_trial,
    '/monitor_takeover': _monitor_takeover,
}


def _parse_decimal_integer(token: str) -> int:
    digits = token.removeprefix('-')
    if len(digits) <= 1000:
        return int(token)
    # Keep large, valid dry samples exact within the HTTP body limit.
    result = 0
    for index in range(0, len(digits), 9):
        chunk = digits[index:index + 9]
        result = result * 10 ** len(chunk) + int(chunk)
    return -result if token.startswith('-') else result


def _reject_json_constant(token: str):
    raise ValueError(f'{token} is not a JSON number')


def _path_id(segment: str, field: str) -> int:
    if len(segment) > 19 or not segment.isascii() or not segment.isdecimal():
        raise BusinessError('invalid', f'invalid {field}')
    return positive_id(int(segment), field)


class RehearsalHandler(BaseHTTPRequestHandler):
    def _response(self, http_status: int, payload: dict) -> None:
        content = json.dumps(payload, allow_nan=False).encode('utf-8')
        self.send_response(http_status)
        self.send_header('Content-Type', 'application/json; charset=utf-8')
        self.send_header('Content-Length', str(len(content)))
        self.end_headers()
        self.wfile.write(content)

    def log_request(self, code='-', size='-'):
        # The HTTP client receives the structured status for each rehearsal operation.
        return None

    def _json_body(self) -> dict:
        if self.headers.get_content_type() != 'application/json':
            raise BusinessError('invalid', 'expected application/json')
        length = self.headers.get('Content-Length', '')
        if len(length) > 5 or not length.isascii() or not length.isdecimal():
            raise BusinessError('invalid', 'invalid JSON body length')
        count = int(length)
        if not 0 < count <= MAX_BODY_BYTES:
            raise BusinessError('invalid', 'invalid JSON body length')
        raw = self.rfile.read(count)
        try:
            body = json.loads(raw.decode('utf-8'), parse_int=_parse_decimal_integer, parse_constant=_reject_json_constant)
        except (ValueError, RecursionError) as error:
            raise BusinessError('invalid', 'malformed JSON body') from error
        if not isinstance(body, dict):
            raise BusinessError('invalid', 'expected a JSON object')
        return body

    def _path(self) -> str:
        return self.path.partition('?')[0]

    def _handle(self, operation) -> None:
        try:
            with closing(open_database(self.server.database_path)) as database:
                status, result = operation(database)
        except BusinessError as error:
            self._response(ERROR_STATUS[error.code], {
                'status': error.code, 'message': str(error), **error.details,
            })
            return
        self._response(status, {'status': 'ok', **result})

    def _post(self, database):
        operation = POST_OPERATIONS.get(self._path())
        if operation is None:
            raise BusinessError('not_found', 'unknown operation')
        return operation(database, self._json_body(), self.server.seat_client)

    def _get(self, database):
        path = self._path()
        base, _, segment = path.rpartition('/')
        if base == '/monitor_trial':
            return query_trial(database, self.server.seat_client, _path_id(segment, 'trial_id'))
        with read_transaction(database):
            if path == '/routes':
                return 200, list_workspace_routes(database)
            if base == '/routes':
                revision = get_route_revision(database, _path_id(segment, 'revision_id'))
                return 200, {'revision_id': revision.revision_id, 'route': revision.document()}
            if base == '/receipt_get':
                receipt = receipt_get(database, _path_id(segment, 'receipt_id'))
                return 200, {'receipt': asdict(receipt)}
        raise BusinessError('not_found', 'unknown operation')

    def do_POST(self):
        self._handle(self._post)

    def do_GET(self):
        self._handle(self._get)


class RehearsalServer(ThreadingHTTPServer):
    def __init__(self, database_path: str | Path, port: int, seat_client: SeatClient | None = None):
        self.database_path = Path(database_path)
        self.seat_client = seat_client
        super().__init__(('127.0.0.1', port), RehearsalHandler)


def create_server(
    database_path: str | Path, port: int = 0, seat_client: SeatClient | None = None,
) -> RehearsalServer:
    with closing(open_database(database_path)) as database:
        initialize_revisions(database)
        initialize_takes(database)
        initialize_frames(database)
        initialize_frozen_frames(database)
        initialize_receipts(database)
        initialize_snapshots(database)
        initialize_builtin_routes(database)
        initialize_trials(database)
    return RehearsalServer(database_path, port, seat_client)


def _connect_seat(arguments) -> SeatClient | None:
    if arguments.seat_port is None:
        return None
    client = SeatClient(arguments.seat_host, arguments.seat_port)
    if client.probe():
        return client
    if arguments.seat_db is not None:
        # The seat stores its own database and keeps running after the console stops.
        command = [
            sys.executable, '-B', '-m', 'seat.service',
            '--db', str(arguments.seat_db), '--port', str(arguments.seat_port),
        ]
        subprocess.Popen(
            command, cwd=Path(__file__).resolve().parents[1],
            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            start_new_session=True,
        )
        deadline = time.monotonic() + 10.0
        while time.monotonic() < deadline:
            if client.probe():
                break
            time.sleep(0.05)
        else:
            raise SystemExit('the seat service did not start')
    return client


def main() -> None:
    parser = argparse.ArgumentParser(description='Run the rehearsal HTTP workbench on loopback')
    parser.add_argument('--db', type=Path, required=True, help='workspace SQLite file')
    parser.add_argument('--port', type=int, default=8765)
    parser.add_argument('--seat-host', default='127.0.0.1', help='seat-side trial service host')
    parser.add_argument('--seat-port', type=int, default=None, help='seat-side trial service port')
    parser.add_argument('--seat-db', type=Path, default=None,
                        help='seat-side SQLite file used to launch the seat service when absent')
    arguments = parser.parse_args()
    seat_client = _connect_seat(arguments)
    with create_server(arguments.db, arguments.port, seat_client) as server:
        print(f'Rehearsal HTTP listening on 127.0.0.1:{server.server_port}', flush=True)
        if seat_client is not None:
            print(f'Seat trial service at {seat_client.host}:{seat_client.port}', flush=True)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            return


if __name__ == '__main__':
    main()
