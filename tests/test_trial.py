import json
from http.client import RemoteDisconnected
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from tests.support import route, seat_link, serve, serve_seat
from trial_lab import ok, prepare_rehearsal, relay


class TrialTestCase(unittest.TestCase):
    def setUp(self):
        self.scratch = self.enterContext(TemporaryDirectory())
        self.console_db = Path(self.scratch) / 'control.sqlite3'
        self.seat_db = Path(self.scratch) / 'seat.sqlite3'

    def problem(self, result, status, code):
        actual_status, data = result
        self.assertEqual(actual_status, status, data)
        self.assertEqual(data['status'], code)
        return data

    def open_b_trial(self, console, params, start, request_id=1, cue=-40, max_step=20, expected=201):
        return ok(console.post('/monitor_trial', {
            'request_id': request_id,
            'take_id': params['take_id'],
            'frame_id': params['frame_id'],
            'seat': 'B',
            'start_receipt_id': start['receipt_id'],
            'mode': 'normal',
            'cue': cue,
            'max_step': max_step,
        }), expected)

    def step(self, seat, request_id, trial_id, plan_id):
        return seat.post('/trial_step', {
            'request_id': request_id, 'trial_id': trial_id, 'plan_id': plan_id,
        })

    def deliver(self, seat, request_id, trial_id, plan_id):
        return ok(self.step(seat, request_id, trial_id, plan_id))['step']


class TrialDrillTest(TrialTestCase):
    def test_rehearsal_drill(self):
        with serve_seat(self.seat_db) as seat:
            with serve(self.console_db, seat_link(seat.port)) as console:
                frame, params, start = prepare_rehearsal(console)
                take_id = params['take_id']
                self.assertEqual(start['sample'], 40)
                opened = self.open_b_trial(console, params, start)
                trial_id, plan1 = opened['trial_id'], opened['plan_id']
                self.assertEqual(opened['target_sample'], 87)

                step1 = self.deliver(seat, 1, trial_id, plan1)
                self.assertEqual((step1['sequence'], step1['sample'], step1['plan_id']), (1, 60, plan1))
                self.assertEqual(step1['frame'], frame)
                view = ok(console.get(f'/monitor_trial/{trial_id}'))['trial']
                self.assertEqual([step['sample'] for step in view['steps']], [60])
                self.assertEqual(view['state'], 'running')

                with relay(seat.port) as (proxy, loss):
                    captured = loss.discard_next('POST', '/trial_step')
                    try:
                        proxy.post('/trial_step', {'request_id': 2, 'trial_id': trial_id, 'plan_id': plan1})
                    except RemoteDisconnected:
                        pass
                    else:
                        raise AssertionError('the client received the armed reply')
                    lost = ok(captured.get(timeout=5))['step']
                self.assertEqual((lost['sequence'], lost['sample']), (2, 80))

                retarget = ok(console.post('/monitor_takeover', {
                    'request_id': 1, 'trial_id': trial_id, 'mode': 'normal', 'cue': -80,
                }))
                plan2 = retarget['plan_id']
                self.assertEqual(retarget['target_sample'], 47)
                view = ok(console.get(f'/monitor_trial/{trial_id}'))['trial']
                self.assertEqual([step['sample'] for step in view['steps']], [60, 80])

                self.problem(console.post('/monitor_get', {
                    'take_id': take_id, 'frame_id': params['frame_id'],
                    'seat': 'B', 'mode': 'normal', 'cue': 0,
                }), 409, 'waiting')
                self.problem(console.post('/finish_take', {'take_id': take_id}), 409, 'waiting')

            # The console is stopped; the seat keeps delivering the installed plan.
            step3 = self.deliver(seat, 3, trial_id, plan2)
            step4 = self.deliver(seat, 4, trial_id, plan2)
            self.assertEqual([step3['sample'], step4['sample']], [60, 47])
            self.assertEqual((step3['sequence'], step4['sequence']), (3, 4))
            self.assertEqual((step3['plan_id'], step4['plan_id']), (plan2, plan2))
            reclaim = self.deliver(seat, 2, trial_id, plan1)
            self.assertEqual(reclaim, lost)
            self.problem(self.step(seat, 5, trial_id, plan1), 409, 'frozen')

            with serve(self.console_db, seat_link(seat.port)) as console:
                view = ok(console.get(f'/monitor_trial/{trial_id}'))['trial']
                self.assertEqual(view['state'], 'complete')
                self.assertEqual([step['sample'] for step in view['steps']], [60, 80, 60, 47])
                self.assertEqual([step['plan_id'] for step in view['steps']], [plan1, plan1, plan2, plan2])
                report = ok(console.post('/finish_take', {'take_id': take_id}))
                self.assertEqual(report['trial'], [view])
                again = ok(console.post('/monitor_get', {
                    'take_id': take_id, 'frame_id': params['frame_id'],
                    'seat': 'B', 'mode': 'normal', 'cue': -87,
                }), 201)['receipt']
                self.assertEqual(again['sample'], 40)
                self.assertEqual(ok(console.post('/finish_take', {'take_id': take_id})), report)

            evidence = {
                'case_id': 'trial.rehearsal_drill',
                'cutoff_convention': 'installed',
                'delivered': [
                    {'sequence': step['sequence'], 'sample': step['sample'], 'plan_id': step['plan_id']}
                    for step in view['steps']
                ],
                'reclaimed_step': reclaim,
                'closeout_trial': report['trial'],
                'code_paths': ['trial/console.py', 'trial/storage.py', 'trial/seat_client.py',
                               'seat/core.py', 'seat/service.py', 'monitor/http_service.py',
                               'review/closeout.py'],
                'oracle': 'B starts at 40 toward 87 by 20: 60, 80 delivered (80 reply lost). '
                          'Retarget to 47 takes over from the seat-side last delivery 80: 60, 47. '
                          'Console verifies 60, 80, 60, 47 with plans 1, 1, 2, 2 after reconnecting.',
            }
            print('POINTWISE_SCENARIO ' + json.dumps(evidence, ensure_ascii=True, sort_keys=True), flush=True)


