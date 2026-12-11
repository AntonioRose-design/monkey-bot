"""Monkey Bot API for account registry and activity logging."""
from datetime import datetime, timezone
import asyncio
import hashlib
import secrets
from pathlib import Path
from typing import Literal
from uuid import uuid4
from fastapi import FastAPI, HTTPException, Request, status
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
import hmac
import os
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field
from sqlite3 import IntegrityError
from .database import connect, initialize_database
from .maintenance import reconcile_stale_instances
from .automation import router as automation_router

app = FastAPI(title='Monkey Bot API', version='0.6.0')
app.include_router(automation_router)

@app.middleware('http')
async def require_api_token(request: Request, call_next):
    # Keep health public for uptime checks; protect all data APIs and API docs.
    # Instance heartbeats use their own per-instance credential, not the admin token.
    instance_heartbeat = (request.method == 'POST' and
        request.url.path.startswith('/api/instances/') and
        (request.url.path.endswith('/heartbeat') or
         request.url.path.endswith('/runtime-heartbeat') or
         (request.method == 'POST' and request.url.path.endswith('/screen')) or
         (request.method == 'POST' and request.url.path.endswith('/network-health'))))
    host_heartbeat = (request.method == 'POST' and
        request.url.path.startswith('/api/hosts/') and
        request.url.path.endswith(('/heartbeat', '/metrics', '/alerts')))
    protected = (request.url.path.startswith('/api/') and
        not instance_heartbeat and not host_heartbeat) or request.url.path in {
        '/docs', '/redoc', '/openapi.json'
    }
    if protected:
        configured_token = os.getenv('MONKEY_BOT_API_TOKEN', '')
        if not configured_token:
            return JSONResponse(
                status_code=503,
                content={'detail': 'API authentication is not configured. Set MONKEY_BOT_API_TOKEN.'}
            )
        supplied = request.headers.get('authorization', '')
        expected = f'Bearer {configured_token}'
        if not hmac.compare_digest(supplied, expected):
            return JSONResponse(status_code=401, content={'detail': 'Missing or invalid bearer token'})
    return await call_next(request)

# CORS must wrap the token middleware so browser OPTIONS preflights are answered
# before bearer-token validation. Origins are exact matches, never wildcards.
DEFAULT_CORS_ORIGINS = (
    'https://pages.dev',
    'https://accountmaster.pages.dev',
    'http://localhost:5173',
)

def configured_cors_origins():
    override = os.getenv('MONKEY_BOT_CORS_ORIGINS', '').strip()
    if not override:
        return list(DEFAULT_CORS_ORIGINS)
    origins = [origin.strip().rstrip('/') for origin in override.split(',') if origin.strip()]
    if not origins or '*' in origins:
        raise RuntimeError('MONKEY_BOT_CORS_ORIGINS must contain exact origins; wildcard origins are not allowed.')
    return origins

app.add_middleware(
    CORSMiddleware,
    allow_origins=configured_cors_origins(),
    # Quick Tunnels use a fresh, random subdomain on every launch. Restrict
    # this regex to Cloudflare Pages and trycloudflare HTTPS hostnames only.
    allow_origin_regex=r'^https://([a-z0-9-]+\.)?(pages\.dev|trycloudflare\.com)\Z',
    allow_credentials=False,
    allow_methods=['GET', 'POST', 'PATCH', 'PUT', 'OPTIONS'],
    allow_headers=['Authorization', 'Content-Type'],
    max_age=600,
)

@app.on_event('startup')
def startup():
    initialize_database()


@app.on_event('startup')
async def start_automation_scheduler():
    if os.getenv('MONKEY_BOT_AUTOMATION_SCHEDULER', '1').strip().lower() in {'0', 'false', 'off', 'no'}:
        return
    from .runtime_worker import scheduler_loop
    app.state.automation_scheduler_task = asyncio.create_task(scheduler_loop())


@app.on_event('shutdown')
async def stop_automation_scheduler():
    task = getattr(app.state, 'automation_scheduler_task', None)
    if task is not None:
        task.cancel()
        try:
            await task
        except asyncio.CancelledError:
            pass

def now():
    return datetime.now(timezone.utc).isoformat()

class AccountCreate(BaseModel):
    label: str = Field(min_length=1, max_length=80)
    game_server: str | None = Field(default=None, max_length=80)
    account_reference: str | None = Field(default=None, max_length=120)
    notes: str | None = Field(default=None, max_length=1000)

class InstanceCreate(BaseModel):
    name: str = Field(min_length=1, max_length=80)
    provider: str | None = Field(default=None, max_length=80)
    region: str | None = Field(default=None, max_length=80)

class HostCreate(BaseModel):
    name: str = Field(min_length=1, max_length=100)
    platform: str | None = Field(default=None, max_length=60)
    architecture: str | None = Field(default=None, max_length=60)
    provider: str | None = Field(default=None, max_length=80)
    region: str | None = Field(default=None, max_length=80)
    capacity_slots: int = Field(default=0, ge=0, le=1000000)


class HostStatusUpdate(BaseModel):
    status: Literal['planned', 'ready', 'offline', 'error']
    capacity_slots: int | None = Field(default=None, ge=0, le=1000000)
    active_guests: int | None = Field(default=None, ge=0, le=1000000)


class AssignmentCreate(BaseModel):
    account_id: str
    instance_id: str

class ActivityCreate(BaseModel):
    account_id: str
    activity_type: Literal['stamina', 'rally', 'event_points', 'upgrade', 'note']
    amount: float | None = Field(default=None, ge=0, le=1_000_000_000_000)
    details: str | None = Field(default=None, max_length=1000)
    occurred_at: str | None = Field(default=None, max_length=40)

@app.get('/health')
def health():
    return {'status': 'ok', 'service': 'monkey-bot-api', 'version': '0.6.0'}

@app.post('/api/accounts', status_code=status.HTTP_201_CREATED)
def create_account(payload: AccountCreate):
    record = {'id': str(uuid4()), 'label': payload.label.strip(), 'game_server': payload.game_server,
              'account_reference': payload.account_reference, 'status': 'active', 'notes': payload.notes,
              'created_at': now(), 'updated_at': now()}
    if not record['label']:
        raise HTTPException(422, 'label must not be blank')
    with connect() as db:
        db.execute('''INSERT INTO accounts(id,label,game_server,account_reference,status,notes,created_at,updated_at)
                      VALUES(:id,:label,:game_server,:account_reference,:status,:notes,:created_at,:updated_at)''', record)
    return record

@app.get('/api/accounts')
def list_accounts():
    with connect() as db:
        return [dict(row) for row in db.execute('SELECT * FROM accounts ORDER BY created_at,label')]


class AccountStatusUpdate(BaseModel):
    status: Literal['active', 'paused', 'archived']


@app.patch('/api/accounts/{account_id}/status')
def update_account_status(account_id: str, payload: AccountStatusUpdate):
    """Change account lifecycle status without deleting its activity history."""
    with connect() as db:
        account = db.execute('SELECT id,status FROM accounts WHERE id=?', (account_id,)).fetchone()
        if not account:
            raise HTTPException(404, 'Account not found')
        db.execute('UPDATE accounts SET status=?,updated_at=? WHERE id=?',
                   (payload.status, now(), account_id))
        updated = db.execute('SELECT * FROM accounts WHERE id=?', (account_id,)).fetchone()
    return dict(updated)

@app.post('/api/instances', status_code=status.HTTP_201_CREATED)
def create_instance(payload: InstanceCreate):
    record = {'id': str(uuid4()), 'name': payload.name.strip(), 'provider': payload.provider,
              'region': payload.region, 'status': 'planned', 'endpoint': None,
              'created_at': now(), 'updated_at': now()}
    if not record['name']:
        raise HTTPException(422, 'name must not be blank')
    with connect() as db:
        db.execute('''INSERT INTO android_instances(id,name,provider,region,status,endpoint,created_at,updated_at)
                      VALUES(:id,:name,:provider,:region,:status,:endpoint,:created_at,:updated_at)''', record)
    return record

@app.get('/api/instances')
def list_instances():
    with connect() as db:
        rows = db.execute('''SELECT id,name,provider,region,status,endpoint,host_id,created_at,
            updated_at,last_seen_at FROM android_instances ORDER BY created_at,name''')
        return [dict(row) for row in rows]

class InstanceStatusUpdate(BaseModel):
    status: Literal['planned', 'provisioning', 'online', 'offline', 'error']


@app.patch('/api/instances/{instance_id}/status')
def update_instance_status(instance_id: str, payload: InstanceStatusUpdate):
    """Update the recorded lifecycle state of an Android instance."""
    with connect() as db:
        instance = db.execute('SELECT id FROM android_instances WHERE id=?', (instance_id,)).fetchone()
        if not instance:
            raise HTTPException(404, 'Android instance not found')
        db.execute('UPDATE android_instances SET status=?,updated_at=? WHERE id=?',
                   (payload.status, now(), instance_id))
        updated = db.execute('SELECT * FROM android_instances WHERE id=?', (instance_id,)).fetchone()
    return dict(updated)

@app.post('/api/instances/{instance_id}/heartbeat-token')
def issue_instance_heartbeat_token(instance_id: str):
    """Issue or rotate a one-time per-instance heartbeat credential."""
    token = secrets.token_urlsafe(32)
    token_hash = hashlib.sha256(token.encode('utf-8')).hexdigest()
    with connect() as db:
        cursor = db.execute('''UPDATE android_instances SET heartbeat_token_hash=?,updated_at=?
            WHERE id=?''', (token_hash, now(), instance_id))
        if cursor.rowcount == 0:
            raise HTTPException(404, 'Android instance not found')
    return {'instance_id': instance_id, 'heartbeat_token': token}


@app.post('/api/instances/{instance_id}/heartbeat')
def instance_heartbeat(instance_id: str, request: Request):
    """Record a check-in using this instance's dedicated credential."""
    supplied = request.headers.get('authorization', '')
    if not supplied.startswith('Bearer '):
        raise HTTPException(401, 'Missing or invalid instance bearer token')
    token_hash = hashlib.sha256(supplied[7:].encode('utf-8')).hexdigest()
    checked_in_at = now()
    with connect() as db:
        instance = db.execute('SELECT * FROM android_instances WHERE id=?',
                              (instance_id,)).fetchone()
        if not instance:
            raise HTTPException(404, 'Android instance not found')
        stored_hash = instance['heartbeat_token_hash']
        if not stored_hash or not hmac.compare_digest(token_hash, stored_hash):
            raise HTTPException(401, 'Missing or invalid instance bearer token')
        db.execute('''UPDATE android_instances SET status='online',last_seen_at=?,updated_at=?
            WHERE id=?''', (checked_in_at, checked_in_at, instance_id))
        updated = db.execute('''SELECT id,name,provider,region,status,endpoint,host_id,created_at,
            updated_at,last_seen_at FROM android_instances WHERE id=?''',
            (instance_id,)).fetchone()
    return dict(updated)


@app.post('/api/instances/{instance_id}/runtime-heartbeat')
def instance_runtime_heartbeat(instance_id: str, request: Request):
    """Record a distinct check-in from a component running inside Android."""
    supplied = request.headers.get('authorization', '')
    if not supplied.startswith('Bearer '):
        raise HTTPException(401, 'Missing or invalid instance bearer token')
    token_hash = hashlib.sha256(supplied[7:].encode('utf-8')).hexdigest()
    checked_in_at = now()
    with connect() as db:
        instance = db.execute('SELECT heartbeat_token_hash FROM android_instances WHERE id=?',
                              (instance_id,)).fetchone()
        if not instance:
            raise HTTPException(404, 'Android instance not found')
        stored_hash = instance['heartbeat_token_hash']
        if not stored_hash or not hmac.compare_digest(token_hash, stored_hash):
            raise HTTPException(401, 'Missing or invalid instance bearer token')
        db.execute('UPDATE android_instances SET runtime_seen_at=?,updated_at=? WHERE id=?',
                   (checked_in_at, checked_in_at, instance_id))
        updated = db.execute('SELECT id,name,runtime_seen_at FROM android_instances WHERE id=?',
                             (instance_id,)).fetchone()
    return dict(updated)


@app.post('/api/instances/health/reconcile')
def reconcile_instance_health(stale_after_seconds: int = 300):
    """Mark heartbeat-managed online instances offline after a configurable silence."""
    try:
        return reconcile_stale_instances(stale_after_seconds)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc


