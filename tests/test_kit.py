import json
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from service.application import Application
from service.domain import kit, workflow
from service.errors import ServiceError

POOL_DOCUMENT = json.loads(Path('fixtures/gauge-pool.json').read_text(encoding='utf-8'))


def pool_payload(**overrides):
    return dict(POOL_DOCUMENT, **overrides)


class KitPlanningTests(unittest.TestCase):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.app = Application(Path(folder.name) / 'kit.db', workflow.configure, workflow.ACTIONS)
        self.app.dispatch('register-gauge-pool', POOL_DOCUMENT)

    def plan(self, box, target=None):
        data = {'pool': POOL_DOCUMENT['pool'], 'box': box}
        if target is not None:
            data['target'] = target
        return self.app.dispatch('plan-repair-kit', data)[0]

    def test_pool_registration_is_idempotent_and_validates_twelve_gauges(self):
        repeated = self.app.dispatch('register-gauge-pool', POOL_DOCUMENT)[0]
        self.assertFalse(repeated['created'])
        broken = pool_payload(gauges=POOL_DOCUMENT['gauges'][:11])
        with self.assertRaises(ServiceError) as caught:
            self.app.dispatch('register-gauge-pool', broken)
        self.assertEqual(caught.exception.status, 422)

    def test_readings_must_be_booleans_for_eight_forms(self):
        gauges = [dict(entry, readings=['yes'] * 8) for entry in POOL_DOCUMENT['gauges']]
        with self.assertRaises(ServiceError) as caught:
            self.app.dispatch('register-gauge-pool', pool_payload(pool='other-pool', gauges=gauges))
        self.assertEqual(caught.exception.code, 'invalid_action_input')

    def test_pool_identifier_is_immutable(self):
        changed = pool_payload(gauges=[dict(entry, readings=[not bit for bit in entry['readings']])
                                       for entry in POOL_DOCUMENT['gauges']])
        with self.assertRaises(ServiceError) as caught:
            self.app.dispatch('register-gauge-pool', changed)
        self.assertEqual(caught.exception.code, 'gauge_pool_conflict')

    def test_kit_holds_exactly_five_distinct_gauges(self):
        result = self.plan('cart-1', target='f2')
        self.assertEqual(len(result['gauges']), kit.KIT_CAPACITY)
        self.assertEqual(len(set(result['gauges'])), kit.KIT_CAPACITY)
        self.assertEqual(result['repairable_count'], 3)
        self.assertIn('f2', result['repairable_forms'])

    def test_emergency_target_is_guaranteed_without_sacrificing_patrol_coverage(self):
        emergency = self.plan('cart-2', target='f2')
        self.assertTrue(emergency['target_guaranteed'])
        self.assertEqual(emergency['repairable_forms'], ['f1', 'f2', 'f3'])
        patrol = self.plan('cart-3')
        self.assertEqual(patrol['repairable_count'], emergency['repairable_count'])
        self.assertEqual(patrol['pareto_options'], emergency['pareto_options'])

    def test_unattainable_target_falls_back_to_the_widest_pareto_kit(self):
        result = self.plan('cart-4', target='f0')
        self.assertFalse(result['target_guaranteed'])
        self.assertEqual(result['target'], 'f0')
        self.assertEqual(len(result['repairable_forms']), 3)

    def test_pareto_front_keeps_both_repair_teams_opportunities(self):
        result = self.plan('cart-5', target='f6')
        self.assertTrue(result['target_guaranteed'])
        self.assertEqual(result['repairable_forms'], ['f5', 'f6', 'f7'])
        self.assertEqual(result['pareto_options'], 9)

    def test_box_number_conflicts_are_rejected_and_replays_stable(self):
        first = self.plan('cart-6', target='f2')
        self.assertTrue(first['created'])
        replay = self.plan('cart-6', target='f2')
        self.assertFalse(replay['created'])
        self.assertEqual(replay['gauges'], first['gauges'])
        with self.assertRaises(ServiceError) as caught:
            self.app.dispatch('plan-repair-kit',
                              {'pool': POOL_DOCUMENT['pool'], 'box': 'cart-6', 'target': 'f6'})
        self.assertEqual(caught.exception.code, 'kit_box_conflict')

    def test_kit_report_reads_the_persisted_plan(self):
        self.plan('cart-7', target='f2')
        report = self.app.dispatch('read-repair-kit', {'box': 'cart-7'})[0]
        self.assertEqual(report['gauges'], self.plan('cart-7', target='f2')['gauges'])
        self.assertEqual(len(report['form_words']), kit.FORM_COUNT)