class TrialLifecycleTest(TrialTestCase):
    def test_pending_open_continuation_and_reclaim(self):
        with serve(self.console_db) as console:
            frame, params, start = prepare_rehearsal(console)
            take_id = params['take_id']
            pending = self.open_b_trial(console, params, start, expected=202)
            trial_id, plan1 = pending['trial_id'], pending['plan_id']
            self.assertEqual(pending['target_sample'], 87)
            again = self.open_b_trial(console, params, start, expected=202)
            self.assertEqual(again, pending)
            self.problem(console.post('/monitor_trial', {
                'request_id': 1, 'take_id': params['take_id'], 'frame_id': params['frame_id'],
                'seat': 'B', 'start_receipt_id': start['receipt_id'],
                'mode': 'normal', 'cue': -40, 'max_step': 10,
            }), 409, 'frozen')
            view = console.get(f'/monitor_trial/{trial_id}')
            self.assertEqual(view[0], 202)
            self.assertEqual(view[1]['trial']['state'], 'pending')
            self.problem(console.get('/monitor_trial/999'), 404, 'not_found')
            self.problem(console.post('/monitor_get', {
                'take_id': take_id, 'frame_id': params['frame_id'],
                'seat': 'B', 'mode': 'normal', 'cue': 0,
            }), 409, 'waiting')
            self.problem(console.post('/finish_take', {'take_id': take_id}), 409, 'waiting')

        with serve_seat(self.seat_db) as seat:
            with serve(self.console_db, seat_link(seat.port)) as console:
                opened = self.open_b_trial(console, params, start)
                self.assertEqual((opened['trial_id'], opened['plan_id']), (trial_id, plan1))
                self.assertEqual(self.open_b_trial(console, params, start), opened)
                view = ok(console.get(f'/monitor_trial/{trial_id}'))['trial']
                self.assertEqual(view['state'], 'running')
                for request_id, sample in ((2, 60), (3, 80), (4, 87)):
                    step = self.deliver(seat, request_id, trial_id, plan1)
                    self.assertEqual(step['sample'], sample)
                view = ok(console.get(f'/monitor_trial/{trial_id}'))['trial']
                self.assertEqual(view['state'], 'complete')
                report = ok(console.post('/finish_take', {'take_id': take_id}))
                self.assertEqual([step['sample'] for step in report['trial'][0]['steps']], [60, 80, 87])

    def test_retarget_after_old_target_reached_returns_409(self):
        with serve_seat(self.seat_db) as seat, serve(self.console_db, seat_link(seat.port)) as console:
            frame, params, start = prepare_rehearsal(console)
            opened = self.open_b_trial(console, params, start)
            trial_id, plan1 = opened['trial_id'], opened['plan_id']
            for request_id, sample in ((1, 60), (2, 80), (3, 87)):
                self.assertEqual(self.deliver(seat, request_id, trial_id, plan1)['sample'], sample)
            self.problem(console.post('/monitor_takeover', {
                'request_id': 9, 'trial_id': trial_id, 'mode': 'normal', 'cue': -80,
            }), 409, 'frozen')
            self.problem(self.step(seat, 4, trial_id, plan1), 409, 'frozen')
            reclaim = self.deliver(seat, 2, trial_id, plan1)
            self.assertEqual(reclaim['sample'], 80)
            view = ok(console.get(f'/monitor_trial/{trial_id}'))['trial']
            self.assertEqual(view['state'], 'complete')
            self.assertEqual([step['sample'] for step in view['steps']], [60, 80, 87])
            report = ok(console.post('/finish_take', {'take_id': params['take_id']}))
            self.assertEqual(report['trial'], [view])

    def test_retarget_after_single_step_goes_straight_to_target(self):
        with serve_seat(self.seat_db) as seat, serve(self.console_db, seat_link(seat.port)) as console:
            frame, params, start = prepare_rehearsal(console)
            opened = self.open_b_trial(console, params, start)
            trial_id, plan1 = opened['trial_id'], opened['plan_id']
            self.assertEqual(self.deliver(seat, 1, trial_id, plan1)['sample'], 60)
            retarget = ok(console.post('/monitor_takeover', {
                'request_id': 1, 'trial_id': trial_id, 'mode': 'normal', 'cue': -80,
            }))
            plan2 = retarget['plan_id']
            step = self.deliver(seat, 2, trial_id, plan2)
            self.assertEqual((step['sequence'], step['sample']), (2, 47))
            view = ok(console.get(f'/monitor_trial/{trial_id}'))['trial']
            self.assertEqual([step['sample'] for step in view['steps']], [60, 47])
            self.assertEqual(view['state'], 'complete')
            report = ok(console.post('/finish_take', {'take_id': params['take_id']}))
            self.assertEqual([step['plan_id'] for step in report['trial'][0]['steps']], [plan1, plan2])

    def test_cutoff_waits_for_the_new_plan_installation(self):
        with serve_seat(self.seat_db) as seat:
            seat_port = seat.port
            with serve(self.console_db, seat_link(seat_port)) as console:
                frame, params, start = prepare_rehearsal(console)
                opened = self.open_b_trial(console, params, start)
                trial_id, plan1 = opened['trial_id'], opened['plan_id']
                for request_id, sample in ((1, 60), (2, 80)):
                    self.assertEqual(self.deliver(seat, request_id, trial_id, plan1)['sample'], sample)
                retarget_body = {'request_id': 1, 'trial_id': trial_id, 'mode': 'normal', 'cue': -80}
        # Seat is down: the retarget pends and no new plan is installed.
        with serve(self.console_db, seat_link(seat_port)) as console:
            pending = console.post('/monitor_takeover', retarget_body)
            self.assertEqual(pending[0], 202)
            self.assertEqual(pending[1]['trial_id'], trial_id)
        with serve_seat(self.seat_db) as seat:
            # Before the new plan is installed the old 87 still has delivery eligibility.
            step = self.deliver(seat, 3, trial_id, plan1)
            self.assertEqual((step['sequence'], step['sample']), (3, 87))
            with serve(self.console_db, seat_link(seat.port)) as console:
                self.problem(console.post('/monitor_takeover', retarget_body), 409, 'frozen')
                view = ok(console.get(f'/monitor_trial/{trial_id}'))['trial']
                self.assertEqual(view['state'], 'complete')
                self.assertEqual([step['sample'] for step in view['steps']], [60, 80, 87])
                report = ok(console.post('/finish_take', {'take_id': params['take_id']}))
                self.assertEqual(report['trial'], [view])

    def test_monitor_get_protection_and_receipt_replay(self):
        with serve_seat(self.seat_db) as seat, serve(self.console_db, seat_link(seat.port)) as console:
            frame, params, start = prepare_rehearsal(console)
            take_id, frame_id = params['take_id'], params['frame_id']
            for source, sample in (('A', 100), ('B', 80)):
                ok(console.post('/frame_submit', {
                    'take_id': take_id, 'frame_id': 21, 'source': source, 'sample': sample,
                }))
            ok(console.post('/frame_freeze', {'take_id': take_id, 'frame_id': 21}))
            opened = self.open_b_trial(console, params, start)
            trial_id, plan1 = opened['trial_id'], opened['plan_id']
            for frame_choice in (frame_id, 21):
                self.problem(console.post('/monitor_get', {
                    'take_id': take_id, 'frame_id': frame_choice, 'seat': 'B', 'mode': 'normal', 'cue': 0,
                }), 409, 'waiting')
            other = ok(console.post('/monitor_get', {
                'take_id': take_id, 'frame_id': frame_id, 'seat': 'A', 'mode': 'normal', 'cue': 0,
            }), 201)['receipt']
            self.assertEqual(other['sample'], 127)
            self.assertEqual(ok(console.get(f"/receipt_get/{start['receipt_id']}"))['receipt'], start)
            for request_id in (1, 2, 3):
                self.deliver(seat, request_id, trial_id, plan1)
            settled = ok(console.post('/monitor_get', {
                'take_id': take_id, 'frame_id': frame_id, 'seat': 'B', 'mode': 'normal', 'cue': -87,
            }), 201)['receipt']
            self.assertEqual(settled['sample'], 40)
            ok(console.post('/finish_take', {'take_id': take_id}))

    def test_both_seats_closeout_lists_each_trial(self):
        with serve_seat(self.seat_db) as seat, serve(self.console_db, seat_link(seat.port)) as console:
            frame, params, start = prepare_rehearsal(console)
            take_id, frame_id = params['take_id'], params['frame_id']
            start_a = ok(console.post('/monitor_get', {
                'take_id': take_id, 'frame_id': frame_id, 'seat': 'A', 'mode': 'normal', 'cue': 0,
            }), 201)['receipt']
            self.assertEqual(start_a['sample'], 127)
            trial_b = self.open_b_trial(console, params, start, request_id=1)
            trial_a = ok(console.post('/monitor_trial', {
                'request_id': 2, 'take_id': take_id, 'frame_id': frame_id, 'seat': 'A',
                'start_receipt_id': start_a['receipt_id'], 'mode': 'normal', 'cue': -27, 'max_step': 20,
            }), 201)
            self.assertEqual(trial_a['target_sample'], 100)
            for seat_choice in ('A', 'B'):
                self.problem(console.post('/monitor_get', {
                    'take_id': take_id, 'frame_id': frame_id, 'seat': seat_choice,
                    'mode': 'normal', 'cue': 0,
                }), 409, 'waiting')
            for request_id, sample in ((1, 60), (2, 80), (3, 87)):
                self.assertEqual(self.deliver(seat, request_id, trial_b['trial_id'], trial_b['plan_id'])['sample'], sample)
            self.problem(console.post('/finish_take', {'take_id': take_id}), 409, 'waiting')
            for request_id, sample in ((4, 107), (5, 100)):
                self.assertEqual(self.deliver(seat, request_id, trial_a['trial_id'], trial_a['plan_id'])['sample'], sample)
            report = ok(console.post('/finish_take', {'take_id': take_id}))
            self.assertEqual([view['seat'] for view in report['trial']], ['B', 'A'])
            self.assertEqual(
                [[step['sample'] for step in view['steps']] for view in report['trial']],
                [[60, 80, 87], [107, 100]],
            )
            self.assertEqual([view['state'] for view in report['trial']], ['complete', 'complete'])
            self.assertEqual(ok(console.post('/finish_take', {'take_id': take_id})), report)

    def test_seat_reopens_with_its_original_database(self):
        with serve_seat(self.seat_db) as seat, serve(self.console_db, seat_link(seat.port)) as console:
            frame, params, start = prepare_rehearsal(console)
            opened = self.open_b_trial(console, params, start)
            trial_id, plan1 = opened['trial_id'], opened['plan_id']
            self.assertEqual(self.deliver(seat, 1, trial_id, plan1)['sample'], 60)
        with serve_seat(self.seat_db) as seat:
            state = ok(seat.get(f'/seat_trial/{trial_id}'))
            self.assertEqual([step['sample'] for step in state['steps']], [60])
            step = self.deliver(seat, 2, trial_id, plan1)
            self.assertEqual((step['sequence'], step['sample']), (2, 80))
            with serve(self.console_db, seat_link(seat.port)) as console:
                view = ok(console.get(f'/monitor_trial/{trial_id}'))['trial']
                self.assertEqual([step['sample'] for step in view['steps']], [60, 80])

    def test_target_already_reached_arrives_without_steps(self):
        with serve_seat(self.seat_db) as seat, serve(self.console_db, seat_link(seat.port)) as console:
            frame, params, start = prepare_rehearsal(console)
            opened = self.open_b_trial(console, params, start, cue=-87)
            trial_id, plan1 = opened['trial_id'], opened['plan_id']
            self.assertEqual(opened['target_sample'], 40)
            view = ok(console.get(f'/monitor_trial/{trial_id}'))['trial']
            self.assertEqual((view['state'], view['steps']), ('complete', []))
            self.problem(self.step(seat, 1, trial_id, plan1), 409, 'frozen')
            report = ok(console.post('/finish_take', {'take_id': params['take_id']}))
            self.assertEqual(report['trial'], [view])

        with serve_seat(self.seat_db) as seat, serve(self.console_db, seat_link(seat.port)) as console:
            frame, params, start = prepare_rehearsal(console)
            opened = self.open_b_trial(console, params, start, request_id=2)
            trial_id, plan1 = opened['trial_id'], opened['plan_id']
            self.assertEqual(self.deliver(seat, 1, trial_id, plan1)['sample'], 60)
            retarget = ok(console.post('/monitor_takeover', {
                'request_id': 1, 'trial_id': trial_id, 'mode': 'normal', 'cue': -67,
            }))
            self.assertEqual(retarget['target_sample'], 60)
            self.problem(self.step(seat, 2, trial_id, retarget['plan_id']), 409, 'frozen')
            view = ok(console.get(f'/monitor_trial/{trial_id}'))['trial']
            self.assertEqual(view['state'], 'complete')
            self.assertEqual([step['sample'] for step in view['steps']], [60])
            report = ok(console.post('/finish_take', {'take_id': params['take_id']}))
            self.assertEqual(report['trial'], [view])

    def test_validation_and_unknown_references(self):
        with serve_seat(self.seat_db) as seat, serve(self.console_db, seat_link(seat.port)) as console:
            frame, params, start = prepare_rehearsal(console)
            take_id, frame_id = params['take_id'], params['frame_id']
            base = {
                'request_id': 1, 'take_id': take_id, 'frame_id': frame_id, 'seat': 'B',
                'start_receipt_id': start['receipt_id'], 'mode': 'normal', 'cue': -40, 'max_step': 20,
            }
            for patch in (
                {'request_id': 0}, {'max_step': 0}, {'max_step': '20'}, {'cue': 128},
                {'mode': 'loud'}, {'seat': 'C'},
            ):
                with self.subTest(patch=patch):
                    self.problem(console.post('/monitor_trial', {**base, **patch}), 400, 'invalid')
            self.problem(console.post('/monitor_trial', {**base, 'take_id': 999}), 404, 'not_found')
            self.problem(console.post('/monitor_trial', {**base, 'frame_id': 99}), 409, 'waiting')
            self.problem(
                console.post('/monitor_trial', {**base, 'start_receipt_id': 999}), 404, 'not_found',
            )
            start_a = ok(console.post('/monitor_get', {
                'take_id': take_id, 'frame_id': frame_id, 'seat': 'A', 'mode': 'normal', 'cue': 0,
            }), 201)['receipt']
            self.problem(console.post('/monitor_trial', {
                **base, 'start_receipt_id': start_a['receipt_id'],
            }), 400, 'invalid')

            opened = self.open_b_trial(console, params, start)
            trial_id, plan1 = opened['trial_id'], opened['plan_id']
            self.problem(console.post('/monitor_trial', {**base, 'request_id': 2}), 409, 'frozen')
            self.problem(console.post('/monitor_takeover', {
                'request_id': 3, 'trial_id': 999, 'mode': 'normal', 'cue': 0,
            }), 404, 'not_found')
            self.problem(console.post('/monitor_takeover', {
                'request_id': 3, 'trial_id': trial_id, 'mode': 'loud', 'cue': 0,
            }), 400, 'invalid')
            self.problem(self.step(seat, 1, 999, plan1), 404, 'not_found')
            self.problem(self.step(seat, 1, trial_id, 999), 404, 'not_found')
            self.assertEqual(self.deliver(seat, 1, trial_id, plan1)['sample'], 60)
            self.problem(self.step(seat, 1, trial_id, plan1 + 1), 409, 'frozen')
            self.problem(console.get('/monitor_trial/abc'), 400, 'invalid')
            self.problem(console.get('/monitor_trial/999'), 404, 'not_found')

            for request_id, sample in ((2, 80), (3, 87)):
                self.deliver(seat, request_id, trial_id, plan1)
            ok(console.post('/finish_take', {'take_id': take_id}))
            self.problem(console.post('/monitor_trial', {**base, 'request_id': 5}), 409, 'frozen')


class TrialDrillFixtureTest(TrialTestCase):
    def test_second_retarget_is_rejected(self):
        with serve_seat(self.seat_db) as seat, serve(self.console_db, seat_link(seat.port)) as console:
            frame, params, start = prepare_rehearsal(console)
            opened = self.open_b_trial(console, params, start)
            trial_id, plan1 = opened['trial_id'], opened['plan_id']
            first = ok(console.post('/monitor_takeover', {
                'request_id': 1, 'trial_id': trial_id, 'mode': 'normal', 'cue': -80,
            }))
            self.assertEqual(first['target_sample'], 47)
            self.problem(console.post('/monitor_takeover', {
                'request_id': 2, 'trial_id': trial_id, 'mode': 'normal', 'cue': -70,
            }), 409, 'frozen')
            replay = ok(console.post('/monitor_takeover', {
                'request_id': 1, 'trial_id': trial_id, 'mode': 'normal', 'cue': -80,
            }))
            self.assertEqual(replay, first)
            self.problem(console.post('/monitor_takeover', {
                'request_id': 1, 'trial_id': trial_id, 'mode': 'normal', 'cue': -70,
            }), 409, 'frozen')
