"""Question resend must send a message only (no answers or conditions mixed in)."""
import os
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

os.environ['AGENT_OFFLINE'] = '1'
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from fastapi.testclient import TestClient
from backend.api import main as api


class QuestionRestartTests(unittest.TestCase):
    def test_restart_requires_message_and_rejects_mixed_condition_requests(self):
        with patch.object(api.chat_storage, 'identity', return_value=None):
            client = TestClient(api.app)
            for payload in [{'restart': True, 'answers': {'pump_size': '32m'}},
                            {'restart': True, 'message': '질문', 'conditions': {}},
                            {'restart': True, 'message': '질문', 'answers': {}}]:
                self.assertEqual(client.post('/api/chat', json=payload).status_code, 422)


if __name__ == '__main__':
    unittest.main()
