"""SQLite evidence ledger for block scrubbing."""
import json,sqlite3
from contextlib import contextmanager

SCHEMA='''
CREATE TABLE IF NOT EXISTS volumes(id TEXT PRIMARY KEY, generation INTEGER NOT NULL, blocks INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS manifests(volume TEXT, block INTEGER, generation INTEGER, checksum TEXT,
 PRIMARY KEY(volume,block,generation));
CREATE TABLE IF NOT EXISTS observations(id TEXT PRIMARY KEY, volume TEXT, block INTEGER, generation INTEGER,
 actual TEXT, status TEXT);
CREATE TABLE IF NOT EXISTS replicas(id TEXT PRIMARY KEY, volume TEXT, block INTEGER, generation INTEGER,
 checksum TEXT, readable INTEGER, status TEXT);
CREATE TABLE IF NOT EXISTS repairs(id TEXT PRIMARY KEY, volume TEXT, block INTEGER, source_replica TEXT,
 old_checksum TEXT, status TEXT, generation INTEGER);
CREATE TABLE IF NOT EXISTS scan_jobs(id TEXT PRIMARY KEY, volume TEXT, generation INTEGER,
 next_block INTEGER, state TEXT);
CREATE TABLE IF NOT EXISTS preserved_bytes(id TEXT PRIMARY KEY, repair_id TEXT, volume TEXT,
 block INTEGER, checksum TEXT);
CREATE TABLE IF NOT EXISTS decisions(id INTEGER PRIMARY KEY, volume TEXT, block INTEGER, kind TEXT,
 outcome TEXT, evidence TEXT);
CREATE TABLE IF NOT EXISTS events(id TEXT PRIMARY KEY, kind TEXT, payload TEXT, result TEXT);
CREATE TABLE IF NOT EXISTS repair_policies(id TEXT PRIMARY KEY, volume TEXT, generation INTEGER,
 budget INTEGER, costs_json TEXT, windows_json TEXT, scenarios_json TEXT, tree_json TEXT,
 guarantee INTEGER, best INTEGER, state TEXT);
CREATE TABLE IF NOT EXISTS policy_attempts(policy_id TEXT, seq INTEGER, block INTEGER, cost INTEGER,
 repair_id TEXT, observed INTEGER NOT NULL DEFAULT 0, outcome TEXT, PRIMARY KEY(policy_id,seq));
CREATE TABLE IF NOT EXISTS policy_receipts(policy_id TEXT, event_id TEXT, attempt_seq INTEGER,
 outcome TEXT, PRIMARY KEY(policy_id,event_id));
'''

@contextmanager
def db(path):
    con=sqlite3.connect(path);con.row_factory=sqlite3.Row;con.executescript(SCHEMA)
    try: yield con;con.commit()
    except: con.rollback();raise
    finally:con.close()

def one(con,sql,args=()):
    r=con.execute(sql,args).fetchone();return dict(r) if r else None
def allrows(con,sql,args=()):return [dict(x) for x in con.execute(sql,args)]
def decide(con,v,b,kind,outcome,evidence):
    con.execute('INSERT INTO decisions(volume,block,kind,outcome,evidence) VALUES(?,?,?,?,?)',
                (v,b,kind,outcome,json.dumps(evidence,sort_keys=True)))
