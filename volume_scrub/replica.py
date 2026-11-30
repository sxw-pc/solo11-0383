from .store import one,allrows,decide

def claim(con,p):
    v=one(con,'SELECT * FROM volumes WHERE id=?',(p['volume'],))
    if not v:return {'status':'rejected','reason':'unknown_volume'}
    manifest=one(con,'SELECT * FROM manifests WHERE volume=? AND block=? AND generation=?',
                 (p['volume'],p['block'],v['generation']))
    status='healthy' if manifest and p['generation']==v['generation'] and p['checksum']==manifest['checksum'] and p['readable'] else 'untrusted'
    con.execute('INSERT INTO replicas VALUES(?,?,?,?,?,?,?)',
                (p['id'],p['volume'],p['block'],p['generation'],p['checksum'],int(p['readable']),status))
    decide(con,p['volume'],p['block'],'replica',status,{'replica':p['id'],'generation':p['generation']})
    return {'status':status}

def source(con,volume,block):
    current=one(con,'SELECT generation FROM volumes WHERE id=?',(volume,))
    if not current:return None
    candidates=allrows(con,'SELECT * FROM replicas WHERE volume=? AND block=? AND generation=? AND status="healthy" ORDER BY id',
                       (volume,block,current['generation']))
    return candidates[0] if candidates else None