@app.get('/api/instances/health')
def instance_health(stale_after_seconds: int = 300):
    """Explain each instance's heartbeat state without exposing credential material."""
    if stale_after_seconds < 30 or stale_after_seconds > 86400:
        raise HTTPException(422, 'stale_after_seconds must be between 30 and 86400')
    current = datetime.now(timezone.utc)
    with connect() as db:
        rows = db.execute('''SELECT id,name,provider,region,status,last_seen_at,runtime_seen_at,
            CASE WHEN heartbeat_token_hash IS NULL OR heartbeat_token_hash='' THEN 0 ELSE 1 END
            AS heartbeat_configured
            FROM android_instances ORDER BY created_at,name''').fetchall()
    instances = []
    for row in rows:
        item = dict(row)
        item['heartbeat_configured'] = bool(item['heartbeat_configured'])
        item['runtime_age_seconds'] = None
        item['runtime_health'] = 'unverified'
        if item.get('runtime_seen_at'):
            try:
                runtime_seen = datetime.fromisoformat(item['runtime_seen_at'].replace('Z', '+00:00'))
                if runtime_seen.tzinfo is None or runtime_seen.utcoffset() is None:
                    raise ValueError('timestamp has no timezone')
                item['runtime_age_seconds'] = max(0, int((current - runtime_seen.astimezone(timezone.utc)).total_seconds()))
                item['runtime_health'] = 'verified' if item['runtime_age_seconds'] <= stale_after_seconds else 'overdue'
            except ValueError:
                item['runtime_health'] = 'invalid_timestamp'
        item['age_seconds'] = None
        if not item['heartbeat_configured']:
            item['health'] = 'not_configured'
            item['diagnosis'] = 'No heartbeat credential has been generated for this instance.'
        elif not item['last_seen_at']:
            item['health'] = 'waiting_first_checkin'
            item['diagnosis'] = 'Credential exists, but this instance has never checked in.'
        else:
            try:
                seen = datetime.fromisoformat(item['last_seen_at'].replace('Z', '+00:00'))
                if seen.tzinfo is None or seen.utcoffset() is None:
                    raise ValueError('timestamp has no timezone')
                age = max(0, int((current - seen.astimezone(timezone.utc)).total_seconds()))
            except ValueError:
                item['health'] = 'invalid_timestamp'
                item['diagnosis'] = 'Stored check-in timestamp is invalid; inspect the instance record.'
            else:
                item['age_seconds'] = age
                if age <= stale_after_seconds and item['status'] == 'online':
                    item['health'] = 'healthy'
                    item['diagnosis'] = 'Host heartbeat is recent. Android runtime remains unverified until its own component checks in.'
                elif age > stale_after_seconds:
                    item['health'] = 'overdue'
                    item['diagnosis'] = 'Host agent check-in is overdue; verify the agent, network, and endpoint.'
                else:
                    item['health'] = 'offline'
                    item['diagnosis'] = 'Last check-in is recent, but the instance is marked offline.'
        instances.append(item)
    counts = {}
    for item in instances:
        counts[item['health']] = counts.get(item['health'], 0) + 1
    return {'stale_after_seconds': stale_after_seconds, 'total': len(instances),
            'counts': counts, 'instances': instances}


@app.post('/api/hosts', status_code=status.HTTP_201_CREATED)
def create_host(payload: HostCreate):
    """Register a compute host separately from the Android guests it may run."""
    name = payload.name.strip()
    if not name:
        raise HTTPException(422, 'name must not be blank')
    record = {
        'id': str(uuid4()), 'name': name, 'platform': payload.platform,
        'architecture': payload.architecture, 'provider': payload.provider,
        'region': payload.region, 'status': 'planned',
        'capacity_slots': payload.capacity_slots, 'active_guests': 0,
        'created_at': now(), 'updated_at': now(), 'last_seen_at': None,
    }
    with connect() as db:
        db.execute('''INSERT INTO compute_hosts
            (id,name,platform,architecture,provider,region,status,capacity_slots,
             active_guests,created_at,updated_at,last_seen_at)
            VALUES(:id,:name,:platform,:architecture,:provider,:region,:status,
             :capacity_slots,:active_guests,:created_at,:updated_at,:last_seen_at)''', record)
    return record


@app.get('/api/hosts')
def list_hosts():
    with connect() as db:
        rows = db.execute('''SELECT id,name,platform,architecture,provider,region,status,
            capacity_slots,active_guests,created_at,updated_at,last_seen_at
            FROM compute_hosts ORDER BY created_at,name''').fetchall()
    return [dict(row) for row in rows]


@app.patch('/api/hosts/{host_id}/status')
def update_host_status(host_id: str, payload: HostStatusUpdate):
    with connect() as db:
        host = db.execute('SELECT id,capacity_slots,active_guests FROM compute_hosts WHERE id=?',
                          (host_id,)).fetchone()
        if not host:
            raise HTTPException(404, 'Compute host not found')
        capacity = payload.capacity_slots if payload.capacity_slots is not None else host['capacity_slots']
        active = payload.active_guests if payload.active_guests is not None else host['active_guests']
        if active > capacity:
            raise HTTPException(422, 'active_guests cannot exceed capacity_slots')
        db.execute('''UPDATE compute_hosts SET status=?,capacity_slots=?,active_guests=?,updated_at=?
            WHERE id=?''', (payload.status, capacity, active, now(), host_id))
        updated = db.execute('''SELECT id,name,platform,architecture,provider,region,status,
            capacity_slots,active_guests,created_at,updated_at,last_seen_at
            FROM compute_hosts WHERE id=?''', (host_id,)).fetchone()
    return dict(updated)


@app.post('/api/hosts/{host_id}/heartbeat-token')
def issue_host_heartbeat_token(host_id: str):
    """Issue or rotate a host-specific credential; only its hash is persisted."""
    token = secrets.token_urlsafe(32)
    token_hash = hashlib.sha256(token.encode('utf-8')).hexdigest()
    with connect() as db:
        cursor = db.execute('UPDATE compute_hosts SET heartbeat_token_hash=?,updated_at=? WHERE id=?',
                            (token_hash, now(), host_id))
        if cursor.rowcount == 0:
            raise HTTPException(404, 'Compute host not found')
    return {'host_id': host_id, 'heartbeat_token': token}


@app.post('/api/hosts/{host_id}/heartbeat')
def host_heartbeat(host_id: str, request: Request):
    """Accept a host-agent heartbeat using its dedicated credential."""
    supplied = request.headers.get('authorization', '')
    if not supplied.startswith('Bearer '):
        raise HTTPException(401, 'Missing or invalid host bearer token')
    supplied_hash = hashlib.sha256(supplied[7:].encode('utf-8')).hexdigest()
    checked_in_at = now()
    with connect() as db:
        host = db.execute('SELECT heartbeat_token_hash FROM compute_hosts WHERE id=?',
                          (host_id,)).fetchone()
        if not host:
            raise HTTPException(404, 'Compute host not found')
        stored_hash = host['heartbeat_token_hash']
        if not stored_hash or not hmac.compare_digest(supplied_hash, stored_hash):
            raise HTTPException(401, 'Missing or invalid host bearer token')
        db.execute('''UPDATE compute_hosts SET status='ready',last_seen_at=?,updated_at=?
            WHERE id=?''', (checked_in_at, checked_in_at, host_id))
        updated = db.execute('''SELECT id,name,status,capacity_slots,active_guests,last_seen_at
            FROM compute_hosts WHERE id=?''', (host_id,)).fetchone()
    return dict(updated)


@app.post('/api/hosts/{host_id}/instances/{instance_id}/attach')
def attach_instance_to_host(host_id: str, instance_id: str):
    """Reserve one capacity slot and associate an Android guest with a ready host."""
    with connect() as db:
        db.execute('BEGIN IMMEDIATE')
        host = db.execute('SELECT * FROM compute_hosts WHERE id=?', (host_id,)).fetchone()
        if not host:
            raise HTTPException(404, 'Compute host not found')
        if host['status'] != 'ready':
            raise HTTPException(409, 'Only ready compute hosts can accept guests')
        instance = db.execute('SELECT id,host_id FROM android_instances WHERE id=?',
                              (instance_id,)).fetchone()
        if not instance:
            raise HTTPException(404, 'Android instance not found')
        if instance['host_id']:
            raise HTTPException(409, 'Android instance is already attached to a host')
        active = db.execute('SELECT COUNT(*) FROM android_instances WHERE host_id=?',
                            (host_id,)).fetchone()[0]
        if active >= host['capacity_slots']:
            raise HTTPException(409, 'Compute host has no available capacity')
        db.execute("UPDATE android_instances SET host_id=?,status='provisioning',updated_at=? WHERE id=?",
                   (host_id, now(), instance_id))
        db.execute('UPDATE compute_hosts SET active_guests=?,updated_at=? WHERE id=?',
                   (active + 1, now(), host_id))
        result = db.execute('SELECT id,name,host_id,status FROM android_instances WHERE id=?',
                            (instance_id,)).fetchone()
    return dict(result)


@app.post('/api/hosts/{host_id}/instances/{instance_id}/detach')
def detach_instance_from_host(host_id: str, instance_id: str):
    """Release a guest's host slot without deleting its instance record."""
    with connect() as db:
        db.execute('BEGIN IMMEDIATE')
        instance = db.execute('SELECT id,host_id FROM android_instances WHERE id=?',
                              (instance_id,)).fetchone()
        if not instance:
            raise HTTPException(404, 'Android instance not found')
        if instance['host_id'] != host_id:
            raise HTTPException(409, 'Android instance is not attached to this host')
        db.execute('UPDATE android_instances SET host_id=NULL,status="offline",updated_at=? WHERE id=?',
                   (now(), instance_id))
        active = db.execute('SELECT COUNT(*) FROM android_instances WHERE host_id=?',
                            (host_id,)).fetchone()[0]
        db.execute('UPDATE compute_hosts SET active_guests=?,updated_at=? WHERE id=?',
                   (active, now(), host_id))
        result = db.execute('SELECT id,name,host_id,status FROM android_instances WHERE id=?',
                            (instance_id,)).fetchone()
    return dict(result)


@app.get('/api/hosts/{host_id}/instances')
def list_host_instances(host_id: str):
    with connect() as db:
        if not db.execute('SELECT id FROM compute_hosts WHERE id=?', (host_id,)).fetchone():
            raise HTTPException(404, 'Compute host not found')
        rows = db.execute('''SELECT id,name,provider,region,status,host_id,last_seen_at,runtime_seen_at
            FROM android_instances WHERE host_id=? ORDER BY created_at,name''', (host_id,)).fetchall()
    return [dict(row) for row in rows]


@app.post('/api/assignments', status_code=status.HTTP_201_CREATED)
def assign_account(payload: AssignmentCreate):
    with connect() as db:
        account = db.execute('SELECT id,status FROM accounts WHERE id=?', (payload.account_id,)).fetchone()
        if not account:
            raise HTTPException(404, 'Account not found')
        if account['status'] != 'active':
            raise HTTPException(409, 'Only active accounts can be assigned')
        instance = db.execute('SELECT id,status FROM android_instances WHERE id=?',
                                (payload.instance_id,)).fetchone()
        if not instance:
            raise HTTPException(404, 'Android instance not found')
        if instance['status'] != 'online':
            raise HTTPException(409, 'Only online Android instances can receive new assignments')
        try:
            assignment_id = str(uuid4())
            db.execute('INSERT INTO assignments(id,account_id,instance_id,assigned_at) VALUES(?,?,?,?)',
                       (assignment_id, payload.account_id, payload.instance_id, now()))
        except IntegrityError as exc:
            raise HTTPException(409, 'Account or instance already has an active assignment') from exc
    return {'id': assignment_id, 'account_id': payload.account_id, 'instance_id': payload.instance_id, 'status': 'assigned'}

@app.get('/api/assignments')
def list_assignments():
    with connect() as db:
        rows = db.execute('''SELECT a.id,a.account_id,ac.label AS account_label,
          a.instance_id,i.name AS instance_name,a.assigned_at,a.released_at
          FROM assignments a JOIN accounts ac ON ac.id=a.account_id
          JOIN android_instances i ON i.id=a.instance_id
          WHERE a.released_at IS NULL ORDER BY a.assigned_at''').fetchall()
    return [dict(row) for row in rows]


@app.post('/api/assignments/{assignment_id}/release')
def release_assignment(assignment_id: str):
    """Release an active account-to-instance assignment while retaining its history."""
    released_at = now()
    with connect() as db:
        cursor = db.execute('''UPDATE assignments SET released_at=?
            WHERE id=? AND released_at IS NULL''', (released_at, assignment_id))
        if cursor.rowcount == 0:
            exists = db.execute('SELECT id FROM assignments WHERE id=?', (assignment_id,)).fetchone()
            if not exists:
                raise HTTPException(404, 'Assignment not found')
            raise HTTPException(409, 'Assignment has already been released')
        row = db.execute('''SELECT a.id,a.account_id,ac.label AS account_label,
            a.instance_id,i.name AS instance_name,a.assigned_at,a.released_at
            FROM assignments a JOIN accounts ac ON ac.id=a.account_id
            JOIN android_instances i ON i.id=a.instance_id WHERE a.id=?''',
            (assignment_id,)).fetchone()
    return dict(row)


@app.get('/api/assignments/history')
def assignment_history(limit: int = 100):
    if limit < 1 or limit > 500:
        raise HTTPException(422, 'limit must be between 1 and 500')
    with connect() as db:
        rows = db.execute('''SELECT a.id,a.account_id,ac.label AS account_label,
            a.instance_id,i.name AS instance_name,a.assigned_at,a.released_at
            FROM assignments a JOIN accounts ac ON ac.id=a.account_id
            JOIN android_instances i ON i.id=a.instance_id
            ORDER BY a.assigned_at DESC LIMIT ?''', (limit,)).fetchall()
    return [dict(row) for row in rows]

@app.post('/api/activity', status_code=status.HTTP_201_CREATED)
def create_activity(payload: ActivityCreate):
    with connect() as db:
        if not db.execute('SELECT id FROM accounts WHERE id=?', (payload.account_id,)).fetchone():
            raise HTTPException(404, 'Account not found')
        occurred_at = now()
        if payload.occurred_at:
            try:
                parsed_time = datetime.fromisoformat(payload.occurred_at.replace('Z', '+00:00'))
            except ValueError as exc:
                raise HTTPException(422, 'occurred_at must be a valid ISO 8601 timestamp') from exc
            if parsed_time.tzinfo is None or parsed_time.utcoffset() is None:
                raise HTTPException(422, 'occurred_at must include a timezone, such as Z or +00:00')
            occurred_at = parsed_time.isoformat()
        record = {
            'id': str(uuid4()),
            'account_id': payload.account_id,
            'activity_type': payload.activity_type,
            'amount': payload.amount,
            'details': payload.details.strip() if payload.details else None,
            'occurred_at': occurred_at,
            'created_at': now(),
        }
        db.execute('''INSERT INTO account_activity
            (id,account_id,activity_type,amount,details,occurred_at,created_at)
            VALUES(:id,:account_id,:activity_type,:amount,:details,:occurred_at,:created_at)''', record)
    return record

