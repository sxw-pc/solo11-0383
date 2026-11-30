"""Fault contracts and evidence-bounded path diagnosis.

A contract is the *trusted premise* of an offline diagnosis: a finite set of
components, the components traversed by every replica/probe path, and the
fault sets that the model allows.  It is not a claim about which hardware is
actually broken.

Synthetic observation model: a probe on a path returns ``mismatch`` exactly
when that path intersects the (unknown) fault set, otherwise ``match``.
Only probe receipts already recorded in the ledger can narrow the set of
still-possible faults; a hypothesis is never accepted as a runtime input.
Receipts that no allowed fault set can explain leave the model's coverage
and conservatively block every path of the contract.
"""
import json
from .store import one, allrows, decide

MAX_COMPONENTS = 4
MAX_FAULT_SETS = 4
MAX_PATHS = 4
MAX_EXTRA_PROBES = 2


def _loads(value):
    return json.loads(value) if isinstance(value, str) else value


def load_contract(con, contract_id):
    row = one(con, 'SELECT * FROM fault_contracts WHERE id=?', (contract_id,))
    if not row:
        return None
    return {
        'id': row['id'], 'volume': row['volume'], 'block': row['block'],
        'generation': row['generation'],
        'components': list(_loads(row['components'])),
        'paths': [dict(p) for p in _loads(row['paths'])],
        'fault_sets': [set(s) for s in _loads(row['fault_sets'])],
        'probe_budget': row['probe_budget'],
    }


def current_generation(con, volume):
    v = one(con, 'SELECT generation FROM volumes WHERE id=?', (volume,))
    return v['generation'] if v else None


def register_contract(con, p):
    v = one(con, 'SELECT * FROM volumes WHERE id=?', (p['volume'],))
    if not v:
        return {'status': 'rejected', 'reason': 'unknown_volume'}
    if not 0 <= p['block'] < v['blocks']:
        return {'status': 'rejected', 'reason': 'block_out_of_range'}
    components = list(p['components'])
    paths = list(p['paths'])
    fault_sets = list(p['fault_sets'])
    budget = int(p.get('probe_budget', MAX_EXTRA_PROBES))
    if not (1 <= len(components) <= MAX_COMPONENTS):
        return {'status': 'rejected', 'reason': 'components_out_of_range'}
    if not (1 <= len(paths) <= MAX_PATHS):
        return {'status': 'rejected', 'reason': 'paths_out_of_range'}
    if not (1 <= len(fault_sets) <= MAX_FAULT_SETS):
        return {'status': 'rejected', 'reason': 'fault_sets_out_of_range'}
    if not 0 <= budget <= MAX_EXTRA_PROBES:
        return {'status': 'rejected', 'reason': 'probe_budget_out_of_range'}
    names = set(components)
    if len(names) != len(components):
        return {'status': 'rejected', 'reason': 'duplicate_component'}
    path_names = []
    for path in paths:
        missing = [c for c in path['components'] if c not in names]
        if missing:
            return {'status': 'rejected', 'reason': 'path_unknown_component', 'path': path['name']}
        if not path['components']:
            return {'status': 'rejected', 'reason': 'empty_path', 'path': path['name']}
        path_names.append(path['name'])
    if len(set(path_names)) != len(path_names):
        return {'status': 'rejected', 'reason': 'duplicate_path'}
    norm_sets = []
    for fs in fault_sets:
        bad = [c for c in fs if c not in names]
        if bad:
            return {'status': 'rejected', 'reason': 'fault_set_unknown_component'}
        norm = frozenset(fs)
        if norm in norm_sets:
            return {'status': 'rejected', 'reason': 'duplicate_fault_set'}
        norm_sets.append(norm)
    # One trusted premise per block: a second contract id on the same block
    # would make path qualification ambiguous. Redefining under the same id
    # keeps the receipt history, which is re-evaluated against the new model.
    existing = one(con, 'SELECT id FROM fault_contracts WHERE volume=? AND block=?',
                   (p['volume'], p['block']))
    if existing and existing['id'] != p['id']:
        return {'status': 'rejected', 'reason': 'contract_already_defined',
                'contract': existing['id']}
    con.execute('INSERT INTO fault_contracts(id,volume,block,generation,components,paths,fault_sets,probe_budget)'
                ' VALUES(?,?,?,?,?,?,?,?) ON CONFLICT(id) DO UPDATE SET'
                ' volume=excluded.volume,block=excluded.block,generation=excluded.generation,'
                ' components=excluded.components,paths=excluded.paths,'
                ' fault_sets=excluded.fault_sets,probe_budget=excluded.probe_budget',
                (p['id'], p['volume'], p['block'], v['generation'],
                 json.dumps(components), json.dumps(paths, sort_keys=True),
                 json.dumps(sorted((sorted(s) for s in norm_sets))), budget))
    result = {'status': 'registered', 'id': p['id'], 'paths': path_names,
              'fault_sets': [sorted(s) for s in norm_sets], 'probe_budget': budget}
    decide(con, p['volume'], p['block'], 'fault_contract', 'registered', result)
    return result


