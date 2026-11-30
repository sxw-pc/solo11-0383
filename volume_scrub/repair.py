from .store import one,decide
from .replica import source
from .scrub import readable_ranges

def policy_plan(con,p):
    from .policy import plan
    return plan(con,p)

def policy_next(con,p):
    from .policy import next_attempt
    return next_attempt(con,p)

def policy_observe(con,p):
    from .policy import observe
    return observe(con,p)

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