@app.get('/api/activity')
def list_activity(account_id: str | None = None, limit: int = 100):
    if limit < 1 or limit > 500:
        raise HTTPException(422, 'limit must be between 1 and 500')
    with connect() as db:
        if account_id:
            rows = db.execute('''SELECT x.*,a.label AS account_label FROM account_activity x
                JOIN accounts a ON a.id=x.account_id WHERE x.account_id=?
                ORDER BY x.occurred_at DESC LIMIT ?''', (account_id, limit)).fetchall()
        else:
            rows = db.execute('''SELECT x.*,a.label AS account_label FROM account_activity x
                JOIN accounts a ON a.id=x.account_id
                ORDER BY x.occurred_at DESC LIMIT ?''', (limit,)).fetchall()
    return [dict(row) for row in rows]


@app.get('/api/activity/summary')
def activity_summary(account_id: str | None = None, activity_type: str | None = None):
    """Return aggregate activity totals, optionally filtered by account and type."""
    allowed_types = {'stamina', 'rally', 'event_points', 'upgrade', 'note'}
    if activity_type is not None and activity_type not in allowed_types:
        raise HTTPException(422, 'Unsupported activity_type')
    filters = []
    params = []
    if account_id:
        filters.append('x.account_id=?')
        params.append(account_id)
    if activity_type:
        filters.append('x.activity_type=?')
        params.append(activity_type)
    where = ('WHERE ' + ' AND '.join(filters)) if filters else ''
    with connect() as db:
        rows = db.execute(f'''SELECT x.account_id, a.label AS account_label, x.activity_type,
            COUNT(*) AS entries,
            COALESCE(SUM(x.amount), 0) AS total_amount,
            MAX(x.occurred_at) AS last_occurred_at
            FROM account_activity x JOIN accounts a ON a.id=x.account_id {where}
            GROUP BY x.account_id, a.label, x.activity_type
            ORDER BY a.label, x.activity_type''', params).fetchall()
        totals = db.execute(f'''SELECT COUNT(*) AS entries,
            COALESCE(SUM(x.amount), 0) AS total_amount
            FROM account_activity x {where}''', params).fetchone()
    return {
        'entries': totals['entries'],
        'total_amount': totals['total_amount'],
        'by_account_and_type': [dict(row) for row in rows],
    }

# Keep the dashboard mount last so it cannot shadow API routes.
app.mount('/', StaticFiles(directory=Path(__file__).parent / 'static', html=True), name='dashboard')
,
    allow_credentials=False,
    allow_methods=['GET', 'POST', 'PATCH', 'PUT', 'OPTIONS'],
    allow_headers=['Authorization', 'Content-Type'],
    max_age=600,
)

@app.on_event('startup')
def startup():
    initialize_database()


@app.on_event('startup')
async def start_automation_scheduler():
    if os.getenv('MONKEY_BOT_AUTOMATION_SCHEDULER', '1').strip().lower() in {'0', 'false', 'off', 'no'}:
        return
    from .runtime_worker import scheduler_loop
    app.state.automation_scheduler_task = asyncio.create_task(scheduler_loop())


@app.on_event('shutdown')
async def stop_automation_scheduler():
    task = getattr(app.state, 'automation_scheduler_task', None)
    if task is not None:
        task.cancel()
        try:
            await task
        except asyncio.CancelledError:
            pass

def now():
    return datetime.now(timezone.utc).isoformat()

class AccountCreate(BaseModel):
    label: str = Field(min_length=1, max_length=80)
    game_server: str | None = Field(default=None, max_length=80)
    account_reference: str | None = Field(default=None, max_length=120)
    notes: str | None = Field(default=None, max_length=1000)

class InstanceCreate(BaseModel):
    name: str = Field(min_length=1, max_length=80)
    provider: str | None = Field(default=None, max_length=80)
    region: str | None = Field(default=None, max_length=80)

class HostCreate(BaseModel):
    name: str = Field(min_length=1, max_length=100)
    platform: str | None = Field(default=None, max_length=60)
    architecture: str | None = Field(default=None, max_length=60)
    provider: str | None = Field(default=None, max_length=80)
    region: str | None = Field(default=None, max_length=80)
    capacity_slots: int = Field(default=0, ge=0, le=1000000)


class HostStatusUpdate(BaseModel):
    status: Literal['planned', 'ready', 'offline', 'error']
    capacity_slots: int | None = Field(default=None, ge=0, le=1000000)
    active_guests: int | None = Field(default=None, ge=0, le=1000000)


class AssignmentCreate(BaseModel):
    account_id: str
    instance_id: str

class ActivityCreate(BaseModel):
    account_id: str
    activity_type: Literal['stamina', 'rally', 'event_points', 'upgrade', 'note']
    amount: float | None = Field(default=None, ge=0, le=1_000_000_000_000)
    details: str | None = Field(default=None, max_length=1000)
    occurred_at: str | None = Field(default=None, max_length=40)

@app.get('/health')
def health():
    return {'status': 'ok', 'service': 'monkey-bot-api', 'version': '0.6.0'}

@app.post('/api/accounts', status_code=status.HTTP_201_CREATED)
def create_account(payload: AccountCreate):
    record = {'id': str(uuid4()), 'label': payload.label.strip(), 'game_server': payload.game_server,
              'account_reference': payload.account_reference, 'status': 'active', 'notes': payload.notes,
              'created_at': now(), 'updated_at': now()}
    if not record['label']:
        raise HTTPException(422, 'label must not be blank')
    with connect() as db:
        db.execute('''INSERT INTO accounts(id,label,game_server,account_reference,status,notes,created_at,updated_at)
                      VALUES(:id,:label,:game_server,:account_reference,:status,:notes,:created_at,:updated_at)''', record)
    return record

@app.get('/api/accounts')
def list_accounts():
    with connect() as db:
        return [dict(row) for row in db.execute('SELECT * FROM accounts ORDER BY created_at,label')]


class AccountStatusUpdate(BaseModel):
    status: Literal['active', 'paused', 'archived']


@app.patch('/api/accounts/{account_id}/status')
def update_account_status(account_id: str, payload: AccountStatusUpdate):
    """Change account lifecycle status without deleting its activity history."""
    with connect() as db:
        account = db.execute('SELECT id,status FROM accounts WHERE id=?', (account_id,)).fetchone()
        if not account:
            raise HTTPException(404, 'Account not found')
        db.execute('UPDATE accounts SET status=?,updated_at=? WHERE id=?',
                   (payload.status, now(), account_id))
        updated = db.execute('SELECT * FROM accounts WHERE id=?', (account_id,)).fetchone()
    return dict(updated)

@app.post('/api/instances', status_code=status.HTTP_201_CREATED)
def create_instance(payload: InstanceCreate):
    record = {'id': str(uuid4()), 'name': payload.name.strip(), 'provider': payload.provider,
              'region': payload.region, 'status': 'planned', 'endpoint': None,
              'created_at': now(), 'updated_at': now()}
    if not record['name']:
        raise HTTPException(422, 'name must not be blank')
    with connect() as db:
        db.execute('''INSERT INTO android_instances(id,name,provider,region,status,endpoint,created_at,updated_at)
                      VALUES(:id,:name,:provider,:region,:status,:endpoint,:created_at,:updated_at)''', record)
    return record

@app.get('/api/instances')
def list_instances():
    with connect() as db:
        rows = db.execute('''SELECT id,name,provider,region,status,endpoint,host_id,created_at,
            updated_at,last_seen_at FROM android_instances ORDER BY created_at,name''')
        return [dict(row) for row in rows]

class InstanceStatusUpdate(BaseModel):
    status: Literal['planned', 'provisioning', 'online', 'offline', 'error']


@app.patch('/api/instances/{instance_id}/status')
def update_instance_status(instance_id: str, payload: InstanceStatusUpdate):
    """Update the recorded lifecycle state of an Android instance."""
    with connect() as db:
        instance = db.execute('SELECT id FROM android_instances WHERE id=?', (instance_id,)).fetchone()
        if not instance:
            raise HTTPException(404, 'Android instance not found')
        db.execute('UPDATE android_instances SET status=?,updated_at=? WHERE id=?',
                   (payload.status, now(), instance_id))
        updated = db.execute('SELECT * FROM android_instances WHERE id=?', (instance_id,)).fetchone()
    return dict(updated)

@app.post('/api/instances/{instance_id}/heartbeat-token')
def issue_instance_heartbeat_token(instance_id: str):
    """Issue or rotate a one-time per-instance heartbeat credential."""
    token = secrets.token_urlsafe(32)
    token_hash = hashlib.sha256(token.encode('utf-8')).hexdigest()
    with connect() as db:
        cursor = db.execute('''UPDATE android_instances SET heartbeat_token_hash=?,updated_at=?
            WHERE id=?''', (token_hash, now(), instance_id))
        if cursor.rowcount == 0:
            raise HTTPException(404, 'Android instance not found')
    return {'instance_id': instance_id, 'heartbeat_token': token}


@app.post('/api/instances/{instance_id}/heartbeat')
def instance_heartbeat(instance_id: str, request: Request):
    """Record a check-in using this instance's dedicated credential."""
    supplied = request.headers.get('authorization', '')
    if not supplied.startswith('Bearer '):
        raise HTTPException(401, 'Missing or invalid instance bearer token')
    token_hash = hashlib.sha256(supplied[7:].encode('utf-8')).hexdigest()
    checked_in_at = now()
    with connect() as db:
        instance = db.execute('SELECT * FROM android_instances WHERE id=?',
                              (instance_id,)).fetchone()
        if not instance:
            raise HTTPException(404, 'Android instance not found')
        stored_hash = instance['heartbeat_token_hash']
        if not stored_hash or not hmac.compare_digest(token_hash, stored_hash):
            raise HTTPException(401, 'Missing or invalid instance bearer token')
        db.execute('''UPDATE android_instances SET status='online',last_seen_at=?,updated_at=?
            WHERE id=?''', (checked_in_at, checked_in_at, instance_id))
        updated = db.execute('''SELECT id,name,provider,region,status,endpoint,host_id,created_at,
            updated_at,last_seen_at FROM android_instances WHERE id=?''',
            (instance_id,)).fetchone()
    return dict(updated)


@app.post('/api/instances/{instance_id}/runtime-heartbeat')
def instance_runtime_heartbeat(instance_id: str, request: Request):
    """Record a distinct check-in from a component running inside Android."""
    supplied = request.headers.get('authorization', '')
    if not supplied.startswith('Bearer '):
        raise HTTPException(401, 'Missing or invalid instance bearer token')
    token_hash = hashlib.sha256(supplied[7:].encode('utf-8')).hexdigest()
    checked_in_at = now()
    with connect() as db:
        instance = db.execute('SELECT heartbeat_token_hash FROM android_instances WHERE id=?',
                              (instance_id,)).fetchone()
        if not instance:
            raise HTTPException(404, 'Android instance not found')
        stored_hash = instance['heartbeat_token_hash']
        if not stored_hash or not hmac.compare_digest(token_hash, stored_hash):
            raise HTTPException(401, 'Missing or invalid instance bearer token')
        db.execute('UPDATE android_instances SET runtime_seen_at=?,updated_at=? WHERE id=?',
                   (checked_in_at, checked_in_at, instance_id))
        updated = db.execute('SELECT id,name,runtime_seen_at FROM android_instances WHERE id=?',
                             (instance_id,)).fetchone()
    return dict(updated)


@app.post('/api/instances/health/reconcile')
def reconcile_instance_health(stale_after_seconds: int = 300):
    """Mark heartbeat-managed online instances offline after a configurable silence."""
    try:
        return reconcile_stale_instances(stale_after_seconds)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc


@app.get('/api/instances/health')
def instance_health(stale_after_seconds: int = 300):
    """Explain each instance's heartbeat state without exposing credential material."""
    if stale_after_seconds < 30 or stale_after_seconds > 86400:
        raise HTTPException(422, 'stale_after_seconds must be between 30 and 86400')
    current = datetime.now(timezone.utc)
    with connect() as db:
        rows = db.execute('''SELECT id,name,provider,region,status,last_seen_at,runtime_seen_at,
            CASE WHEN heartbeat_token_hash IS NULL OR heartbeat_token_hash='' THEN 0 ELSE 1 END
            AS heartbeat_configured
            FROM android_instances ORDER BY created_at,name''').fetchall()
    instances = []
    for row in rows:
        item = dict(row)
        item['heartbeat_configured'] = bool(item['heartbeat_configured'])
        item['runtime_age_seconds'] = None
        item['runtime_health'] = 'unverified'
        if item.get('runtime_seen_at'):
            try:
                runtime_seen = datetime.fromisoformat(item['runtime_seen_at'].replace('Z', '+00:00'))
                if runtime_seen.tzinfo is None or runtime_seen.utcoffset() is None:
                    raise ValueError('timestamp has no timezone')
                item['runtime_age_seconds'] = max(0, int((current - runtime_seen.astimezone(timezone.utc)).total_seconds()))
                item['runtime_health'] = 'verified' if item['runtime_age_seconds'] <= stale_after_seconds else 'overdue'
            except ValueError:
                item['runtime_health'] = 'invalid_timestamp'
        item['age_seconds'] = None
        if not item['heartbeat_configured']:
            item['health'] = 'not_configured'
            item['diagnosis'] = 'No heartbeat credential has been generated for this instance.'
        elif not item['last_seen_at']:
            item['health'] = 'waiting_first_checkin'
            item['diagnosis'] = 'Credential exists, but this instance has never checked in.'
        else:
            try:
                seen = datetime.fromisoformat(item['last_seen_at'].replace('Z', '+00:00'))
                if seen.tzinfo is None or seen.utcoffset() is None:
                    raise ValueError('timestamp has no timezone')
                age = max(0, int((current - seen.astimezone(timezone.utc)).total_seconds()))
            except ValueError:
                item['health'] = 'invalid_timestamp'
                item['diagnosis'] = 'Stored check-in timestamp is invalid; inspect the instance record.'
            else:
                item['age_seconds'] = age
                if age <= stale_after_seconds and item['status'] == 'online':
                    item['health'] = 'healthy'
                    item['diagnosis'] = 'Host heartbeat is recent. Android runtime remains unverified until its own component checks in.'
                elif age > stale_after_seconds:
                    item['health'] = 'overdue'
                    item['diagnosis'] = 'Host agent check-in is overdue; verify the agent, network, and endpoint.'
                else:
                    item['health'] = 'offline'
                    item['diagnosis'] = 'Last check-in is recent, but the instance is marked offline.'
        instances.append(item)
    counts = {}
    for item in instances:
        counts[item['health']] = counts.get(item['health'], 0) + 1
    return {'stale_after_seconds': stale_after_seconds, 'total': len(instances),
            'counts': counts, 'instances': instances}


