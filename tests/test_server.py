import io
import json
import threading
import unittest
from http.client import HTTPConnection
from http.server import ThreadingHTTPServer
from unittest.mock import patch
from urllib.error import HTTPError

import server


class RelayTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.httpd = ThreadingHTTPServer(('127.0.0.1', 0), server.Handler)
        cls.thread = threading.Thread(target=cls.httpd.serve_forever, daemon=True)
        cls.thread.start()

    @classmethod
    def tearDownClass(cls):
        cls.httpd.shutdown()
        cls.httpd.server_close()
        cls.thread.join()

    def post(self, data, headers=None):
        conn = HTTPConnection('127.0.0.1', self.httpd.server_port)
        conn.request('POST', '/api/chat', json.dumps(data), {'Content-Type': 'application/json', **(headers or {})})
        response = conn.getresponse()
        result = response.status, json.loads(response.read())
        conn.close()
        return result

    def test_provider_mappings(self):
        cases = {
            'openai': ('api.openai.com', {'choices': [{'message': {'content': 'hello'}}]}),
            'openrouter': ('openrouter.ai', {'choices': [{'message': {'content': 'hello'}}]}),
            'anthropic': ('api.anthropic.com', {'content': [{'type': 'text', 'text': 'hello'}]}),
            'gemini': ('generativelanguage.googleapis.com', {'candidates': [{'content': {'parts': [{'text': 'hello'}]}}]}),
        }
        for provider, (host, result) in cases.items():
            with self.subTest(provider=provider):
                def fake_open(request, timeout):
                    self.assertIn(host, request.full_url)
                    self.assertNotIn('secret-key', request.full_url)
                    payload = json.loads(request.data)
                    if provider == 'gemini':
                        self.assertEqual(payload['contents'][0]['role'], 'user')
                        self.assertEqual(request.get_header('X-goog-api-key'), 'secret-key')
                    elif provider == 'anthropic':
                        self.assertEqual(payload['system'], 'Be helpful')
                        self.assertEqual(request.get_header('X-api-key'), 'secret-key')
                    else:
                        self.assertEqual(payload['messages'][0]['role'], 'system')
                        self.assertEqual(request.get_header('Authorization'), 'Bearer secret-key')
                    return io.BytesIO(json.dumps(result).encode())
                with patch.object(server, 'urlopen', fake_open):
                    status, body = self.post({'provider': provider, 'apiKey': 'secret-key', 'model': 'test-model', 'systemPrompt': 'Be helpful', 'messages': [{'role': 'user', 'content': 'Hi'}]})
                self.assertEqual((status, body), (200, {'content': 'hello'}))

    def test_agentrouter_protocols(self):
        for model, path, result in [
            ('gpt-5', '/v1/chat/completions', {'choices': [{'message': {'content': 'hello'}}]}),
            ('claude-sonnet-4-5', '/v1/messages', {'content': [{'type': 'text', 'text': 'hello'}]}),
        ]:
            with self.subTest(model=model):
                def fake_open(request, timeout):
                    self.assertEqual(request.full_url, 'https://agentrouter.org' + path)
                    self.assertEqual(request.get_header('Authorization'), 'Bearer secret-key')
                    if model.startswith('claude-'):
                        self.assertEqual(request.get_header('Anthropic-version'), '2023-06-01')
                        self.assertEqual(json.loads(request.data)['max_tokens'], 4096)
                    return io.BytesIO(json.dumps(result).encode())
                with patch.object(server, 'urlopen', fake_open):
                    status, body = self.post({'provider': 'agentrouter', 'apiKey': 'secret-key', 'model': model, 'messages': [{'role': 'user', 'content': 'Hi'}]})
                self.assertEqual((status, body), (200, {'content': 'hello'}))

    def test_error_redacts_key(self):
        def fake_open(request, timeout):
            raise HTTPError(request.full_url, 401, 'Unauthorized', {}, io.BytesIO(b'{"error":{"message":"bad secret-key"}}'))
        with patch.object(server, 'urlopen', fake_open):
            status, body = self.post({'provider': 'openai', 'apiKey': 'secret-key', 'model': 'test', 'messages': [{'role': 'user', 'content': 'Hi'}]})
        self.assertEqual(status, 401)
        self.assertNotIn('secret-key', body['error'])

    def test_rejects_bad_origin_and_provider(self):
        self.assertEqual(self.post({}, {'Origin': 'https://evil.example'})[0], 403)
        self.assertEqual(self.post({'provider': 'not-a-provider'})[0], 400)


if __name__ == '__main__':
    unittest.main()
