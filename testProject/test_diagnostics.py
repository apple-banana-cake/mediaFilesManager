"""Bounded diagnostic logs in isolated paths; no application entry point."""
import test_support
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from src.diagnostics import DiagnosticLog


class DiagnosticTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory(prefix='mfm_log_test_')
        self.log=DiagnosticLog(Path(self.temp.name), max_bytes=1200, backups=2)

    def tearDown(self):
        self.log.close()
        self.assertFalse(self.log.thread.is_alive())
        self.temp.cleanup()

    def test_redaction_and_no_content_or_credentials(self):
        self.log.secrets=('private-bridge-credential',)
        self.log.event('capture.read', error='https://x.com/i/api?token=private-bridge-credential Bearer abc.def',
                       metrics={'count':3,'cookie':'private-cookie','comment_text':'private-body'}, headers='private-headers')
        text=self.log.snapshot()['text']
        for secret in ('private-bridge-credential','private-cookie','private-body','private-headers','abc.def'):
            self.assertNotIn(secret,text)
        self.assertEqual(json.loads(text)['metrics'],{'count':3})
        self.assertIn('[redacted]',text)

    def test_rotation_persistence_and_tail_limits(self):
        for index in range(120):self.log.event('row',metrics={'index':index},error='synthetic '*10)
        result=self.log.snapshot(5)
        self.assertEqual(result['count'],5)
        self.assertEqual(json.loads(result['text'].splitlines()[-1])['metrics']['index'],119)
        self.assertTrue(self.log.file.with_name('application.log.2').is_file())
        self.assertFalse(self.log.file.with_name('application.log.3').exists())
        self.log.close()
        self.log=DiagnosticLog(Path(self.temp.name),max_bytes=1200,backups=2)
        self.assertIn('119',self.log.snapshot()['text'])

    def test_clear_is_ordered_and_future_writes_work(self):
        for _ in range(80):self.log.event('before-clear')
        self.log.clear()
        self.assertEqual(self.log.snapshot()['text'],'')
        self.log.event('after-clear')
        self.assertNotIn('before-clear',self.log.snapshot()['text'])
        self.assertIn('after-clear',self.log.snapshot()['text'])

    def test_write_failure_falls_back_without_breaking_capture(self):
        with patch.object(self.log.handler,'emit',side_effect=OSError('synthetic write failure')):
            self.log.event('kept-in-memory',metrics={'count':2})
            result=self.log.snapshot()
        self.assertTrue(result['error'])
        self.assertIn('kept-in-memory',result['text'])

    def test_oversized_event_is_bounded(self):
        self.log.event('oversized',metrics={str(i):'字'*4000 for i in range(50)})
        text=self.log.snapshot()['text']
        self.assertLessEqual(len(text.encode('utf-8')),16*1024)
        self.assertEqual(json.loads(text)['reason'],'event_fields_exceeded_limit')


if __name__=='__main__':unittest.main()
