import tempfile,unittest
from pathlib import Path
from volume_scrub.__main__ import run
from volume_scrub.store import db
from volume_scrub.scrub import window_states
from volume_scrub.policy import fixed_sequence,enumerate_frontier

# blocks: x=0 y=1 z=2 u=3.  x/y/z cost 1, u cost 2, budget 2.
X,Y,Z,U=0,1,2,3
COSTS={str(X):1,str(Y):1,str(Z):1,str(U):2}
WINDOWS=[{'id':'A','blocks':[X,Y],'value':3},
         {'id':'B','blocks':[Z],'value':1},
         {'id':'C','blocks':[U],'value':2}]
# scenario 甲: x/y verify ok, z fails (u always ok); scenario 乙: x/y fail, z ok.
JIA={str(X):'verified',str(Y):'verified',str(Z):'failed',str(U):'verified'}
YI={str(X):'failed',str(Y):'failed',str(Z):'verified',str(U):'verified'}
SCENARIOS={'甲':JIA,'乙':YI}
CHECKSUMS=['cx','cy','cz','cu']
# policy 1: protect C first. policy 2: gamble for A, fall back to B.
U_FIRST=fixed_sequence([U])
ADAPTIVE={'block':X,
         'verified':{'block':Y,'verified':{'stop':True},'failed':{'stop':True}},
         'failed':{'block':Z,'verified':{'stop':True},'failed':{'stop':True}}}
BUDGET=2

class BudgetedRepairPolicyTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.addCleanup(self.tmp.cleanup)
        self.path=str(Path(self.tmp.name)/'db.sqlite')
        run(self.path,'register',dict(event_id='vol',id='v1',generation=1,
                                      blocks=4,checksums=CHECKSUMS))
        for b in range(4):
            run(self.path,'scrub',dict(event_id=f'dam-{b}',id=f'dam-{b}',
                                       volume='v1',block=b,generation=1,actual=f'broken-{b}'))
            run(self.path,'replica',dict(event_id=f'rep-{b}',id=f'rep-{b}',volume='v1',
                                         block=b,generation=1,checksum=CHECKSUMS[b],readable=True))
        self._seq=1000  # globally unique event ids across this test case

    def eid(self,prefix):
        self._seq+=1
        return f'{prefix}-{self._seq}'

    def plan(self,pid,tree):
        return run(self.path,'policy-plan',dict(event_id=self.eid(f'plan-{pid}'),id=pid,
                                                volume='v1',budget=BUDGET,costs=COSTS,
                                                windows=WINDOWS,scenarios=SCENARIOS,tree=tree))

    def drive(self,pid,scenario,tag):
        """Run a policy end to end. Only real verify results feed the policy;
        the scenario label is used solely to pick the checksum we verify with."""
        log=[]
        while True:
            nxt=run(self.path,'policy-next',dict(event_id=self.eid(f'{tag}-n'),
                                                 policy_id=pid))
            if nxt['status']!='attempt':return log,nxt
            b=nxt['block']
            verify_eid=self.eid(f'{tag}-v')
            actual=CHECKSUMS[b] if scenario[str(b)]=='verified' else 'wrong'
            run(self.path,'verify',dict(event_id=verify_eid,id=nxt['repair_id'],actual=actual))
            obs=run(self.path,'policy-observe',
                    dict(event_id=self.eid(f'{tag}-o'),policy_id=pid,
                         verify_event_id=verify_eid))
            self.assertNotIn('情景',str(obs))
            if obs['status']=='scenario_uncovered':
                log.append({'block':b,'outcome':obs['outcome']})
                return log,obs
            self.assertEqual(obs['status'],'observed')
            log.append({'block':b,'outcome':obs['outcome']})

    # ---- planning: non-dominated guarantees -------------------------------
    def test_pareto_frontier_is_exactly_two_nondominated_pairs(self):
        scenarios={k:{int(b):o for b,o in sc.items()} for k,sc in SCENARIOS.items()}
        frontier=enumerate_frontier({X:1,Y:1,Z:1,U:2},scenarios,WINDOWS,BUDGET)
        pairs=sorted((f['guarantee'],f['best']) for f in frontier)
        self.assertEqual(pairs,[(1,3),(2,2)])
        # nothing feasible enlarges either coordinate of a frontier point
        for g,b in pairs:
            self.assertFalse(any(g2>=g and b2>=b and (g2>g or b2>b) for g2,b2 in pairs))

    def test_plan_reports_non_dominated_guarantee_and_best(self):
        r1=self.plan('p-u',U_FIRST);r2=self.plan('p-a',ADAPTIVE)
        self.assertTrue(r1['on_pareto_frontier']);self.assertTrue(r2['on_pareto_frontier'])
        self.assertEqual((r1['guarantee'],r1['best']),(2,2))
        self.assertEqual((r2['guarantee'],r2['best']),(1,3))
        # a fixed list loses one scenario entirely: no adaptive branching => 0 somewhere
        for seq in ([X,Y],[X,Z],[Y,Z]):
            fixed=fixed_sequence(seq)
            r=self.plan('fx-'+'-'.join(map(str,seq)),fixed)
            self.assertEqual(min(r['simulation'][s]['value'] for s in ('甲','乙')),0)

    # ---- public action sequences under each scenario ----------------------
    def test_adaptive_sequence_under_jia_recovers_a(self):
        self.plan('p-a',ADAPTIVE)
        log,end=self.drive('p-a',JIA,'jia')
        self.assertEqual([(a['block'],a['outcome']) for a in log],
                         [(X,'verified'),(Y,'verified')])
        self.assertEqual(end['status'],'complete')
        wins={w['id']:w for w in end['windows']}
        self.assertTrue(wins['A']['open']);self.assertFalse(wins['B']['open'])
        self.assertFalse(wins['C']['open'])
        self.assertEqual(end['recovered_value'],3)

    def test_u_first_sequence_recovers_c_under_jia(self):
        self.plan('p-u',U_FIRST)
        log,end=self.drive('p-u',JIA,'ujia')
        self.assertEqual([(a['block'],a['outcome']) for a in log],[(U,'verified')])
        self.assertEqual(end['status'],'complete')
        wins={w['id']:w for w in end['windows']}
        self.assertTrue(wins['C']['open']);self.assertEqual(end['recovered_value'],2)

    def test_adaptive_sequence_under_yi_falls_back_to_b(self):
        self.plan('p-a2',ADAPTIVE)
        log,end=self.drive('p-a2',YI,'yi')
        self.assertEqual([(a['block'],a['outcome']) for a in log],
                         [(X,'failed'),(Z,'verified')])
        self.assertEqual(end['status'],'complete')
        wins={w['id']:w for w in end['windows']}
        self.assertFalse(wins['A']['open']);self.assertTrue(wins['B']['open'])
        self.assertFalse(wins['C']['open'])
        self.assertEqual(end['recovered_value'],1)

    def test_same_observable_history_gives_same_next_action(self):
        # two fresh policy instances share the same empty history and must
        # choose the same first block; scenario names never enter the choice
        self.plan('p-d1',ADAPTIVE);self.plan('p-d2',ADAPTIVE)
        a1=run(self.path,'policy-next',dict(event_id='det-1',policy_id='p-d1'))
        a2=run(self.path,'policy-next',dict(event_id='det-2',policy_id='p-d2'))
        self.assertEqual(a1['block'],a2['block'])
        self.assertEqual(a1['block'],X)
        self.assertEqual(a1['cost'],a2['cost'])

    # ---- real window open/close, later damage beats old verified ----------
    def test_window_opens_after_verify_and_recloses_on_fresh_damage(self):
        self.plan('p-w',ADAPTIVE)
        before=run(self.path,'windows',dict(event_id='w0',volume='v1',windows=WINDOWS))
        self.assertFalse(any(w['open'] for w in before['windows']))
        self.drive('p-w',JIA,'wdrive')
        after=run(self.path,'windows',dict(event_id='w1',volume='v1',windows=WINDOWS))
        win_a=next(w for w in after['windows'] if w['id']=='A')
        self.assertTrue(win_a['open']);self.assertEqual(after['recovered_value'],3)
        # fresh scrub evidence, same generation, says y is damaged again
        run(self.path,'scrub',dict(event_id='redam-y',id='redam-y',volume='v1',
                                   block=Y,generation=1,actual='broken-again'))
        reclosed=run(self.path,'windows',dict(event_id='w2',volume='v1',windows=WINDOWS))
        win_a2=next(w for w in reclosed['windows'] if w['id']=='A')
        self.assertFalse(win_a2['open'])
        member_y=next(m for m in win_a2['members'] if m['block']==Y)
        self.assertEqual(member_y['reason'],'damaged')
        # old verified repair record is still in the ledger, but cannot win
        with db(self.path) as con:
            old=con.execute("SELECT status FROM repairs WHERE block=? AND status='verified'",(Y,)).fetchall()
            self.assertTrue(old)
        # planning from the real state: y needs repair again, policy tree is exhausted
        tail=run(self.path,'policy-next',dict(event_id='wtail',policy_id='p-w'))
        self.assertEqual(tail['status'],'complete')

    # ---- receipt retry does not double-charge budget ----------------------
    def test_verify_receipt_replay_is_idempotent_and_free(self):
        self.plan('p-r',ADAPTIVE)
        nxt=run(self.path,'policy-next',dict(event_id='rn1',policy_id='p-r'))
        run(self.path,'verify',dict(event_id='rv1',id=nxt['repair_id'],actual=CHECKSUMS[X]))
        o1=run(self.path,'policy-observe',dict(event_id='ro1',policy_id='p-r',
                                               verify_event_id='rv1'))
        self.assertEqual(o1['status'],'observed');self.assertEqual(o1['remaining_budget'],1)
        o2=run(self.path,'policy-observe',dict(event_id='ro1b',policy_id='p-r',
                                               verify_event_id='rv1'))
        self.assertEqual(o2['status'],'receipt_replayed');self.assertFalse(o2['budget_recharged'])
        with db(self.path) as con:
            attempts=con.execute('SELECT * FROM policy_attempts WHERE policy_id="p-r"').fetchall()
            receipts=con.execute('SELECT * FROM policy_receipts WHERE policy_id="p-r"').fetchall()
        self.assertEqual(len(attempts),1);self.assertEqual(len(receipts),1)
        # the underlying verify event itself also replays without new side effects
        again=run(self.path,'verify',dict(event_id='rv1',id=nxt['repair_id'],actual=CHECKSUMS[X]))
        self.assertEqual(again['status'],'verified')
        nxt2=run(self.path,'policy-next',dict(event_id='rn2',policy_id='p-r'))
        self.assertEqual(nxt2['block'],Y)

    def test_failed_attempt_still_costs_budget(self):
        self.plan('p-f',ADAPTIVE)
        run(self.path,'policy-next',dict(event_id='fn1',policy_id='p-f'))
        run(self.path,'verify',dict(event_id='fv1',id='p-f-a0',actual='wrong'))
        obs=run(self.path,'policy-observe',dict(event_id='fo1',policy_id='p-f',
                                                verify_event_id='fv1'))
        self.assertEqual(obs['outcome'],'failed');self.assertEqual(obs['remaining_budget'],1)
        nxt=run(self.path,'policy-next',dict(event_id='fn2',policy_id='p-f'))
        self.assertEqual(nxt['block'],Z)  # branch on real failure, not on a scenario name

    # ---- reality outside approved scenarios: stop, no fake guarantee ------
    def test_uncovered_observation_stops_the_policy(self):
        # no healthy replica for z: a branch asking to repair z cannot be prepared
        with db(self.path) as con:
            con.execute("UPDATE replicas SET status='untrusted' WHERE id='rep-2'")
        self.plan('p-u2',ADAPTIVE)
        run(self.path,'policy-next',dict(event_id='un1',policy_id='p-u2'))
        run(self.path,'verify',dict(event_id='uv1',id='p-u2-a0',actual='wrong'))  # x fails
        run(self.path,'policy-observe',dict(event_id='uo1',policy_id='p-u2',
                                            verify_event_id='uv1'))
        blocked=run(self.path,'policy-next',dict(event_id='un2',policy_id='p-u2'))
        self.assertEqual(blocked['status'],'rejected')
        self.assertEqual(blocked['reason'],'no_trusted_replica')
        # an observed verify result fitting no approved scenario: u fails, both say it passes
        self.plan('p-u3',U_FIRST)
        run(self.path,'policy-next',dict(event_id='un3',policy_id='p-u3'))
        run(self.path,'verify',dict(event_id='uv3',id='p-u3-a0',actual='wrong'))  # u fails
        obs=run(self.path,'policy-observe',dict(event_id='uo3',policy_id='p-u3',
                                                verify_event_id='uv3'))
        self.assertEqual(obs['status'],'scenario_uncovered')
        self.assertEqual(obs['compatible_scenarios'],[])
        stopped=run(self.path,'policy-next',dict(event_id='un4',policy_id='p-u3'))
        self.assertEqual(stopped['reason'],'policy_not_active')

    def test_foreign_receipt_is_rejected(self):
        self.plan('p-g1',ADAPTIVE);self.plan('p-g2',U_FIRST)
        nxt=run(self.path,'policy-next',dict(event_id='gn1',policy_id='p-g1'))
        run(self.path,'verify',dict(event_id='gv1',id=nxt['repair_id'],actual=CHECKSUMS[X]))
        # g2 must open its own attempt first; g1's receipt cannot be consumed by it
        run(self.path,'policy-next',dict(event_id='gn2',policy_id='p-g2'))
        foreign=run(self.path,'policy-observe',dict(event_id='go1',policy_id='p-g2',
                                                    verify_event_id='gv1'))
        self.assertEqual(foreign['reason'],'receipt_does_not_match_open_attempt')
        # and g1 can still consume its own receipt
        own=run(self.path,'policy-observe',dict(event_id='go2',policy_id='p-g1',
                                                verify_event_id='gv1'))
        self.assertEqual(own['status'],'observed')

    # ---- generation change invalidates policy and recovered windows --------
    def test_generation_change_voids_policy_and_old_evidence(self):
        self.plan('p-gen',ADAPTIVE)
        self.drive('p-gen',JIA,'gdrv')
        run(self.path,'register',dict(event_id='vol2',id='v1',generation=2,blocks=4,
                                      checksums=['nx','ny','nz','nu']))
        nxt=run(self.path,'policy-next',dict(event_id='gn',policy_id='p-gen'))
        self.assertEqual(nxt['reason'],'generation_changed')
        obs_dummy=run(self.path,'policy-observe',dict(event_id='go',policy_id='p-gen',
                                                      verify_event_id='nope'))
        self.assertEqual(obs_dummy['reason'],'generation_changed')
        wins=run(self.path,'windows',dict(event_id='gw',volume='v1',windows=WINDOWS))
        self.assertFalse(any(w['open'] for w in wins['windows']))

    # ---- planning limits and legacy per-block entry ------------------------
    def test_plan_limits_and_validation(self):
        too_many={str(b):1 for b in range(5)}
        r=run(self.path,'policy-plan',dict(event_id='big',id='big',volume='v1',budget=2,
                                          costs=too_many,windows=WINDOWS,
                                          scenarios=SCENARIOS,tree=ADAPTIVE))
        self.assertEqual(r['reason'],'too_many_blocks')
        bad=run(self.path,'policy-plan',dict(event_id='zero',id='zero',volume='v1',budget=0,
                                             costs=COSTS,windows=WINDOWS,
                                             scenarios=SCENARIOS,tree=ADAPTIVE))
        self.assertEqual(bad['reason'],'bad_budget')
        # u costs exactly 2 and fits; a tree trying anything after it cannot
        over=self.plan('over',{'block':U,
                               'verified':{'block':X,'verified':{'stop':True},
                                           'failed':{'stop':True}},
                               'failed':{'stop':True}})
        self.assertEqual(over['reason'],'tree_exceeds_budget')

    def test_legacy_per_block_repair_still_works(self):
        r=run(self.path,'repair',dict(event_id='leg-r',id='leg-job',volume='v1',block=Z))
        self.assertEqual(r['status'],'prepared')
        v=run(self.path,'verify',dict(event_id='leg-v',id='leg-job',actual=CHECKSUMS[Z]))
        self.assertEqual(v['status'],'verified')
        with db(self.path) as con:
            ws=window_states(con,'v1',WINDOWS)
        self.assertTrue(next(w for w in ws['windows'] if w['id']=='B')['open'])

if __name__=='__main__':
    unittest.main()
