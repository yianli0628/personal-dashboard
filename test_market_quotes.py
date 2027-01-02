import unittest
from datetime import datetime
from market_quotes import TZ, CODES, phase, parse_trade, collect, parse_futures
def dt(day='2027-01-04', t='09:02:00'):
    return datetime.fromisoformat(day+'T'+t).replace(tzinfo=TZ)
def row(code='2330',day='20270104',t='09:00:01',z='1000'):
    return dict(c=code,d=day,t=t,z=z,y='990')
class Quotes(unittest.TestCase):
    def test_calendar(self):
        for d,t,expected in [('2027-01-02','09:00:00','closed'),('2027-01-01','09:00:00','closed'),('2027-02-02','09:00:00','closed'),('2027-01-04','08:00:00','premarket'),('2027-01-04','08:30:00','indicative'),('2027-01-04','09:00:00','intraday'),('2027-01-04','13:30:00','intraday'),('2027-01-04','13:34:00','await_close'),('2027-01-04','14:00:00','after_close')]:
            self.assertEqual(phase(dt(d,t)),expected)
    def test_trade(self):
        self.assertEqual(parse_trade(row(),dt())['price'],1000)
        for r in [row(day='20261231'),row(t='08:45:00'),row(z='-'),row(t='09:20:00')]:
            self.assertIsNone(parse_trade(r,dt()))
        self.assertIsNone(parse_trade(row(),dt(t='10:00:00')))
        self.assertIsNone(parse_trade(row(),dt(t='08:55:00')))
    def test_collect(self):
        def fetch(url,**kwargs):
            if 'mis.twse' in url: return {'msgArray':[row(c) for c in CODES]}
            raise ValueError('offline test')
        live,global_=collect({},dt(),fetch)
        self.assertEqual(len(live['quotes']),6)
        self.assertFalse(live['missing'])
        self.assertTrue(all(q['kind']=='unavailable' for q in global_['quotes']))
        for t in ['08:00:00','08:30:00']:
            live,_=collect({},dt(t=t),fetch)
            self.assertFalse(live['quotes'])
        live,_=collect({'date':'2027-01-04','index':{'date':'2027-01-04'}},dt(t='14:00:00'),fetch)
        self.assertTrue(live['close_confirmed'])
    def test_futures(self):
        rows=[{'Contract':'TX','ContractMonth(Week)':'202701','Date':'20270104','Last':'38000','TradingSession':'夜盤'}]
        self.assertEqual(parse_futures(rows,dt())[0]['trade_date'],'2027-01-04')
if __name__=='__main__': unittest.main()
