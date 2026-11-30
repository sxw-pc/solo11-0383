from .store import one,allrows,decide
from . import diagnosis

# Fault-diagnosis entries: the trusted contract, privileged probes and the
# evidence-backed isolation state machine live behind the same event ledger.
def contract(con,p):return diagnosis.register_contract(con,p)
def probe(con,p):return diagnosis.probe(con,p)
def diagnose(con,p):return diagnosis.diagnose(con,p)
def apply_isolation(con,p):return diagnosis.apply_isolation(con,p)

def register(con,p):
    old=one(con,'SELECT * FROM volumes WHERE id=?',(p['id'],))
    if old and p['generation']<=old['generation']:return {'status':'rejected','reason':'stale_generation'}
    if p['blocks']<=0:return {'status':'rejected','reason':'empty_volume'}
    con.execute('INSERT INTO volumes VALUES(?,?,?) ON CONFLICT(id) DO UPDATE SET generation=excluded.generation,blocks=excluded.blocks',
                (p['id'],p['generation'],p['blocks']))
    for b,checksum in enumerate(p['checksums']):
        if b>=p['blocks']:break
        con.execute('INSERT INTO manifests VALUES(?,?,?,?)',(p['id'],b,p['generation'],checksum))
    return {'status':'accepted','blocks':p['blocks']}

def inspect(con,p):
    v=one(con,'SELECT * FROM volumes WHERE id=?',(p['volume'],))
    if not v:return {'status':'rejected','reason':'unknown_volume'}
    if not 0<=p['block']<v['blocks']:return {'status':'rejected','reason':'block_out_of_range'}
    expected=one(con,'SELECT * FROM manifests WHERE volume=? AND block=? AND generation=?',
                 (p['volume'],p['block'],v['generation']))
    if p['generation']!=v['generation'] or not expected:
        status='untrusted';reason='stale_or_missing_manifest'
    elif p['actual']==expected['checksum']:
        status='healthy';reason='checksum_match'
    else:status='damaged';reason='checksum_mismatch'
    con.execute('INSERT INTO observations VALUES(?,?,?,?,?,?)',
                (p['id'],p['volume'],p['block'],p['generation'],p['actual'],status))
    decide(con,p['volume'],p['block'],'scrub',status,{'reason':reason,'manifest':expected})
    return {'status':status,'reason':reason}

def readable_ranges(con,volume):
    v=one(con,'SELECT * FROM volumes WHERE id=?',(volume,))
    if not v:return []
    result=[]
    for b in range(v['blocks']):
        latest=one(con,'SELECT * FROM observations WHERE volume=? AND block=? ORDER BY rowid DESC LIMIT 1',(volume,b))
        repair=one(con,'SELECT * FROM repairs WHERE volume=? AND block=? ORDER BY rowid DESC LIMIT 1',(volume,b))
        state='readable' if (latest and latest['status']=='healthy' and latest['generation']==v['generation']) or (repair and repair['status']=='verified' and repair['generation']==v['generation']) else 'blocked'
        if result and result[-1]['status']==state:result[-1]['end']=b+1
        else:result.append({'start':b,'end':b+1,'status':state})
    return result

def scan_batch(con,p):
    v=one(con,'SELECT * FROM volumes WHERE id=?',(p['volume'],))
    if not v:return {'status':'rejected','reason':'unknown_volume'}
    job=one(con,'SELECT * FROM scan_jobs WHERE id=?',(p['id'],))
    if job and job['generation']!=v['generation']:
        return {'status':'rejected','reason':'manifest_changed_during_scan'}
    cursor=job['next_block'] if job else 0
    if p['start']!=cursor:return {'status':'rejected','reason':'scan_cursor_mismatch','expected':cursor}
    for offset,actual in enumerate(p['actuals']):
        b=cursor+offset
        if b>=v['blocks']:return {'status':'rejected','reason':'scan_past_end'}
        inspect(con,{'id':f'{p["id"]}-{b}','volume':p['volume'],'block':b,
                     'generation':v['generation'],'actual':actual})
    nxt=cursor+len(p['actuals']);state='done' if nxt==v['blocks'] else 'partial'
    con.execute('INSERT INTO scan_jobs VALUES(?,?,?,?,?) ON CONFLICT(id) DO UPDATE SET next_block=excluded.next_block,state=excluded.state',
                (p['id'],p['volume'],v['generation'],nxt,state))
    return {'status':state,'next_block':nxt,'readable_ranges':readable_ranges(con,p['volume'])}
