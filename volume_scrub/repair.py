import hashlib,json
from .store import one,decide
from .replica import source,coded_source,domain_readable
from .scrub import readable_ranges

def start(con,p):
    observation=one(con,'SELECT * FROM observations WHERE volume=? AND block=? ORDER BY rowid DESC LIMIT 1',
                    (p['volume'],p['block']))
    if not observation or observation['status']!='damaged':return {'status':'rejected','reason':'no_damage_evidence'}
    candidate=source(con,p['volume'],p['block'])
    if not candidate:return {'status':'blocked','reason':'no_trusted_replica','readable_ranges':readable_ranges(con,p['volume'])}
    con.execute('INSERT INTO repairs VALUES(?,?,?,?,?,?,?)',
                (p['id'],p['volume'],p['block'],candidate['id'],observation['actual'],'prepared',candidate['generation']))
    con.execute('INSERT INTO preserved_bytes VALUES(?,?,?,?,?)',
                (p['id'],p['id'],p['volume'],p['block'],observation['actual']))
    result={'status':'prepared','source':candidate['id'],'old_checksum':observation['actual']}
    decide(con,p['volume'],p['block'],'repair',result['status'],result)
    return result

def finish(con,p):
    job=one(con,'SELECT * FROM repairs WHERE id=?',(p['id'],))
    if not job or job['status']!='prepared':return {'status':'rejected','reason':'unknown_or_completed_job'}
    candidate=source(con,job['volume'],job['block'])
    if not candidate or candidate['id']!=job['source_replica'] or p['actual']!=candidate['checksum']:
        status='failed';reason='reverify_mismatch'
    else:status='verified';reason='reverify_passed'
    con.execute('UPDATE repairs SET status=? WHERE id=?',(status,p['id']))
    result={'status':status,'reason':reason,'readable_ranges':readable_ranges(con,job['volume'])}
    decide(con,job['volume'],job['block'],'finish',status,result)
    return result

def gf2_solve(equations,k):
    """Solve XOR equations over GF(2); each equation is (coeffs, bytes).

    Returns {slice_index: int value} when the coefficients have full rank k,
    else None. Independence comes from the coefficient rows, never from
    comparing fragment bytes.
    """
    basis={}
    for coeffs,data in equations:
        x=0
        for j,c in enumerate(coeffs):
            if c:x|=1<<j
        y=int.from_bytes(data,'big')
        while x:
            p=x.bit_length()-1
            if p in basis:x^=basis[p][0];y^=basis[p][1]
            else:basis[p]=(x,y);break
    if len(basis)<k:return None
    sol={}
    for p in sorted(basis):
        mask,y=basis[p];val=y;rest=mask^(1<<p);r=0
        while rest:
            if rest&1:val^=sol[r]
            rest>>=1;r+=1
        sol[p]=val
    return sol

def decode_block(equations,k,slice_bytes):
    """Recover the original block: k slices concatenated in index order."""
    sol=gf2_solve(equations,k)
    if sol is None:return None
    return b''.join(sol[j].to_bytes(slice_bytes,'big') for j in range(k))

def start_coded(con,p):
    observation=one(con,'SELECT * FROM observations WHERE volume=? AND block=? ORDER BY rowid DESC LIMIT 1',
                    (p['volume'],p['block']))
    if not observation or observation['status']!='damaged':return {'status':'rejected','reason':'no_damage_evidence'}
    protection=p.get('protection')
    if protection not in ('none','domain'):return {'status':'rejected','reason':'unknown_protection'}
    plan=coded_source(con,p['volume'],p['block'],protection)
    if plan['status']!='ok':
        return {'status':'blocked','reason':plan['status'],'readable_ranges':readable_ranges(con,p['volume'])}
    con.execute('INSERT INTO coded_repairs VALUES(?,?,?,?,?,?,?,?)',
                (p['id'],p['volume'],p['block'],json.dumps(plan['fragments']),protection,
                 observation['actual'],'prepared',plan['generation']))
    con.execute('INSERT INTO preserved_bytes VALUES(?,?,?,?,?)',
                (p['id'],p['id'],p['volume'],p['block'],observation['actual']))
    result={'status':'prepared','fragments':plan['fragments'],'cost':plan['cost'],
            'protection':protection,'old_checksum':observation['actual']}
    decide(con,p['volume'],p['block'],'coded-repair',result['status'],result)
    return result

def finish_coded(con,p):
    job=one(con,'SELECT * FROM coded_repairs WHERE id=?',(p['id'],))
    if not job or job['status']!='prepared':return {'status':'rejected','reason':'unknown_or_completed_job'}
    v=one(con,'SELECT generation FROM volumes WHERE id=?',(job['volume'],))
    m=one(con,'SELECT * FROM coded_manifests WHERE volume=? AND block=? AND generation=?',
          (job['volume'],job['block'],job['generation']))
    if not v or v['generation']!=job['generation'] or not m:
        status,reason='failed','stale_generation'
    else:
        rows=json.loads(m['rows'])
        equations=[]
        for fid in json.loads(job['fragments']):
            f=one(con,'SELECT * FROM fragments WHERE id=?',(fid,))
            if f and f['status']=='healthy' and f['generation']==job['generation'] \
               and domain_readable(con,job['volume'],f['domain']):
                equations.append((rows[f['row_index']]['coeffs'],bytes.fromhex(f['bytes'])))
        block=decode_block(equations,m['k'],m['slice_bytes'])
        if block is None:
            # commitment cannot be met from still-trusted sources: keep the job
            # prepared and the old damage evidence untouched, wait for fragments
            result={'status':'blocked','reason':'insufficient_fragments',
                    'readable_ranges':readable_ranges(con,job['volume'])}
            decide(con,job['volume'],job['block'],'coded-verify',result['status'],result)
            return result
        digest=hashlib.sha256(block).hexdigest()
        if digest==m['block_sha256']:status,reason='verified','reverify_passed'
        else:status,reason='failed','checksum_mismatch'
    con.execute('UPDATE coded_repairs SET status=? WHERE id=?',(status,p['id']))
    result={'status':status,'reason':reason,'readable_ranges':readable_ranges(con,job['volume'])}
    if status=='verified':result['block_sha256']=digest
    decide(con,job['volume'],job['block'],'coded-verify',status,result)
    return result
