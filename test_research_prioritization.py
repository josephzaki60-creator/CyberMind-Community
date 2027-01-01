import sqlite3
import tempfile
import unittest
from pathlib import Path

from cm_db import ClosingConnection
from cm_prioritization import history, prioritize, verify


class AdaptivePrioritizationTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(); self.db = str(Path(self.tmp.name)/'priority.sqlite3')
        self.tasks = [
            {'id':'a','title':'Review local documentation inventory','priority':'high','evidence_gap':True,'quality_score':35},
            {'id':'b','title':'Review local documentation inventory','priority':'medium'},
            {'id':'c','title':'Review old blocked evidence','priority':'low','status':'blocked','age_days':30,'no_progress_count':3},
            {'id':'d','title':'Completed source review','priority':'critical','status':'completed'}]
    def tearDown(self): self.tmp.cleanup()
    def test_rank_reasons_duplicates_and_closed_tasks(self):
        result = prioritize(self.tasks, db_path=self.db)
        by_id = {x['id']:x for x in result['tasks']}
        self.assertEqual(result['tasks'][0]['id'], 'a')
        self.assertEqual(by_id['b']['duplicate_of'], 'a')
        self.assertEqual(by_id['c']['status'], 'blocked')
        self.assertEqual(by_id['d']['score'], 0)
        self.assertFalse(result['policy']['execution'])
    def test_history_and_integrity(self):
        prioritize(self.tasks, db_path=self.db)
        self.assertEqual(len(history(db_path=self.db)['runs']), 1)
        self.assertTrue(verify(db_path=self.db)['valid'])
        with sqlite3.connect(self.db, factory=ClosingConnection) as c: c.execute("UPDATE adaptive_priority_runs SET result_json='{}'")
        self.assertFalse(verify(db_path=self.db)['valid'])
    def test_rejects_bad_weights_and_duplicate_ids(self):
        with self.assertRaises(ValueError): prioritize(self.tasks, weights={'priority':101}, db_path=self.db)
        with self.assertRaises(ValueError): prioritize([{'id':'x','title':'one'},{'id':'x','title':'two'}], db_path=self.db)
    def test_low_reported_quality_increases_review_priority(self):
        tasks=[{'id':'good','title':'Good result','quality_score':95},{'id':'weak','title':'Weak result','quality_score':20}]
        result=prioritize(tasks, db_path=self.db)
        self.assertEqual(result['tasks'][0]['id'], 'weak')
        self.assertTrue(result['policy']['quality_score_is_user_supplied_signal_not_verified_truth'])

    def test_deterministic_order_for_equal_scores(self):
        tasks=[{'id':'z','title':'Z task'},{'id':'a','title':'A task'}]
        result=prioritize(tasks, db_path=self.db)
        self.assertEqual([x['id'] for x in result['tasks']], ['a','z'])

if __name__ == '__main__': unittest.main()
