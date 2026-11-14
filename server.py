#!/usr/bin/env python3
"""Nura's minimal static server and fixed-provider API relay (Python 3.9+)."""
import json
import os
import re
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

ROOT = Path(__file__).resolve().parent
STATIC = {'/': ('index.html', 'text/html; charset=utf-8'), '/index.html': ('index.html', 'text/html; charset=utf-8'), '/style.css': ('style.css', 'text/css; charset=utf-8'), '/app.js': ('app.js', 'text/javascript; charset=utf-8')}
MAX_BODY = 2_000_000

class Handler(BaseHTTPRequestHandler):
    def send_json(self, status, payload):
        data = json.dumps(payload).encode('utf-8')
        self.send_response(status)
        self.send_header('Content-Type', 'application/json; charset=utf-8')
        self.send_header('Content-Length', str(len(data)))
        self.send_header('Cache-Control', 'no-store')
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        path = self.path.split('?', 1)[0]
        if path not in STATIC:
            self.send_error(404)
            return
        filename, content_type = STATIC[path]
        data = (ROOT / filename).read_bytes()
        self.send_response(200)
        self.send_header('Content-Type', content_type)
        self.send_header('Content-Length', str(len(data)))
        self.send_header('X-Content-Type-Options', 'nosniff')
        self.end_headers()
        self.wfile.write(data)

    def do_POST(self):
        if self.path != '/api/chat':
            self.send_error(404)
            return
        # Browsers must be same-origin; requests without Origin remain usable by local clients.
        origin = self.headers.get('Origin')
        if origin:
            from urllib.parse import urlsplit
            if urlsplit(origin).netloc != self.headers.get('Host'):
                self.send_json(403, {'error': 'Cross-origin requests are not allowed.'})
                return
        try:
            length = int(self.headers.get('Content-Length', '0'))
            if not 0 < length <= MAX_BODY:
                raise ValueError('Request is empty or too large.')
            data = json.loads(self.rfile.read(length))
            provider, key, model = data.get('provider'), data.get('apiKey'), data.get('model')
            messages, system = data.get('messages'), data.get('systemPrompt', '')
            if provider not in ('openai', 'anthropic', 'gemini', 'openrouter', 'agentrouter'):
                raise ValueError('Unsupported provider.')
            if not isinstance(key, str) or not key.strip() or len(key) > 4096 or '\n' in key or '\r' in key:
                raise ValueError('A valid API key is required.')
            if not isinstance(model, str) or not re.fullmatch(r'[A-Za-z0-9_.:/-]{1,200}', model):
                raise ValueError('Invalid model name.')
            if not isinstance(system, str) or len(system) > 20000:
                raise ValueError('Invalid custom instructions.')
            if not isinstance(messages, list) or not messages or len(messages) > 200:
                raise ValueError('A conversation with 1–200 messages is required.')
            for msg in messages:
                if not isinstance(msg, dict) or msg.get('role') not in ('user', 'assistant') or not isinstance(msg.get('content'), str) or len(msg['content']) > 100000:
                    raise ValueError('Invalid conversation message.')
            headers = {'Content-Type': 'application/json'}
            agent_claude = provider == 'agentrouter' and model.lower().startswith('claude-')
            if provider in ('openai', 'openrouter') or (provider == 'agentrouter' and not agent_claude):
                urls = {'openai': 'https://api.openai.com/v1/chat/completions', 'openrouter': 'https://openrouter.ai/api/v1/chat/completions', 'agentrouter': 'https://agentrouter.org/v1/chat/completions'}
                url = urls[provider]
                headers['Authorization'] = 'Bearer ' + key
                payload = {'model': model, 'messages': ([{'role': 'system', 'content': system}] if system else []) + messages}
            elif provider == 'anthropic' or agent_claude:
                url = 'https://agentrouter.org/v1/messages' if agent_claude else 'https://api.anthropic.com/v1/messages'
                headers['anthropic-version'] = '2023-06-01'
                if agent_claude: headers['Authorization'] = 'Bearer ' + key
                else: headers['x-api-key'] = key
                payload = {'model': model, 'max_tokens': 4096, 'messages': messages}
                if system: payload['system'] = system
            else:
                # model is restricted above, and is a path component, never a host.
                from urllib.parse import quote
                url = 'https://generativelanguage.googleapis.com/v1beta/models/' + quote(model, safe='') + ':generateContent'
                headers['x-goog-api-key'] = key
                payload = {'contents': [{'role': 'model' if m['role'] == 'assistant' else 'user', 'parts': [{'text': m['content']}]} for m in messages]}
                if system: payload['systemInstruction'] = {'parts': [{'text': system}]}
            request = Request(url, data=json.dumps(payload).encode('utf-8'), headers=headers, method='POST')
            with urlopen(request, timeout=120) as response:
                result = json.load(response)
            if provider in ('openai', 'openrouter') or (provider == 'agentrouter' and not agent_claude):
                content = result['choices'][0]['message'].get('content') or ''
            elif provider == 'anthropic' or agent_claude:
                content = '\n'.join(part.get('text', '') for part in result.get('content', []) if part.get('type') == 'text')
            else:
                content = '\n'.join(part.get('text', '') for part in result['candidates'][0]['content']['parts'])
            self.send_json(200, {'content': content})
        except HTTPError as exc:
            try:
                error_data = json.loads(exc.read(100000))
                error = error_data.get('error', {})
                message = error.get('message', 'Provider rejected the request.') if isinstance(error, dict) else str(error)
                message = str(message).replace(key, '[redacted]')[:500]
            except Exception:
                message = 'Provider rejected the request.'
            self.send_json(exc.code if 400 <= exc.code < 600 else 502, {'error': message})
        except (ValueError, TypeError, json.JSONDecodeError) as exc:
            self.send_json(400, {'error': str(exc)[:300]})
        except (URLError, TimeoutError, OSError):
            self.send_json(502, {'error': 'Could not reach the AI provider. Check your connection and try again.'})
        except (KeyError, IndexError, AttributeError):
            self.send_json(502, {'error': 'The provider returned an unexpected response. Check your model and try again.'})

    def log_message(self, fmt, *args):
        # Never log request bodies or API keys.
        print('%s - %s' % (self.address_string(), fmt % args), flush=True)

if __name__ == '__main__':
    port = int(os.environ.get('PORT', '8080'))
    server = ThreadingHTTPServer(('0.0.0.0', port), Handler)
    print('Nura running on http://0.0.0.0:%s' % port, flush=True)
    server.serve_forever()