def observe(fault_set, path_components):
    """Synthetic probe model: mismatch iff the path meets a faulty component."""
    return 'mismatch' if set(fault_set) & set(path_components) else 'match'


def load_receipts(con, contract_id):
    return allrows(con, 'SELECT * FROM probes WHERE contract=? ORDER BY rowid', (contract_id,))


def explained_sets(contract, receipts):
    """Return fault sets consistent with every receipt, or None if none fit."""
    possible = []
    for fs in contract['fault_sets']:
        ok = True
        for r in receipts:
            if observe(fs, _path_components(contract, r['path'])) != r['result']:
                ok = False
                break
        if ok:
            possible.append(fs)
    return possible or None


def _path_components(contract, name):
    for path in contract['paths']:
        if path['name'] == name:
            return path['components']
    raise KeyError(name)


def suspect_paths(contract, possible):
    """Paths that could intersect a fault under at least one possible case."""
    result = []
    for path in contract['paths']:
        comps = set(path['components'])
        if any(comps & fs for fs in possible):
            result.append(comps)
    return result


def minimal_isolation(contract, possible):
    """Smallest safe isolation, preferring the one that keeps the largest
    safe supply set.  A safe isolation must intersect every suspect path so
    that no path still serving can be bad in any possible case."""
    suspects = suspect_paths(contract, possible)
    if not suspects:
        return []
    comps = list(contract['components'])
    best = None
    for mask in range(1, 1 << len(comps)):
        iso = {comps[i] for i in range(len(comps)) if mask & (1 << i)}
        if not all(iso & path for path in suspects):
            continue
        supply = safe_supply(contract, possible, iso)
        key = (-len(supply), len(iso), sorted(iso))
        if best is None or key < best[0]:
            best = (key, sorted(iso))
    return best[1] if best else sorted(comps)


def signature(contract, fault_set):
    return tuple((path['name'], observe(fault_set, path['components']))
                 for path in contract['paths'])


def safe_supply(contract, possible, isolated):
    """Paths safe for every still-possible fault and outside the isolation."""
    isolated = set(isolated)
    qualified = []
    for path in contract['paths']:
        comps = set(path['components'])
        if comps & isolated:
            continue
        if all(not (comps & fs) for fs in possible):
            qualified.append(path['name'])
    return sorted(qualified)


def _leaf(contract, possible):
    iso = minimal_isolation(contract, possible)
    return {'leaf': True,
            'fault_sets': sorted((sorted(s) for s in possible)),
            'isolation': iso,
            'qualified_paths': safe_supply(contract, possible, iso)}


def build_tree(contract, possible, remaining):
    """Find an executable probe tree whose leaves each keep one maximal safe
    supply set.  Return None when no tree inside the budget resolves the
    ambiguity — the caller must then keep the ambiguity explicit."""
    groups = {}
    for fs in possible:
        groups.setdefault(signature(contract, fs), []).append(fs)
    supplies = {tuple(safe_supply(contract, group, minimal_isolation(contract, group)))
                for group in groups.values()}
    if len(groups) == 1 or len(supplies) == 1:
        return _leaf(contract, possible)
    if remaining <= 0:
        return None
    for path in contract['paths']:
        branches = {}
        for fs in possible:
            branches.setdefault(observe(fs, path['components']), []).append(fs)
        if len(branches) == 1:
            continue
        subtrees = {}
        ok = True
        for outcome, members in sorted(branches.items()):
            subtree = build_tree(contract, members, remaining - 1)
            if subtree is None:
                ok = False
                break
            subtrees[outcome] = subtree
        if ok:
            return {'leaf': False, 'path': path['name'], 'branches': subtrees}
    return None


def current_isolation(con, contract_id):
    row = one(con, 'SELECT * FROM isolation_state WHERE contract=?', (contract_id,))
    if not row:
        return set()
    return set(_loads(row['isolated']))


