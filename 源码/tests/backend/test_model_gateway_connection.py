"""A desktop proxy must not intercept the private model gateway."""
import asyncio
import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from app.core.model_profiles import ModelProfile
from app.services.deepseek_client import DeepSeekClient


def test_internal_model_request_ignores_unavailable_desktop_proxy(monkeypatch):
    class Gateway(BaseHTTPRequestHandler):
        def do_POST(self):
            self.rfile.read(int(self.headers['Content-Length']))
            body = json.dumps({'choices': [{'message': {'content': '{"ok":true}'}}]}).encode()
            self.send_response(200)
            self.send_header('Content-Type', 'application/json')
            self.send_header('Content-Length', str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *args):
            pass

    monkeypatch.setenv('HTTP_PROXY', 'http://127.0.0.1:1')
    monkeypatch.setenv('ALL_PROXY', 'http://127.0.0.1:1')
    monkeypatch.setenv('NO_PROXY', '')
    server = ThreadingHTTPServer(('127.0.0.1', 0), Gateway)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()

    async def run():
        client = DeepSeekClient(ModelProfile(
            name='local-gateway', base_url=f'http://127.0.0.1:{server.server_port}/v1',
            api_key='local-test', model='local-test', timeout=2,
            json_response_format=False, source='test',
        ))
        try:
            result = await client.generate_json(system_prompt='test', user_prompt='test', max_retries=0)
            assert result == {'ok': True}
        finally:
            await client.aclose()

    try:
        asyncio.run(run())
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)