@app.post('/api/hosts', status_code=status.HTTP_201_CREATED)
def create_host(payload: HostCreate):
    """Register a compute host separately from the Android guests it may run."""
    name = payload.name.strip()
    if not name:
        raise HTTPException(422, 'name must not be blank')
    record = {
        'id': str(uuid4()), 'name': name, 'platform': payload.platform,
        'architecture': payload.architecture, 'provider': payload.provider,
        'region': payload.region, 'status': 'planned',
        'capacity_slots': payload.capacity_slots, 'active_guests': 0,
        'created_at': now(), 'updated_at': now(), 'last_seen_at': None,
    }
    with connect() as db:
        db.execute('''INSERT INTO compute_hosts
            (id,name,platform,architecture,provider,region,status,capacity_slots,
             active_guests,created_at,updated_at,last_seen_at)
            VALUES(:id,:name,:platform,:architecture,:provider,:region,:status,
             :capacity_slots,:active_guests,:created_at,:updated_at,:last_seen_at)''', record)
    return record


@app.get('/api/hosts')
def list_hosts():
    with connect() as db:
        rows = db.execute('''SELECT id,name,platform,architecture,provider,region,status,
            capacity_slots,active_guests,created_at,updated_at,last_seen_at
            FROM compute_hosts ORDER BY created_at,name''').fetchall()
    return [dict(row) for row in rows]


@app.patch('/api/hosts/{host_id}/status')
def update_host_status(host_id: str, payload: HostStatusUpdate):
    with connect() as db:
        host = db.execute('SELECT id,capacity_slots,active_guests FROM compute_hosts WHERE id=?',
                          (host_id,)).fetchone()
        if not host:
            raise HTTPException(404, 'Compute host not found')
        capacity = payload.capacity_slots if payload.capacity_slots is not None else host['capacity_slots']
        active = payload.active_guests if payload.active_guests is not None else host['active_guests']
        if active > capacity:
            raise HTTPException(422, 'active_guests cannot exceed capacity_slots')
        db.execute('''UPDATE compute_hosts SET status=?,capacity_slots=?,active_guests=?,updated_at=?
            WHERE id=?''', (payload.status, capacity, active, now(), host_id))
        updated = db.execute('''SELECT id,name,platform,architecture,provider,region,status,
            capacity_slots,active_guests,created_at,updated_at,last_seen_at
            FROM compute_hosts WHERE id=?''', (host_id,)).fetchone()
    return dict(updated)


@app.post('/api/hosts/{host_id}/heartbeat-token')
def issue_host_heartbeat_token(host_id: str):
    """Issue or rotate a host-specific credential; only its hash is persisted."""
    token = secrets.token_urlsafe(32)
    token_hash = hashlib.sha256(token.encode('utf-8')).hexdigest()
    with connect() as db:
        cursor = db.execute('UPDATE compute_hosts SET heartbeat_token_hash=?,updated_at=? WHERE id=?',
                            (token_hash, now(), host_id))
        if cursor.rowcount == 0:
            raise HTTPException(404, 'Compute host not found')
    return {'host_id': host_id, 'heartbeat_token': token}


@app.post('/api/hosts/{host_id}/heartbeat')
def host_heartbeat(host_id: str, request: Request):
    """Accept a host-agent heartbeat using its dedicated credential."""
    supplied = request.headers.get('authorization', '')
    if not supplied.startswith('Bearer '):
        raise HTTPException(401, 'Missing or invalid host bearer token')
    supplied_hash = hashlib.sha256(supplied[7:].encode('utf-8')).hexdigest()
    checked_in_at = now()
    with connect() as db:
        host = db.execute('SELECT heartbeat_token_hash FROM compute_hosts WHERE id=?',
                          (host_id,)).fetchone()
        if not host:
            raise HTTPException(404, 'Compute host not found')
        stored_hash = host['heartbeat_token_hash']
        if not stored_hash or not hmac.compare_digest(supplied_hash, stored_hash):
            raise HTTPException(401, 'Missing or invalid host bearer token')
        db.execute('''UPDATE compute_hosts SET status='ready',last_seen_at=?,updated_at=?
            WHERE id=?''', (checked_in_at, checked_in_at, host_id))
        updated = db.execute('''SELECT id,name,status,capacity_slots,active_guests,last_seen_at
            FROM compute_hosts WHERE id=?''', (host_id,)).fetchone()
    return dict(updated)


@app.post('/api/hosts/{host_id}/instances/{instance_id}/attach')
def attach_instance_to_host(host_id: str, instance_id: str):
    """Reserve one capacity slot and associate an Android guest with a ready host."""
    with connect() as db:
        db.execute('BEGIN IMMEDIATE')
        host = db.execute('SELECT * FROM compute_hosts WHERE id=?', (host_id,)).fetchone()
        if not host:
            raise HTTPException(404, 'Compute host not found')
        if host['status'] != 'ready':
            raise HTTPException(409, 'Only ready compute hosts can accept guests')
        instance = db.execute('SELECT id,host_id FROM android_instances WHERE id=?',
                              (instance_id,)).fetchone()
        if not instance:
            raise HTTPException(404, 'Android instance not found')
        if instance['host_id']:
            raise HTTPException(409, 'Android instance is already attached to a host')
        active = db.execute('SELECT COUNT(*) FROM android_instances WHERE host_id=?',
                            (host_id,)).fetchone()[0]
        if active >= host['capacity_slots']:
            raise HTTPException(409, 'Compute host has no available capacity')
        db.execute("UPDATE android_instances SET host_id=?,status='provisioning',updated_at=? WHERE id=?",
                   (host_id, now(), instance_id))
        db.execute('UPDATE compute_hosts SET active_guests=?,updated_at=? WHERE id=?',
                   (active + 1, now(), host_id))
        result = db.execute('SELECT id,name,host_id,status FROM android_instances WHERE id=?',
                            (instance_id,)).fetchone()
    return dict(result)


@app.post('/api/hosts/{host_id}/instances/{instance_id}/detach')
def detach_instance_from_host(host_id: str, instance_id: str):
    """Release a guest's host slot without deleting its instance record."""
    with connect() as db:
        db.execute('BEGIN IMMEDIATE')
        instance = db.execute('SELECT id,host_id FROM android_instances WHERE id=?',
                              (instance_id,)).fetchone()
        if not instance:
            raise HTTPException(404, 'Android instance not found')
        if instance['host_id'] != host_id:
            raise HTTPException(409, 'Android instance is not attached to this host')
        db.execute('UPDATE android_instances SET host_id=NULL,status="offline",updated_at=? WHERE id=?',
                   (now(), instance_id))
        active = db.execute('SELECT COUNT(*) FROM android_instances WHERE host_id=?',
                            (host_id,)).fetchone()[0]
        db.execute('UPDATE compute_hosts SET active_guests=?,updated_at=? WHERE id=?',
                   (active, now(), host_id))
        result = db.execute('SELECT id,name,host_id,status FROM android_instances WHERE id=?',
                            (instance_id,)).fetchone()
    return dict(result)


@app.get('/api/hosts/{host_id}/instances')
def list_host_instances(host_id: str):
    with connect() as db:
        if not db.execute('SELECT id FROM compute_hosts WHERE id=?', (host_id,)).fetchone():
            raise HTTPException(404, 'Compute host not found')
        rows = db.execute('''SELECT id,name,provider,region,status,host_id,last_seen_at,runtime_seen_at
            FROM android_instances WHERE host_id=? ORDER BY created_at,name''', (host_id,)).fetchall()
    return [dict(row) for row in rows]


@app.post('/api/assignments', status_code=status.HTTP_201_CREATED)
def assign_account(payload: AssignmentCreate):
    with connect() as db:
        account = db.execute('SELECT id,status FROM accounts WHERE id=?', (payload.account_id,)).fetchone()
        if not account:
            raise HTTPException(404, 'Account not found')
        if account['status'] != 'active':
            raise HTTPException(409, 'Only active accounts can be assigned')
        instance = db.execute('SELECT id,status FROM android_instances WHERE id=?',
                                (payload.instance_id,)).fetchone()
        if not instance:
            raise HTTPException(404, 'Android instance not found')
        if instance['status'] != 'online':
            raise HTTPException(409, 'Only online Android instances can receive new assignments')
        try:
            assignment_id = str(uuid4())
            db.execute('INSERT INTO assignments(id,account_id,instance_id,assigned_at) VALUES(?,?,?,?)',
                       (assignment_id, payload.account_id, payload.instance_id, now()))
        except IntegrityError as exc:
            raise HTTPException(409, 'Account or instance already has an active assignment') from exc
    return {'id': assignment_id, 'account_id': payload.account_id, 'instance_id': payload.instance_id, 'status': 'assigned'}

@app.get('/api/assignments')
def list_assignments():
    with connect() as db:
        rows = db.execute('''SELECT a.id,a.account_id,ac.label AS account_label,
          a.instance_id,i.name AS instance_name,a.assigned_at,a.released_at
          FROM assignments a JOIN accounts ac ON ac.id=a.account_id
          JOIN android_instances i ON i.id=a.instance_id
          WHERE a.released_at IS NULL ORDER BY a.assigned_at''').fetchall()
    return [dict(row) for row in rows]


@app.post('/api/assignments/{assignment_id}/release')
def release_assignment(assignment_id: str):
    """Release an active account-to-instance assignment while retaining its history."""
    released_at = now()
    with connect() as db:
        cursor = db.execute('''UPDATE assignments SET released_at=?
            WHERE id=? AND released_at IS NULL''', (released_at, assignment_id))
        if cursor.rowcount == 0:
            exists = db.execute('SELECT id FROM assignments WHERE id=?', (assignment_id,)).fetchone()
            if not exists:
                raise HTTPException(404, 'Assignment not found')
            raise HTTPException(409, 'Assignment has already been released')
        row = db.execute('''SELECT a.id,a.account_id,ac.label AS account_label,
            a.instance_id,i.name AS instance_name,a.assigned_at,a.released_at
            FROM assignments a JOIN accounts ac ON ac.id=a.account_id
            JOIN android_instances i ON i.id=a.instance_id WHERE a.id=?''',
            (assignment_id,)).fetchone()
    return dict(row)


@app.get('/api/assignments/history')
def assignment_history(limit: int = 100):
    if limit < 1 or limit > 500:
        raise HTTPException(422, 'limit must be between 1 and 500')
    with connect() as db:
        rows = db.execute('''SELECT a.id,a.account_id,ac.label AS account_label,
            a.instance_id,i.name AS instance_name,a.assigned_at,a.released_at
            FROM assignments a JOIN accounts ac ON ac.id=a.account_id
            JOIN android_instances i ON i.id=a.instance_id
            ORDER BY a.assigned_at DESC LIMIT ?''', (limit,)).fetchall()
    return [dict(row) for row in rows]

@app.post('/api/activity', status_code=status.HTTP_201_CREATED)
def create_activity(payload: ActivityCreate):
    with connect() as db:
        if not db.execute('SELECT id FROM accounts WHERE id=?', (payload.account_id,)).fetchone():
            raise HTTPException(404, 'Account not found')
        occurred_at = now()
        if payload.occurred_at:
            try:
                parsed_time = datetime.fromisoformat(payload.occurred_at.replace('Z', '+00:00'))
            except ValueError as exc:
                raise HTTPException(422, 'occurred_at must be a valid ISO 8601 timestamp') from exc
            if parsed_time.tzinfo is None or parsed_time.utcoffset() is None:
                raise HTTPException(422, 'occurred_at must include a timezone, such as Z or +00:00')
            occurred_at = parsed_time.isoformat()
        record = {
            'id': str(uuid4()),
            'account_id': payload.account_id,
            'activity_type': payload.activity_type,
            'amount': payload.amount,
            'details': payload.details.strip() if payload.details else None,
            'occurred_at': occurred_at,
            'created_at': now(),
        }
        db.execute('''INSERT INTO account_activity
            (id,account_id,activity_type,amount,details,occurred_at,created_at)
            VALUES(:id,:account_id,:activity_type,:amount,:details,:occurred_at,:created_at)''', record)
    return record

@app.get('/api/activity')
def list_activity(account_id: str | None = None, limit: int = 100):
    if limit < 1 or limit > 500:
        raise HTTPException(422, 'limit must be between 1 and 500')
    with connect() as db:
        if account_id:
            rows = db.execute('''SELECT x.*,a.label AS account_label FROM account_activity x
                JOIN accounts a ON a.id=x.account_id WHERE x.account_id=?
                ORDER BY x.occurred_at DESC LIMIT ?''', (account_id, limit)).fetchall()
        else:
            rows = db.execute('''SELECT x.*,a.label AS account_label FROM account_activity x
                JOIN accounts a ON a.id=x.account_id
                ORDER BY x.occurred_at DESC LIMIT ?''', (limit,)).fetchall()
    return [dict(row) for row in rows]


