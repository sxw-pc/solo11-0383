import hashlib,json,tempfile,unittest
from pathlib import Path
from volume_scrub.__main__ import run
from volume_scrub.store import db,one,allrows
from volume_scrub.scrub import readable_ranges
from volume_scrub.repair import decode_block

def sha(b):return hashlib.sha256(b).hexdigest()

# k=2, two-byte slices; original block is the slices concatenated in index order.
SLICES=[bytes.fromhex('dead'),bytes.fromhex('beef')]
BLOCK=b''.join(SLICES)
COEFFS=[[1,0],[0,1],[1,0],[1,1]]  # rows a,b,c,d of the worked example

def xor_rows(coeffs,slices=SLICES):
    out=bytearray(len(slices[0]))
    for bit,s in zip(coeffs,slices):
        if bit:
            for i,x in enumerate(s):out[i]^=x
    return bytes(out)

class CodedRepairTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.addCleanup(self.tmp.cleanup)
        self.path=str(Path(self.tmp.name)/'db.sqlite')
        run(self.path,'register',{'event_id':'vol','id':'v1','generation':1,'blocks':2,'checksums':['h0','h1']})
    def manifest(self,event_id='cm',slices=SLICES,rows=COEFFS,block_sha=None,**over):
        p=dict(event_id=event_id,id=event_id,volume='v1',block=1,generation=1,k=len(slices),
               slice_bytes=len(slices[0]),block_sha256=block_sha or sha(b''.join(slices)),
               rows=[{'coeffs':c,'sha256':sha(xor_rows(c,slices))} for c in rows],domains=['A','B'])
        p.update(over)
        return run(self.path,'coded-manifest',p)
    def fragment(self,fid,row,domain,cost,data=None,generation=1,readable=True):
        data=xor_rows(COEFFS[row]) if data is None else data
        return run(self.path,'fragment',dict(event_id=fid,id=fid,volume='v1',block=1,generation=generation,
                                             domain=domain,row=row,cost=cost,bytes=data.hex(),readable=readable))
    def fragments_abcd(self):
        self.fragment('a',0,'A',1);self.fragment('b',1,'A',1)
        self.fragment('c',2,'B',2);self.fragment('d',3,'B',2)
    def damage(self,event_id='obs',actual='corrupt',generation=1):
        return run(self.path,'scrub',dict(event_id=event_id,id=event_id,volume='v1',block=1,generation=generation,actual=actual))
    def coded_repair(self,jid,protection):
        return run(self.path,'coded-repair',dict(event_id=jid,id=jid,volume='v1',block=1,protection=protection))
    def coded_verify(self,jid):
        return run(self.path,'coded-verify',dict(event_id=jid+'-v',id=jid))
    def ranges(self):
        with db(self.path) as con:return readable_ranges(con,'v1')
    def block1(self):
        return next(r['status'] for r in self.ranges() if r['start']<=1<r['end'])

    def test_decode_recovers_original_byte_order(self):
        # rows presented out of order still yield slices in index order
        eqs=[([1,1],xor_rows([1,1])),([1,0],xor_rows([1,0]))]
        self.assertEqual(decode_block(eqs,2,2),BLOCK)
        # k=4 triangular system, scrambled row order
        s4=[bytes([0x10+i,0x20+i,0x30+i]) for i in range(4)]
        rows4=[[1,0,0,0],[1,1,0,0],[1,1,1,0],[1,1,1,1]]
        eqs4=[(c,xor_rows(c,s4)) for c in [rows4[3],rows4[1],rows4[2],rows4[0]]]
        self.assertEqual(decode_block(eqs4,4,3),b''.join(s4))
        # duplicated information never reaches full rank
        self.assertIsNone(decode_block([([1,0],xor_rows([1,0])),([1,0],xor_rows([1,0]))],2,2))

    def test_minimal_commitment_recovers_block_bytes(self):
        self.manifest();self.fragments_abcd();self.damage()
        plan=self.coded_repair('job-min','none')
        self.assertEqual((plan['status'],plan['fragments'],plan['cost']),('prepared',['a','b'],2))
        result=self.coded_verify('job-min')
        self.assertEqual((result['status'],result['reason']),('verified','reverify_passed'))
        self.assertEqual(result['block_sha256'],sha(BLOCK))
        self.assertEqual(self.block1(),'readable')
        with db(self.path) as con:
            job=one(con,'SELECT * FROM coded_repairs WHERE id="job-min"')
            self.assertEqual((job['protection'],job['generation']),('none',1))
            frags={f['id']:f for f in allrows(con,'SELECT * FROM fragments')}
            eqs=[(COEFFS[frags[f]['row_index']],bytes.fromhex(frags[f]['bytes'])) for f in json.loads(job['fragments'])]
            self.assertEqual(decode_block(eqs,2,2),BLOCK)

    def test_same_row_new_id_and_same_coeffs_new_row_add_no_rank(self):
        self.manifest()
        self.fragment('a1',0,'A',1)
        self.fragment('a2',0,'A',1)   # same coding row re-reported under a new id
        self.fragment('c',2,'B',2)    # different row and domain, same coefficients [1,0]
        self.damage()
        self.assertEqual(self.coded_repair('job','none')['reason'],'insufficient_fragments')
        self.assertEqual(self.block1(),'blocked')

    def test_block_digest_mismatch_is_not_marked_readable(self):
        self.manifest(block_sha=sha(b'not-the-block'))
        self.fragment('a',0,'A',1);self.fragment('b',1,'A',1)
        self.damage()
        self.assertEqual(self.coded_repair('job','none')['status'],'prepared')
        result=self.coded_verify('job')
        self.assertEqual((result['status'],result['reason']),('failed','checksum_mismatch'))
        self.assertEqual(self.block1(),'blocked')
        with db(self.path) as con:
            self.assertEqual(one(con,'SELECT checksum FROM preserved_bytes WHERE id="job"')['checksum'],'corrupt')
            self.assertEqual(one(con,'SELECT status FROM observations WHERE volume="v1" AND block=1 ORDER BY rowid DESC LIMIT 1')['status'],'damaged')

    def test_domain_withdrawal_changes_real_decodability(self):
        self.manifest();self.fragments_abcd();self.damage()
        cheap=self.coded_repair('job-min','none')
        guarded=self.coded_repair('job-dom','domain')
        self.assertEqual((cheap['fragments'],cheap['cost']),(['a','b'],2))
        self.assertEqual((guarded['fragments'],guarded['cost']),(['a','b','c','d'],6))
        run(self.path,'domain',{'event_id':'wd','id':'wd','volume':'v1','domain':'A','readable':False})
        stalled=self.coded_verify('job-min')
        self.assertEqual((stalled['status'],stalled['reason']),('blocked','insufficient_fragments'))
        self.assertEqual(self.block1(),'blocked')
        with db(self.path) as con:
            self.assertEqual(one(con,'SELECT status FROM coded_repairs WHERE id="job-min"')['status'],'prepared')
        done=self.coded_verify('job-dom')
        self.assertEqual(done['status'],'verified')
        self.assertEqual(done['block_sha256'],sha(BLOCK))
        self.assertEqual(self.block1(),'readable')
        # a fresh minimal plan after the withdrawal can only use domain B rows
        fresh=self.coded_repair('job-fresh','none')
        self.assertEqual((fresh['fragments'],fresh['cost']),(['c','d'],4))

    def test_protection_promise_needs_real_cross_domain_redundancy(self):
        self.manifest()
        self.fragment('a',0,'A',1);self.fragment('b',1,'A',1)
        self.fragment('a2',0,'A',1);self.fragment('b2',1,'A',1)  # k extra copies, still one domain
        self.damage()
        self.assertEqual(self.coded_repair('job-dom','domain')['reason'],'insufficient_fragments')
        cheap=self.coded_repair('job-min','none')
        self.assertEqual((cheap['status'],cheap['cost']),('prepared',2))

    def test_equal_byte_rows_still_count_by_coefficients(self):
        # s0 == s1, so rows [1,0] and [0,1] carry identical bytes but stay independent
        slices=[b'\xaa\xbb',b'\xaa\xbb'];block=b''.join(slices);rows=[[1,0],[0,1]]
        self.manifest(slices=slices,rows=rows)
        data=xor_rows([1,0],slices)
        self.fragment('a',0,'A',1,data=data)
        self.fragment('b',1,'A',1,data=data)  # same bytes as a, different coding row
        self.damage()
        self.assertEqual(self.coded_repair('job','none')['status'],'prepared')
        result=self.coded_verify('job')
        self.assertEqual(result['status'],'verified')
        self.assertEqual(result['block_sha256'],sha(block))

    def test_guarded_job_verifies_without_any_failure(self):
        # all four rows still present: over-determined system decodes fine
        self.manifest();self.fragments_abcd();self.damage()
        plan=self.coded_repair('job-dom','domain')
        self.assertEqual((plan['status'],plan['cost']),('prepared',6))
        result=self.coded_verify('job-dom')
        self.assertEqual((result['status'],result['reason']),('verified','reverify_passed'))
        self.assertEqual(result['block_sha256'],sha(BLOCK))
        self.assertEqual(self.block1(),'readable')

    def test_generation_binding(self):
        self.manifest();self.fragments_abcd();self.damage()
        self.coded_repair('job-done','none');self.coded_repair('job-open','none')
        self.assertEqual(self.coded_verify('job-done')['status'],'verified')
        self.assertEqual(self.block1(),'readable')
        run(self.path,'register',{'event_id':'vol2','id':'v1','generation':2,'blocks':2,'checksums':['n0','n1']})
        # the verified generation-1 job grants no readability for generation 2
        self.assertTrue(all(r['status']=='blocked' for r in self.ranges()))
        self.assertEqual(self.coded_verify('job-open')['reason'],'stale_generation')
        self.assertEqual(self.fragment('late',0,'A',1,generation=1)['status'],'untrusted')
        self.damage(event_id='obs2',generation=2)
        self.assertEqual(self.coded_repair('job-g2','none')['reason'],'no_coded_manifest')

    def test_manifest_contract_limits(self):
        def m(event_id,**kw):
            p=dict(event_id=event_id,id=event_id,volume='v1',block=1,generation=1,k=2,slice_bytes=2,
                   block_sha256=sha(BLOCK),domains=['A','B'],
                   rows=[{'coeffs':[1,0],'sha256':sha(b'\xde\xad')},{'coeffs':[0,1],'sha256':sha(b'\xbe\xef')}])
            p.update(kw);return run(self.path,'coded-manifest',p)
        self.assertEqual(m('ok')['status'],'accepted')
        self.assertEqual(m('dup')['reason'],'duplicate_manifest')
        self.assertEqual(m('k5',k=5,rows=[{'coeffs':[1,0,0,0,0],'sha256':sha(b'ab')}]*2)['reason'],'invalid_contract')
        self.assertEqual(m('rows9',rows=[{'coeffs':[1,0],'sha256':sha(b'ab')}]*9)['reason'],'invalid_contract')
        self.assertEqual(m('dom3',domains=['A','B','C'])['reason'],'invalid_contract')
        self.assertEqual(m('sb33',slice_bytes=33)['reason'],'invalid_contract')
        self.assertEqual(m('zero',rows=[{'coeffs':[0,0],'sha256':sha(b'\x00\x00')}])['reason'],'invalid_contract')
        self.assertEqual(m('stale',generation=0)['reason'],'stale_generation')

    def test_fragment_validation(self):
        self.manifest()
        self.assertEqual(self.fragment('good',0,'A',1)['status'],'healthy')
        self.assertEqual(self.fragment('badbytes',1,'A',1,data=b'\x00\x00')['status'],'untrusted')
        self.assertEqual(self.fragment('badrow',7,'A',1,data=b'\xde\xad')['status'],'untrusted')
        self.assertEqual(self.fragment('baddom',0,'X',1)['status'],'untrusted')
        self.assertEqual(self.fragment('stale',0,'A',1,generation=0)['status'],'untrusted')
        self.assertEqual(self.fragment('unread',0,'A',1,readable=False)['status'],'untrusted')
        self.damage()
        # only the healthy row-0 fragment counts; rank 1 cannot repair
        self.assertEqual(self.coded_repair('job','none')['reason'],'insufficient_fragments')

if __name__=='__main__':unittest.main()
