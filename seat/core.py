import sqlite3

from mix.cues import validate_cue_sample
from routing.sources import text_name
from routing.storage import BusinessError, positive_id, write_transaction
from seat.storage import (
    SeatStep,
    get_seat_plan,
    get_seat_plan_by_index,
    get_seat_step,
    get_seat_trial,
    get_step_request,
    insert_seat_plan,
    insert_seat_step,
    insert_seat_trial,
    insert_step_request,
    last_step_of_plan,
    last_step_of_trial,
    list_seat_plans,
    list_seat_steps,
    mark_seat_plan,
)


def _sample(value, field: str) -> int:
    if type(value) is not int or not -128 <= value <= 127:
        raise BusinessError('invalid', f'{field} must be an integer in [-128, 127]')
    return value


def _mode(value) -> str:
    if value not in ('normal', 'no_self'):
        raise BusinessError('invalid', 'mode must be normal or no_self')
    return value


def _frame_document(trial) -> dict:
    return {
        'take_id': trial.take_id,
        'frame_id': trial.frame_id,
        'revision_id': trial.revision_id,
        'sequence': trial.frame_sequence,
    }


def _step_document(trial, step) -> dict:
    return {
        'trial_id': step.trial_id,
        'plan_id': step.plan_id,
        'sequence': step.sequence,
        'sample': step.sample,
        'frame': _frame_document(trial),
    }


def trial_state_document(database: sqlite3.Connection, trial_id: int) -> dict:
    trial = get_seat_trial(database, trial_id)
    if trial is None:
        raise BusinessError('not_found', 'trial does not exist')
    plans = [
        {
            'plan_id': plan.plan_id,
            'plan_index': plan.plan_index,
            'mode': plan.mode,
            'cue': plan.cue,
            'target_sample': plan.target_sample,
            'base_sample': plan.base_sample,
            'arrived': plan.arrived,
            'cutoff': plan.cutoff,
        }
        for plan in list_seat_plans(database, trial_id)
    ]
    steps = [
        {
            'plan_id': step.plan_id,
            'sequence': step.sequence,
            'sample': step.sample,
            'request_id': step.request_id,
        }
        for step in list_seat_steps(database, trial_id)
    ]
    return {'trial_id': trial_id, 'plans': plans, 'steps': steps}


def _same_first_install(trial, plan, body: dict) -> bool:
    return (
        plan.plan_id == body.get('plan_id')
        and plan.mode == body.get('mode')
        and plan.cue == body.get('cue')
        and plan.target_sample == body.get('target_sample')
        and plan.base_sample == body.get('base_sample')
        and trial.take_id == body.get('take_id')
        and trial.frame_id == body.get('frame_id')
        and trial.revision_id == body.get('revision_id')
        and trial.frame_sequence == body.get('frame_sequence')
        and trial.seat == body.get('seat')
        and trial.start_receipt_id == body.get('start_receipt_id')
        and trial.max_step == body.get('max_step')
    )