@app.get('/api/activity/summary')
def activity_summary(account_id: str | None = None, activity_type: str | None = None):
    """Return aggregate activity totals, optionally filtered by account and type."""
    allowed_types = {'stamina', 'rally', 'event_points', 'upgrade', 'note'}
    if activity_type is not None and activity_type not in allowed_types:
        raise HTTPException(422, 'Unsupported activity_type')
    filters = []
    params = []
    if account_id:
        filters.append('x.account_id=?')
        params.append(account_id)
    if activity_type:
        filters.append('x.activity_type=?')
        params.append(activity_type)
    where = ('WHERE ' + ' AND '.join(filters)) if filters else ''
    with connect() as db:
        rows = db.execute(f'''SELECT x.account_id, a.label AS account_label, x.activity_type,
            COUNT(*) AS entries,
            COALESCE(SUM(x.amount), 0) AS total_amount,
            MAX(x.occurred_at) AS last_occurred_at
            FROM account_activity x JOIN accounts a ON a.id=x.account_id {where}
            GROUP BY x.account_id, a.label, x.activity_type
            ORDER BY a.label, x.activity_type''', params).fetchall()
        totals = db.execute(f'''SELECT COUNT(*) AS entries,
            COALESCE(SUM(x.amount), 0) AS total_amount
            FROM account_activity x {where}''', params).fetchone()
    return {
        'entries': totals['entries'],
        'total_amount': totals['total_amount'],
        'by_account_and_type': [dict(row) for row in rows],
    }

# Keep the dashboard mount last so it cannot shadow API routes.
app.mount('/', StaticFiles(directory=Path(__file__).parent / 'static', html=True), name='dashboard')
,
    allow_credentials=False,
    allow_methods=['GET', 'POST', 'PATCH', 'PUT', 'OPTIONS'],
    allow_headers=['Authorization', 'Content-Type'],
    max_age=600,
)

@app.on_event('startup')
def startup():
    initialize_database()


@app.on_event('startup')
async def start_automation_scheduler():
    if os.getenv('MONKEY_BOT_AUTOMATION_SCHEDULER', '1').strip().lower() in {'0', 'false', 'off', 'no'}:
        return
    from .runtime_worker import scheduler_loop
    app.state.automation_scheduler_task = asyncio.create_task(scheduler_loop())


@app.on_event('shutdown')
async def stop_automation_scheduler():
    task = getattr(app.state, 'automation_scheduler_task', None)
    if task is not None:
        task.cancel()
        try:
            await task
        except asyncio.CancelledError:
            pass

def now():
    return datetime.now(timezone.utc).isoformat()

class AccountCreate(BaseModel):
    label: str = Field(min_length=1, max_length=80)
    game_server: str | None = Field(default=None, max_length=80)
    account_reference: str | None = Field(default=None, max_length=120)
    notes: str | None = Field(default=None, max_length=1000)

class InstanceCreate(BaseModel):
    name: str = Field(min_length=1, max_length=80)
    provider: str | None = Field(default=None, max_length=80)
    region: str | None = Field(default=None, max_length=80)

class HostCreate(BaseModel):
    name: str = Field(min_length=1, max_length=100)
    platform: str | None = Field(default=None, max_length=60)
    architecture: str | None = Field(default=None, max_length=60)
    provider: str | None = Field(default=None, max_length=80)
    region: str | None = Field(default=None, max_length=80)
    capacity_slots: int = Field(default=0, ge=0, le=1000000)


class HostStatusUpdate(BaseModel):
    status: Literal['planned', 'ready', 'offline', 'error']
    capacity_slots: int | None = Field(default=None, ge=0, le=1000000)
    active_guests: int | None = Field(default=None, ge=0, le=1000000)


class AssignmentCreate(BaseModel):
    account_id: str
    instance_id: str

class ActivityCreate(BaseModel):
    account_id: str
    activity_type: Literal['stamina', 'rally', 'event_points', 'upgrade', 'note']
    amount: float | None = Field(default=None, ge=0, le=1_000_000_000_000)
    details: str | None = Field(default=None, max_length=1000)
    occurred_at: str | None = Field(default=None, max_length=40)

@app.get('/health')
def health():
    return {'status': 'ok', 'service': 'monkey-bot-api', 'version': '0.6.0'}

@app.post('/api/accounts', status_code=status.HTTP_201_CREATED)
def create_account(payload: AccountCreate):
    record = {'id': str(uuid4()), 'label': payload.label.strip(), 'game_server': payload.game_server,
              'account_reference': payload.account_reference, 'status': 'active', 'notes': payload.notes,
              'created_at': now(), 'updated_at': now()}
    if not record['label']:
        raise HTTPException(422, 'label must not be blank')
    with connect() as db:
        db.execute('''INSERT INTO accounts(id,label,game_server,account_reference,status,notes,created_at,updated_at)
                      VALUES(:id,:label,:game_server,:account_reference,:status,:notes,:created_at,:updated_at)''', record)
    return record

@app.get('/api/accounts')
def list_accounts():
    with connect() as db:
        return [dict(row) for row in db.execute('SELECT * FROM accounts ORDER BY created_at,label')]


class AccountStatusUpdate(BaseModel):
    status: Literal['active', 'paused', 'archived']


@app.patch('/api/accounts/{account_id}/status')
def update_account_status(account_id: str, payload: AccountStatusUpdate):
    """Change account lifecycle status without deleting its activity history."""
    with connect() as db:
        account = db.execute('SELECT id,status FROM accounts WHERE id=?', (account_id,)).fetchone()
        if not account:
            raise HTTPException(404, 'Account not found')
        db.execute('UPDATE accounts SET status=?,updated_at=? WHERE id=?',
                   (payload.status, now(), account_id))
        updated = db.execute('SELECT * FROM accounts WHERE id=?', (account_id,)).fetchone()
    return dict(updated)

@app.post('/api/instances', status_code=status.HTTP_201_CREATED)
def create_instance(payload: InstanceCreate):
    record = {'id': str(uuid4()), 'name': payload.name.strip(), 'provider': payload.provider,
              'region': payload.region, 'status': 'planned', 'endpoint': None,
              'created_at': now(), 'updated_at': now()}
    if not record['name']:
        raise HTTPException(422, 'name must not be blank')
    with connect() as db:
        db.execute('''INSERT INTO android_instances(id,name,provider,region,status,endpoint,created_at,updated_at)
                      VALUES(:id,:name,:provider,:region,:status,:endpoint,:created_at,:updated_at)''', record)
    return record

@app.get('/api/instances')
def list_instances():
    with connect() as db:
        rows = db.execute('''SELECT id,name,provider,region,status,endpoint,host_id,created_at,
            updated_at,last_seen_at FROM android_instances ORDER BY created_at,name''')
        return [dict(row) for row in rows]

class InstanceStatusUpdate(BaseModel):
    status: Literal['planned', 'provisioning', 'online', 'offline', 'error']


@app.patch('/api/instances/{instance_id}/status')
def update_instance_status(instance_id: str, payload: InstanceStatusUpdate):
    """Update the recorded lifecycle state of an Android instance."""
    with connect() as db:
        instance = db.execute('SELECT id FROM android_instances WHERE id=?', (instance_id,)).fetchone()
        if not instance:
            raise HTTPException(404, 'Android instance not found')
        db.execute('UPDATE android_instances SET status=?,updated_at=? WHERE id=?',
                   (payload.status, now(), instance_id))
        updated = db.execute('SELECT * FROM android_instances WHERE id=?', (instance_id,)).fetchone()
    return dict(updated)

@app.post('/api/instances/{instance_id}/heartbeat-token')
def issue_instance_heartbeat_token(instance_id: str):
    """Issue or rotate a one-time per-instance heartbeat credential."""
    token = secrets.token_urlsafe(32)
    token_hash = hashlib.sha256(token.encode('utf-8')).hexdigest()
    with connect() as db:
        cursor = db.execute('''UPDATE android_instances SET heartbeat_token_hash=?,updated_at=?
            WHERE id=?''', (token_hash, now(), instance_id))
        if cursor.rowcount == 0:
            raise HTTPException(404, 'Android instance not found')
    return {'instance_id': instance_id, 'heartbeat_token': token}


@app.post('/api/instances/{instance_id}/heartbeat')
def instance_heartbeat(instance_id: str, request: Request):
    """Record a check-in using this instance's dedicated credential."""
    supplied = request.headers.get('authorization', '')
    if not supplied.startswith('Bearer '):
        raise HTTPException(401, 'Missing or invalid instance bearer token')
    token_hash = hashlib.sha256(supplied[7:].encode('utf-8')).hexdigest()
    checked_in_at = now()
    with connect() as db:
        instance = db.execute('SELECT * FROM android_instances WHERE id=?',
                              (instance_id,)).fetchone()
        if not instance:
            raise HTTPException(404, 'Android instance not found')
        stored_hash = instance['heartbeat_token_hash']
        if not stored_hash or not hmac.compare_digest(token_hash, stored_hash):
            raise HTTPException(401, 'Missing or invalid instance bearer token')
        db.execute('''UPDATE android_instances SET status='online',last_seen_at=?,updated_at=?
            WHERE id=?''', (checked_in_at, checked_in_at, instance_id))
        updated = db.execute('''SELECT id,name,provider,region,status,endpoint,host_id,created_at,
            updated_at,last_seen_at FROM android_instances WHERE id=?''',
            (instance_id,)).fetchone()
    return dict(updated)


@app.post('/api/instances/{instance_id}/runtime-heartbeat')
def instance_runtime_heartbeat(instance_id: str, request: Request):
    """Record a distinct check-in from a component running inside Android."""
    supplied = request.headers.get('authorization', '')
    if not supplied.startswith('Bearer '):
        raise HTTPException(401, 'Missing or invalid instance bearer token')
    token_hash = hashlib.sha256(supplied[7:].encode('utf-8')).hexdigest()
    checked_in_at = now()
    with connect() as db:
        instance = db.execute('SELECT heartbeat_token_hash FROM android_instances WHERE id=?',
                              (instance_id,)).fetchone()
        if not instance:
            raise HTTPException(404, 'Android instance not found')
        stored_hash = instance['heartbeat_token_hash']
        if not stored_hash or not hmac.compare_digest(token_hash, stored_hash):
            raise HTTPException(401, 'Missing or invalid instance bearer token')
        db.execute('UPDATE android_instances SET runtime_seen_at=?,updated_at=? WHERE id=?',
                   (checked_in_at, checked_in_at, instance_id))
        updated = db.execute('SELECT id,name,runtime_seen_at FROM android_instances WHERE id=?',
                             (instance_id,)).fetchone()
    return dict(updated)


@app.post('/api/instances/health/reconcile')
def reconcile_instance_health(stale_after_seconds: int = 300):
    """Mark heartbeat-managed online instances offline after a configurable silence."""
    try:
        return reconcile_stale_instances(stale_after_seconds)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc


@app.get('/api/instances/health')
def instance_health(stale_after_seconds: int = 300):
    """Explain each instance's heartbeat state without exposing credential material."""
    if stale_after_seconds < 30 or stale_after_seconds > 86400:
        raise HTTPException(422, 'stale_after_seconds must be between 30 and 86400')
    current = datetime.now(timezone.utc)
    with connect() as db:
        rows = db.execute('''SELECT id,name,provider,region,status,last_seen_at,runtime_seen_at,
            CASE WHEN heartbeat_token_hash IS NULL OR heartbeat_token_hash='' THEN 0 ELSE 1 END
            AS heartbeat_configured
            FROM android_instances ORDER BY created_at,name''').fetchall()
    instances = []
    for row in rows:
        item = dict(row)
        item['heartbeat_configured'] = bool(item['heartbeat_configured'])
        item['runtime_age_seconds'] = None
        item['runtime_health'] = 'unverified'
        if item.get('runtime_seen_at'):
            try:
                runtime_seen = datetime.fromisoformat(item['runtime_seen_at'].replace('Z', '+00:00'))
                if runtime_seen.tzinfo is None or runtime_seen.utcoffset() is None:
                    raise ValueError('timestamp has no timezone')
                item['runtime_age_seconds'] = max(0, int((current - runtime_seen.astimezone(timezone.utc)).total_seconds()))
                item['runtime_health'] = 'verified' if item['runtime_age_seconds'] <= stale_after_seconds else 'overdue'
            except ValueError:
                item['runtime_health'] = 'invalid_timestamp'
        item['age_seconds'] = None
        if not item['heartbeat_configured']:
            item['health'] = 'not_configured'
            item['diagnosis'] = 'No heartbeat credential has been generated for this instance.'
        elif not item['last_seen_at']:
            item['health'] = 'waiting_first_checkin'
            item['diagnosis'] = 'Credential exists, but this instance has never checked in.'
        else:
            try:
                seen = datetime.fromisoformat(item['last_seen_at'].replace('Z', '+00:00'))
                if seen.tzinfo is None or seen.utcoffset() is None:
                    raise ValueError('timestamp has no timezone')
                age = max(0, int((current - seen.astimezone(timezone.utc)).total_seconds()))
            except ValueError:
                item['health'] = 'invalid_timestamp'
                item['diagnosis'] = 'Stored check-in timestamp is invalid; inspect the instance record.'
            else:
                item['age_seconds'] = age
                if age <= stale_after_seconds and item['status'] == 'online':
                    item['health'] = 'healthy'
                    item['diagnosis'] = 'Host heartbeat is recent. Android runtime remains unverified until its own component checks in.'
                elif age > stale_after_seconds:
                    item['health'] = 'overdue'
                    item['diagnosis'] = 'Host agent check-in is overdue; verify the agent, network, and endpoint.'
                else:
                    item['health'] = 'offline'
                    item['diagnosis'] = 'Last check-in is recent, but the instance is marked offline.'
        instances.append(item)
    counts = {}
    for item in instances:
        counts[item['health']] = counts.get(item['health'], 0) + 1
    return {'stale_after_seconds': stale_after_seconds, 'total': len(instances),
            'counts': counts, 'instances': instances}


