import argparse,json
from .store import db,one
from . import scrub,replica,repair

HANDLERS={'register':scrub.register,'scrub':scrub.inspect,'scan':scrub.scan_batch,
          'windows':scrub.windows,'replica':replica.claim,
          'repair':repair.start,'verify':repair.finish,
          'policy-plan':repair.policy_plan,'policy-next':repair.policy_next,
          'policy-observe':repair.policy_observe}
def run(path,kind,p):
    with db(path) as con:
        old=one(con,'SELECT * FROM events WHERE id=?',(p['event_id'],))
        if old:
            if json.loads(old['payload'])!=p:raise ValueError('event id reused with changed payload')
            return json.loads(old['result'])
        result=HANDLERS[kind](con,p)
        con.execute('INSERT INTO events VALUES(?,?,?,?)',
                    (p['event_id'],kind,json.dumps(p,sort_keys=True),json.dumps(result,sort_keys=True)))
        return result

def main():
    ap=argparse.ArgumentParser();ap.add_argument('command',choices=HANDLERS)
    ap.add_argument('--fixture',required=True);ap.add_argument('--db',default='volume-scrub.sqlite')
    a=ap.parse_args()
    with open(a.fixture,encoding='utf8') as f:p=json.load(f)
    print(json.dumps(run(a.db,a.command,p),ensure_ascii=False,sort_keys=True))
if __name__=='__main__':main()
