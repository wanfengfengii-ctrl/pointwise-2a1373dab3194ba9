import http.client
import json


class SeatUnreachable(Exception):
    """The seat service did not produce a usable answer."""


class SeatConflict(Exception):
    """The seat service rejected the plan installation with a 409."""


class SeatNotFound(Exception):
    """The seat service does not know the requested trial."""


class SeatClient:
    """Console-side handle for the loopback HTTP handover to the seat service."""

    def __init__(self, host: str, port: int, timeout: float = 3.0):
        self.host = host
        self.port = port
        self.timeout = timeout

    def _exchange(self, method: str, path: str, payload: dict | None) -> tuple[int, dict]:
        connection = http.client.HTTPConnection(self.host, self.port, timeout=self.timeout)
        try:
            body = None if payload is None else json.dumps(payload)
            headers = {} if payload is None else {'Content-Type': 'application/json'}
            connection.request(method, path, body, headers)
            with connection.getresponse() as response:
                raw = response.read()
            return response.status, json.loads(raw.decode('utf-8'))
        except (OSError, http.client.HTTPException, ValueError) as error:
            raise SeatUnreachable(f'the seat service did not answer: {error}') from error
        finally:
            connection.close()

    def probe(self) -> bool:
        """Any structured answer, even a 404, proves the seat service is up."""
        try:
            self._exchange('GET', '/seat_trial/1', None)
        except SeatUnreachable:
            return False
        return True

    def install_plan(self, payload: dict) -> dict:
        status, document = self._exchange('POST', '/seat_plan', payload)
        if status == 200:
            return document
        if status == 409:
            raise SeatConflict(document.get('message', 'the seat rejected the plan'))
        if status == 404:
            raise SeatNotFound(document.get('message', 'the seat does not know the trial'))
        raise RuntimeError(f'unexpected seat answer {status}: {document}')

    def fetch_trial(self, trial_id: int) -> dict:
        status, document = self._exchange('GET', f'/seat_trial/{trial_id}', None)
        if status == 200:
            return document
        if status == 404:
            raise SeatNotFound(document.get('message', 'the seat does not know the trial'))
        raise RuntimeError(f'unexpected seat answer {status}: {document}')
