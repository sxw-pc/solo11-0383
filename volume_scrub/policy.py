"""Budgeted, observation-branched repair policies.

A policy is a decision tree whose only branch input is the actual reverify
outcome (verified/failed) of the repair it itself attempted. Scenario names are
planning-time material for computing the guaranteed and best-case recovered
service value; runtime code never reads them when choosing the next attempt,
and an observed history matching no approved scenario stops the policy instead
of pretending the original guarantees still hold.
"""
import json

from .store import one,allrows,decide
from . import repair
from .scrub import window_states

MAX_BLOCKS=4
MAX_WINDOWS=3
MAX_SCENARIOS=4
STOP={'stop':True}
VERIFIED='verified'
FAILED='failed'

def _ints(m):
    return {int(k):v for k,v in m.items()}

def fixed_sequence(blocks):
    """Tree that always attempts blocks in order, ignoring outcomes."""
    node=STOP
    for b in reversed(blocks):
        node={'block':b,VERIFIED:node,FAILED:node}
    return node

def simulate(tree,scenario,costs,windows,budget):
    """Replay one tree under one approved scenario. Failures still cost."""
    node=tree;spent=0;actions=[];verified=set()
    while not node.get('stop'):
        b=node['block'];cost=costs[b]
        if spent+cost>budget:break
        spent+=cost;actions.append(b)
        outcome=scenario[b]
        if outcome==VERIFIED:verified.add(b)
        node=node[outcome]
    value=sum(w['value'] for w in windows if all(b in verified for b in w['blocks']))
    return {'actions':actions,'verified':sorted(verified),'spent':spent,'value':value}

def evaluate(tree,costs,scenarios,windows,budget):
    per={name:simulate(tree,sc,costs,windows,budget) for name,sc in scenarios.items()}
    values=[r['value'] for r in per.values()]
    return {'per_scenario':per,
            'guarantee':min(values),
            'best':max(values)}

def _all_trees(blocks,costs,budget,spent,attempted):
    """Every affordable contingent tree from this history prefix."""
    yield STOP
    for b in blocks:
        if b in attempted:continue
        cost=costs[b]
        if spent+cost>budget:continue
        sub_attempted=attempted|{b}
        for ok in _all_trees(blocks,costs,budget,spent+cost,sub_attempted):
            for bad in _all_trees(blocks,costs,budget,spent+cost,sub_attempted):
                yield {'block':b,VERIFIED:ok,FAILED:bad}

def enumerate_frontier(costs,scenarios,windows,budget):
    """Pareto frontier of (guarantee,best) over all feasible trees.

    A tree dominates another when its guarantee and best are both no worse and
    at least one is strictly better. The frontier is exactly the set whose
    guarantees and best cannot jointly be enlarged.
    """
    blocks=sorted(costs)
    seen_trees=set()
    points={}
    for tree in _all_trees(blocks,costs,budget,0,frozenset()):
        key=json.dumps(tree,sort_keys=True)
        if key in seen_trees:continue
        seen_trees.add(key)
        r=evaluate(tree,costs,scenarios,windows,budget)
        point=(r['guarantee'],r['best'])
        # one representative tree per (guarantee,best) pair
        points.setdefault(point,tree)
    frontier=[]
    for (g,b),tree in points.items():
        dominated=any(g2>=g and b2>=b and (g2>g or b2>b) for g2,b2 in points)
        if not dominated:frontier.append({'tree':tree,'guarantee':g,'best':b})
    frontier.sort(key=lambda x:(-x['guarantee'],-x['best']))
    return frontier

def _validate_tree(node,costs,budget,spent=0):
    if not isinstance(node,dict):return 'tree_node_not_object'
    if node.get('stop') is True:
        return None if len(node)==1 else 'stop_node_with_extras'
    b=node.get('block')
    if not isinstance(b,int) or b not in costs:return 'tree_block_unknown'
    if spent+costs[b]>budget:return 'tree_exceeds_budget'
    for branch in (VERIFIED,FAILED):
        if branch not in node:return f'tree_missing_{branch}_branch'
        err=_validate_tree(node[branch],costs,budget,spent+costs[b])
        if err:return err
    if len(node)!=3:return 'tree_node_with_extras'
    return None