class ReadbackTests(unittest.TestCase):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.app = Application(Path(folder.name) / 'readback.db', workflow.configure, workflow.ACTIONS)
        self.app.dispatch('register-gauge-pool', POOL_DOCUMENT)
        self.kit = self.app.dispatch('plan-repair-kit',
                                     {'pool': POOL_DOCUMENT['pool'], 'box': 'cart-a', 'target': 'f2'})[0]
        self.words = self.kit['form_words']

    def report(self, bits):
        return self.app.dispatch('report-kit-reading', {'box': 'cart-a', 'reading': bits})[0]

    def reading_of(self, form_id):
        return kit.word_to_reading(int(self.words[form_id], 2))

    def test_exact_report_of_a_certified_form_is_identified(self):
        result = self.report(self.reading_of('f2'))
        self.assertEqual(result['identified'], 'f2')
        self.assertEqual(result['plausible_forms'], ['f2'])

    def test_one_reversed_gauge_still_identifies_the_certified_form(self):
        reading = self.reading_of('f2')
        reading[0] = not reading[0]
        result = self.report(reading)
        self.assertEqual(result['identified'], 'f2')
        self.assertEqual(result['plausible_forms'], ['f2'])

    def test_ambiguous_report_lists_every_plausible_form_without_guessing(self):
        result = self.report(self.reading_of('f0'))
        self.assertIsNone(result['identified'])
        self.assertEqual(result['plausible_forms'], ['f0', 'f4', 'f5', 'f6', 'f7'])

    def test_late_drawings_append_sequences_and_history_is_replayable(self):
        first = self.report(self.reading_of('f3'))
        second = self.report(self.reading_of('f1'))
        self.assertEqual((first['sequence'], second['sequence']), (1, 2))
        history = self.app.dispatch('list-kit-readings', {'box': 'cart-a'})[0]
        self.assertEqual([row['identified'] for row in history['reports']], ['f3', 'f1'])

    def test_unknown_box_and_malformed_reading_are_rejected(self):
        with self.assertRaises(ServiceError) as caught:
            self.app.dispatch('report-kit-reading', {'box': 'missing', 'reading': [False] * 5})
        self.assertEqual(caught.exception.code, 'kit_missing')
        with self.assertRaises(ServiceError):
            self.report([False] * 4)

    def test_unknown_pool_and_target_are_rejected(self):
        with self.assertRaises(ServiceError) as caught:
            self.app.dispatch('plan-repair-kit', {'pool': 'no-such-pool', 'box': 'cart-x'})
        self.assertEqual(caught.exception.code, 'gauge_pool_missing')
        with self.assertRaises(ServiceError):
            self.app.dispatch('plan-repair-kit',
                              {'pool': POOL_DOCUMENT['pool'], 'box': 'cart-x', 'target': 'f9'})

    def test_kit_and_readings_survive_application_restart(self):
        self.report(self.reading_of('f2'))
        reopened = Application(self.app.storage.path, workflow.configure, workflow.ACTIONS)
        report = reopened.dispatch('read-repair-kit', {'box': 'cart-a'})[0]
        self.assertEqual(report['repairable_forms'], self.kit['repairable_forms'])
        history = reopened.dispatch('list-kit-readings', {'box': 'cart-a'})[0]
        self.assertEqual(history['reports'][0]['identified'], 'f2')


class DistanceContractTests(unittest.TestCase):
    def test_certification_requires_hamming_distance_three_between_every_form(self):
        signatures = POOL_DOCUMENT['gauges']
        by_gauge = [entry['readings'] for entry in signatures]
        certified, words = kit.repairable_forms(by_gauge, (0, 1, 2, 3, 4))
        self.assertEqual({kit.FORM_IDS[index] for index in certified}, {'f1', 'f2', 'f3'})
        for index in certified:
            others = [other for other in range(kit.FORM_COUNT) if other != index]
            self.assertTrue(all((words[index] ^ words[other]).bit_count() >= kit.MIN_DISTANCE for other in others))
        # f0 shares its word with f4..f7, so one reversed gauge cannot separate them.
        self.assertEqual(words[0], 0)
        self.assertEqual(sum(1 for other in range(4, 8) if words[other] == words[0]), 4)

    def test_every_combination_is_scored_within_the_enumeration_budget(self):
        from math import comb
        by_gauge = [entry['readings'] for entry in POOL_DOCUMENT['gauges']]
        evaluated = kit.evaluate_pools([entry['gauge'] for entry in POOL_DOCUMENT['gauges']], by_gauge)
        self.assertEqual(len(evaluated), comb(kit.GAUGE_COUNT, kit.KIT_CAPACITY))


class ConcurrentPlanningTests(unittest.TestCase):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.db_path = Path(folder.name) / 'concurrent.db'
        self.app = Application(self.db_path, workflow.configure, workflow.ACTIONS)
        self.app.dispatch('register-gauge-pool', POOL_DOCUMENT)

    def request(self, box, target=None):
        data = {'pool': POOL_DOCUMENT['pool'], 'box': box}
        if target:
            data['target'] = target
        start = time.perf_counter()
        result = self.app.dispatch('plan-repair-kit', data)[0]
        return result, (time.perf_counter() - start) * 1000

    def test_planning_meets_the_latency_budget_serially(self):
        durations = []
        for index in range(20):
            _, duration = self.request(f'serial-{index}', 'f2' if index % 2 else 'f6')
            durations.append(duration)
        durations.sort()
        self.assertLessEqual(durations[int(0.95 * (len(durations) - 1))], 150)

    def test_four_carts_plan_concurrently_under_the_latency_budget(self):
        requests = [('emergency-a', 'f2'), ('emergency-b', 'f6'), ('patrol-a', None), ('patrol-b', None)]
        with ThreadPoolExecutor(max_workers=4) as pool:
            outcomes = list(pool.map(lambda item: self.request(*item), requests))
        results, durations = zip(*outcomes)
        self.assertLessEqual(max(durations), 150)
        boxes = {result['box']: result['gauges'] for result in results}
        self.assertEqual(len(boxes), 4)
        self.assertTrue(all(len(gauges) == kit.KIT_CAPACITY for gauges in boxes.values()))
        emergency = next(result for result in results if result['box'] == 'emergency-a')
        self.assertTrue(emergency['target_guaranteed'])
        self.assertIn('f2', emergency['repairable_forms'])
        patrol = next(result for result in results if result['box'] == 'patrol-a')
        self.assertEqual(patrol['repairable_count'], emergency['repairable_count'])
