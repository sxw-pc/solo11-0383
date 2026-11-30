import tempfile
import unittest
from pathlib import Path

from volume_scrub.__main__ import run
from volume_scrub.store import db, one
from volume_scrub import diagnosis
from volume_scrub.replica import source

# Narrative contract: node A has two read paths for the block.
# r1 goes through A and link L; r2 goes through A and direct attach P.
# Trusted fault sets: {A} (the node) or {L} (the link).
COMPONENTS = ['A', 'L', 'P']
PATHS = [{'name': 'r1', 'components': ['A', 'L']},
         {'name': 'r2', 'components': ['A', 'P']}]
FAULT_SETS = [['A'], ['L']]


class PathDiagnosisTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = str(Path(self.tmp.name) / 'db.sqlite')
        run(self.path, 'register',
            {'event_id': 'vol', 'id': 'v1', 'generation': 1, 'blocks': 2,
             'checksums': ['a', 'b']})
        # The block was observed damaged; both paths had previously passed
        # digest checks, so replicas may be claimed on them while qualified.
        run(self.path, 'scrub',
            {'event_id': 'damage', 'id': 'damage', 'volume': 'v1', 'block': 1,
             'generation': 1, 'actual': 'bad'})
        self.seq = 0

    def contract(self, budget=2, cid='c1', block=1):
        p = {'event_id': f'contract-{cid}', 'id': cid, 'volume': 'v1',
             'block': block, 'components': COMPONENTS, 'paths': PATHS,
             'fault_sets': FAULT_SETS, 'probe_budget': budget}
        return run(self.path, 'contract', p)

    def probe(self, path, result, cid='c1', receipt=None):
        self.seq += 1
        receipt = receipt or f'probe-{cid}-{self.seq}'
        return run(self.path, 'probe',
                   {'event_id': receipt, 'receipt': receipt, 'id': cid,
                    'path': path, 'result': result})

    def diagnose(self, cid='c1', mode='precise'):
        self.seq += 1
        return run(self.path, 'diagnose',
                   {'event_id': f'diag-{cid}-{self.seq}', 'id': cid, 'mode': mode})

    def isolate(self, components, reason, cid='c1', receipt=None):
        self.seq += 1
        receipt = receipt or f'iso-{cid}-{self.seq}'
        result = run(self.path, 'apply-isolation',
                     {'event_id': receipt, 'receipt': receipt, 'id': cid,
                      'isolated': components, 'reason': reason})
        if isinstance(result, dict):
            result['_receipt'] = receipt
        return result

    def claim(self, rid, path):
        return run(self.path, 'replica',
                   {'event_id': f'rep-{rid}', 'id': rid, 'volume': 'v1',
                    'block': 1, 'generation': 1, 'checksum': 'b',
                    'readable': True, 'path': path})

    def test_contract_validation_limits(self):
        ok = self.contract()
        self.assertEqual(ok['status'], 'registered')
        self.assertEqual(ok['fault_sets'], [['A'], ['L']])
        bad = run(self.path, 'contract',
                  {'event_id': 'bad-contract', 'id': 'bad', 'volume': 'v1',
                   'block': 1, 'components': ['A'],
                   'paths': [{'name': 'x', 'components': ['A', 'Z']}],
                   'fault_sets': [['A']], 'probe_budget': 2})
        self.assertEqual(bad['status'], 'rejected')
        self.assertEqual(bad['reason'], 'path_unknown_component')
        too_big = run(self.path, 'contract',
                      {'event_id': 'big-contract', 'id': 'big', 'volume': 'v1',
                       'block': 1, 'components': ['A', 'L', 'P', 'X', 'Y'],
                       'paths': PATHS, 'fault_sets': FAULT_SETS,
                       'probe_budget': 2})
        self.assertEqual(too_big['reason'], 'components_out_of_range')
        # One premise per block: a second id is refused; redefining under the
        # same id stays possible once the model needs replacing.
        clash = run(self.path, 'contract',
                    {'event_id': 'clash', 'id': 'other', 'volume': 'v1',
                     'block': 1, 'components': COMPONENTS, 'paths': PATHS,
                     'fault_sets': FAULT_SETS, 'probe_budget': 1})
        self.assertEqual(clash['status'], 'rejected')
        self.assertEqual(clash['reason'], 'contract_already_defined')
        redefined = run(self.path, 'contract',
                        {'event_id': 'contract-c1-v2', 'id': 'c1',
                         'volume': 'v1', 'block': 1, 'components': COMPONENTS,
                         'paths': PATHS, 'fault_sets': FAULT_SETS,
                         'probe_budget': 1})
        self.assertEqual(redefined['status'], 'registered')
        self.assertEqual(redefined['probe_budget'], 1)

    def test_conservative_contract_isolates_a_and_blocks_both_paths(self):
        self.contract()
        first = self.probe('r1', 'mismatch')
        # Only real receipts narrow the hypothesis set: A or L both fit.
        self.assertEqual(first['status'], 'recorded')
        self.assertEqual(first['possible_faults'], [['A'], ['L']])
        # Zero extra probes: the conservative action isolates A, which stops
        # both r1 and r2 even though L alone might be the fault.
        applied = self.isolate(['A'], 'conservative_node_isolation')
        self.assertEqual(applied['status'], 'applied')
        self.assertEqual(applied['qualified_paths'], [])
        with db(self.path) as con:
            self.claim('rep-r2', 'r2')
            self.assertIsNone(source(con, 'v1', 1))
        repair = run(self.path, 'repair',
                     {'event_id': 'job-blocked', 'id': 'job-blocked',
                      'volume': 'v1', 'block': 1})
        self.assertEqual(repair['status'], 'blocked')
        self.assertEqual(repair['reason'], 'no_trusted_replica')

    def test_precise_contract_probe_tree_keeps_r2_when_r2_matches(self):
        self.contract(budget=2)
        self.probe('r1', 'mismatch')
        diag = self.diagnose()
        # The precise contract must offer an executable one-probe tree inside
        # the budget instead of guessing the faulty component by majority.
        self.assertEqual(diag['status'], 'diagnosed')
        self.assertFalse(diag['tree']['leaf'])
        self.assertEqual(diag['tree']['path'], 'r2')
        branches = diag['tree']['branches']
        self.assertEqual(branches['match']['qualified_paths'], ['r2'])
        self.assertEqual(branches['mismatch']['qualified_paths'], [])
        # The r2 receipt succeeds: A is excluded, only L remains possible.
        second = self.probe('r2', 'match')
        self.assertEqual(second['possible_faults'], [['L']])
        # Atomic replacement A -> L, never clear-then-replace.
        switched = self.isolate(['L'], 'link_isolated_after_r2_match')
        self.assertEqual(switched['status'], 'applied')
        self.assertEqual(switched['qualified_paths'], ['r2'])
        with db(self.path) as con:
            row = one(con, 'SELECT * FROM isolation_state WHERE contract="c1"')
            self.assertEqual(row['isolated'], '["L"]')
            self.claim('rep-r2', 'r2')
            picked = source(con, 'v1', 1)
            self.assertEqual(picked['id'], 'rep-r2')
        prepared = run(self.path, 'repair',
                       {'event_id': 'job', 'id': 'job', 'volume': 'v1',
                        'block': 1})
        self.assertEqual(prepared['status'], 'prepared')
        self.assertEqual(prepared['source'], 'rep-r2')

    def test_r2_mismatch_confirms_node_fault_and_keeps_r2_blocked(self):
        self.contract()
        self.probe('r1', 'mismatch')
        second = self.probe('r2', 'mismatch')
        self.assertEqual(second['possible_faults'], [['A']])
        applied = self.isolate(['A'], 'node_fault_confirmed')
        self.assertEqual(applied['qualified_paths'], [])
        with db(self.path) as con:
            self.claim('rep-r2', 'r2')
            self.assertIsNone(source(con, 'v1', 1))

    def test_budget_cannot_predict_outcomes(self):
        # Budget of zero additional probes: the ambiguity must stay explicit,
        # no tree may be fabricated from hypothesized identities.
        self.contract(budget=0)
        first = self.probe('r1', 'mismatch')
        self.assertEqual(first['status'], 'rejected')
        self.assertEqual(first['reason'], 'probe_budget_exhausted')
        diag = self.diagnose()
        self.assertEqual(diag['status'], 'ambiguous')
        self.assertIsNone(diag['tree'])
        self.assertEqual(diag['possible_faults'], [['A'], ['L']])
        # Suspect paths still cannot serve while ambiguity remains.
        blocked = self.isolate(['P'], 'attempt_to_keep_r2')
        self.assertEqual(blocked['status'], 'rejected')
        self.assertEqual(blocked['reason'], 'unsafe_isolation')

    def test_unexplained_receipt_leaves_model_and_blocks_all_paths(self):
        # A contract allowing only {L}: once r1 mismatches, an r2 mismatch is
        # impossible under the model (L never touches r2). The receipt must be
        # kept as history while every path is blocked and a new diagnosis is
        # demanded.
        narrow = run(self.path, 'contract',
                     {'event_id': 'c3', 'id': 'c3', 'volume': 'v1', 'block': 0,
                      'components': COMPONENTS, 'paths': PATHS,
                      'fault_sets': [['L']], 'probe_budget': 2})
        self.assertEqual(narrow['status'], 'registered')
        first = run(self.path, 'probe',
                    {'event_id': 'n1', 'receipt': 'n1', 'id': 'c3',
                     'path': 'r1', 'result': 'mismatch'})
        self.assertEqual(first['status'], 'recorded')
        uncovered = run(self.path, 'probe',
                        {'event_id': 'n2', 'receipt': 'n2', 'id': 'c3',
                         'path': 'r2', 'result': 'mismatch'})
        self.assertEqual(uncovered['status'], 'model_not_covered')
        self.assertEqual(uncovered['qualified_paths'], [])
        self.assertEqual(set(uncovered['isolated']), {'A', 'L', 'P'})
        # Isolation changes are refused until a new contract is defined.
        retry = run(self.path, 'apply-isolation',
                    {'event_id': 'retry-iso', 'receipt': 'retry-iso',
                     'id': 'c3', 'isolated': ['L'],
                     'reason': 'replay_after_model_gap'})
        self.assertEqual(retry['status'], 'rejected')
        self.assertEqual(retry['reason'], 'model_not_covered')
        with db(self.path) as con:
            self.assertFalse(diagnosis.qualification(con, 'v1', 0, 'r2')['eligible'])
            # Both receipts remain in the ledger; history is not rewritten.
            self.assertEqual(con.execute(
                'SELECT COUNT(*) AS n FROM probes WHERE contract="c3"').fetchone()['n'], 2)

    def test_isolation_switch_has_no_empty_window(self):
        self.contract()
        self.probe('r1', 'mismatch')
        self.isolate(['A'], 'conservative_first')
        self.probe('r2', 'match')
        # UPSERT replacement: at no committed point is the row missing.
        before = []
        with db(self.path) as con:
            con.create_function('snapshot', 0, lambda: before.append(
                one(con, 'SELECT isolated FROM isolation_state WHERE contract="c1"')['isolated']))
            con.execute('SELECT snapshot()')
            switched = diagnosis.apply_isolation(
                con, {'receipt': 'switch', 'id': 'c1', 'isolated': ['L'],
                      'reason': 'refined_to_link'})
            con.execute('SELECT snapshot()')
        self.assertEqual(switched['status'], 'applied')
        self.assertEqual(before, ['["A"]', '["L"]'])

    def test_prepared_job_reverifies_against_lost_source_eligibility(self):
        self.contract()
        self.probe('r1', 'mismatch')
        self.probe('r2', 'match')
        self.isolate(['L'], 'link_only')
        self.claim('rep-r2', 'r2')
        prepared = run(self.path, 'repair',
                       {'event_id': 'job', 'id': 'job', 'volume': 'v1',
                        'block': 1})
        self.assertEqual(prepared['status'], 'prepared')
        # New evidence widens the evidence-backed isolation onto r2. The
        # replica row keeps its old healthy label, but current path
        # qualification now disqualifies it, so finish must fail.
        widened = self.isolate(['A', 'L'], 'new_evidence_blocks_r2')
        self.assertEqual(widened['status'], 'applied')
        self.assertEqual(widened['qualified_paths'], [])
        finish = run(self.path, 'verify',
                     {'event_id': 'verify-job', 'id': 'job', 'actual': 'b'})
        self.assertEqual(finish['status'], 'failed')
        self.assertEqual(finish['reason'], 'reverify_mismatch')
        # The failed ticket and the history are preserved, not rewritten.
        with db(self.path) as con:
            job = one(con, 'SELECT * FROM repairs WHERE id="job"')
            self.assertEqual(job['source_replica'], 'rep-r2')
            self.assertEqual(job['status'], 'failed')
            self.assertEqual(
                one(con, 'SELECT status FROM replicas WHERE id="rep-r2"')['status'],
                'healthy')
            self.assertGreaterEqual(
                con.execute('SELECT COUNT(*) AS n FROM probes').fetchone()['n'], 2)

    def test_replayed_receipts_and_old_healthy_label_never_restore_supply(self):
        self.contract()
        self.probe('r1', 'mismatch')
        applied = self.isolate(['A'], 'conservative')
        self.claim('rep-r2', 'r2')
        # Replaying the same isolation receipt through the event ledger is a
        # no-op idempotent read; it never loosens the applied isolation.
        replay = run(self.path, 'apply-isolation',
                     {'event_id': applied['_receipt'],
                      'receipt': applied['_receipt'], 'id': 'c1',
                      'isolated': ['A'], 'reason': 'conservative'})
        self.assertEqual(replay['isolated'], ['A'])
        # A fresh event reusing a persisted receipt id is refused by the
        # engine guard before any state is replaced.
        with db(self.path) as con:
            direct = diagnosis.apply_isolation(
                con, {'receipt': applied['_receipt'], 'id': 'c1',
                      'isolated': ['L'], 'reason': 'attempted_loosening'})
        self.assertEqual(direct['status'], 'rejected')
        self.assertEqual(direct['reason'], 'receipt_replayed')
        again = self.claim('rep-r2', 'r2')
        self.assertEqual(again['status'], 'untrusted')
        with db(self.path) as con:
            self.assertIsNone(source(con, 'v1', 1))


if __name__ == '__main__':
    unittest.main()
