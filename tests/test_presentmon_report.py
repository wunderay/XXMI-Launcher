import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch


class PresentMonReportTests(unittest.TestCase):
    def setUp(self):
        with patch.object(sys, 'path', [str(Path(__file__).resolve().parents[1]/'tools/perf'), *sys.path]):
            from presentmon_report import read_capture
        self.read = read_capture
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.csv = self.root/'frames.csv'

    def test_marked_capture_uses_one_chain_and_qpc_boundaries(self):
        self.csv.write_text(
            'Application,ProcessID,SwapChainAddress,QPCTime,TimeInSeconds,msBetweenPresents,Dropped\n'
            'ZEnlessZoneZero.exe,12,0x1,100,0.1,10,0\n'
            'ZEnlessZoneZero.exe,12,0x1,110,0.2,20,1\n'
            'ZEnlessZoneZero.exe,12,0x1,120,0.3,50,0\n'
            'ZEnlessZoneZero.exe,12,0x2,105,0.2,500,0\n'
            'ZEnlessZoneZero.exe,13,0x1,100,0.1,1000,0\n'
            'other.exe,12,0x1,100,0.1,200,0\n', encoding='utf-16')
        (self.root/'run.json').write_text(json.dumps({
            'utc': '2026-12-10T13:00:00Z', 'pid': 12, 'qpc': 90, 'frequency': 10,
        }))
        (self.root/'cues.tsv').write_text('one_cue\t100\none_done\t110\ntwo_cue\t110\ntwo_done\t120\nreturn_cue\t120\n')
        report = self.read(self.root, budgets=[20], phases=[('named', '.2', '.3')])
        self.assertEqual(report['recorded_start_utc'], '2026-12-10T13:00:00Z')
        self.assertEqual((report['pid'],report['swap_chain']), (12,'0x1'))
        self.assertEqual(report['overall']['median_ms'], 20)
        self.assertEqual(report['overall']['worst_ms'], 50)
        self.assertEqual(report['overall']['p95_ms'], 50)
        self.assertEqual(report['overall']['over_budget'], [{'budget_ms':20,'count':1}])
        self.assertEqual([(p['label'],p['present_intervals']['worst_ms']) for p in report['phases']],
                         [('one',10),('two',20),('named',20)])
        self.assertEqual(report['events'][-1]['label'],'return_cue')
        self.assertEqual(report['events'][-1]['seconds_from_run_start'], 3)
        self.assertEqual(report['phases'][0]['start_s_from_run_start'], 1)
        self.assertEqual(report['phases'][0]['end_s_from_run_start'], 2)

    def test_modern_fields_and_missing_qpc(self):
        self.csv.write_text(
            'Application,ProcessID,SwapChainAddress,TimeInMs,MsBetweenPresents,CPUStartQPCTimeInMs\n'
            'ZenlessZoneZero.exe,1,A,50,0,10000\n'
            'ZenlessZoneZero.exe,1,A,100,NA,10050\n'
            'ZenlessZoneZero.exe,1,A,250,8,10100\n'
            'ZenlessZoneZero.exe,1,A,300,12,10150\n'
            'ZenlessZoneZero.exe,1,A,350,nan,10200\n', encoding='utf-8-sig')
        report = self.read(self.csv, phases=[('only second',.3,.31)])
        self.assertIsNone(report['recorded_start_utc'])
        self.assertEqual(report['overall']['samples'],2)
        self.assertEqual(report['phases'][0]['present_intervals']['median_ms'],12)
        (self.root/'cues.tsv').write_text('x_cue\t100\nx_done\t110\n')
        with self.assertRaisesRegex(ValueError,'QPCTime'):
            self.read(self.csv)

    def test_requires_real_present_interval_and_valid_budgets(self):
        self.csv.write_text('Application,ProcessID,SwapChainAddress,MsInPresentAPI\nZZZ.exe,1,A,7\n')
        with self.assertRaisesRegex(ValueError,'MsBetweenPresents'):
            self.read(self.csv)
        with self.assertRaisesRegex(ValueError,'budgets'):
            self.read(self.csv, budgets=[float('nan')])


if __name__ == '__main__':
    unittest.main()
