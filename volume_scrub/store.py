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
CREATE TABLE IF NOT EXISTS fault_contracts(id TEXT PRIMARY KEY, volume TEXT, block INTEGER,
 generation INTEGER, components TEXT, paths TEXT, fault_sets TEXT, probe_budget INTEGER);
CREATE TABLE IF NOT EXISTS probes(id TEXT PRIMARY KEY, contract TEXT, volume TEXT, block INTEGER,
 generation INTEGER, path TEXT, result TEXT, explainable INTEGER);
CREATE TABLE IF NOT EXISTS isolation_state(contract TEXT PRIMARY KEY, volume TEXT, block INTEGER,
 generation INTEGER, isolated TEXT, reason TEXT, evidence TEXT);
CREATE TABLE IF NOT EXISTS isolation_events(id TEXT PRIMARY KEY, contract TEXT, isolated TEXT,
 reason TEXT, evidence TEXT);
'''
# Newer ledgers already carry these columns inside SCHEMA; older files need an
# in-place migration so an existing replica table gains its path record.
MIGRATIONS=('ALTER TABLE replicas ADD COLUMN path TEXT',)

@contextmanager
def db(path):
    con=sqlite3.connect(path);con.row_factory=sqlite3.Row
    con.executescript(SCHEMA)
    for stmt in MIGRATIONS:
        try:con.execute(stmt)
        except sqlite3.OperationalError:pass
    try: yield con;con.commit()
    except: con.rollback();raise
    finally:con.close()

def one(con,sql,args=()):
    r=con.execute(sql,args).fetchone();return dict(r) if r else None
def allrows(con,sql,args=()):return [dict(x) for x in con.execute(sql,args)]
def decide(con,v,b,kind,outcome,evidence):
    con.execute('INSERT INTO decisions(volume,block,kind,outcome,evidence) VALUES(?,?,?,?,?)',
                (v,b,kind,outcome,json.dumps(evidence,sort_keys=True)))
