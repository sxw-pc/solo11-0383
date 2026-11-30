import tempfile,unittest
from pathlib import Path
from volume_scrub.__main__ import run
from volume_scrub.store import db,one
from volume_scrub.scrub import readable_ranges

class ScrubTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.addCleanup(self.tmp.cleanup)
        self.path=str(Path(self.tmp.name)/'db.sqlite')
        self.vol={'event_id':'vol','id':'v1','generation':1,'blocks':3,'checksums':['a','b','c']}
        run(self.path,'register',self.vol)
    def inspect(self,actual,generation=1,event_id='obs'):
        return run(self.path,'scrub',dict(event_id=event_id,id=event_id,volume='v1',block=1,generation=generation,actual=actual))
    def replica(self,checksum='b',generation=1,event_id='rep'):
        return run(self.path,'replica',dict(event_id=event_id,id=event_id,volume='v1',block=1,generation=generation,checksum=checksum,readable=True))
    def test_manifest_generation_and_damage(self):
        self.assertEqual(self.inspect('b',generation=0)['status'],'untrusted')
        self.assertEqual(self.inspect('bad',event_id='damage')['status'],'damaged')
        with db(self.path) as con:self.assertEqual(readable_ranges(con,'v1')[0]['status'],'blocked')
    def test_repair_and_reverify(self):
        self.inspect('bad');self.assertEqual(self.replica()['status'],'healthy')
        self.assertEqual(run(self.path,'repair',dict(event_id='job',id='job',volume='v1',block=1))['status'],'prepared')
        self.assertEqual(run(self.path,'verify',dict(event_id='verify',id='job',actual='b'))['status'],'verified')
        with db(self.path) as con:self.assertEqual(readable_ranges(con,'v1')[1]['status'],'readable')
    def test_untrusted_replica_cannot_repair(self):
        self.inspect('bad');self.assertEqual(self.replica('x',event_id='badrep')['status'],'untrusted')
        self.assertEqual(run(self.path,'repair',dict(event_id='job',id='job',volume='v1',block=1))['reason'],'no_trusted_replica')
    def test_idempotency(self):
        p=dict(event_id='scan',id='scan',volume='v1',block=1,generation=1,actual='b')
        self.assertEqual(run(self.path,'scrub',p),run(self.path,'scrub',p))
        with self.assertRaises(ValueError):run(self.path,'scrub',{**p,'actual':'bad'})
    def test_interrupted_scan_and_preserved_old_bytes(self):
        first=run(self.path,'scan',dict(event_id='s1',id='job-s',volume='v1',start=0,actuals=['a','wrong']))
        self.assertEqual((first['status'],first['next_block']),('partial',2))
        self.assertEqual(run(self.path,'scan',dict(event_id='badcursor',id='job-s',volume='v1',start=0,actuals=['c']))['reason'],'scan_cursor_mismatch')
        self.assertEqual(run(self.path,'scan',dict(event_id='s2',id='job-s',volume='v1',start=2,actuals=['c']))['status'],'done')
        self.replica()
        run(self.path,'repair',dict(event_id='repair',id='repair',volume='v1',block=1))
        with db(self.path) as con:
            self.assertEqual(one(con,'SELECT checksum FROM preserved_bytes WHERE id="repair"')['checksum'],'wrong')
            self.assertEqual(readable_ranges(con,'v1'),[{'start':0,'end':1,'status':'readable'},
                                                       {'start':1,'end':2,'status':'blocked'},
                                                       {'start':2,'end':3,'status':'readable'}])
    def test_rebaseline_invalidates_old_scan_and_replica(self):
        self.inspect('b')
        self.replica()
        updated={**self.vol,'event_id':'new-baseline','generation':2,'checksums':['a','new-b','c']}
        self.assertEqual(run(self.path,'register',updated)['status'],'accepted')
        with db(self.path) as con:self.assertEqual(readable_ranges(con,'v1')[0]['status'],'blocked')
        self.assertEqual(self.inspect('b',generation=1,event_id='old-gen')['status'],'untrusted')
        self.assertEqual(self.replica(checksum='b',generation=1,event_id='old-rep')['status'],'untrusted')
        self.assertEqual(self.inspect('new-b',generation=2,event_id='new-gen')['status'],'healthy')
    def test_old_replica_cannot_repair_after_new_baseline(self):
        self.inspect('bad');self.replica()
        updated={**self.vol,'event_id':'new-baseline','generation':2,'checksums':['a','new-b','c']}
        run(self.path,'register',updated)
        self.inspect('damage-v2',generation=2,event_id='damage-v2')
        result=run(self.path,'repair',dict(event_id='repair-v2',id='repair-v2',volume='v1',block=1))
        self.assertEqual(result['reason'],'no_trusted_replica')
