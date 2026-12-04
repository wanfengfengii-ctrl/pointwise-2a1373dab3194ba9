import json
import sqlite3

from mix.monitor_modes import MonitorMode, render_monitor_sample
from monitor.receipts import receipt_get
from monitor.requests import parse_monitor_request
from monitor.seats import resolve_monitor_seat
from review.snapshots import get_closeout_snapshot
from routing.storage import BusinessError, positive_id, write_transaction
from takes.freeze import FrozenFrameRef, get_frozen_frame_ref
from takes.sessions import get_take
from trial.seat_client import SeatClient, SeatConflict, SeatNotFound, SeatUnreachable
from trial.storage import (
    Trial,
    complete_request,
    find_trial_by_seat,
    get_plan,
    get_plan_by_index,
    get_request,
    get_trial,
    insert_plan,
    insert_request,
    insert_step_if_absent,
    insert_trial,
    list_plans,
    list_steps,
    list_take_trials,
    mark_plan_installed,
    pending_requests_for_trial,
    retarget_request_for_trial,
)


def _canonical(body: dict) -> str:
    return json.dumps(body, sort_keys=True)


def _frame_ref(trial: Trial) -> FrozenFrameRef:
    return FrozenFrameRef(trial.take_id, trial.frame_id, trial.revision_id, trial.frame_sequence)


def _frame_document(trial: Trial) -> dict:
    return {
        'take_id': trial.take_id,
        'frame_id': trial.frame_id,
        'revision_id': trial.revision_id,
        'sequence': trial.frame_sequence,
    }


def _trial_state(database: sqlite3.Connection, trial_id: int) -> str:
    installed = [plan for plan in list_plans(database, trial_id) if plan.installed]
    if not installed:
        return 'pending'
    current = max(installed, key=lambda plan: plan.plan_index)
    return 'complete' if current.arrived else 'running'


def _step_document(trial: Trial, step) -> dict:
    return {
        'trial_id': step.trial_id,
        'plan_id': step.plan_id,
        'sequence': step.sequence,
        'sample': step.sample,
        'frame': _frame_document(trial),
    }


def trial_view(database: sqlite3.Connection, trial_id: int) -> dict:
    trial = get_trial(database, trial_id)
    return {
        'trial_id': trial.trial_id,
        'seat': trial.seat,
        'start_receipt_id': trial.start_receipt_id,
        'frame': _frame_document(trial),
        'state': _trial_state(database, trial_id),
        'steps': [_step_document(trial, step) for step in list_steps(database, trial_id)],
    }


def merge_seat_state(database: sqlite3.Connection, trial_id: int, document: dict) -> None:
    """Record the seat-side plans and deliveries the console has now verified."""
    if document.get('trial_id') != trial_id:
        raise RuntimeError('the seat answered about another trial')
    for plan_document in document['plans']:
        plan = get_plan(database, plan_document['plan_id'])
        if plan is None or plan.trial_id != trial_id:
            raise RuntimeError('the seat reported a plan the console never issued')
        mark_plan_installed(
            database, plan.plan_id,
            arrived=bool(plan_document['arrived']),
            cutoff=bool(plan_document['cutoff']),
            base_sample=plan_document['base_sample'],
        )
    for step_document in document['steps']:
        insert_step_if_absent(
            database, trial_id, step_document['sequence'], step_document['plan_id'], step_document['sample'],
        )
    for request in pending_requests_for_trial(database, trial_id):
        plan = get_plan(database, request.plan_id)
        if plan is not None and plan.installed:
            outcome = {'trial_id': trial_id, 'plan_id': plan.plan_id, 'target_sample': plan.target_sample}
            complete_request(
                database, request.endpoint, request.request_id, outcome,
                201 if request.endpoint == 'open' else 200,
            )


def try_sync(database: sqlite3.Connection, seat_client: SeatClient | None, trial_id: int) -> bool:
    """Pull the seat-side trial state into the console; False when the seat cannot answer."""
    if seat_client is None:
        return False
    try:
        document = seat_client.fetch_trial(trial_id)
    except (SeatUnreachable, SeatNotFound):
        return False
    merge_seat_state(database, trial_id, document)
    return True