def qualification(con, volume, block, path_name):
    """Current path eligibility consumed by replica.source and repair reverify.

    A path qualifies only when its contract is current, the diagnosis stays
    inside model coverage, and no still-possible fault (nor the applied
    isolation) touches it.  Historical healthy labels and old probe receipts
    are never enough on their own."""
    row = one(con, 'SELECT * FROM fault_contracts WHERE volume=? AND block=?', (volume, block))
    if not row:
        return {'eligible': True, 'contract': None}
    cid = row['id']
    gen = current_generation(con, volume)
    if gen != row['generation']:
        # A superseded contract can neither qualify nor disqualify a path;
        # a current diagnosis must be defined for the new generation first.
        return {'eligible': False, 'contract': cid, 'reason': 'stale_generation'}
    full = load_contract(con, cid)
    try:
        components = set(_path_components(full, path_name))
    except KeyError:
        return {'eligible': False, 'contract': cid, 'reason': 'unknown_path'}
    receipts = load_receipts(con, cid)
    possible = explained_sets(full, receipts)
    if possible is None:
        return {'eligible': False, 'contract': cid, 'reason': 'model_not_covered'}
    isolated = current_isolation(con, cid)
    if components & isolated:
        return {'eligible': False, 'contract': cid, 'reason': 'path_isolated'}
    if any(components & fs for fs in possible):
        return {'eligible': False, 'contract': cid, 'reason': 'path_suspect'}
    return {'eligible': True, 'contract': cid,
            'possible_faults': sorted((sorted(s) for s in possible))}


def probe(con, p):
    contract = load_contract(con, p['id'])
    if not contract:
        return {'status': 'rejected', 'reason': 'unknown_contract'}
    if current_generation(con, contract['volume']) != contract['generation']:
        return {'status': 'rejected', 'reason': 'stale_generation'}
    try:
        components = _path_components(contract, p['path'])
    except KeyError:
        return {'status': 'rejected', 'reason': 'unknown_path'}
    if p['result'] not in ('match', 'mismatch'):
        return {'status': 'rejected', 'reason': 'unknown_probe_result'}
    receipts = load_receipts(con, p['id'])
    # Replaying an identical receipt never consumes budget.
    if any(r['id'] == p['receipt'] for r in receipts):
        prior = next(r for r in receipts if r['id'] == p['receipt'])
        if (prior['path'], prior['result']) == (p['path'], p['result']):
            return {'status': 'duplicate', 'reason': 'receipt_already_recorded'}
        return {'status': 'rejected', 'reason': 'receipt_replayed_with_changed_payload'}
    if any(r['path'] == p['path'] and r['result'] == p['result'] for r in receipts):
        return {'status': 'duplicate', 'reason': 'receipt_already_recorded'}
    extra = max(0, len(receipts) - 1)
    if extra >= contract['probe_budget']:
        return {'status': 'rejected', 'reason': 'probe_budget_exhausted',
                'budget': contract['probe_budget']}
    explainable = any(observe(fs, components) == p['result'] for fs in contract['fault_sets'])
    con.execute('INSERT INTO probes(id,contract,volume,block,generation,path,result,explainable)'
                ' VALUES(?,?,?,?,?,?,?,?)',
                (p['receipt'], p['id'], contract['volume'], contract['block'],
                 contract['generation'], p['path'], p['result'], int(explainable)))
    receipts = load_receipts(con, p['id'])
    possible = explained_sets(contract, receipts)
    evidence = {'contract': p['id'], 'path': p['path'], 'result': p['result'],
                'explainable': explainable,
                'possible_faults': sorted((sorted(s) for s in possible or []))}
    if possible is None:
        # Outside the model: block every path first, then demand a new contract.
        all_components = sorted(contract['components'])
        _replace_isolation(con, contract, all_components, 'model_not_covered', evidence)
        result = {'status': 'model_not_covered', 'contract': p['id'],
                  'reason': 'result_unexplained_by_contract',
                  'qualified_paths': [], 'isolated': all_components}
        decide(con, contract['volume'], contract['block'], 'probe', 'model_not_covered', evidence)
        return result
    iso = minimal_isolation(contract, possible)
    result = {'status': 'recorded', 'contract': p['id'], 'path': p['path'],
              'result': p['result'],
              'possible_faults': sorted((sorted(s) for s in possible)),
              'conservative_isolation': iso,
              'qualified_paths': safe_supply(contract, possible, iso)}
    decide(con, contract['volume'], contract['block'], 'probe', 'recorded', evidence)
    return result