@app.post('/api/hosts', status_code=status.HTTP_201_CREATED)
def create_host(payload: HostCreate):
    """Register a compute host separately from the Android guests it may run."""
    name = payload.name.strip()
    if not name:
        raise HTTPException(422, 'name must not be blank')
    record = {
        'id': str(uuid4()), 'name': name, 'platform': payload.platform,
        'architecture': payload.architecture, 'provider': payload.provider,
        'region': payload.region, 'status': 'planned',
        'capacity_slots': payload.capacity_slots, 'active_guests': 0,
        'created_at': now(), 'updated_at': now(), 'last_seen_at': None,
    }
    with connect() as db:
        db.execute('''INSERT INTO compute_hosts
            (id,name,platform,architecture,provider,region,status,capacity_slots,
             active_guests,created_at,updated_at,last_seen_at)
            VALUES(:id,:name,:platform,:architecture,:provider,:region,:status,
             :capacity_slots,:active_guests,:created_at,:updated_at,:last_seen_at)''', record)
    return record


@app.get('/api/hosts')
def list_hosts():
    with connect() as db:
        rows = db.execute('''SELECT id,name,platform,architecture,provider,region,status,
            capacity_slots,active_guests,created_at,updated_at,last_seen_at
            FROM compute_hosts ORDER BY created_at,name''').fetchall()
    return [dict(row) for row in rows]


@app.patch('/api/hosts/{host_id}/status')
def update_host_status(host_id: str, payload: HostStatusUpdate):
    with connect() as db:
        host = db.execute('SELECT id,capacity_slots,active_guests FROM compute_hosts WHERE id=?',
                          (host_id,)).fetchone()
        if not host:
            raise HTTPException(404, 'Compute host not found')
        capacity = payload.capacity_slots if payload.capacity_slots is not None else host['capacity_slots']
        active = payload.active_guests if payload.active_guests is not None else host['active_guests']
        if active > capacity:
            raise HTTPException(422, 'active_guests cannot exceed capacity_slots')
        db.execute('''UPDATE compute_hosts SET status=?,capacity_slots=?,active_guests=?,updated_at=?
            WHERE id=?''', (payload.status, capacity, active, now(), host_id))
        updated = db.execute('''SELECT id,name,platform,architecture,provider,region,status,
            capacity_slots,active_guests,created_at,updated_at,last_seen_at
            FROM compute_hosts WHERE id=?''', (host_id,)).fetchone()
    return dict(updated)


@app.post('/api/hosts/{host_id}/heartbeat-token')
def issue_host_heartbeat_token(host_id: str):
    """Issue or rotate a host-specific credential; only its hash is persisted."""
    token = secrets.token_urlsafe(32)
    token_hash = hashlib.sha256(token.encode('utf-8')).hexdigest()
    with connect() as db:
        cursor = db.execute('UPDATE compute_hosts SET heartbeat_token_hash=?,updated_at=? WHERE id=?',
                            (token_hash, now(), host_id))
        if cursor.rowcount == 0:
            raise HTTPException(404, 'Compute host not found')
    return {'host_id': host_id, 'heartbeat_token': token}


@app.post('/api/hosts/{host_id}/heartbeat')
def host_heartbeat(host_id: str, request: Request):
    """Accept a host-agent heartbeat using its dedicated credential."""
    supplied = request.headers.get('authorization', '')
    if not supplied.startswith('Bearer '):
        raise HTTPException(401, 'Missing or invalid host bearer token')
    supplied_hash = hashlib.sha256(supplied[7:].encode('utf-8')).hexdigest()
    checked_in_at = now()
    with connect() as db:
        host = db.execute('SELECT heartbeat_token_hash FROM compute_hosts WHERE id=?',
                          (host_id,)).fetchone()
        if not host:
            raise HTTPException(404, 'Compute host not found')
        stored_hash = host['heartbeat_token_hash']
        if not stored_hash or not hmac.compare_digest(supplied_hash, stored_hash):
            raise HTTPException(401, 'Missing or invalid host bearer token')
        db.execute('''UPDATE compute_hosts SET status='ready',last_seen_at=?,updated_at=?
            WHERE id=?''', (checked_in_at, checked_in_at, host_id))
        updated = db.execute('''SELECT id,name,status,capacity_slots,active_guests,last_seen_at
            FROM compute_hosts WHERE id=?''', (host_id,)).fetchone()
    return dict(updated)


@app.post('/api/hosts/{host_id}/instances/{instance_id}/attach')
def attach_instance_to_host(host_id: str, instance_id: str):
    """Reserve one capacity slot and associate an Android guest with a ready host."""
    with connect() as db:
        db.execute('BEGIN IMMEDIATE')
        host = db.execute('SELECT * FROM compute_hosts WHERE id=?', (host_id,)).fetchone()
        if not host:
            raise HTTPException(404, 'Compute host not found')
        if host['status'] != 'ready':
            raise HTTPException(409, 'Only ready compute hosts can accept guests')
        instance = db.execute('SELECT id,host_id FROM android_instances WHERE id=?',
                              (instance_id,)).fetchone()
        if not instance:
            raise HTTPException(404, 'Android instance not found')
        if instance['host_id']:
            raise HTTPException(409, 'Android instance is already attached to a host')
        active = db.execute('SELECT COUNT(*) FROM android_instances WHERE host_id=?',
                            (host_id,)).fetchone()[0]
        if active >= host['capacity_slots']:
            raise HTTPException(409, 'Compute host has no available capacity')
        db.execute("UPDATE android_instances SET host_id=?,status='provisioning',updated_at=? WHERE id=?",
                   (host_id, now(), instance_id))
        db.execute('UPDATE compute_hosts SET active_guests=?,updated_at=? WHERE id=?',
                   (active + 1, now(), host_id))
        result = db.execute('SELECT id,name,host_id,status FROM android_instances WHERE id=?',
                            (instance_id,)).fetchone()
    return dict(result)


@app.post('/api/hosts/{host_id}/instances/{instance_id}/detach')
def detach_instance_from_host(host_id: str, instance_id: str):
    """Release a guest's host slot without deleting its instance record."""
    with connect() as db:
        db.execute('BEGIN IMMEDIATE')
        instance = db.execute('SELECT id,host_id FROM android_instances WHERE id=?',
                              (instance_id,)).fetchone()
        if not instance:
            raise HTTPException(404, 'Android instance not found')
        if instance['host_id'] != host_id:
            raise HTTPException(409, 'Android instance is not attached to this host')
        db.execute('UPDATE android_instances SET host_id=NULL,status="offline",updated_at=? WHERE id=?',
                   (now(), instance_id))
        active = db.execute('SELECT COUNT(*) FROM android_instances WHERE host_id=?',
                            (host_id,)).fetchone()[0]
        db.execute('UPDATE compute_hosts SET active_guests=?,updated_at=? WHERE id=?',
                   (active, now(), host_id))
        result = db.execute('SELECT id,name,host_id,status FROM android_instances WHERE id=?',
                            (instance_id,)).fetchone()
    return dict(result)


@app.get('/api/hosts/{host_id}/instances')
def list_host_instances(host_id: str):
    with connect() as db:
        if not db.execute('SELECT id FROM compute_hosts WHERE id=?', (host_id,)).fetchone():
            raise HTTPException(404, 'Compute host not found')
        rows = db.execute('''SELECT id,name,provider,region,status,host_id,last_seen_at,runtime_seen_at
            FROM android_instances WHERE host_id=? ORDER BY created_at,name''', (host_id,)).fetchall()
    return [dict(row) for row in rows]


@app.post('/api/assignments', status_code=status.HTTP_201_CREATED)
def assign_account(payload: AssignmentCreate):
    with connect() as db:
        account = db.execute('SELECT id,status FROM accounts WHERE id=?', (payload.account_id,)).fetchone()
        if not account:
            raise HTTPException(404, 'Account not found')
        if account['status'] != 'active':
            raise HTTPException(409, 'Only active accounts can be assigned')
        instance = db.execute('SELECT id,status FROM android_instances WHERE id=?',
                                (payload.instance_id,)).fetchone()
        if not instance:
            raise HTTPException(404, 'Android instance not found')
        if instance['status'] != 'online':
            raise HTTPException(409, 'Only online Android instances can receive new assignments')
        try:
            assignment_id = str(uuid4())
            db.execute('INSERT INTO assignments(id,account_id,instance_id,assigned_at) VALUES(?,?,?,?)',
                       (assignment_id, payload.account_id, payload.instance_id, now()))
        except IntegrityError as exc:
            raise HTTPException(409, 'Account or instance already has an active assignment') from exc
    return {'id': assignment_id, 'account_id': payload.account_id, 'instance_id': payload.instance_id, 'status': 'assigned'}

@app.get('/api/assignments')
def list_assignments():
    with connect() as db:
        rows = db.execute('''SELECT a.id,a.account_id,ac.label AS account_label,
          a.instance_id,i.name AS instance_name,a.assigned_at,a.released_at
          FROM assignments a JOIN accounts ac ON ac.id=a.account_id
          JOIN android_instances i ON i.id=a.instance_id
          WHERE a.released_at IS NULL ORDER BY a.assigned_at''').fetchall()
    return [dict(row) for row in rows]


@app.post('/api/assignments/{assignment_id}/release')
def release_assignment(assignment_id: str):
    """Release an active account-to-instance assignment while retaining its history."""
    released_at = now()
    with connect() as db:
        cursor = db.execute('''UPDATE assignments SET released_at=?
            WHERE id=? AND released_at IS NULL''', (released_at, assignment_id))
        if cursor.rowcount == 0:
            exists = db.execute('SELECT id FROM assignments WHERE id=?', (assignment_id,)).fetchone()
            if not exists:
                raise HTTPException(404, 'Assignment not found')
            raise HTTPException(409, 'Assignment has already been released')
        row = db.execute('''SELECT a.id,a.account_id,ac.label AS account_label,
            a.instance_id,i.name AS instance_name,a.assigned_at,a.released_at
            FROM assignments a JOIN accounts ac ON ac.id=a.account_id
            JOIN android_instances i ON i.id=a.instance_id WHERE a.id=?''',
            (assignment_id,)).fetchone()
    return dict(row)


@app.get('/api/assignments/history')
def assignment_history(limit: int = 100):
    if limit < 1 or limit > 500:
        raise HTTPException(422, 'limit must be between 1 and 500')
    with connect() as db:
        rows = db.execute('''SELECT a.id,a.account_id,ac.label AS account_label,
            a.instance_id,i.name AS instance_name,a.assigned_at,a.released_at
            FROM assignments a JOIN accounts ac ON ac.id=a.account_id
            JOIN android_instances i ON i.id=a.instance_id
            ORDER BY a.assigned_at DESC LIMIT ?''', (limit,)).fetchall()
    return [dict(row) for row in rows]

@app.post('/api/activity', status_code=status.HTTP_201_CREATED)
def create_activity(payload: ActivityCreate):
    with connect() as db:
        if not db.execute('SELECT id FROM accounts WHERE id=?', (payload.account_id,)).fetchone():
            raise HTTPException(404, 'Account not found')
        occurred_at = now()
        if payload.occurred_at:
            try:
                parsed_time = datetime.fromisoformat(payload.occurred_at.replace('Z', '+00:00'))
            except ValueError as exc:
                raise HTTPException(422, 'occurred_at must be a valid ISO 8601 timestamp') from exc
            if parsed_time.tzinfo is None or parsed_time.utcoffset() is None:
                raise HTTPException(422, 'occurred_at must include a timezone, such as Z or +00:00')
            occurred_at = parsed_time.isoformat()
        record = {
            'id': str(uuid4()),
            'account_id': payload.account_id,
            'activity_type': payload.activity_type,
            'amount': payload.amount,
            'details': payload.details.strip() if payload.details else None,
            'occurred_at': occurred_at,
            'created_at': now(),
        }
        db.execute('''INSERT INTO account_activity
            (id,account_id,activity_type,amount,details,occurred_at,created_at)
            VALUES(:id,:account_id,:activity_type,:amount,:details,:occurred_at,:created_at)''', record)
    return record

@app.get('/api/activity')
def list_activity(account_id: str | None = None, limit: int = 100):
    if limit < 1 or limit > 500:
        raise HTTPException(422, 'limit must be between 1 and 500')
    with connect() as db:
        if account_id:
            rows = db.execute('''SELECT x.*,a.label AS account_label FROM account_activity x
                JOIN accounts a ON a.id=x.account_id WHERE x.account_id=?
                ORDER BY x.occurred_at DESC LIMIT ?''', (account_id, limit)).fetchall()
        else:
            rows = db.execute('''SELECT x.*,a.label AS account_label FROM account_activity x
                JOIN accounts a ON a.id=x.account_id
                ORDER BY x.occurred_at DESC LIMIT ?''', (limit,)).fetchall()
    return [dict(row) for row in rows]


@app.get('/api/activity/summary')
def activity_summary(account_id: str | None = None, activity_type: str | None = None):
    """Return aggregate activity totals, optionally filtered by account and type."""
    allowed_types = {'stamina', 'rally', 'event_points', 'upgrade', 'note'}
    if activity_type is not None and activity_type not in allowed_types:
        raise HTTPException(422, 'Unsupported activity_type')
    filters = []
    params = []
    if account_id:
        filters.append('x.account_id=?')
        params.append(account_id)
    if activity_type:
        filters.append('x.activity_type=?')
        params.append(activity_type)
    where = ('WHERE ' + ' AND '.join(filters)) if filters else ''
    with connect() as db:
        rows = db.execute(f'''SELECT x.account_id, a.label AS account_label, x.activity_type,
            COUNT(*) AS entries,
            COALESCE(SUM(x.amount), 0) AS total_amount,
            MAX(x.occurred_at) AS last_occurred_at
            FROM account_activity x JOIN accounts a ON a.id=x.account_id {where}
            GROUP BY x.account_id, a.label, x.activity_type
            ORDER BY a.label, x.activity_type''', params).fetchall()
        totals = db.execute(f'''SELECT COUNT(*) AS entries,
            COALESCE(SUM(x.amount), 0) AS total_amount
            FROM account_activity x {where}''', params).fetchone()
    return {
        'entries': totals['entries'],
        'total_amount': totals['total_amount'],
        'by_account_and_type': [dict(row) for row in rows],
    }

