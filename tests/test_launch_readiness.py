import os
import tempfile
import unittest
from pathlib import Path

from fastapi.testclient import TestClient

from app.main import DEFAULT_CORS_ORIGINS, app


class LaunchReadinessTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.previous_env = {
            name: os.environ.get(name)
            for name in ('MONKEY_BOT_DB', 'MONKEY_BOT_API_TOKEN')
        }
        os.environ['MONKEY_BOT_DB'] = str(Path(self.temp.name) / 'launch-readiness.sqlite3')
        os.environ['MONKEY_BOT_API_TOKEN'] = 'launch-readiness-test-token'
        self.client_context = TestClient(app)
        self.client = self.client_context.__enter__()
        self.headers = {'Authorization': 'Bearer launch-readiness-test-token'}

    def tearDown(self):
        self.client_context.__exit__(None, None, None)
        for name, value in self.previous_env.items():
            if value is None:
                os.environ.pop(name, None)
            else:
                os.environ[name] = value
        self.temp.cleanup()

    def test_health_is_public(self):
        response = self.client.get('/health')
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()['status'], 'ok')

    def test_api_health_is_public_for_desktop_readiness_probe(self):
        response = self.client.get('/api/health')
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()['status'], 'ok')

    def test_swarm_command_read_endpoints_return_lists(self):
        for path in ('/api/instances', '/api/assignments', '/api/hosts', '/api/activity'):
            with self.subTest(path=path):
                response = self.client.get(path, headers=self.headers)
                self.assertEqual(response.status_code, 200)
                self.assertIsInstance(response.json(), list)

    def test_swarm_command_read_endpoints_require_bearer_token(self):
        for path in ('/api/instances', '/api/assignments', '/api/hosts', '/api/activity'):
            with self.subTest(path=path):
                response = self.client.get(path)
                self.assertEqual(response.status_code, 401)

    def test_browser_origins_pass_preflight_without_bearer_token(self):
        for origin in DEFAULT_CORS_ORIGINS:
            with self.subTest(origin=origin):
                response = self.client.options(
                    '/api/instances',
                    headers={
                        'Origin': origin,
                        'Access-Control-Request-Method': 'GET',
                        'Access-Control-Request-Headers': 'authorization',
                    },
                )
                self.assertEqual(response.status_code, 200)
                self.assertEqual(response.headers.get('access-control-allow-origin'), origin)
                self.assertIn(
                    'authorization',
                    response.headers.get('access-control-allow-headers', '').lower(),
                )
                self.assertIn('GET', response.headers.get('access-control-allow-methods', ''))
                put_response = self.client.options('/api/nests/nest-001/routines', headers={
                    'Origin': origin, 'Access-Control-Request-Method': 'PUT',
                    'Access-Control-Request-Headers': 'authorization,content-type',
                })
                self.assertEqual(put_response.status_code, 200)
                self.assertIn('PUT', put_response.headers.get('access-control-allow-methods', ''))

    def test_unlisted_origin_is_not_granted_cors_access(self):
        response = self.client.options(
            '/api/instances',
            headers={
                'Origin': 'https://not-our-app.example',
                'Access-Control-Request-Method': 'GET',
                'Access-Control-Request-Headers': 'authorization',
            },
        )
        self.assertEqual(response.status_code, 400)
        self.assertNotIn('access-control-allow-origin', response.headers)


if __name__ == '__main__':
    unittest.main()
