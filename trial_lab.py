from contextlib import contextmanager
from http.client import RemoteDisconnected
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
from queue import Queue
from tempfile import TemporaryDirectory
from threading import Lock, Thread

from tests.support import Client, route, serve


class ReplyLoss:
    def __init__(self):
        self._lock = Lock()
        self._next = {}

    def discard_next(self, method, path):
        captured = Queue(maxsize=1)
        with self._lock:
            key = (method, path)
            if key in self._next:
                raise ValueError("a drop is already armed for this request")
            self._next[key] = captured
        return captured

    def claim(self, method, path):
        with self._lock:
            return self._next.pop((method, path), None)


@contextmanager
def relay(upstream_port):
    loss = ReplyLoss()
    upstream = Client(upstream_port)

    class Handler(BaseHTTPRequestHandler):
        def forward(self):
            count = int(self.headers.get("Content-Length", "0"))
            body = self.rfile.read(count) if count else None
            captured = loss.claim(self.command, self.path)
            try:
                status, document = upstream.send(self.command, self.path, body)
            except OSError:
                self.close_connection = True
                return
            if captured is not None:
                captured.put_nowait((status, document))
                self.close_connection = True
                return
            content = json.dumps(document, allow_nan=False).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(content)))
            self.end_headers()
            self.wfile.write(content)

        do_GET = forward
        do_POST = forward

        def log_message(self, format, *args):
            pass

    with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
        worker = Thread(target=server.serve_forever, kwargs={"poll_interval": 0.02})
        worker.start()
        try:
            yield Client(server.server_port), loss
        finally:
            server.shutdown()
            worker.join()


def ok(result, expected=200):
    status, document = result
    if status != expected or document.get("status") != "ok":
        raise AssertionError((expected, status, document))
    return document


def prepare_rehearsal(client):
    revision = ok(client.post("/route_save", route("foldback", "outer")), 201)["revision_id"]
    take = ok(client.post("/open_take", {"revision_id": revision}), 201)["take_id"]
    key = {"take_id": take, "frame_id": 20}
    for source, sample in (("A", 100), ("B", 80)):
        ok(client.post("/frame_submit", {**key, "source": source, "sample": sample}))
    frame = ok(client.post("/frame_freeze", key))["frame"]
    params = {**key, "seat": "B", "mode": "normal"}
    start = ok(client.post("/monitor_get", {**params, "cue": -87}), 201)["receipt"]
    return frame, params, start


def check():
    with TemporaryDirectory() as scratch:
        database = Path(scratch) / "control.sqlite3"
        with serve(database) as console, relay(console.port) as (client, loss):
            frame, params, start = prepare_rehearsal(client)
            captured = loss.discard_next("POST", "/monitor_get")
            try:
                client.post("/monitor_get", {**params, "cue": -40})
            except RemoteDisconnected:
                pass
            else:
                raise AssertionError("the client received the armed reply")
            lost = ok(captured.get(timeout=5), 201)["receipt"]
            retarget = ok(client.post("/monitor_get", {**params, "cue": -80}), 201)["receipt"]
        receipt_id = lost["receipt_id"]
        with serve(database) as restarted:
            replay = ok(restarted.get(f"/receipt_get/{receipt_id}"))["receipt"]
            report = ok(restarted.post("/finish_take", {"take_id": frame["take_id"]}))
        actual = [item["sample"] for item in (start, lost, retarget)]
        if actual != [40, 87, 47] or replay != lost:
            raise AssertionError((actual, replay, lost))
        if report["frames"] != [{"frame": frame, "receipts": [start, lost, retarget]}]:
            raise AssertionError(report)
        print(json.dumps({"samples": actual, "replayed": replay, "closeout": report}, sort_keys=True))


if __name__ == "__main__":
    check()
