import json
from .store import one,decide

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

def block_state(con,volume,block,generation=None):
    """Current readability of one block, from current-generation evidence only.

    The latest evidence in decision order wins. A new damaged/untrusted scrub
    re-closes the block even if an older repair was verified, and a verified
    repair re-opens it even if the last scrub said damaged. Prepared/failed
    repairs never count as readable.
    """
    v=one(con,'SELECT * FROM volumes WHERE id=?',(volume,))
    if not v:return {'readable':False,'reason':'unknown_volume'}
    gen=v['generation'] if generation is None else generation
    scrub=one(con,
        "SELECT outcome,id FROM decisions WHERE volume=? AND block=? AND kind='scrub' "
        'ORDER BY id DESC LIMIT 1',(volume,block))
    finish=one(con,
        "SELECT outcome,id FROM decisions WHERE volume=? AND block=? AND kind='finish' "
        'ORDER BY id DESC LIMIT 1',(volume,block))
    if finish and (not scrub or finish['id']>scrub['id']):
        if finish['outcome']=='verified':
            verified=one(con,'SELECT * FROM repairs WHERE volume=? AND block=? '
                             'AND status="verified" ORDER BY rowid DESC LIMIT 1',(volume,block))
            if verified and verified['generation']==gen:
                return {'readable':True,'reason':'repair_verified','generation':gen}
        return {'readable':False,'reason':finish['outcome'],'generation':gen}
    obs=one(con,'SELECT * FROM observations WHERE volume=? AND block=? ORDER BY rowid DESC LIMIT 1',
            (volume,block))
    if not obs:return {'readable':False,'reason':'no_current_evidence','generation':gen}
    if obs['generation']!=gen:
        return {'readable':False,'reason':'stale_generation','generation':gen}
    if obs['status']=='healthy':
        return {'readable':True,'reason':'scrub_healthy','generation':gen}
    if obs['status']=='damaged':
        return {'readable':False,'reason':'damaged','generation':gen}
    return {'readable':False,'reason':'untrusted','generation':gen}

def readable_ranges(con,volume):
    v=one(con,'SELECT * FROM volumes WHERE id=?',(volume,))
    if not v:return []
    result=[]
    for b in range(v['blocks']):
        state='readable' if block_state(con,volume,b,v['generation'])['readable'] else 'blocked'
        if result and result[-1]['status']==state:result[-1]['end']=b+1
        else:result.append({'start':b,'end':b+1,'status':state})
    return result

def _load_windows(con,volume,windows):
    if windows is not None:
        return windows
    pol=one(con,'SELECT windows_json FROM repair_policies WHERE volume=? ORDER BY rowid DESC LIMIT 1',
            (volume,))
    if not pol:return []
    return json.loads(pol['windows_json'])

def window_states(con,volume,windows=None,generation=None):
    """Service windows: open only while every member block has current-generation
    valid evidence (healthy scrub or verified repair not superseded by damage)."""
    v=one(con,'SELECT * FROM volumes WHERE id=?',(volume,))
    if not v:return {'status':'rejected','reason':'unknown_volume','windows':[]}
    gen=v['generation'] if generation is None else generation
    wins=_load_windows(con,volume,windows)
    out=[]
    for w in wins:
        members=[]
        for b in w['blocks']:
            st=block_state(con,volume,b,gen)
            members.append({'block':b,'readable':st['readable'],'reason':st['reason']})
        open_=all(m['readable'] for m in members)
        out.append({'id':w['id'],'blocks':list(w['blocks']),'value':w['value'],
                    'open':open_,'members':members})
    recovered=sum(w['value'] for w in out if w['open'])
    return {'status':'ok','volume':volume,'generation':gen,'windows':out,
            'recovered_value':recovered}

def windows(con,p):
    return window_states(con,p['volume'],p.get('windows'))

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
