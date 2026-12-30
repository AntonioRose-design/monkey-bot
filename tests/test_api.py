import os
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from fastapi.testclient import TestClient
from app.auto_harvester import AutoHarvester
from app.database import connect
from PIL import Image
from app.main import app
import app.main as main

class RegistryTests(unittest.TestCase):
    def test_multiplayer_view_parameter_serves_dedicated_command_page(self):
        response = self.client.get('/?view=multiplayer')
        self.assertEqual(response.status_code, 200, response.text)
        self.assertIn('Monkey MultiPlayer', response.text)
        self.assertIn('--violet:#8b5cf6', response.text)
        self.assertIn('--cyan:#06b6d4', response.text)
        self.assertEqual(response.headers.get('cache-control'), 'no-store')


    # Background loops started by app startup hold the SQLite file open from
    # worker threads; on Windows that blocks TemporaryDirectory cleanup
    # (WinError 32). Disable them for this class -- the established pattern
    # in the other TestClient suites -- and restore the prior environment
    # deterministically after the client (and its shutdown handlers) exit.
    _ENV_KEYS = (
        'MONKEY_BOT_DB', 'MONKEY_BOT_API_TOKEN',
        'MONKEY_BOT_AUTOMATION_SCHEDULER', 'ANT_LEGION_UPDATE_MONITOR',
        'MONKEY_BOT_SELF_HEAL_AUTO',
    )

    def setUp(self):
        self._saved_env = {key: os.environ.get(key) for key in self._ENV_KEYS}
        self.temp = tempfile.TemporaryDirectory()
        os.environ['MONKEY_BOT_DB'] = str(Path(self.temp.name) / 'test.sqlite3')
        os.environ['MONKEY_BOT_API_TOKEN'] = 'test-only-token'
        os.environ['MONKEY_BOT_AUTOMATION_SCHEDULER'] = '0'
        os.environ['ANT_LEGION_UPDATE_MONITOR'] = '0'
        os.environ['MONKEY_BOT_SELF_HEAL_AUTO'] = '0'
        self.context = TestClient(app, headers={'Authorization': 'Bearer test-only-token'})
        self.client = self.context.__enter__()

    def tearDown(self):
        self.context.__exit__(None, None, None)
        for key, value in self._saved_env.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value
        self.temp.cleanup()

    def test_ai_diagnostic_bundle_returns_bounded_execution_context(self):
        event = {
            'id': 1, 'timestamp': '2026-12-19T00:00:00+00:00',
            'instance_id': 'instance-1', 'instance_name': 'LD9',
            'routine': 'Daily Login Rewards', 'level': 'ERROR',
            'message': 'Gift Center verification failed',
        }
        with patch.object(main, 'get_execution_logs', return_value=[event]) as read_logs:
            response = self.client.get('/api/diagnostics/bundle?instance_id=instance-1&limit=10')
        self.assertEqual(response.status_code, 200, response.text)
        payload = response.json()
        self.assertEqual(payload['bundle'], 'MONKEYBOT_AI_DIAGNOSTIC')
        self.assertEqual(payload['events'], [event])
        self.assertEqual(payload['event_count'], 1)
        self.assertIsInstance(payload['failure_artifacts'], list)
        read_logs.assert_called_once_with(instance_id='instance-1', limit=10)


    def set_instance_online(self, instance_id):
        response = self.client.patch('/api/instances/' + instance_id + '/status',
                                     json={'status': 'online'})
        self.assertEqual(response.status_code, 200)

    def test_multiplayer_preset_can_be_created_listed_and_assigned(self):
        instance = self.client.post('/api/instances', json={'name': 'preset-target'}).json()
        created = self.client.post('/api/presets', json={
            'preset_id': 'safe-daily', 'label': 'Safe Daily',
            'preset': {'routine': 'daily', 'requires_confirmation': True},
        })
        self.assertEqual(created.status_code, 201, created.text)
        listed = self.client.get('/api/presets')
        self.assertEqual(listed.status_code, 200, listed.text)
        self.assertEqual(listed.json()['custom'][0]['preset_id'], 'safe-daily')
        assigned = self.client.post('/api/instances/' + instance['id'] + '/farm-preset',
                                    json={'preset_id': 'safe-daily'})
        self.assertEqual(assigned.status_code, 200, assigned.text)
        self.assertEqual(assigned.json()['preset_id'], 'safe-daily')
        self.assertTrue(assigned.json()['preset']['requires_confirmation'])

    def test_multiplayer_builtin_preset_can_be_assigned_without_custom_row(self):
        instance = self.client.post('/api/instances', json={'name': 'builtin-preset-target'}).json()
        presets = self.client.get('/api/presets').json()
        self.assertIn('daily_login_rewards', [item['preset_id'] for item in presets['built_in']])
        assigned = self.client.post('/api/instances/' + instance['id'] + '/farm-preset',
                                    json={'preset_id': 'daily_login_rewards'})
        self.assertEqual(assigned.status_code, 200, assigned.text)
        self.assertEqual(assigned.json()['preset_id'], 'daily_login_rewards')
        self.assertTrue(assigned.json()['preset']['claim_available_only'])
    def test_multiplayer_preset_assignment_rejects_unknown_instance_or_preset(self):
        missing_instance = self.client.post('/api/instances/missing/farm-preset',
                                            json={'preset_id': 'safe-daily'})
        self.assertEqual(missing_instance.status_code, 404)
        instance = self.client.post('/api/instances', json={'name': 'preset-target'}).json()
        missing_preset = self.client.post('/api/instances/' + instance['id'] + '/farm-preset',
                                           json={'preset_id': 'missing'})
        self.assertEqual(missing_preset.status_code, 404)
    def test_vision_intelligence_v3_status_endpoint_exposes_fail_safe_defaults(self):
        response = self.client.get(
            "/api/vision-intelligence-v3/status",
            params={"instance_id": "vision-v3-test-slot"},
        )
        self.assertEqual(response.status_code, 200, response.text)
        payload = response.json()
        self.assertEqual(payload["instance_id"], "vision-v3-test-slot")
        self.assertEqual(payload["temporal_state"], "Stable")
        self.assertEqual(payload["active_screen_state"], "unknown")
        self.assertFalse(payload["tactical"]["incoming_attack"])

    def test_vision_intelligence_v4_status_endpoint_exposes_safe_default_scene(self):
        response = self.client.get(
            "/api/vision-intelligence-v4/status",
            params={"instance_id": "vision-v4-test-slot"},
        )
        self.assertEqual(response.status_code, 200, response.text)
        payload = response.json()
        self.assertEqual(payload["instance_id"], "vision-v4-test-slot")
        self.assertEqual(payload["scene"], "unknown")
        self.assertIsNone(payload["planned_transition"])

    def test_vision_intelligence_v4_xray_endpoint_returns_semantic_boxes(self):
        from io import BytesIO
        image = Image.new("RGB", (320, 200), (15, 20, 28))
        buffer = BytesIO()
        image.save(buffer, format="PNG")
        regions = [
            {"label": "Queen", "left": 15, "top": 14, "width": 52, "height": 18, "confidence": 98},
            {"label": "💎", "left": 280, "top": 12, "width": 24, "height": 18, "confidence": 99},
        ]
        with patch("app.ui_brain._capture_instance", return_value=("adb.exe", "serial", buffer.getvalue())), \
             patch("app.ui_brain._ocr_scan", return_value=(regions, "Queen", "available")):
            response = self.client.get(
                "/api/vision-intelligence-v4/xray",
                params={"instance_id": "vision-v4-xray-slot"},
            )
        self.assertEqual(response.status_code, 200, response.text)
        payload = response.json()
        self.assertEqual(payload["width"], 320)
        self.assertEqual(payload["height"], 200)
        boxes = {item["label"]: item for item in payload["boxes"]}
        self.assertEqual(boxes["💎"]["kind"], "blocked")
        self.assertIn(boxes["Queen"]["kind"], {"safe", "landmark", "unverified"})

    def test_static_html_and_javascript_responses_declare_utf8(self):
        from fastapi import FastAPI
        from app.main import UTF8StaticFiles

        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            (root / "index.html").write_text("<p>Harvest • LIVE</p>", encoding="utf-8")
            (root / "dashboard.js").write_text(
                "const status = 'Update Skipped • Cached';",
                encoding="utf-8",
            )
            static_app = FastAPI()
            static_app.mount("/", UTF8StaticFiles(directory=folder, html=True), name="static")

            with TestClient(static_app) as static_client:
                for path in ("/", "/dashboard.js"):
                    with self.subTest(path=path):
                        response = static_client.get(path)
                        self.assertEqual(response.status_code, 200)
                        self.assertIn("charset=utf-8", response.headers["content-type"].lower())
                        # Revalidate after a pull: never pair fresh HTML
                        # with stale cached identity/telemetry JS.
                        self.assertEqual(
                            response.headers.get("cache-control"), "no-cache")
                        self.assertIn("•", response.text)
                        self.assertNotIn("Â·", response.text)

    def test_release_notes_endpoint_returns_cards_and_latest_ten_commits(self):
        from app.main import RELEASE_NOTES_PATH
        fixture = {
            "version": 1,
            "cards": [
                {"category": "FEATURE", "title": "Release Card", "description": "Curated release details."},
            ],
        }
        commits = [
            {"hash": f"abc{i}", "date": "2026-12-12", "subject": f"Commit {i}"}
            for i in range(10)
        ]
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "release_notes.json"
            path.write_text(__import__("json").dumps(fixture), encoding="utf-8")
            with patch("app.main.RELEASE_NOTES_PATH", path), patch(
                "app.main._latest_git_commits", return_value=commits,
            ) as git_log:
                response = self.client.get("/api/release-notes")
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.json()["cards"], fixture["cards"])
        self.assertEqual(response.json()["commits"], commits)
        self.assertEqual(response.json()["commit_limit"], 10)
        git_log.assert_called_once_with()

    def test_release_notes_endpoint_remains_protected_by_session_auth(self):
        response = TestClient(app).get("/api/release-notes")
        self.assertEqual(response.status_code, 401)

    def test_latest_git_commits_uses_ten_short_hash_date_and_subject_rows(self):
        from subprocess import CompletedProcess
        from app.main import _latest_git_commits
        output = "\n".join(
            f"abc{i}|2026-12-12|feature {i}" for i in range(12)
        )
        with patch("app.main.subprocess.run", return_value=CompletedProcess(
            ["git"], 0, output, "",
        )) as run:
            commits = _latest_git_commits()
        self.assertEqual(len(commits), 10)
        self.assertEqual(commits[0], {
            "hash": "abc0", "date": "2026-12-12", "subject": "feature 0",
        })
        self.assertEqual(run.call_args.args[0], [
            "git", "log", "-n", "10", "--date=short",
            "--pretty=format:%h|%ad|%s",
        ])
        self.assertEqual(run.call_args.kwargs["timeout"], 1.5)


    def test_auto_explore_rejects_unsupported_emulator_provider(self):
        instance = self.client.post('/api/instances', json={'name': 'android-no-explore'}).json()
        response = self.client.post('/api/instances/' + instance['id'] + '/explore')
        self.assertEqual(response.status_code, 409)
        self.assertIn('LDPlayer', response.json()['detail'])

    def test_auto_explore_starts_for_running_ldplayer_and_uses_instance_metadata(self):
        instance = self.client.post('/api/instances', json={'name': 'ldplayer-explore'}).json()
        with connect() as db:
            db.execute("""UPDATE android_instances
                SET emulator_engine='LDPlayer', emulator_index=7,
                    console_path='C:/LDPlayer/ldconsole.exe', emulator_state='running'
                WHERE id=?""", (instance['id'],))

        with patch('app.main.harvester.start_exploration', return_value={
            'instance_id': instance['id'], 'active': True, 'state': 'running',
            'targets_total': 14, 'targets_visited': 0, 'targets_skipped': 0,
            'screens_saved': 0, 'buttons_saved': 0,
        }) as start:
            response = self.client.post('/api/instances/' + instance['id'] + '/explore')

        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.json()['active'])
        self.assertEqual(response.json()['targets_total'], 14)
        self.assertEqual(start.call_count, 1)
        self.assertEqual(start.call_args.args[0], instance['id'])
        self.assertEqual(start.call_args.args[1], 'C:/LDPlayer/ldconsole.exe')
        self.assertEqual(start.call_args.args[2], 7)

    def test_auto_explore_requires_running_emulator_state(self):
        instance = self.client.post('/api/instances', json={'name': 'ldplayer-stopped'}).json()
        with connect() as db:
            db.execute("""UPDATE android_instances
                SET emulator_engine='LDPlayer', emulator_index=2,
                    console_path='C:/LDPlayer/ldconsole.exe', emulator_state='stopped'
                WHERE id=?""", (instance['id'],))
        with patch('app.main.harvester.start_exploration') as start:
            response = self.client.post('/api/instances/' + instance['id'] + '/explore')
        self.assertEqual(response.status_code, 409)
        self.assertIn('Launch the emulator', response.json()['detail'])
        start.assert_not_called()

    def test_auto_explore_status_endpoint_returns_worker_progress(self):
        with patch('app.main.harvester.explore_status', return_value={
            'instance_id': 'test-slot', 'active': False, 'state': 'completed',
            'targets_total': 14, 'targets_visited': 11, 'targets_skipped': 3,
            'screens_saved': 8, 'buttons_saved': 12,
        }) as status:
            response = self.client.get('/api/harvester/explore-status?instance_id=test-slot')
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()['targets_visited'], 11)
        status.assert_called_once_with('test-slot')

    def test_harvest_image_endpoint_serves_confined_png_and_rejects_traversal(self):
        with tempfile.TemporaryDirectory() as folder:
            library = AutoHarvester(Path(folder))
            image_file = library.screens_dir / "api-thumbnail.png"
            image_file.write_bytes(b"PNG fixture bytes")
            with patch("app.main.harvester.image_path", side_effect=library.image_path):
                response = self.client.get(
                    "/api/harvest/image",
                    params={"path": "screens/api-thumbnail.png"},
                )
                traversal = self.client.get(
                    "/api/harvest/image",
                    params={"path": "screens/../../outside.png"},
                )

            self.assertEqual(response.status_code, 200)
            self.assertEqual(response.headers.get("content-type"), "image/png")
            self.assertEqual(response.content, b"PNG fixture bytes")
            self.assertEqual(traversal.status_code, 404)

        unauthorized = TestClient(app).get(
            "/api/harvest/image", params={"path": "screens/api-thumbnail.png"},
        )
        self.assertEqual(unauthorized.status_code, 401)

    def test_harvest_cleanup_endpoint_runs_library_deduplication(self):
        summary = {
            "duplicate_screens_removed": 200,
            "duplicate_buttons_removed": 40,
            "orphan_files_removed": 10,
            "capped_screens_removed": 0,
            "capped_buttons_removed": 0,
            "cleanup_errors": 0,
            "screens_kept": 12,
            "buttons_kept": 24,
            "bytes_before": 1024 * 1024,
            "bytes_after": 128 * 1024,
        }
        with patch("app.main.harvester.cleanup_library", return_value=summary) as cleanup:
            response = self.client.post("/api/harvester/cleanup")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["duplicate_screens_removed"], 200)
        self.assertEqual(response.json()["screens_kept"], 12)
        cleanup.assert_called_once_with()

    def test_api_rejects_missing_token(self):
        response = TestClient(app).get('/api/accounts')
        self.assertEqual(response.status_code, 401)

    def test_api_rejects_wrong_token(self):
        response = TestClient(app, headers={'Authorization': 'Bearer wrong'}).get('/api/accounts')
        self.assertEqual(response.status_code, 401)

    def test_localtunnel_cors_preflight_allows_bypass_reminder_header(self):
        response = TestClient(app).options('/health', headers={
            'Origin': 'https://ant-legion-multiverse.pages.dev',
            'Access-Control-Request-Method': 'GET',
            'Access-Control-Request-Headers': 'authorization,bypass-tunnel-reminder',
        })
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.headers.get('access-control-allow-origin'),
                         'https://ant-legion-multiverse.pages.dev')
        allowed_headers = response.headers.get('access-control-allow-headers', '').lower()
        self.assertIn('bypass-tunnel-reminder', allowed_headers)

    def test_health(self):
        response = self.client.get('/health')
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()['status'], 'ok')
        self.assertEqual(response.json()['version'], '0.6.0')

    def test_instance_health_diagnostics_do_not_expose_token_hash(self):
        instance = self.client.post('/api/instances', json={'name': 'diagnostic-node'}).json()
        before = self.client.get('/api/instances/health').json()['instances'][0]
        self.assertEqual(before['health'], 'not_configured')
        self.assertNotIn('heartbeat_token_hash', before)
        issued = self.client.post('/api/instances/' + instance['id'] + '/heartbeat-token')
        self.assertEqual(issued.status_code, 200)
        waiting = self.client.get('/api/instances/health').json()['instances'][0]
        self.assertEqual(waiting['health'], 'waiting_first_checkin')
        token = issued.json()['heartbeat_token']
        agent = TestClient(app, headers={'Authorization': 'Bearer ' + token})
        self.assertEqual(agent.post('/api/instances/' + instance['id'] + '/heartbeat').status_code, 200)
        healthy = self.client.get('/api/instances/health').json()['instances'][0]
        self.assertEqual(healthy['health'], 'healthy')
        self.assertIsNone(healthy.get('heartbeat_token_hash'))

    def test_instance_health_rejects_invalid_threshold(self):
        self.assertEqual(self.client.get('/api/instances/health?stale_after_seconds=1').status_code, 422)

    def test_compute_host_registry_is_separate_from_android_instances(self):
        host = self.client.post('/api/hosts', json={
            'name': 'linux-host-01', 'platform': 'linux',
            'architecture': 'x86_64', 'provider': 'self-hosted',
            'capacity_slots': 12,
        })
        self.assertEqual(host.status_code, 201)
        self.assertEqual(host.json()['status'], 'planned')
        self.assertEqual(host.json()['capacity_slots'], 12)
        self.assertEqual(self.client.get('/api/instances').json(), [])
        listed = self.client.get('/api/hosts').json()
        self.assertEqual(len(listed), 1)
        self.assertEqual(listed[0]['name'], 'linux-host-01')

    def test_compute_host_heartbeat_uses_dedicated_token(self):
        host = self.client.post('/api/hosts', json={'name': 'linux-host-02'}).json()
        token_response = self.client.post('/api/hosts/' + host['id'] + '/heartbeat-token')
        self.assertEqual(token_response.status_code, 200)
        token = token_response.json()['heartbeat_token']
        self.assertEqual(len(token), 43)
        agent = TestClient(app, headers={'Authorization': 'Bearer ' + token})
        heartbeat = agent.post('/api/hosts/' + host['id'] + '/heartbeat')
        self.assertEqual(heartbeat.status_code, 200)
        self.assertEqual(heartbeat.json()['status'], 'ready')
        self.assertIsNotNone(heartbeat.json()['last_seen_at'])
        self.assertNotIn('heartbeat_token_hash', heartbeat.json())

    def test_compute_host_rejects_bad_heartbeat_token(self):
        host = self.client.post('/api/hosts', json={'name': 'linux-host-03'}).json()
        self.client.post('/api/hosts/' + host['id'] + '/heartbeat-token')
        agent = TestClient(app, headers={'Authorization': 'Bearer wrong'})
        self.assertEqual(agent.post('/api/hosts/' + host['id'] + '/heartbeat').status_code, 401)

    def test_compute_host_capacity_cannot_be_below_active_guests(self):
        host = self.client.post('/api/hosts', json={'name': 'linux-host-04',
                                                    'capacity_slots': 4}).json()
        response = self.client.patch('/api/hosts/' + host['id'] + '/status', json={
            'status': 'ready', 'active_guests': 3
        })
        self.assertEqual(response.status_code, 200)
        invalid = self.client.patch('/api/hosts/' + host['id'] + '/status', json={
            'status': 'ready', 'capacity_slots': 2
        })
        self.assertEqual(invalid.status_code, 422)

    def test_host_reserves_capacity_for_attached_android_guest(self):
        host = self.client.post('/api/hosts', json={
            'name': 'host-attach', 'capacity_slots': 1
        }).json()
        token = self.client.post('/api/hosts/' + host['id'] + '/heartbeat-token').json()['heartbeat_token']
        agent = TestClient(app, headers={'Authorization': 'Bearer ' + token})
        self.assertEqual(agent.post('/api/hosts/' + host['id'] + '/heartbeat').status_code, 200)

        guest = self.client.post('/api/instances', json={'name': 'guest-01'}).json()
        attached = self.client.post('/api/hosts/' + host['id'] + '/instances/' + guest['id'] + '/attach')
        self.assertEqual(attached.status_code, 200)
        self.assertEqual(attached.json()['host_id'], host['id'])
        self.assertEqual(attached.json()['status'], 'provisioning')
        host_state = self.client.get('/api/hosts').json()[0]
        self.assertEqual(host_state['active_guests'], 1)
        self.assertEqual(self.client.get('/api/hosts/' + host['id'] + '/instances').json()[0]['id'],
                         guest['id'])

        second = self.client.post('/api/instances', json={'name': 'guest-02'}).json()
        full = self.client.post('/api/hosts/' + host['id'] + '/instances/' + second['id'] + '/attach')
        self.assertEqual(full.status_code, 409)
        self.assertIn('no available capacity', full.json()['detail'])

        detached = self.client.post('/api/hosts/' + host['id'] + '/instances/' + guest['id'] + '/detach')
        self.assertEqual(detached.status_code, 200)
        self.assertIsNone(detached.json()['host_id'])
        self.assertEqual(self.client.get('/api/hosts').json()[0]['active_guests'], 0)

    def test_host_attach_rejects_unready_host(self):
        host = self.client.post('/api/hosts', json={
            'name': 'host-not-ready', 'capacity_slots': 2
        }).json()
        guest = self.client.post('/api/instances', json={'name': 'guest-waiting'}).json()
        response = self.client.post('/api/hosts/' + host['id'] + '/instances/' + guest['id'] + '/attach')
        self.assertEqual(response.status_code, 409)
        self.assertIsNone(self.client.get('/api/instances').json()[0]['host_id'])

    def test_create_and_assign(self):
        account = self.client.post('/api/accounts', json={'label':'Main nest','game_server':'426'})
        instance = self.client.post('/api/instances', json={'name':'android-01','provider':'ZMTO'})
        self.assertEqual(account.status_code, 201)
        self.assertEqual(instance.status_code, 201)
        self.set_instance_online(instance.json()['id'])
        assigned = self.client.post('/api/assignments', json={
            'account_id':account.json()['id'], 'instance_id':instance.json()['id']})
        self.assertEqual(assigned.status_code, 201)
        self.assertEqual(len(self.client.get('/api/assignments').json()), 1)

    def test_prevents_account_double_assignment(self):
        account = self.client.post('/api/accounts', json={'label':'Main nest'}).json()
        first = self.client.post('/api/instances', json={'name':'android-01'}).json()
        second = self.client.post('/api/instances', json={'name':'android-02'}).json()
        self.set_instance_online(first['id'])
        self.set_instance_online(second['id'])
        self.assertEqual(self.client.post('/api/assignments', json={'account_id':account['id'],'instance_id':first['id']}).status_code, 201)
        conflict = self.client.post('/api/assignments', json={'account_id':account['id'],'instance_id':second['id']})
        self.assertEqual(conflict.status_code, 409)

    def test_paused_account_cannot_receive_new_assignment(self):
        account = self.client.post('/api/accounts', json={'label':'Paused nest'}).json()
        instance = self.client.post('/api/instances', json={'name':'android-paused'}).json()
        self.client.patch('/api/accounts/' + account['id'] + '/status', json={'status':'paused'})
        response = self.client.post('/api/assignments', json={
            'account_id': account['id'], 'instance_id': instance['id']
        })
        self.assertEqual(response.status_code, 409)
        self.assertEqual(response.json()['detail'], 'Only active accounts can be assigned')

    def test_archived_account_cannot_receive_new_assignment(self):
        account = self.client.post('/api/accounts', json={'label':'Archived nest'}).json()
        instance = self.client.post('/api/instances', json={'name':'android-archived'}).json()
        self.client.patch('/api/accounts/' + account['id'] + '/status', json={'status':'archived'})
        response = self.client.post('/api/assignments', json={
            'account_id': account['id'], 'instance_id': instance['id']
        })
        self.assertEqual(response.status_code, 409)

    def test_instance_heartbeat_requires_dedicated_token(self):
        instance = self.client.post('/api/instances', json={'name':'android-heartbeat'}).json()
        missing = self.client.post('/api/instances/' + instance['id'] + '/heartbeat')
        self.assertEqual(missing.status_code, 401)
        issued = self.client.post('/api/instances/' + instance['id'] + '/heartbeat-token')
        self.assertEqual(issued.status_code, 200)
        token = issued.json()['heartbeat_token']
        self.assertEqual(len(token), 43)
        response = TestClient(app, headers={'Authorization': 'Bearer ' + token}).post(
            '/api/instances/' + instance['id'] + '/heartbeat')
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()['status'], 'online')
        self.assertIsNotNone(response.json()['last_seen_at'])
        self.assertEqual(response.json()['last_seen_at'], response.json()['updated_at'])
        self.assertNotIn('heartbeat_token_hash', response.json())
        self.assertNotIn('heartbeat_token_hash', self.client.get('/api/instances').json()[0])

    def test_instance_heartbeat_token_rotation_invalidates_old_token(self):
        instance = self.client.post('/api/instances', json={'name':'android-rotate'}).json()
        first = self.client.post('/api/instances/' + instance['id'] + '/heartbeat-token').json()['heartbeat_token']
        second = self.client.post('/api/instances/' + instance['id'] + '/heartbeat-token').json()['heartbeat_token']
        old_response = TestClient(app, headers={'Authorization': 'Bearer ' + first}).post(
            '/api/instances/' + instance['id'] + '/heartbeat')
        new_response = TestClient(app, headers={'Authorization': 'Bearer ' + second}).post(
            '/api/instances/' + instance['id'] + '/heartbeat')
        self.assertEqual(old_response.status_code, 401)
        self.assertEqual(new_response.status_code, 200)

    def test_instance_heartbeat_unknown_instance_returns_404(self):
        response = TestClient(app, headers={'Authorization': 'Bearer random-instance-token'}).post(
            '/api/instances/missing/heartbeat')
        self.assertEqual(response.status_code, 404)

    def test_host_heartbeat_service_installation_uses_the_authenticated_desktop_session(self):
        instance = self.client.post('/api/instances', json={'name': 'heartbeat-service-target'}).json()
        expected = {
            'registered': True,
            'service_registered': True,
            'service': {'service': 'systemd --user'},
            'credential_storage': 'os-vault',
            'instance_id': instance['id'],
            'runtime_instance_id': 'monkeyemu-01',
        }
        with patch('app.main._is_local_guest_request', return_value=True), \
             patch('app.main.monkey_emulator_manager.register_host_heartbeat_agent',
                   return_value=expected) as register:
            response = self.client.post(
                '/api/instances/monkeyemu-01/heartbeat/install-service'
            )
        self.assertEqual(response.status_code, 200, response.text)
        self.assertTrue(response.json()['success'])
        self.assertEqual(response.json()['service'], expected['service'])
        register.assert_called_once_with(
            'monkeyemu-01',
            base_url='http://127.0.0.1:8000',
            api_token='test-only-token',
        )

    def test_host_heartbeat_service_installation_rejects_non_local_requests(self):
        with patch('app.main._is_local_guest_request', return_value=False):
            response = self.client.post(
                '/api/instances/monkeyemu-01/heartbeat/install-service'
            )
        self.assertEqual(response.status_code, 403)

    def test_host_heartbeat_service_installation_surfaces_secure_vault_failure(self):
        result = {
            'registered': False,
            'service_registered': False,
            'reason': 'Secure credential storage is unavailable.',
        }
        with patch('app.main._is_local_guest_request', return_value=True), \
             patch('app.main.monkey_emulator_manager.register_host_heartbeat_agent',
                   return_value=result):
            response = self.client.post(
                '/api/instances/monkeyemu-01/heartbeat/install-service'
            )
        self.assertEqual(response.status_code, 503)
        self.assertIn('Secure credential storage', response.json()['detail'])

    def test_heartbeat_token_issuance_remains_admin_protected(self):
        instance = self.client.post('/api/instances', json={'name':'android-admin'}).json()
        response = TestClient(app).post('/api/instances/' + instance['id'] + '/heartbeat-token')
        self.assertEqual(response.status_code, 401)

    def test_reconcile_marks_stale_heartbeat_offline(self):
        instance = self.client.post('/api/instances', json={'name':'android-stale'}).json()
        token = self.client.post('/api/instances/' + instance['id'] + '/heartbeat-token').json()['heartbeat_token']
        heartbeat = TestClient(app, headers={'Authorization': 'Bearer ' + token}).post(
            '/api/instances/' + instance['id'] + '/heartbeat')
        self.assertEqual(heartbeat.status_code, 200)
        db_path = Path(os.environ['MONKEY_BOT_DB'])
        db = sqlite3.connect(db_path)
        try:
            with db:
                db.execute("UPDATE android_instances SET last_seen_at='2020-01-01T00:00:00+00:00' WHERE id=?",
                           (instance['id'],))
        finally:
            db.close()
        response = self.client.post('/api/instances/health/reconcile?stale_after_seconds=300')
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()['count'], 1)
        self.assertEqual(response.json()['marked_offline'][0]['id'], instance['id'])
        current = self.client.get('/api/instances').json()[0]
        self.assertEqual(current['status'], 'offline')

    def test_reconcile_does_not_change_instances_without_heartbeat(self):
        instance = self.client.post('/api/instances', json={'name':'android-never-seen'}).json()
        self.client.patch('/api/instances/' + instance['id'] + '/status', json={'status':'online'})
        response = self.client.post('/api/instances/health/reconcile')
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()['count'], 0)
        current = self.client.get('/api/instances').json()[0]
        self.assertEqual(current['status'], 'online')

    def test_reconcile_rejects_out_of_range_threshold(self):
        for value in (29, 86401):
            response = self.client.post('/api/instances/health/reconcile',
                                        params={'stale_after_seconds': value})
            self.assertEqual(response.status_code, 422)

    def test_only_online_instances_can_receive_new_assignments(self):
        account = self.client.post('/api/accounts', json={'label':'Availability test'}).json()
        instance = self.client.post('/api/instances', json={'name':'android-not-ready'}).json()
        response = self.client.post('/api/assignments', json={
            'account_id': account['id'], 'instance_id': instance['id']
        })
        self.assertEqual(response.status_code, 409)
        self.assertEqual(response.json()['detail'],
                         'Only online Android instances can receive new assignments')
        self.set_instance_online(instance['id'])
        assigned = self.client.post('/api/assignments', json={
            'account_id': account['id'], 'instance_id': instance['id']
        })
        self.assertEqual(assigned.status_code, 201)

    def test_offline_instance_cannot_receive_new_assignment(self):
        account = self.client.post('/api/accounts', json={'label':'Offline test'}).json()
        instance = self.client.post('/api/instances', json={'name':'android-offline'}).json()
        self.set_instance_online(instance['id'])
        self.client.patch('/api/instances/' + instance['id'] + '/status',
                          json={'status':'offline'})
        response = self.client.post('/api/assignments', json={
            'account_id': account['id'], 'instance_id': instance['id']
        })
        self.assertEqual(response.status_code, 409)

    def test_release_assignment_preserves_history_and_frees_instance(self):
        account = self.client.post('/api/accounts', json={'label':'Main nest'}).json()
        first = self.client.post('/api/instances', json={'name':'android-01'}).json()
        second = self.client.post('/api/instances', json={'name':'android-02'}).json()
        self.set_instance_online(first['id'])
        self.set_instance_online(second['id'])
        assigned = self.client.post('/api/assignments', json={
            'account_id': account['id'], 'instance_id': first['id']
        }).json()
        released = self.client.post('/api/assignments/' + assigned['id'] + '/release')
        self.assertEqual(released.status_code, 200)
        self.assertIsNotNone(released.json()['released_at'])
        self.assertEqual(self.client.get('/api/assignments').json(), [])
        history = self.client.get('/api/assignments/history').json()
        self.assertEqual(len(history), 1)
        self.assertEqual(history[0]['id'], assigned['id'])
        reassigned = self.client.post('/api/assignments', json={
            'account_id': account['id'], 'instance_id': second['id']
        })
        self.assertEqual(reassigned.status_code, 201)

    def test_release_unknown_assignment_returns_404(self):
        response = self.client.post('/api/assignments/not-a-real-id/release')
        self.assertEqual(response.status_code, 404)

    def test_release_assignment_twice_returns_409(self):
        account = self.client.post('/api/accounts', json={'label':'Main nest'}).json()
        instance = self.client.post('/api/instances', json={'name':'android-01'}).json()
        self.set_instance_online(instance['id'])
        assigned = self.client.post('/api/assignments', json={
            'account_id': account['id'], 'instance_id': instance['id']
        }).json()
        self.assertEqual(self.client.post('/api/assignments/' + assigned['id'] + '/release').status_code, 200)
        self.assertEqual(self.client.post('/api/assignments/' + assigned['id'] + '/release').status_code, 409)

    def test_account_status_can_be_paused_and_reactivated(self):
        account = self.client.post('/api/accounts', json={'label':'Main nest'}).json()
        paused = self.client.patch('/api/accounts/' + account['id'] + '/status',
                                   json={'status':'paused'})
        self.assertEqual(paused.status_code, 200)
        self.assertEqual(paused.json()['status'], 'paused')
        active = self.client.patch('/api/accounts/' + account['id'] + '/status',
                                   json={'status':'active'})
        self.assertEqual(active.status_code, 200)
        self.assertEqual(active.json()['status'], 'active')

    def test_account_can_be_archived_without_losing_activity(self):
        account = self.client.post('/api/accounts', json={'label':'Old nest'}).json()
        self.client.post('/api/activity', json={
            'account_id': account['id'], 'activity_type':'note', 'details':'Keep this record'
        })
        archived = self.client.patch('/api/accounts/' + account['id'] + '/status',
                                     json={'status':'archived'})
        self.assertEqual(archived.status_code, 200)
        self.assertEqual(archived.json()['status'], 'archived')
        history = self.client.get('/api/activity', params={'account_id':account['id']})
        self.assertEqual(len(history.json()), 1)

    def test_account_status_rejects_invalid_value(self):
        account = self.client.post('/api/accounts', json={'label':'Main nest'}).json()
        response = self.client.patch('/api/accounts/' + account['id'] + '/status',
                                     json={'status':'deleted'})
        self.assertEqual(response.status_code, 422)

    def test_account_status_unknown_account_returns_404(self):
        response = self.client.patch('/api/accounts/missing/status', json={'status':'paused'})
        self.assertEqual(response.status_code, 404)

    def test_instance_status_can_be_updated(self):
        instance = self.client.post('/api/instances', json={'name':'android-lifecycle'}).json()
        for value in ('provisioning', 'online', 'offline', 'error', 'planned'):
            response = self.client.patch('/api/instances/' + instance['id'] + '/status',
                                         json={'status': value})
            self.assertEqual(response.status_code, 200)
            self.assertEqual(response.json()['status'], value)

    def test_instance_status_rejects_invalid_value(self):
        instance = self.client.post('/api/instances', json={'name':'android-invalid'}).json()
        response = self.client.patch('/api/instances/' + instance['id'] + '/status',
                                     json={'status':'running'})
        self.assertEqual(response.status_code, 422)

    def test_instance_status_unknown_instance_returns_404(self):
        response = self.client.patch('/api/instances/missing/status',
                                     json={'status':'offline'})
        self.assertEqual(response.status_code, 404)

    def test_activity_log_round_trip(self):
        account = self.client.post('/api/accounts', json={'label':'THC nest'}).json()
        created = self.client.post('/api/activity', json={
            'account_id': account['id'], 'activity_type': 'rally',
            'amount': 18000, 'details': 'Predator rally'
        })
        self.assertEqual(created.status_code, 201)
        history = self.client.get('/api/activity', params={'account_id': account['id']})
        self.assertEqual(len(history.json()), 1)
        self.assertEqual(history.json()[0]['amount'], 18000)
        self.assertEqual(history.json()[0]['activity_type'], 'rally')

    def test_activity_summary_aggregates_amounts(self):
        account = self.client.post('/api/accounts', json={'label':'THC nest'}).json()
        for amount in (12000, 18000):
            response = self.client.post('/api/activity', json={
                'account_id': account['id'], 'activity_type': 'rally',
                'amount': amount
            })
            self.assertEqual(response.status_code, 201)
        summary = self.client.get('/api/activity/summary').json()
        self.assertEqual(summary['entries'], 2)
        self.assertEqual(summary['total_amount'], 30000)
        self.assertEqual(summary['by_account_and_type'][0]['entries'], 2)
        self.assertEqual(summary['by_account_and_type'][0]['total_amount'], 30000)

    def test_activity_summary_can_filter_by_type(self):
        account = self.client.post('/api/accounts', json={'label':'THC nest'}).json()
        for kind, amount in (('rally', 18000), ('stamina', 25)):
            response = self.client.post('/api/activity', json={
                'account_id': account['id'], 'activity_type': kind, 'amount': amount
            })
            self.assertEqual(response.status_code, 201)
        summary = self.client.get('/api/activity/summary', params={
            'account_id': account['id'], 'activity_type': 'rally'
        })
        self.assertEqual(summary.status_code, 200)
        self.assertEqual(summary.json()['entries'], 1)
        self.assertEqual(summary.json()['total_amount'], 18000)
        self.assertEqual(summary.json()['by_account_and_type'][0]['activity_type'], 'rally')

    def test_activity_summary_rejects_unknown_type(self):
        response = self.client.get('/api/activity/summary', params={'activity_type': 'password'})
        self.assertEqual(response.status_code, 422)

    def test_activity_rejects_invalid_timestamp(self):
        account = self.client.post('/api/accounts', json={'label':'THF nest'}).json()
        response = self.client.post('/api/activity', json={
            'account_id': account['id'], 'activity_type': 'note',
            'occurred_at': 'yesterday'
        })
        self.assertEqual(response.status_code, 422)

    def test_activity_rejects_timestamp_without_timezone(self):
        account = self.client.post('/api/accounts', json={'label':'THF nest'}).json()
        response = self.client.post('/api/activity', json={
            'account_id': account['id'], 'activity_type': 'note',
            'occurred_at': '2026-11-30T12:00:00'
        })
        self.assertEqual(response.status_code, 422)

    def test_activity_requires_existing_account(self):
        response = self.client.post('/api/activity', json={
            'account_id': 'missing', 'activity_type': 'note', 'details': 'test'
        })
        self.assertEqual(response.status_code, 404)

    def test_host_heartbeat_does_not_claim_android_runtime_is_verified(self):
        instance = self.client.post('/api/instances', json={'name': 'separate-health'}).json()
        token = self.client.post('/api/instances/' + instance['id'] + '/heartbeat-token').json()['heartbeat_token']
        agent = TestClient(app, headers={'Authorization': 'Bearer ' + token})
        self.assertEqual(agent.post('/api/instances/' + instance['id'] + '/heartbeat').status_code, 200)
        diagnostic = self.client.get('/api/instances/health').json()['instances'][0]
        self.assertEqual(diagnostic['health'], 'healthy')
        self.assertEqual(diagnostic['runtime_health'], 'unverified')
        self.assertIsNone(diagnostic['runtime_age_seconds'])

    def test_android_runtime_checkin_is_separate_and_token_protected(self):
        instance = self.client.post('/api/instances', json={'name': 'runtime-check'}).json()
        token = self.client.post('/api/instances/' + instance['id'] + '/heartbeat-token').json()['heartbeat_token']
        agent = TestClient(app, headers={'Authorization': 'Bearer ' + token})
        rejected = TestClient(app).post('/api/instances/' + instance['id'] + '/runtime-heartbeat')
        self.assertEqual(rejected.status_code, 401)
        response = agent.post('/api/instances/' + instance['id'] + '/runtime-heartbeat')
        self.assertEqual(response.status_code, 200)
        diagnostic = self.client.get('/api/instances/health').json()['instances'][0]
        self.assertEqual(diagnostic['runtime_health'], 'verified')
        self.assertIsNotNone(diagnostic['runtime_age_seconds'])
        self.assertNotIn('heartbeat_token_hash', diagnostic)


    def test_cors_allows_cloudflare_quick_tunnel_with_bearer_header(self):
        response = self.client.options('/api/accounts', headers={
            'Origin': 'https://random-subdomain.trycloudflare.com',
            'Access-Control-Request-Method': 'GET',
            'Access-Control-Request-Headers': 'authorization',
        })
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.headers.get('access-control-allow-origin'),
                         'https://random-subdomain.trycloudflare.com')
        self.assertIn('authorization',
                      response.headers.get('access-control-allow-headers', '').lower())

    def test_cors_allows_pages_dev_subdomains(self):
        response = self.client.options('/api/accounts', headers={
            'Origin': 'https://ant-legion-multiverse.pages.dev',
            'Access-Control-Request-Method': 'GET',
            'Access-Control-Request-Headers': 'authorization',
        })
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.headers.get('access-control-allow-origin'),
                         'https://ant-legion-multiverse.pages.dev')

    def test_cors_rejects_lookalike_quick_tunnel_domain(self):
        response = self.client.options('/api/accounts', headers={
            'Origin': 'https://random-subdomain.trycloudflare.com.attacker.example',
            'Access-Control-Request-Method': 'GET',
            'Access-Control-Request-Headers': 'authorization',
        })
        self.assertNotEqual(response.headers.get('access-control-allow-origin'),
                            'https://random-subdomain.trycloudflare.com.attacker.example')


    def test_auto_register_heartbeat_issues_one_time_agent_credential(self):
        instance = self.client.post('/api/instances', json={'name': 'auto-heartbeat'}).json()
        response = self.client.post(
            '/api/instances/' + instance['id'] + '/heartbeat/auto-register',
            json={'agent': 'host', 'version': '2.0'},
        )
        self.assertEqual(response.status_code, 200, response.text)
        token = response.json()['heartbeat_token']
        self.assertTrue(token)
        self.assertEqual(response.json()['credential_storage'], 'os-vault-required')
        agent = TestClient(app, headers={'Authorization': 'Bearer ' + token})
        heartbeat = agent.post('/api/instances/' + instance['id'] + '/heartbeat', json={
            'platform': 'Windows', 'cpu_percent': 32.5, 'ram_total_mb': 16384,
            'ram_used_mb': 8192, 'qemu_processes': 1, 'ldplayer_processes': 0,
            'adb_available': True, 'adb_online_devices': 1,
            'adb_port_5555_healthy': True, 'untrusted_secret': 'must-not-persist',
        })
        self.assertEqual(heartbeat.status_code, 200, heartbeat.text)
        self.assertTrue(heartbeat.json()['telemetry_recorded'])
        telemetry = self.client.get('/api/instances/' + instance['id'] + '/telemetry')
        self.assertEqual(telemetry.status_code, 200, telemetry.text)
        host = telemetry.json()['host']
        self.assertEqual(host['platform'], 'Windows')
        self.assertEqual(host['cpu_percent'], 32.5)
        self.assertNotIn('untrusted_secret', host)

    def test_android_runtime_report_persists_game_state_separately(self):
        instance = self.client.post('/api/instances', json={'name': 'android-runtime-report'}).json()
        token = self.client.post(
            '/api/instances/' + instance['id'] + '/heartbeat/auto-register',
            json={'agent': 'host'},
        ).json()['heartbeat_token']
        agent = TestClient(app, headers={'Authorization': 'Bearer ' + token})
        response = agent.post('/api/instances/' + instance['id'] + '/runtime-heartbeat', json={
            'boot_completed': True, 'package_installed': True,
            'package_version_name': '9.4.1', 'package_version_code': 941,
            'game_foreground': True, 'game_process_running': True,
            'doze_exempt': True, 'watchdog_enabled': True,
        })
        self.assertEqual(response.status_code, 200, response.text)
        self.assertTrue(response.json()['runtime_report_recorded'])
        telemetry = self.client.get('/api/instances/' + instance['id'] + '/telemetry').json()
        self.assertTrue(telemetry['android']['boot_completed'])
        self.assertEqual(telemetry['android']['package_version_name'], '9.4.1')

    def test_auto_register_requires_desktop_admin_session(self):
        instance = self.client.post('/api/instances', json={'name': 'protected-heartbeat'}).json()
        response = TestClient(app).post(
            '/api/instances/' + instance['id'] + '/heartbeat/auto-register',
            json={'agent': 'host'},
        )
        self.assertEqual(response.status_code, 401)

    def test_auto_register_resolves_emulator_runtime_id_to_registry_uuid(self):
        instance = self.client.post('/api/instances', json={'name': 'MonkeyEmu-01'}).json()
        runtime_id = 'monkeyemu-runtime-id-01'
        with connect() as db:
            db.execute(
                'UPDATE android_instances SET discovery_key=? WHERE id=?',
                ('monkeyemu:' + runtime_id, instance['id']),
            )
        response = self.client.post(
            '/api/instances/' + runtime_id + '/heartbeat/auto-register',
            json={'agent': 'host'},
        )
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.json()['instance_id'], instance['id'])
        self.assertEqual(response.json()['runtime_instance_id'], runtime_id)
        agent = TestClient(app, headers={'Authorization': 'Bearer ' + response.json()['heartbeat_token']})
        heartbeat = agent.post(
            '/api/instances/' + instance['id'] + '/heartbeat',
            json={'platform': 'Linux', 'uptime_seconds': 100},
        )
        self.assertEqual(heartbeat.status_code, 200, heartbeat.text)

    def test_auto_setup_returns_job_and_persisted_progress(self):
        def fake_setup(*, finalize=False, progress_callback=None, api_token=""):
            if progress_callback:
                progress_callback("qemu", 8, "QEMU is present.")
                progress_callback("android", 24, "Android image ready.")
                progress_callback("complete", 100, "Verification complete.")
            return {"success": True, "stage": "ready", "runtime_verified": True, "instance_id": "none"}
        with patch.object(main.monkey_emulator_manager, "auto_provision_all", side_effect=fake_setup):
            response = self.client.post('/api/monkey-emulator/auto-provision-all', json={"finalize": False})
        self.assertEqual(response.status_code, 202, response.text)
        job_id = response.json()["job_id"]
        progress = self.client.get('/api/monkey-emulator/auto-provision-all/' + job_id)
        self.assertEqual(progress.status_code, 200, progress.text)
        self.assertEqual(progress.json()["state"], "completed")
        self.assertEqual(progress.json()["progress"], 100)
        self.assertEqual(progress.json()["result"]["runtime_verified"], True)
        self.assertEqual([entry["stage"] for entry in progress.json()["logs"]], ["starting", "qemu", "android", "complete", "ready"])
        generic = self.client.get('/api/monkey-emulator/jobs/' + job_id)
        self.assertEqual(generic.status_code, 200, generic.text)
        self.assertEqual(generic.json()["job_id"], job_id)


if __name__ == '__main__':
    unittest.main()


class PrivateNetworkAccessCorsTests(unittest.TestCase):
    def test_pages_dev_preflight_allows_private_network_access(self):
        client = TestClient(app)
        response = client.options(
            "/api/health",
            headers={
                "Origin": "https://ant-legion-multiverse.pages.dev",
                "Access-Control-Request-Method": "GET",
                "Access-Control-Request-Private-Network": "true",
            },
        )
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.headers.get("access-control-allow-origin"), "https://ant-legion-multiverse.pages.dev")
        self.assertEqual(response.headers.get("access-control-allow-private-network"), "true")

    def test_unapproved_origin_does_not_receive_private_network_permission(self):
        client = TestClient(app)
        response = client.options(
            "/api/health",
            headers={
                "Origin": "https://evil.example",
                "Access-Control-Request-Method": "GET",
                "Access-Control-Request-Private-Network": "true",
            },
        )
        self.assertNotIn("access-control-allow-private-network", response.headers)
