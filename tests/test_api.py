import os
import tempfile
import unittest
from pathlib import Path
from fastapi.testclient import TestClient
from app.main import app

class RegistryTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        os.environ['MONKEY_BOT_DB'] = str(Path(self.temp.name) / 'test.sqlite3')
        self.context = TestClient(app)
        self.client = self.context.__enter__()

    def tearDown(self):
        self.context.__exit__(None, None, None)
        os.environ.pop('MONKEY_BOT_DB', None)
        self.temp.cleanup()

    def test_health(self):
        response = self.client.get('/health')
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()['status'], 'ok')

    def test_create_and_assign(self):
        account = self.client.post('/api/accounts', json={'label':'Main nest','game_server':'426'})
        instance = self.client.post('/api/instances', json={'name':'android-01','provider':'ZMTO'})
        self.assertEqual(account.status_code, 201)
        self.assertEqual(instance.status_code, 201)
        assigned = self.client.post('/api/assignments', json={
            'account_id':account.json()['id'], 'instance_id':instance.json()['id']})
        self.assertEqual(assigned.status_code, 201)
        self.assertEqual(len(self.client.get('/api/assignments').json()), 1)

    def test_prevents_account_double_assignment(self):
        account = self.client.post('/api/accounts', json={'label':'Main nest'}).json()
        first = self.client.post('/api/instances', json={'name':'android-01'}).json()
        second = self.client.post('/api/instances', json={'name':'android-02'}).json()
        self.assertEqual(self.client.post('/api/assignments', json={'account_id':account['id'],'instance_id':first['id']}).status_code, 201)
        conflict = self.client.post('/api/assignments', json={'account_id':account['id'],'instance_id':second['id']})
        self.assertEqual(conflict.status_code, 409)

if __name__ == '__main__':
    unittest.main()