def _install(seat_client: SeatClient | None, payload: dict) -> dict:
    if seat_client is None:
        raise SeatUnreachable('no seat service is configured')
    return seat_client.install_plan(payload)


def _install_payload(database: sqlite3.Connection, trial_id: int, plan_id: int) -> dict:
    trial = get_trial(database, trial_id)
    plan = get_plan(database, plan_id)
    payload = {
        'trial_id': trial_id,
        'plan_id': plan_id,
        'plan_index': plan.plan_index,
        'mode': plan.mode,
        'cue': plan.cue,
        'target_sample': plan.target_sample,
    }
    if plan.plan_index == 1:
        payload.update({
            'take_id': trial.take_id,
            'frame_id': trial.frame_id,
            'revision_id': trial.revision_id,
            'frame_sequence': trial.frame_sequence,
            'seat': trial.seat,
            'start_receipt_id': trial.start_receipt_id,
            'max_step': trial.max_step,
            'base_sample': plan.base_sample,
        })
    return payload


def _parse_mode(body: dict) -> MonitorMode:
    try:
        return MonitorMode(body.get('mode'))
    except ValueError as error:
        raise BusinessError('invalid', 'mode must be normal or no_self') from error


def _create_trial(database: sqlite3.Connection, body: dict) -> tuple[int, int]:
    request = parse_monitor_request(body)
    start_receipt_id = positive_id(body.get('start_receipt_id'), 'start_receipt_id')
    max_step = positive_id(body.get('max_step'), 'max_step')
    get_take(database, request.take_id)
    if get_closeout_snapshot(database, request.take_id) is not None:
        raise BusinessError('frozen', 'the take is already finished')
    frame = get_frozen_frame_ref(database, request.take_id, request.frame_id)
    if frame is None:
        raise BusinessError('waiting', 'the frame has not been frozen')
    seat = resolve_monitor_seat(database, frame, request.seat)
    receipt = receipt_get(database, start_receipt_id)
    if receipt.frame.take_id != frame.take_id or receipt.frame.frame_id != frame.frame_id \
            or receipt.seat != seat:
        raise BusinessError('invalid', 'start_receipt_id is not a verified receipt for this frame and seat')
    if find_trial_by_seat(database, request.take_id, seat) is not None:
        raise BusinessError('frozen', 'the seat already opened a trial on this take')
    target = render_monitor_sample(database, frame, seat, request.mode, request.cue).sample
    trial_id = insert_trial(database, frame, seat, start_receipt_id, max_step)
    plan_id = insert_plan(
        database, trial_id, 1, request.mode.value, request.cue, target,
        base_sample=receipt.sample, arrived=receipt.sample == target,
    )
    return trial_id, plan_id


def open_trial(
    database: sqlite3.Connection, seat_client: SeatClient | None, body: dict,
) -> tuple[int, dict]:
    request_id = positive_id(body.get('request_id'), 'request_id')
    params = _canonical(body)
    with write_transaction(database):
        record = get_request(database, 'open', request_id)
        if record is not None and record.params != params:
            raise BusinessError('frozen', 'request_id was already used with different parameters')
        if record is not None and record.state == 'done':
            return record.http_status, json.loads(record.result)
        if record is None:
            trial_id, plan_id = _create_trial(database, body)
            insert_request(database, 'open', request_id, params, trial_id, plan_id)
        else:
            trial_id, plan_id = record.trial_id, record.plan_id
        payload = _install_payload(database, trial_id, plan_id)
        outcome = {
            'trial_id': trial_id,
            'plan_id': plan_id,
            'target_sample': get_plan(database, plan_id).target_sample,
        }
    try:
        document = _install(seat_client, payload)
    except SeatUnreachable:
        return 202, outcome
    with write_transaction(database):
        merge_seat_state(database, trial_id, document)
        complete_request(database, 'open', request_id, outcome, 201)
    return 201, outcome