# Keep the dashboard mount last so it cannot shadow API routes.
app.mount('/', StaticFiles(directory=Path(__file__).parent / 'static', html=True), name='dashboard')
,
    allow_credentials=False,
    allow_methods=['GET', 'POST', 'PATCH', 'PUT', 'OPTIONS'],
    allow_headers=['Authorization', 'Content-Type'],
    max_age=600,
)

@app.on_event('startup')
def startup():
    initialize_database()


@app.on_event('startup')
async def start_automation_scheduler():
    if os.getenv('MONKEY_BOT_AUTOMATION_SCHEDULER', '1').strip().lower() in {'0', 'false', 'off', 'no'}:
        return
    from .runtime_worker import scheduler_loop
    app.state.automation_scheduler_task = asyncio.create_task(scheduler_loop())


@app.on_event('shutdown')
async def stop_automation_scheduler():
    task = getattr(app.state, 'automation_scheduler_task', None)
    if task is not None:
        task.cancel()
        try:
            await task
        except asyncio.CancelledError:
            pass

def now():
    return datetime.now(timezone.utc).isoformat()

class AccountCreate(BaseModel):
    label: str = Field(min_length=1, max_length=80)
    game_server: str | None = Field(default=None, max_length=80)
    account_reference: str | None = Field(default=None, max_length=120)
    notes: str | None = Field(default=None, max_length=1000)

class InstanceCreate(BaseModel):
    name: str = Field(min_length=1, max_length=80)
    provider: str | None = Field(default=None, max_length=80)
    region: str | None = Field(default=None, max_length=80)

class HostCreate(BaseModel):
    name: str = Field(min_length=1, max_length=100)
    platform: str | None = Field(default=None, max_length=60)
    architecture: str | None = Field(default=None, max_length=60)
    provider: str | None = Field(default=None, max_length=80)
    region: str | None = Field(default=None, max_length=80)
    capacity_slots: int = Field(default=0, ge=0, le=1000000)


class HostStatusUpdate(BaseModel):
    status: Literal['planned', 'ready', 'offline', 'error']
    capacity_slots: int | None = Field(default=None, ge=0, le=1000000)
    active_guests: int | None = Field(default=None, ge=0, le=1000000)


class AssignmentCreate(BaseModel):
    account_id: str
    instance_id: str

class ActivityCreate(BaseModel):
    account_id: str
    activity_type: Literal['stamina', 'rally', 'event_points', 'upgrade', 'note']
    amount: float | None = Field(default=None, ge=0, le=1_000_000_000_000)
    details: str | None = Field(default=None, max_length=1000)
    occurred_at: str | None = Field(default=None, max_length=40)

@app.get('/health')
def health():
    return {'status': 'ok', 'service': 'monkey-bot-api', 'version': '0.6.0'}

@app.post('/api/accounts', status_code=status.HTTP_201_CREATED)
def create_account(payload: AccountCreate):
    record = {'id': str(uuid4()), 'label': payload.label.strip(), 'game_server': payload.game_server,
              'account_reference': payload.account_reference, 'status': 'active', 'notes': payload.notes,
              'created_at': now(), 'updated_at': now()}
    if not record['label']:
        raise HTTPException(422, 'label must not be blank')
    with connect() as db:
        db.execute('''INSERT INTO accounts(id,label,game_server,account_reference,status,notes,created_at,updated_at)
                      VALUES(:id,:label,:game_server,:account_reference,:status,:notes,:created_at,:updated_at)''', record)
    return record

@app.get('/api/accounts')
def list_accounts():
    with connect() as db:
        return [dict(row) for row in db.execute('SELECT * FROM accounts ORDER BY created_at,label')]


class AccountStatusUpdate(BaseModel):
    status: Literal['active', 'paused', 'archived']


@app.patch('/api/accounts/{account_id}/status')
def update_account_status(account_id: str, payload: AccountStatusUpdate):
    """Change account lifecycle status without deleting its activity history."""
    with connect() as db:
        account = db.execute('SELECT id,status FROM accounts WHERE id=?', (account_id,)).fetchone()
        if not account:
            raise HTTPException(404, 'Account not found')
        db.execute('UPDATE accounts SET status=?,updated_at=? WHERE id=?',
                   (payload.status, now(), account_id))
        updated = db.execute('SELECT * FROM accounts WHERE id=?', (account_id,)).fetchone()
    return dict(updated)

@app.post('/api/instances', status_code=status.HTTP_201_CREATED)
def create_instance(payload: InstanceCreate):
    record = {'id': str(uuid4()), 'name': payload.name.strip(), 'provider': payload.provider,
              'region': payload.region, 'status': 'planned', 'endpoint': None,
              'created_at': now(), 'updated_at': now()}
    if not record['name']:
        raise HTTPException(422, 'name must not be blank')
    with connect() as db:
        db.execute('''INSERT INTO android_instances(id,name,provider,region,status,endpoint,created_at,updated_at)
                      VALUES(:id,:name,:provider,:region,:status,:endpoint,:created_at,:updated_at)''', record)
    return record

@app.get('/api/instances')
def list_instances():
    with connect() as db:
        rows = db.execute('''SELECT id,name,provider,region,status,endpoint,host_id,created_at,
            updated_at,last_seen_at FROM android_instances ORDER BY created_at,name''')
        return [dict(row) for row in rows]

class InstanceStatusUpdate(BaseModel):
    status: Literal['planned', 'provisioning', 'online', 'offline', 'error']


@app.patch('/api/instances/{instance_id}/status')
def update_instance_status(instance_id: str, payload: InstanceStatusUpdate):
    """Update the recorded lifecycle state of an Android instance."""
    with connect() as db:
        instance = db.execute('SELECT id FROM android_instances WHERE id=?', (instance_id,)).fetchone()
        if not instance:
            raise HTTPException(404, 'Android instance not found')
        db.execute('UPDATE android_instances SET status=?,updated_at=? WHERE id=?',
                   (payload.status, now(), instance_id))
        updated = db.execute('SELECT * FROM android_instances WHERE id=?', (instance_id,)).fetchone()
    return dict(updated)

@app.post('/api/instances/{instance_id}/heartbeat-token')
def issue_instance_heartbeat_token(instance_id: str):
    """Issue or rotate a one-time per-instance heartbeat credential."""
    token = secrets.token_urlsafe(32)
    token_hash = hashlib.sha256(token.encode('utf-8')).hexdigest()
    with connect() as db:
        cursor = db.execute('''UPDATE android_instances SET heartbeat_token_hash=?,updated_at=?
            WHERE id=?''', (token_hash, now(), instance_id))
        if cursor.rowcount == 0:
            raise HTTPException(404, 'Android instance not found')
    return {'instance_id': instance_id, 'heartbeat_token': token}


@app.post('/api/instances/{instance_id}/heartbeat')
def instance_heartbeat(instance_id: str, request: Request):
    """Record a check-in using this instance's dedicated credential."""
    supplied = request.headers.get('authorization', '')
    if not supplied.startswith('Bearer '):
        raise HTTPException(401, 'Missing or invalid instance bearer token')
    token_hash = hashlib.sha256(supplied[7:].encode('utf-8')).hexdigest()
    checked_in_at = now()
    with connect() as db:
        instance = db.execute('SELECT * FROM android_instances WHERE id=?',
                              (instance_id,)).fetchone()
        if not instance:
            raise HTTPException(404, 'Android instance not found')
        stored_hash = instance['heartbeat_token_hash']
        if not stored_hash or not hmac.compare_digest(token_hash, stored_hash):
            raise HTTPException(401, 'Missing or invalid instance bearer token')
        db.execute('''UPDATE android_instances SET status='online',last_seen_at=?,updated_at=?
            WHERE id=?''', (checked_in_at, checked_in_at, instance_id))
        updated = db.execute('''SELECT id,name,provider,region,status,endpoint,host_id,created_at,
            updated_at,last_seen_at FROM android_instances WHERE id=?''',
            (instance_id,)).fetchone()
    return dict(updated)


@app.post('/api/instances/{instance_id}/runtime-heartbeat')
def instance_runtime_heartbeat(instance_id: str, request: Request):
    """Record a distinct check-in from a component running inside Android."""
    supplied = request.headers.get('authorization', '')
    if not supplied.startswith('Bearer '):
        raise HTTPException(401, 'Missing or invalid instance bearer token')
    token_hash = hashlib.sha256(supplied[7:].encode('utf-8')).hexdigest()
    checked_in_at = now()
    with connect() as db:
        instance = db.execute('SELECT heartbeat_token_hash FROM android_instances WHERE id=?',
                              (instance_id,)).fetchone()
        if not instance:
            raise HTTPException(404, 'Android instance not found')
        stored_hash = instance['heartbeat_token_hash']
        if not stored_hash or not hmac.compare_digest(token_hash, stored_hash):
            raise HTTPException(401, 'Missing or invalid instance bearer token')
        db.execute('UPDATE android_instances SET runtime_seen_at=?,updated_at=? WHERE id=?',
                   (checked_in_at, checked_in_at, instance_id))
        updated = db.execute('SELECT id,name,runtime_seen_at FROM android_instances WHERE id=?',
                             (instance_id,)).fetchone()
    return dict(updated)


@app.post('/api/instances/health/reconcile')
def reconcile_instance_health(stale_after_seconds: int = 300):
    """Mark heartbeat-managed online instances offline after a configurable silence."""
    try:
        return reconcile_stale_instances(stale_after_seconds)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc


@app.get('/api/instances/health')
def instance_health(stale_after_seconds: int = 300):
    """Explain each instance's heartbeat state without exposing credential material."""
    if stale_after_seconds < 30 or stale_after_seconds > 86400:
        raise HTTPException(422, 'stale_after_seconds must be between 30 and 86400')
    current = datetime.now(timezone.utc)
    with connect() as db:
        rows = db.execute('''SELECT id,name,provider,region,status,last_seen_at,runtime_seen_at,
            CASE WHEN heartbeat_token_hash IS NULL OR heartbeat_token_hash='' THEN 0 ELSE 1 END
            AS heartbeat_configured
            FROM android_instances ORDER BY created_at,name''').fetchall()
    instances = []
    for row in rows:
        item = dict(row)
        item['heartbeat_configured'] = bool(item['heartbeat_configured'])
        item['runtime_age_seconds'] = None
        item['runtime_health'] = 'unverified'
        if item.get('runtime_seen_at'):
            try:
                runtime_seen = datetime.fromisoformat(item['runtime_seen_at'].replace('Z', '+00:00'))
                if runtime_seen.tzinfo is None or runtime_seen.utcoffset() is None:
                    raise ValueError('timestamp has no timezone')
                item['runtime_age_seconds'] = max(0, int((current - runtime_seen.astimezone(timezone.utc)).total_seconds()))
                item['runtime_health'] = 'verified' if item['runtime_age_seconds'] <= stale_after_seconds else 'overdue'
            except ValueError:
                item['runtime_health'] = 'invalid_timestamp'
        item['age_seconds'] = None
        if not item['heartbeat_configured']:
            item['health'] = 'not_configured'
            item['diagnosis'] = 'No heartbeat credential has been generated for this instance.'
        elif not item['last_seen_at']:
            item['health'] = 'waiting_first_checkin'
            item['diagnosis'] = 'Credential exists, but this instance has never checked in.'
        else:
            try:
                seen = datetime.fromisoformat(item['last_seen_at'].replace('Z', '+00:00'))
                if seen.tzinfo is None or seen.utcoffset() is None:
                    raise ValueError('timestamp has no timezone')
                age = max(0, int((current - seen.astimezone(timezone.utc)).total_seconds()))
            except ValueError:
                item['health'] = 'invalid_timestamp'
                item['diagnosis'] = 'Stored check-in timestamp is invalid; inspect the instance record.'
            else:
                item['age_seconds'] = age
                if age <= stale_after_seconds and item['status'] == 'online':
                    item['health'] = 'healthy'
                    item['diagnosis'] = 'Host heartbeat is recent. Android runtime remains unverified until its own component checks in.'
                elif age > stale_after_seconds:
                    item['health'] = 'overdue'
                    item['diagnosis'] = 'Host agent check-in is overdue; verify the agent, network, and endpoint.'
                else:
                    item['health'] = 'offline'
                    item['diagnosis'] = 'Last check-in is recent, but the instance is marked offline.'
        instances.append(item)
    counts = {}
    for item in instances:
        counts[item['health']] = counts.get(item['health'], 0) + 1
    return {'stale_after_seconds': stale_after_seconds, 'total': len(instances),
            'counts': counts, 'instances': instances}


@app.post('/api/hosts', status_code=status.HTTP_201_CREATED)
def create_host(payload: HostCreate):
    """Register a compute host separately from the Android guests it may run."""
    name = payload.name.strip()
    if not name:
        raise HTTPException(422, 'name must not be blank')
    record = {
        'id': str(uuid4()), 'name': name, 'platform': payload.platform,
        'architecture': payload.architecture, 'provider': payload.provider,
        'region': payload.region, 'status': 'planned',
        'capacity_slots': payload.capacity_slots, 'active_guests': 0,
        'created_at': now(), 'updated_at': now(), 'last_seen_at': None,
    }
    with connect() as db:
        db.execute('''INSERT INTO compute_hosts
            (id,name,platform,architecture,provider,region,status,capacity_slots,
             active_guests,created_at,updated_at,last_seen_at)
            VALUES(:id,:name,:platform,:architecture,:provider,:region,:status,
             :capacity_slots,:active_guests,:created_at,:updated_at,:last_seen_at)''', record)
    return record


