import hashlib,json
from .store import one,allrows,decide

MAX_K=4;MAX_ROWS=8;MAX_DOMAINS=2;MAX_SLICE_BYTES=32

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

def _hex64(s):return isinstance(s,str) and len(s)==64 and all(c in '0123456789abcdef' for c in s)

def coded_manifest(con,p):
    v=one(con,'SELECT * FROM volumes WHERE id=?',(p['volume'],))
    if not v:return {'status':'rejected','reason':'unknown_volume'}
    if p['generation']!=v['generation']:return {'status':'rejected','reason':'stale_generation'}
    if not 0<=p['block']<v['blocks']:return {'status':'rejected','reason':'block_out_of_range'}
    k=p.get('k');slice_bytes=p.get('slice_bytes');rows=p.get('rows');domains=p.get('domains')
    ok=isinstance(k,int) and not isinstance(k,bool) and 1<=k<=MAX_K \
       and isinstance(slice_bytes,int) and not isinstance(slice_bytes,bool) and 1<=slice_bytes<=MAX_SLICE_BYTES \
       and isinstance(rows,list) and 1<=len(rows)<=MAX_ROWS and _hex64(p.get('block_sha256')) \
       and isinstance(domains,list) and 1<=len(domains)<=MAX_DOMAINS \
       and all(isinstance(d,str) for d in domains) and len(set(domains))==len(domains)
    if ok:
        for r in rows:
            coeffs=r.get('coeffs') if isinstance(r,dict) else None
            if not(isinstance(coeffs,list) and len(coeffs)==k and all(c in (0,1) for c in coeffs)
                   and any(coeffs) and _hex64(r.get('sha256'))):ok=False;break
    if not ok:return {'status':'rejected','reason':'invalid_contract'}
    if one(con,'SELECT 1 AS x FROM coded_manifests WHERE volume=? AND block=? AND generation=?',
           (p['volume'],p['block'],p['generation'])):
        return {'status':'rejected','reason':'duplicate_manifest'}
    con.execute('INSERT INTO coded_manifests VALUES(?,?,?,?,?,?,?,?)',
                (p['volume'],p['block'],p['generation'],k,slice_bytes,p['block_sha256'],
                 json.dumps([{'coeffs':[int(c) for c in r['coeffs']],'sha256':r['sha256']} for r in rows]),
                 json.dumps(list(domains))))
    return {'status':'accepted','k':k,'rows':len(rows)}

def claim_fragment(con,p):
    v=one(con,'SELECT * FROM volumes WHERE id=?',(p['volume'],))
    if not v:return {'status':'rejected','reason':'unknown_volume'}
    m=one(con,'SELECT * FROM coded_manifests WHERE volume=? AND block=? AND generation=?',
          (p['volume'],p['block'],v['generation']))
    rows=json.loads(m['rows']) if m else []
    domains=json.loads(m['domains']) if m else []
    raw=p.get('bytes')
    raw=raw if isinstance(raw,str) else ''
    try:data=bytes.fromhex(raw)
    except ValueError:data=None
    row=p.get('row');cost=p.get('cost')
    ok=bool(m) and p.get('generation')==v['generation'] and p.get('domain') in domains \
       and isinstance(row,int) and not isinstance(row,bool) and 0<=row<len(rows) \
       and data is not None and len(data)==m['slice_bytes'] \
       and hashlib.sha256(data).hexdigest()==rows[row]['sha256'] \
       and isinstance(cost,int) and not isinstance(cost,bool) and cost>=0 and p.get('readable')
    status='healthy' if ok else 'untrusted'
    con.execute('INSERT INTO fragments VALUES(?,?,?,?,?,?,?,?,?,?,?)',
                (p['id'],p['volume'],p['block'],p.get('generation'),p.get('domain'),row,
                 cost if isinstance(cost,int) else -1,
                 hashlib.sha256(data).hexdigest() if data is not None else None,
                 raw,int(bool(p.get('readable'))),status))
    decide(con,p['volume'],p['block'],'fragment',status,
           {'fragment':p['id'],'generation':p.get('generation'),'domain':p.get('domain'),'row':row})
    return {'status':status}

def set_domain(con,p):
    v=one(con,'SELECT * FROM volumes WHERE id=?',(p['volume'],))
    if not v:return {'status':'rejected','reason':'unknown_volume'}
    readable=int(bool(p.get('readable')))
    con.execute('INSERT INTO domain_state VALUES(?,?,?) ON CONFLICT(volume,domain) DO UPDATE SET readable=excluded.readable',
                (p['volume'],p['domain'],readable))
    return {'status':'accepted','domain':p['domain'],'readable':bool(readable)}

def domain_readable(con,volume,domain):
    r=one(con,'SELECT readable FROM domain_state WHERE volume=? AND domain=?',(volume,domain))
    return bool(r['readable']) if r else True

def available_fragments(con,volume,block,generation):
    frags=allrows(con,'SELECT * FROM fragments WHERE volume=? AND block=? AND generation=? AND status="healthy" ORDER BY id',
                  (volume,block,generation))
    return [f for f in frags if f['readable'] and domain_readable(con,volume,f['domain'])]

def _mask(coeffs):
    m=0
    for j,c in enumerate(coeffs):
        if c:m|=1<<j
    return m

def gf2_rank(masks):
    basis={}
    for x in masks:
        while x:
            p=x.bit_length()-1
            if p in basis:x^=basis[p]
            else:basis[p]=x;break
    return len(basis)

def coded_source(con,volume,block,protection):
    """Pick the cheapest fragment set fulfilling the protection promise.

    protection 'none': coefficient rows must have rank k.
    protection 'domain': after removing any single declared fault domain the
    remaining rows must still have rank k. Rank comes from the manifest
    coefficients only; identical bytes or re-reported rows never add rank, and
    same-coefficient rows in different domains stay distinct candidates.
    """
    current=one(con,'SELECT generation FROM volumes WHERE id=?',(volume,))
    if not current:return {'status':'unknown_volume'}
    m=one(con,'SELECT * FROM coded_manifests WHERE volume=? AND block=? AND generation=?',
          (volume,block,current['generation']))
    if not m:return {'status':'no_coded_manifest'}
    rows=json.loads(m['rows']);domains=json.loads(m['domains']);k=m['k']
    best={}
    for f in available_fragments(con,volume,block,current['generation']):
        key=(_mask(rows[f['row_index']]['coeffs']),f['domain'])
        if key not in best or (f['cost'],f['id'])<(best[key]['cost'],best[key]['id']):best[key]=f
    cands=sorted(best.values(),key=lambda f:(f['cost'],f['id']))
    chosen=None
    for combo in range(1,1<<len(cands)):
        sel=[cands[i] for i in range(len(cands)) if combo>>i&1]
        masks=[_mask(rows[f['row_index']]['coeffs']) for f in sel]
        if protection=='domain':
            feasible=all(gf2_rank([x for f,x in zip(sel,masks) if f['domain']!=d])>=k for d in domains)
        else:feasible=gf2_rank(masks)>=k
        if not feasible:continue
        ids=tuple(sorted(f['id'] for f in sel))
        key=(sum(f['cost'] for f in sel),len(sel),ids)
        if chosen is None or key<chosen[0]:chosen=(key,list(ids))
    if chosen is None:return {'status':'insufficient_fragments'}
    return {'status':'ok','fragments':chosen[1],'cost':chosen[0][0],'generation':current['generation']}
