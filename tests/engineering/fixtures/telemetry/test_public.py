import unittest
from ingest import select
from gate import summarize


class ReleaseCases(unittest.TestCase):
    def test_last_attempt_can_still_be_incomplete(self):
        key = dict(board="Quartz",op="mix",seed=1,build="new")
        events = [dict(key,attempt=2,kind="start"),dict(key,attempt=1,kind="finish",status="ok",us=20)]
        self.assertEqual(select(events)[("Quartz","mix",1,"new")],
                         {"attempt":2,"status":"incomplete","us":None})

    def test_only_paired_seeds_count(self):
        row = lambda ms: dict(attempt=1,status="ok",us=ms)
        latest = {("Quartz","mix",0,"base"):row(100), ("Quartz","mix",1,"new"):row(500),
                  ("Quartz","mix",2,"base"):row(300), ("Quartz","mix",2,"new"):row(330)}
        expected = {"release":"hold","groups":[dict(board="Quartz",op="mix",paired=1,p50_bp=11000,
                                                     p95_bp=11000,verdict="insufficient")]}
        self.assertEqual(summarize(latest,{"min_pairs":2,"limit_bp":12000},"hold"),expected)