def plan(con,p):
    pid=p['id'];volume=p['volume']
    if one(con,'SELECT id FROM repair_policies WHERE id=?',(pid,)):
        return {'status':'rejected','reason':'policy_exists'}
    v=one(con,'SELECT * FROM volumes WHERE id=?',(volume,))
    if not v:return {'status':'rejected','reason':'unknown_volume'}
    budget=p['budget']
    if not isinstance(budget,int) or budget<=0:return {'status':'rejected','reason':'bad_budget'}
    costs=_ints(p['costs'])
    if not costs or len(costs)>MAX_BLOCKS:return {'status':'rejected','reason':'too_many_blocks'}
    if any(not isinstance(c,int) or c<=0 for c in costs.values()):
        return {'status':'rejected','reason':'bad_cost'}
    windows=p['windows']
    if len(windows)>MAX_WINDOWS:return {'status':'rejected','reason':'too_many_windows'}
    for w in windows:
        if not w['blocks'] or any(b not in costs for b in w['blocks']):
            return {'status':'rejected','reason':'window_block_unknown'}
        if not isinstance(w['value'],int) or w['value']<=0:
            return {'status':'rejected','reason':'bad_window_value'}
    scenarios={name:_ints(sc) for name,sc in p['scenarios'].items()}
    if not scenarios or len(scenarios)>MAX_SCENARIOS:
        return {'status':'rejected','reason':'bad_scenario_count'}
    for name,sc in scenarios.items():
        if set(sc)!=set(costs):return {'status':'rejected','reason':'scenario_must_cover_blocks'}
        if any(o not in (VERIFIED,FAILED) for o in sc.values()):
            return {'status':'rejected','reason':'bad_scenario_outcome'}
    tree=p['tree']
    if tree==STOP or not isinstance(tree,dict) or tree.get('stop'):
        return {'status':'rejected','reason':'empty_tree'}
    err=_validate_tree(tree,costs,budget)
    if err:return {'status':'rejected','reason':err}
    r=evaluate(tree,costs,scenarios,windows,budget)
    frontier=enumerate_frontier(costs,scenarios,windows,budget)
    on_frontier=(r['guarantee'],r['best']) in {(f['guarantee'],f['best']) for f in frontier}
    con.execute('INSERT INTO repair_policies VALUES(?,?,?,?,?,?,?,?,?,?,?)',
                (pid,volume,v['generation'],budget,json.dumps(costs,sort_keys=True),
                 json.dumps(windows,sort_keys=True),json.dumps(scenarios,sort_keys=True),
                 json.dumps(tree,sort_keys=True),r['guarantee'],r['best'],'active'))
    decide(con,volume,-1,'policy_plan','accepted',
           {'policy':pid,'guarantee':r['guarantee'],'best':r['best']})
    return {'status':'accepted','policy_id':pid,'volume':volume,'generation':v['generation'],
            'budget':budget,'guarantee':r['guarantee'],'best':r['best'],
            'on_pareto_frontier':on_frontier,'frontier':frontier,
            'simulation':r['per_scenario']}

def _load(con,pid):
    row=one(con,'SELECT * FROM repair_policies WHERE id=?',(pid,))
    if not row:return None,{'status':'rejected','reason':'unknown_policy'}
    pol=dict(row)
    pol['costs']={int(k):v for k,v in json.loads(row['costs_json']).items()}
    pol['windows']=json.loads(row['windows_json'])
    pol['scenarios']={name:{int(k):v for k,v in sc.items()}
                      for name,sc in json.loads(row['scenarios_json']).items()}
    pol['tree']=json.loads(row['tree_json'])
    return pol,None

def _check_generation(con,pol):
    v=one(con,'SELECT * FROM volumes WHERE id=?',(pol['volume'],))
    if not v or v['generation']!=pol['generation']:
        con.execute('UPDATE repair_policies SET state=? WHERE id=?',
                    ('generation_changed',pol['id']))
        return {'status':'rejected','reason':'generation_changed',
                'policy_state':'generation_changed'}
    return None

def _attempts(con,pid):
    return allrows(con,'SELECT * FROM policy_attempts WHERE policy_id=? ORDER BY seq',(pid,))

def _walk(tree,observed):
    """Tree position after consuming the real observed (block,outcome) history.

    The walk only uses outcomes the policy itself saw; scenario names never
    enter it, so identical observable histories always reach the same node.
    """
    node=tree
    for att in observed:
        if node.get('stop'):return None,'history_past_stop'
        if node['block']!=att['block']:return None,'history_does_not_match_tree'
        node=node[att['outcome']]
    return node,None

