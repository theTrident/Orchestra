import unittest
import planner
import replay


class BoardExamples(unittest.TestCase):
    def test_second_row_uses_stride(self):
        spec = dict(rows=2, cols=5, lanes=4, src_base=3, dst_base=31, src_stride=8, dst_stride=9)
        plan = planner.build(spec)
        self.assertEqual([(d["src"], d["dst"], d["valid"]) for d in plan],
                         [(3, 31, 4), (7, 35, 1), (11, 40, 4), (15, 44, 1)])

    def test_padding_survives_replay(self):
        spec = dict(rows=1, cols=3, lanes=4, src_base=0, dst_base=8, src_stride=3, dst_stride=4)
        mem = bytearray(range(16))
        replay.apply(mem, spec, [dict(row=0,col=0,src=0,dst=8,lanes=4,valid=3)])
        self.assertEqual(list(mem[8:12]), [0, 1, 2, 11])
