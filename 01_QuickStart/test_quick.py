from pathlib import Path
import sys,tempfile,unittest,json,csv
from unittest.mock import patch
sys.path.insert(0,str(Path(__file__).resolve().parent))
import lab
class QueryOnly:
    def __init__(self):self.commands=[]
    def open_resource(self,*a,**kw):return self
    def close(self):pass
    def query(self,cmd):
        self.commands.append(cmd)
        assert cmd.startswith(':FETCh:SPECtrum') or cmd in ['*IDN?',':FREQuency:STARt?',':FREQuency:STOP?',':TRACe:DATA? TRACE1']
        if cmd.startswith(':FETCh:'):return (lab.ROOT/'05_Samples/UTS3036A'/('spectrum'+cmd[-2]+'_raw.txt')).read_text()
        return {'*IDN?':'UNI-T,UTS3036A,ASAC125460003,1.0',':FREQuency:STARt?':'1',':FREQuency:STOP?':'3',':TRACe:DATA? TRACE1':'-100,-98,-103'}[cmd]
class Receiver:
    def __init__(self,**kwargs):
        self.f=(lab.ROOT/'05_Samples/Matcher/frame_log.csv').open(encoding='utf-8-sig');self.frames=csv.DictReader(self.f)
    def __enter__(self):return self
    def __exit__(self,*args):self.f.close()
    def read_one_frame(self,**kwargs):return lab.parse_status_frame(bytes.fromhex(next(self.frames)['frame_hex']))
class Checks(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory(); self.addCleanup(self.tmp.cleanup)
        self.t=Path(self.tmp.name);self.d=json.loads((lab.HERE/'devices.example.json').read_text(encoding='utf-8-sig'))
        self.q=QueryOnly()
    def perform(self,*cmd):
        (self.t/'devices.local.json').write_text(json.dumps(self.d))
        with patch.object(lab,'HERE',self.t),patch.object(lab.pyvisa,'ResourceManager',return_value=self.q),patch.object(lab,'RFMatcherClient',Receiver),patch.object(lab,'make_run',return_value=self.t):lab.main(list(cmd))
    def test_default_off(self):
        with self.assertRaises(ValueError):self.perform('id','uts')
        self.assertEqual(self.q.commands,[])
    def test_mismatch(self):
        self.d['uts'].update(checked=True,serial='OTHER')
        with self.assertRaises(ValueError):self.perform('iq','uts')
        self.assertEqual(self.q.commands,['*IDN?'])
    def test_iq(self):
        self.d['uts']['checked']=True;self.perform('iq','uts')
        self.assertEqual(len((self.t/'uts_iq.csv').read_text(encoding='utf-8-sig').splitlines()),1002)
    def test_trace(self):
        self.d['uts']['checked']=True;self.perform('trace','uts')
        self.assertTrue((self.t/'spectrum.csv').is_file())
    def test_matcher(self):
        self.d['matcher']['checked']=True;self.perform('listen','matcher')
        self.assertEqual(len((self.t/'feedback.csv').read_text(encoding='utf-8-sig').splitlines()),11)
    def test_nan_or_missing(self):
        for x in ('0,1,2,nan','1,2'):
            with self.assertRaises(ValueError):lab.iq('0,0,2,0,1,2,0,1,1,1,1',x)
if __name__=='__main__':unittest.main()
