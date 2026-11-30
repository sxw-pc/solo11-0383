from .store import one,allrows,decide
from .diagnosis import qualification

def claim(con,p):
    v=one(con,'SELECT * FROM volumes WHERE id=?',(p['volume'],))
    if not v:return {'status':'rejected','reason':'unknown_volume'}
    manifest=one(con,'SELECT * FROM manifests WHERE volume=? AND block=? AND generation=?',
                 (p['volume'],p['block'],v['generation']))
    path=p.get('path')
    has_contract=one(con,'SELECT id FROM fault_contracts WHERE volume=? AND block=?',(p['volume'],p['block']))
    if has_contract and not path:
        q={'eligible':False,'reason':'path_required_by_contract'}
    else:
        q=qualification(con,p['volume'],p['block'],path) if path else {'eligible':True}
    base_ok=bool(manifest and p['generation']==v['generation'] and p['checksum']==manifest['checksum'] and p['readable'])
    if base_ok and q['eligible']:
        status='healthy';reason='checksum_match'
    elif path and not q['eligible']:
        status='untrusted';reason=q.get('reason','path_not_qualified')
    else:
        status='untrusted';reason='checksum_or_readability_failed'
    con.execute('INSERT INTO replicas VALUES(?,?,?,?,?,?,?,?)',
                (p['id'],p['volume'],p['block'],p['generation'],p['checksum'],int(p['readable']),status,path))
    decide(con,p['volume'],p['block'],'replica',status,
           {'replica':p['id'],'generation':p['generation'],'path':path,'path_reason':reason})
    return {'status':status,'reason':reason}

def source(con,volume,block):
    current=one(con,'SELECT generation FROM volumes WHERE id=?',(volume,))
    if not current:return None
    candidates=allrows(con,'SELECT * FROM replicas WHERE volume=? AND block=? AND generation=? AND status="healthy" ORDER BY id',
                       (volume,block,current['generation']))
    # The old healthy label alone never re-enables supply: every candidate is
    # re-checked against current contract coverage and isolation state.
    for candidate in candidates:
        q=qualification(con,volume,block,candidate['path'])
        if q['eligible']:
            return candidate
    return None
