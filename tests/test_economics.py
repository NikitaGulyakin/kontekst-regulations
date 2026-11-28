import unittest
from decimal import Decimal
from evaluation.economics import summarize, summarize_daily

class EconomicsTests(unittest.TestCase):
    def usage(self, **overrides):
        usage = {'model':'qwen2.5:7b-instruct','calls':2,'input_tokens':1000,
                 'output_tokens':200,'unknown_calls':0,'complete':True}
        usage.update(overrides)
        return {'result_count':1,'model_answer':{'usage':usage}}

    def test_aggregate_cost_includes_all_calls_and_zero_model_cases(self):
        cases=[self.usage(), {'result_count':0, 'model_answer':{'status':'insufficient'}}]
        out=summarize(cases, model='qwen2.5:7b-instruct', input_price=Decimal('1'),
                      output_price=Decimal('2'), monthly_requests=1000)
        self.assertEqual(out['model_calls'],2)
        self.assertEqual(Decimal(out['total_cost']),Decimal('0.0014'))
        self.assertEqual(Decimal(out['monthly_projection']),Decimal('0.7'))

    def test_incomplete_usage_cannot_be_presented_as_total(self):
        cases=[self.usage(unknown_calls=1,complete=False), {'result_count':1,'model_answer':{'status':'unavailable'}}]
        out=summarize(cases, model='qwen2.5:7b-instruct', input_price=Decimal('1'), output_price=Decimal('2'))
        self.assertEqual(out['questions_with_incomplete_usage'],2)
        self.assertIsNone(out['total_cost'])
        self.assertIsNone(out['monthly_projection'])
        self.assertEqual(Decimal(out['known_token_cost']),Decimal('0.0014'))

    def test_rejects_different_models_and_invalid_prices(self):
        with self.assertRaises(ValueError):
            summarize([self.usage()], model='another', input_price=Decimal('1'), output_price=Decimal('1'))
        with self.assertRaises(ValueError):
            summarize([], model='another', input_price=Decimal('-1'), output_price=Decimal('1'))

    def test_daily_aggregates_and_truncation(self):
        data={'enabled':True,'truncated':False,'items':[{'model':'qwen3:8b','requests':3,'calls':2,
              'input_tokens':1000,'output_tokens':200,'unknown_calls':0,'incomplete_requests':0}]}
        args={'model':'qwen3:8b','input_price':Decimal('1'),'output_price':Decimal('2')}
        result=summarize_daily(data,**args)
        self.assertEqual(Decimal(result['total_cost']),Decimal('0.0014'))
        data['truncated']=True
        self.assertIsNone(summarize_daily(data,**args)['total_cost'])
        data['truncated']=False
        data['items'][0]['unknown_calls']=1
        self.assertIsNone(summarize_daily(data,**args)['total_cost'])

if __name__=='__main__': unittest.main()