def install_plan(database: sqlite3.Connection, body: dict) -> dict:
    """Install a console-issued plan; the new target's installation cuts off old steps."""
    trial_id = positive_id(body.get('trial_id'), 'trial_id')
    positive_id(body.get('plan_id'), 'plan_id')
    plan_index = body.get('plan_index')
    if plan_index not in (1, 2):
        raise BusinessError('invalid', 'plan_index must be 1 or 2')
    mode = _mode(body.get('mode'))
    cue = validate_cue_sample(body.get('cue'))
    target = _sample(body.get('target_sample'), 'target_sample')
    with write_transaction(database):
        if plan_index == 1:
            trial = get_seat_trial(database, trial_id)
            if trial is not None:
                plan = get_seat_plan_by_index(database, trial_id, 1)
                if not _same_first_install(trial, plan, body):
                    raise BusinessError('frozen', 'the trial is already installed with different parameters')
                return trial_state_document(database, trial_id)
            take_id = positive_id(body.get('take_id'), 'take_id')
            frame_id = positive_id(body.get('frame_id'), 'frame_id')
            revision_id = positive_id(body.get('revision_id'), 'revision_id')
            frame_sequence = positive_id(body.get('frame_sequence'), 'frame_sequence')
            start_receipt_id = positive_id(body.get('start_receipt_id'), 'start_receipt_id')
            max_step = positive_id(body.get('max_step'), 'max_step')
            try:
                seat = text_name(body.get('seat'), 'seat')
            except ValueError as error:
                raise BusinessError('invalid', str(error)) from error
            base = _sample(body.get('base_sample'), 'base_sample')
            insert_seat_trial(
                database, trial_id, take_id, frame_id, revision_id, frame_sequence,
                seat, start_receipt_id, max_step,
            )
            insert_seat_plan(
                database, body['plan_id'], trial_id, 1, mode, cue, target, base, arrived=base == target,
            )
            return trial_state_document(database, trial_id)

        trial = get_seat_trial(database, trial_id)
        if trial is None:
            raise BusinessError('not_found', 'trial does not exist')
        existing = get_seat_plan_by_index(database, trial_id, 2)
        if existing is not None:
            if existing.plan_id != body.get('plan_id') \
                    or (existing.mode, existing.cue, existing.target_sample) != (mode, cue, target):
                raise BusinessError('frozen', 'the new target is already installed with different parameters')
            return trial_state_document(database, trial_id)
        first = get_seat_plan_by_index(database, trial_id, 1)
        if first.arrived:
            raise BusinessError('frozen', 'the previous target was already reached')
        last = last_step_of_trial(database, trial_id)
        base = last.sample if last is not None else first.base_sample
        mark_seat_plan(database, first.plan_id, cutoff=True)
        insert_seat_plan(database, body['plan_id'], trial_id, 2, mode, cue, target, base, arrived=base == target)
        return trial_state_document(database, trial_id)


def trial_step(database: sqlite3.Connection, body: dict) -> dict:
    """Deliver the next level of an installed plan, or re-claim a delivered one by request_id."""
    request_id = positive_id(body.get('request_id'), 'request_id')
    trial_id = positive_id(body.get('trial_id'), 'trial_id')
    plan_id = positive_id(body.get('plan_id'), 'plan_id')
    with write_transaction(database):
        prior = get_step_request(database, request_id)
        if prior is not None:
            if prior['trial_id'] != trial_id or prior['plan_id'] != plan_id:
                raise BusinessError('frozen', 'request_id was already used with different parameters')
            step = get_seat_step(database, trial_id, prior['sequence'])
            return _step_document(get_seat_trial(database, trial_id), step)
        trial = get_seat_trial(database, trial_id)
        if trial is None:
            raise BusinessError('not_found', 'trial does not exist')
        plan = get_seat_plan(database, plan_id)
        if plan is None or plan.trial_id != trial_id:
            raise BusinessError('not_found', 'plan does not exist for the trial')
        if plan.cutoff:
            raise BusinessError('frozen', 'the plan was cut off when the new target was installed')
        if plan.arrived:
            raise BusinessError('frozen', 'the plan already reached its target')
        last_in_plan = last_step_of_plan(database, plan_id)
        current = last_in_plan.sample if last_in_plan is not None else plan.base_sample
        delta = plan.target_sample - current
        move = min(trial.max_step, abs(delta))
        following = current + move if delta > 0 else current - move
        last_in_trial = last_step_of_trial(database, trial_id)
        sequence = 1 if last_in_trial is None else last_in_trial.sequence + 1
        insert_seat_step(database, trial_id, sequence, plan_id, following, request_id)
        insert_step_request(database, request_id, trial_id, plan_id, sequence)
        if following == plan.target_sample:
            mark_seat_plan(database, plan_id, arrived=True)
        return _step_document(trial, SeatStep(trial_id, sequence, plan_id, following, request_id))