def retarget_trial(
    database: sqlite3.Connection, seat_client: SeatClient | None, body: dict,
) -> tuple[int, dict]:
    request_id = positive_id(body.get('request_id'), 'request_id')
    params = _canonical(body)
    with write_transaction(database):
        record = get_request(database, 'retarget', request_id)
        if record is not None and record.params != params:
            raise BusinessError('frozen', 'request_id was already used with different parameters')
        if record is not None and record.state == 'done':
            return record.http_status, json.loads(record.result)
        if record is None:
            trial_id = positive_id(body.get('trial_id'), 'trial_id')
            trial = get_trial(database, trial_id)
            if trial is None:
                raise BusinessError('not_found', 'trial does not exist')
            mode = _parse_mode(body)
            cue = body.get('cue')
            if type(cue) is not int or not -128 <= cue <= 127:
                raise BusinessError('invalid', 'cue must be an integer in [-128, 127]')
            state = _trial_state(database, trial_id)
            if state == 'complete':
                raise BusinessError('frozen', 'the previous target was already reached')
            if state == 'pending':
                raise BusinessError('waiting', 'the trial plan has not been installed')
            if get_plan_by_index(database, trial_id, 2) is not None \
                    or retarget_request_for_trial(database, trial_id) is not None:
                raise BusinessError('frozen', 'the target was already changed once')
            target = render_monitor_sample(database, _frame_ref(trial), trial.seat, mode, cue).sample
            plan_id = insert_plan(database, trial_id, 2, mode.value, cue, target, base_sample=None, arrived=False)
            insert_request(database, 'retarget', request_id, params, trial_id, plan_id)
        else:
            trial_id, plan_id = record.trial_id, record.plan_id
            if _trial_state(database, trial_id) == 'complete':
                raise BusinessError('frozen', 'the previous target was already reached')
        payload = _install_payload(database, trial_id, plan_id)
        outcome = {
            'trial_id': trial_id,
            'plan_id': plan_id,
            'target_sample': get_plan(database, plan_id).target_sample,
        }
    try:
        document = _install(seat_client, payload)
    except SeatUnreachable:
        return 202, outcome
    except SeatConflict as error:
        with write_transaction(database):
            try_sync(database, seat_client, trial_id)
        raise BusinessError('frozen', 'the previous target was already reached') from error
    with write_transaction(database):
        merge_seat_state(database, trial_id, document)
        complete_request(database, 'retarget', request_id, outcome, 200)
    return 200, outcome


def query_trial(
    database: sqlite3.Connection, seat_client: SeatClient | None, trial_id: int,
) -> tuple[int, dict]:
    positive_id(trial_id, 'trial_id')
    with write_transaction(database):
        if get_trial(database, trial_id) is None:
            raise BusinessError('not_found', 'trial does not exist')
        synced = True
        if _trial_state(database, trial_id) != 'complete':
            synced = try_sync(database, seat_client, trial_id)
        view = trial_view(database, trial_id)
    if view['state'] == 'complete':
        return 200, {'trial': view}
    if not synced or view['state'] == 'pending':
        return 202, {'trial': view}
    return 200, {'trial': view}


def guard_seat_available(
    database: sqlite3.Connection, seat_client: SeatClient | None, take_id: int, seat: str,
) -> None:
    """Reject a normal first-issue while this take and seat has an unsettled trial."""
    trial = find_trial_by_seat(database, take_id, seat)
    if trial is None:
        return
    if _trial_state(database, trial.trial_id) != 'complete':
        try_sync(database, seat_client, trial.trial_id)
    if _trial_state(database, trial.trial_id) != 'complete':
        raise BusinessError('waiting', 'the seat has an unsettled monitor trial on this take')


def settled_trial_views(
    database: sqlite3.Connection, seat_client: SeatClient | None, take_id: int,
) -> list[dict]:
    """Verified final views of every trial on the take; 409 while any is unsettled."""
    trials = list_take_trials(database, take_id)
    for trial in trials:
        if _trial_state(database, trial.trial_id) != 'complete':
            try_sync(database, seat_client, trial.trial_id)
    views = []
    for trial in trials:
        if _trial_state(database, trial.trial_id) != 'complete':
            raise BusinessError('waiting', 'a monitor trial on this take has not been verified complete')
        views.append(trial_view(database, trial.trial_id))
    return views