def next_attempt(con,p):
    pol,reject=_load(con,p['policy_id'])
    if reject:return reject
    bad=_check_generation(con,pol)
    if bad:return bad
    if pol['state']!='active':
        return {'status':'rejected','reason':'policy_not_active','policy_state':pol['state']}
    attempts=_attempts(con,p['policy_id'])
    pending=[a for a in attempts if not a['observed']]
    if pending:
        a=pending[0]
        return {'status':'wait_verify','policy_id':pol['id'],'seq':a['seq'],
                'block':a['block'],'repair_id':a['repair_id']}
    node,err=_walk(pol['tree'],attempts)
    if err:return {'status':'rejected','reason':err}
    ws=window_states(con,pol['volume'],pol['windows'])
    if node.get('stop'):
        return {'status':'complete','policy_id':pol['id'],'reason':'tree_stop',
                'windows':ws['windows'],'recovered_value':ws['recovered_value']}
    block=node['block'];spent=sum(a['cost'] for a in attempts)
    if spent+pol['costs'][block]>pol['budget']:
        return {'status':'complete','policy_id':pol['id'],'reason':'budget_exhausted',
                'windows':ws['windows'],'recovered_value':ws['recovered_value']}
    latest=one(con,'SELECT * FROM observations WHERE volume=? AND block=? ORDER BY rowid DESC LIMIT 1',
               (pol['volume'],block))
    if not latest or latest['status']!='damaged' or latest['generation']!=pol['generation']:
        return {'status':'rejected','reason':'block_not_damaged','block':block}
    seq=len(attempts)
    repair_id=f'{pol["id"]}-a{seq}'
    started=repair.start(con,{'id':repair_id,'volume':pol['volume'],'block':block})
    if started['status']!='prepared':
        started.update({'status':'rejected','policy_id':pol['id'],'block':block,
                        'repair_status':started['status']})
        return started
    con.execute('INSERT INTO policy_attempts VALUES(?,?,?,?,?,0,NULL)',
                (pol['id'],seq,block,pol['costs'][block],repair_id))
    return {'status':'attempt','policy_id':pol['id'],'seq':seq,'block':block,
            'cost':pol['costs'][block],'repair_id':repair_id,
            'spent':spent+pol['costs'][block],
            'remaining_budget':pol['budget']-spent-pol['costs'][block]}

def _compatible(pol,attempts):
    observed={a['block']:a['outcome'] for a in attempts if a['observed']}
    return [name for name,sc in pol['scenarios'].items()
            if all(sc[b]==o for b,o in observed.items())]

def observe(con,p):
    pol,reject=_load(con,p['policy_id'])
    if reject:return reject
    bad=_check_generation(con,pol)
    if bad:return bad
    receipt=one(con,'SELECT * FROM policy_receipts WHERE policy_id=? AND event_id=?',
                (pol['id'],p['verify_event_id']))
    if receipt:
        return {'status':'receipt_replayed','policy_id':pol['id'],
                'seq':receipt['attempt_seq'],'outcome':receipt['outcome'],
                'policy_state':pol['state'],'budget_recharged':False}
    ev=one(con,'SELECT * FROM events WHERE id=?',(p['verify_event_id'],))
    if not ev:return {'status':'rejected','reason':'unknown_verify_event'}
    if ev['kind']!='verify':return {'status':'rejected','reason':'not_a_verify_event'}
    payload=json.loads(ev['payload']);result=json.loads(ev['result'])
    attempts=_attempts(con,pol['id'])
    target=next((a for a in attempts if not a['observed']),None)
    if not target:return {'status':'rejected','reason':'no_open_attempt'}
    if payload.get('id')!=target['repair_id']:
        return {'status':'rejected','reason':'receipt_does_not_match_open_attempt'}
    outcome=result.get('status')
    if outcome not in (VERIFIED,FAILED):
        return {'status':'rejected','reason':'unexpected_verify_status'}
    con.execute('UPDATE policy_attempts SET observed=1,outcome=? WHERE policy_id=? AND seq=?',
                (outcome,pol['id'],target['seq']))
    con.execute('INSERT INTO policy_receipts VALUES(?,?,?,?)',
                (pol['id'],p['verify_event_id'],target['seq'],outcome))
    observed=[a for a in _attempts(con,pol['id']) if a['observed']]
    compatible=_compatible(pol,observed)
    windows=window_states(con,pol['volume'],pol['windows'])
    if not compatible:
        con.execute('UPDATE repair_policies SET state=? WHERE id=?',
                    ('scenario_uncovered',pol['id']))
        return {'status':'scenario_uncovered','policy_id':pol['id'],
                'seq':target['seq'],'block':target['block'],'outcome':outcome,
                'compatible_scenarios':[],
                'note':'observed history matches no approved scenario; guarantees void',
                'windows':windows['windows'],'recovered_value':windows['recovered_value']}
    spent=sum(a['cost'] for a in attempts)
    return {'status':'observed','policy_id':pol['id'],'seq':target['seq'],
            'block':target['block'],'outcome':outcome,
            'compatible_scenarios':compatible,
            'remaining_budget':pol['budget']-spent,
            'windows':windows['windows'],'recovered_value':windows['recovered_value']}
