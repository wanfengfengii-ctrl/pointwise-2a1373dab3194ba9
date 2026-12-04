import argparse
from contextlib import closing
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path

from routing.storage import BusinessError, open_database, positive_id, read_transaction
from seat.core import install_plan, trial_state_document, trial_step
from seat.storage import initialize_seat


MAX_BODY_BYTES = 65536
ERROR_STATUS = {'invalid': 400, 'not_found': 404, 'waiting': 409, 'frozen': 409}


def _path_id(segment: str, field: str) -> int:
    if len(segment) > 19 or not segment.isascii() or not segment.isdecimal():
        raise BusinessError('invalid', f'invalid {field}')
    return positive_id(int(segment), field)


class SeatHandler(BaseHTTPRequestHandler):
    def _response(self, http_status: int, payload: dict) -> None:
        content = json.dumps(payload, allow_nan=False).encode('utf-8')
        self.send_response(http_status)
        self.send_header('Content-Type', 'application/json; charset=utf-8')
        self.send_header('Content-Length', str(len(content)))
        self.end_headers()
        self.wfile.write(content)

    def log_request(self, code='-', size='-'):
        # The trial client receives the structured status for each seat operation.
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
            body = json.loads(raw.decode('utf-8'))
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
        path = self._path()
        if path == '/trial_step':
            return 200, {'step': trial_step(database, self._json_body())}
        if path == '/seat_plan':
            return 200, install_plan(database, self._json_body())
        raise BusinessError('not_found', 'unknown operation')

    def _get(self, database):
        base, _, segment = self._path().rpartition('/')
        if base == '/seat_trial':
            with read_transaction(database):
                return 200, trial_state_document(database, _path_id(segment, 'trial_id'))
        raise BusinessError('not_found', 'unknown operation')

    def do_POST(self):
        self._handle(self._post)

    def do_GET(self):
        self._handle(self._get)


class SeatServer(ThreadingHTTPServer):
    def __init__(self, database_path: str | Path, port: int):
        self.database_path = Path(database_path)
        super().__init__(('127.0.0.1', port), SeatHandler)


def create_seat_server(database_path: str | Path, port: int = 0) -> SeatServer:
    with closing(open_database(database_path)) as database:
        initialize_seat(database)
    return SeatServer(database_path, port)


def main() -> None:
    parser = argparse.ArgumentParser(description='Run the seat-side trial service on loopback')
    parser.add_argument('--db', type=Path, required=True, help='seat-side SQLite file')
    parser.add_argument('--port', type=int, default=8766)
    arguments = parser.parse_args()
    with create_seat_server(arguments.db, arguments.port) as server:
        print(f'Seat trial service listening on 127.0.0.1:{server.server_port}', flush=True)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            return


if __name__ == '__main__':
    main()