@app.get('/api/hosts')
def list_hosts():
    with connect() as db:
        rows = db.execute('''SELECT id,name,platform,architecture,provider,region,status,
            capacity_slots,active_guests,created_at,updated_at,last_seen_at
            FROM compute_hosts ORDER BY created_at,name''').fetchall()
    return [dict(row) for row in rows]


@app.patch('/api/hosts/{host_id}/status')
def update_host_status(host_id: str, payload: HostStatusUpdate):
    with connect() as db:
        host = db.execute('SELECT id,capacity_slots,active_guests FROM compute_hosts WHERE id=?',
                          (host_id,)).fetchone()
        if not host:
            raise HTTPException(404, 'Compute host not found')
        capacity = payload.capacity_slots if payload.capacity_slots is not None else host['capacity_slots']
        active = payload.active_guests if payload.active_guests is not None else host['active_guests']
        if active > capacity:
            raise HTTPException(422, 'active_guests cannot exceed capacity_slots')
        db.execute('''UPDATE compute_hosts SET status=?,capacity_slots=?,active_guests=?,updated_at=?
            WHERE id=?''', (payload.status, capacity, active, now(), host_id))
        updated = db.execute('''SELECT id,name,platform,architecture,provider,region,status,
            capacity_slots,active_guests,created_at,updated_at,last_seen_at
            FROM compute_hosts WHERE id=?''', (host_id,)).fetchone()
    return dict(updated)


@app.post('/api/hosts/{host_id}/heartbeat-token')
def issue_host_heartbeat_token(host_id: str):
    """Issue or rotate a host-specific credential; only its hash is persisted."""
    token = secrets.token_urlsafe(32)
    token_hash = hashlib.sha256(token.encode('utf-8')).hexdigest()
    with connect() as db:
        cursor = db.execute('UPDATE compute_hosts SET heartbeat_token_hash=?,updated_at=? WHERE id=?',
                            (token_hash, now(), host_id))
        if cursor.rowcount == 0:
            raise HTTPException(404, 'Compute host not found')
    return {'host_id': host_id, 'heartbeat_token': token}


@app.post('/api/hosts/{host_id}/heartbeat')
def host_heartbeat(host_id: str, request: Request):
    """Accept a host-agent heartbeat using its dedicated credential."""
    supplied = request.headers.get('authorization', '')
    if not supplied.startswith('Bearer '):
        raise HTTPException(401, 'Missing or invalid host bearer token')
    supplied_hash = hashlib.sha256(supplied[7:].encode('utf-8')).hexdigest()
    checked_in_at = now()
    with connect() as db:
        host = db.execute('SELECT heartbeat_token_hash FROM compute_hosts WHERE id=?',
                          (host_id,)).fetchone()
        if not host:
            raise HTTPException(404, 'Compute host not found')
        stored_hash = host['heartbeat_token_hash']
        if not stored_hash or not hmac.compare_digest(supplied_hash, stored_hash):
            raise HTTPException(401, 'Missing or invalid host bearer token')
        db.execute('''UPDATE compute_hosts SET status='ready',last_seen_at=?,updated_at=?
            WHERE id=?''', (checked_in_at, checked_in_at, host_id))
        updated = db.execute('''SELECT id,name,status,capacity_slots,active_guests,last_seen_at
            FROM compute_hosts WHERE id=?''', (host_id,)).fetchone()
    return dict(updated)


@app.post('/api/hosts/{host_id}/instances/{instance_id}/attach')
def attach_instance_to_host(host_id: str, instance_id: str):
    """Reserve one capacity slot and associate an Android guest with a ready host."""
    with connect() as db:
        db.execute('BEGIN IMMEDIATE')
        host = db.execute('SELECT * FROM compute_hosts WHERE id=?', (host_id,)).fetchone()
        if not host:
            raise HTTPException(404, 'Compute host not found')
        if host['status'] != 'ready':
            raise HTTPException(409, 'Only ready compute hosts can accept guests')
        instance = db.execute('SELECT id,host_id FROM android_instances WHERE id=?',
                              (instance_id,)).fetchone()
        if not instance:
            raise HTTPException(404, 'Android instance not found')
        if instance['host_id']:
            raise HTTPException(409, 'Android instance is already attached to a host')
        active = db.execute('SELECT COUNT(*) FROM android_instances WHERE host_id=?',
                            (host_id,)).fetchone()[0]
        if active >= host['capacity_slots']:
            raise HTTPException(409, 'Compute host has no available capacity')
        db.execute("UPDATE android_instances SET host_id=?,status='provisioning',updated_at=? WHERE id=?",
                   (host_id, now(), instance_id))
        db.execute('UPDATE compute_hosts SET active_guests=?,updated_at=? WHERE id=?',
                   (active + 1, now(), host_id))
        result = db.execute('SELECT id,name,host_id,status FROM android_instances WHERE id=?',
                            (instance_id,)).fetchone()
    return dict(result)


@app.post('/api/hosts/{host_id}/instances/{instance_id}/detach')
def detach_instance_from_host(host_id: str, instance_id: str):
    """Release a guest's host slot without deleting its instance record."""
    with connect() as db:
        db.execute('BEGIN IMMEDIATE')
        instance = db.execute('SELECT id,host_id FROM android_instances WHERE id=?',
                              (instance_id,)).fetchone()
        if not instance:
            raise HTTPException(404, 'Android instance not found')
        if instance['host_id'] != host_id:
            raise HTTPException(409, 'Android instance is not attached to this host')
        db.execute('UPDATE android_instances SET host_id=NULL,status="offline",updated_at=? WHERE id=?',
                   (now(), instance_id))
        active = db.execute('SELECT COUNT(*) FROM android_instances WHERE host_id=?',
                            (host_id,)).fetchone()[0]
        db.execute('UPDATE compute_hosts SET active_guests=?,updated_at=? WHERE id=?',
                   (active, now(), host_id))
        result = db.execute('SELECT id,name,host_id,status FROM android_instances WHERE id=?',
                            (instance_id,)).fetchone()
    return dict(result)


@app.get('/api/hosts/{host_id}/instances')
def list_host_instances(host_id: str):
    with connect() as db:
        if not db.execute('SELECT id FROM compute_hosts WHERE id=?', (host_id,)).fetchone():
            raise HTTPException(404, 'Compute host not found')
        rows = db.execute('''SELECT id,name,provider,region,status,host_id,last_seen_at,runtime_seen_at
            FROM android_instances WHERE host_id=? ORDER BY created_at,name''', (host_id,)).fetchall()
    return [dict(row) for row in rows]


@app.post('/api/assignments', status_code=status.HTTP_201_CREATED)
def assign_account(payload: AssignmentCreate):
    with connect() as db:
        account = db.execute('SELECT id,status FROM accounts WHERE id=?', (payload.account_id,)).fetchone()
        if not account:
            raise HTTPException(404, 'Account not found')
        if account['status'] != 'active':
            raise HTTPException(409, 'Only active accounts can be assigned')
        instance = db.execute('SELECT id,status FROM android_instances WHERE id=?',
                                (payload.instance_id,)).fetchone()
        if not instance:
            raise HTTPException(404, 'Android instance not found')
        if instance['status'] != 'online':
            raise HTTPException(409, 'Only online Android instances can receive new assignments')
        try:
            assignment_id = str(uuid4())
            db.execute('INSERT INTO assignments(id,account_id,instance_id,assigned_at) VALUES(?,?,?,?)',
                       (assignment_id, payload.account_id, payload.instance_id, now()))
        except IntegrityError as exc:
            raise HTTPException(409, 'Account or instance already has an active assignment') from exc
    return {'id': assignment_id, 'account_id': payload.account_id, 'instance_id': payload.instance_id, 'status': 'assigned'}

@app.get('/api/assignments')
def list_assignments():
    with connect() as db:
        rows = db.execute('''SELECT a.id,a.account_id,ac.label AS account_label,
          a.instance_id,i.name AS instance_name,a.assigned_at,a.released_at
          FROM assignments a JOIN accounts ac ON ac.id=a.account_id
          JOIN android_instances i ON i.id=a.instance_id
          WHERE a.released_at IS NULL ORDER BY a.assigned_at''').fetchall()
    return [dict(row) for row in rows]


@app.post('/api/assignments/{assignment_id}/release')
def release_assignment(assignment_id: str):
    """Release an active account-to-instance assignment while retaining its history."""
    released_at = now()
    with connect() as db:
        cursor = db.execute('''UPDATE assignments SET released_at=?
            WHERE id=? AND released_at IS NULL''', (released_at, assignment_id))
        if cursor.rowcount == 0:
            exists = db.execute('SELECT id FROM assignments WHERE id=?', (assignment_id,)).fetchone()
            if not exists:
                raise HTTPException(404, 'Assignment not found')
            raise HTTPException(409, 'Assignment has already been released')
        row = db.execute('''SELECT a.id,a.account_id,ac.label AS account_label,
            a.instance_id,i.name AS instance_name,a.assigned_at,a.released_at
            FROM assignments a JOIN accounts ac ON ac.id=a.account_id
            JOIN android_instances i ON i.id=a.instance_id WHERE a.id=?''',
            (assignment_id,)).fetchone()
    return dict(row)


@app.get('/api/assignments/history')
def assignment_history(limit: int = 100):
    if limit < 1 or limit > 500:
        raise HTTPException(422, 'limit must be between 1 and 500')
    with connect() as db:
        rows = db.execute('''SELECT a.id,a.account_id,ac.label AS account_label,
            a.instance_id,i.name AS instance_name,a.assigned_at,a.released_at
            FROM assignments a JOIN accounts ac ON ac.id=a.account_id
            JOIN android_instances i ON i.id=a.instance_id
            ORDER BY a.assigned_at DESC LIMIT ?''', (limit,)).fetchall()
    return [dict(row) for row in rows]

@app.post('/api/activity', status_code=status.HTTP_201_CREATED)
def create_activity(payload: ActivityCreate):
    with connect() as db:
        if not db.execute('SELECT id FROM accounts WHERE id=?', (payload.account_id,)).fetchone():
            raise HTTPException(404, 'Account not found')
        occurred_at = now()
        if payload.occurred_at:
            try:
                parsed_time = datetime.fromisoformat(payload.occurred_at.replace('Z', '+00:00'))
            except ValueError as exc:
                raise HTTPException(422, 'occurred_at must be a valid ISO 8601 timestamp') from exc
            if parsed_time.tzinfo is None or parsed_time.utcoffset() is None:
                raise HTTPException(422, 'occurred_at must include a timezone, such as Z or +00:00')
            occurred_at = parsed_time.isoformat()
        record = {
            'id': str(uuid4()),
            'account_id': payload.account_id,
            'activity_type': payload.activity_type,
            'amount': payload.amount,
            'details': payload.details.strip() if payload.details else None,
            'occurred_at': occurred_at,
            'created_at': now(),
        }
        db.execute('''INSERT INTO account_activity
            (id,account_id,activity_type,amount,details,occurred_at,created_at)
            VALUES(:id,:account_id,:activity_type,:amount,:details,:occurred_at,:created_at)''', record)
    return record

@app.get('/api/activity')
def list_activity(account_id: str | None = None, limit: int = 100):
    if limit < 1 or limit > 500:
        raise HTTPException(422, 'limit must be between 1 and 500')
    with connect() as db:
        if account_id:
            rows = db.execute('''SELECT x.*,a.label AS account_label FROM account_activity x
                JOIN accounts a ON a.id=x.account_id WHERE x.account_id=?
                ORDER BY x.occurred_at DESC LIMIT ?''', (account_id, limit)).fetchall()
        else:
            rows = db.execute('''SELECT x.*,a.label AS account_label FROM account_activity x
                JOIN accounts a ON a.id=x.account_id
                ORDER BY x.occurred_at DESC LIMIT ?''', (limit,)).fetchall()
    return [dict(row) for row in rows]


@app.get('/api/activity/summary')
def activity_summary(account_id: str | None = None, activity_type: str | None = None):
    """Return aggregate activity totals, optionally filtered by account and type."""
    allowed_types = {'stamina', 'rally', 'event_points', 'upgrade', 'note'}
    if activity_type is not None and activity_type not in allowed_types:
        raise HTTPException(422, 'Unsupported activity_type')
    filters = []
    params = []
    if account_id:
        filters.append('x.account_id=?')
        params.append(account_id)
    if activity_type:
        filters.append('x.activity_type=?')
        params.append(activity_type)
    where = ('WHERE ' + ' AND '.join(filters)) if filters else ''
    with connect() as db:
        rows = db.execute(f'''SELECT x.account_id, a.label AS account_label, x.activity_type,
            COUNT(*) AS entries,
            COALESCE(SUM(x.amount), 0) AS total_amount,
            MAX(x.occurred_at) AS last_occurred_at
            FROM account_activity x JOIN accounts a ON a.id=x.account_id {where}
            GROUP BY x.account_id, a.label, x.activity_type
            ORDER BY a.label, x.activity_type''', params).fetchall()
        totals = db.execute(f'''SELECT COUNT(*) AS entries,
            COALESCE(SUM(x.amount), 0) AS total_amount
            FROM account_activity x {where}''', params).fetchone()
    return {
        'entries': totals['entries'],
        'total_amount': totals['total_amount'],
        'by_account_and_type': [dict(row) for row in rows],
    }

# Keep the dashboard mount last so it cannot shadow API routes.
app.mount('/', StaticFiles(directory=Path(__file__).parent / 'static', html=True), name='dashboard')