def diagnose(con, p):
    contract = load_contract(con, p['id'])
    if not contract:
        return {'status': 'rejected', 'reason': 'unknown_contract'}
    if current_generation(con, contract['volume']) != contract['generation']:
        return {'status': 'rejected', 'reason': 'stale_generation'}
    receipts = load_receipts(con, p['id'])
    possible = explained_sets(contract, receipts)
    if possible is None:
        return {'status': 'model_not_covered', 'contract': p['id'],
                'reason': 'result_unexplained_by_contract',
                'qualified_paths': [], 'tree': None}
    remaining = max(0, contract['probe_budget'] - max(0, len(receipts) - 1))
    tree = build_tree(contract, possible, remaining)
    iso = minimal_isolation(contract, possible)
    result = {
        'status': 'diagnosed', 'contract': p['id'], 'mode': p.get('mode', 'precise'),
        'possible_faults': sorted((sorted(s) for s in possible)),
        'conservative_isolation': iso,
        'qualified_paths': safe_supply(contract, possible, iso),
        'applied_isolation': sorted(current_isolation(con, p['id'])),
        'probes_used': len(receipts), 'probes_remaining': remaining,
        'tree': tree,
    }
    if tree is None:
        result['status'] = 'ambiguous'
        result['reason'] = 'budget_cannot_distinguish_safe_supply'
    decide(con, contract['volume'], contract['block'], 'diagnose', result['status'],
            {k: result[k] for k in ('possible_faults', 'probes_remaining')})
    return result


def _replace_isolation(con, contract, isolated, reason, evidence):
    # Single-row UPSERT: the new evidence-backed state replaces the old one
    # atomically; there is no window where isolation is first cleared.
    con.execute('INSERT INTO isolation_state VALUES(?,?,?,?,?,?,?) '
                'ON CONFLICT(contract) DO UPDATE SET volume=excluded.volume,'
                'block=excluded.block,generation=excluded.generation,'
                'isolated=excluded.isolated,reason=excluded.reason,evidence=excluded.evidence',
                (contract['id'], contract['volume'], contract['block'],
                 contract['generation'], json.dumps(sorted(isolated)),
                 reason, json.dumps(evidence, sort_keys=True)))


def apply_isolation(con, p):
    contract = load_contract(con, p['id'])
    if not contract:
        return {'status': 'rejected', 'reason': 'unknown_contract'}
    if current_generation(con, contract['volume']) != contract['generation']:
        return {'status': 'rejected', 'reason': 'stale_generation'}
    isolated = set(p['isolated'])
    unknown = sorted(c for c in isolated if c not in set(contract['components']))
    if unknown:
        return {'status': 'rejected', 'reason': 'unknown_component', 'components': unknown}
    receipts = load_receipts(con, p['id'])
    prior_event = one(con, 'SELECT * FROM isolation_events WHERE id=?', (p['receipt'],))
    if prior_event:
        return {'status': 'rejected', 'reason': 'receipt_replayed'}
    possible = explained_sets(contract, receipts)
    if possible is None:
        return {'status': 'rejected', 'reason': 'model_not_covered',
                'detail': 'redefine_contract_before_isolation'}
    # Safety: every path that could intersect any still-possible fault must be
    # taken out of service by the isolation.  Over-isolation is allowed (the
    # conservative A case); under-isolation that leaves a suspect path serving
    # is rejected.
    suspect = suspect_paths(contract, possible)
    uncovered = [sorted(comps) for comps in suspect if not (comps & isolated)]
    if uncovered:
        return {'status': 'rejected', 'reason': 'unsafe_isolation',
                'uncovered_paths': uncovered}
    evidence = {'mode': p.get('mode', 'precise'), 'receipts': len(receipts),
                'possible_faults': sorted((sorted(s) for s in possible)),
                'reason': p.get('reason', 'evidence_backed_isolation')}
    _replace_isolation(con, contract, isolated, p.get('reason', 'evidence_backed_isolation'), evidence)
    con.execute('INSERT INTO isolation_events VALUES(?,?,?,?,?)',
                (p['receipt'], p['id'], json.dumps(sorted(isolated)),
                 p.get('reason', 'evidence_backed_isolation'),
                 json.dumps(evidence, sort_keys=True)))
    qualified = safe_supply(contract, possible, isolated)
    result = {'status': 'applied', 'contract': p['id'],
              'isolated': sorted(isolated), 'qualified_paths': qualified}
    decide(con, contract['volume'], contract['block'], 'apply_isolation', 'applied', evidence)
    return result
