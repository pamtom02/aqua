"""Durable acquisition behavior against a disposable PostgreSQL database."""

import os
import subprocess
import sys

import pytest

pytestmark = pytest.mark.postgres


def test_acquisition_queue_atomic_results_and_authorization(tmp_path):
    dsn = os.environ.get("TEST_DATABASE_URL")
    if not dsn:
        pytest.skip("TEST_DATABASE_URL is not set")
    script = r"""
from concurrent.futures import ThreadPoolExecutor
from datetime import date
from uuid import UUID,uuid4
from fastapi import Response
from fastapi.testclient import TestClient
from app.start import prepare
prepare()
from app.main import app
from app.auth import create_user,_new_session
from app.config import settings
from app.database import database
from app.satellite_worker import consume_once
from domain.backprop import BackpropModel
from domain.satellite_acquisition import AcquisitionError
from infrastructure.real_dataset import load_bundle,PostgresBackpropResults
from infrastructure.satellite_jobs import SatelliteJobs,JobConflict,JobLimit
from psycopg import sql
from contextlib import contextmanager
from tests.test_satellite_acquisition import SCENE,raster_bytes
from infrastructure.copernicus import grid
from domain.satellite_acquisition import screen_pixels
from tests.test_satellite_acquisition import raster
from rasterio.transform import from_origin
import hashlib

writer=create_user(str(uuid4())+'@example.invalid','Satellite-test-password-82347!','Researcher','investigador')
reader=create_user(str(uuid4())+'@example.invalid','Satellite-reader-password-95237!','Auditor','auditor')
headers={'Authorization':'Bearer '+_new_session(writer,Response())['access_token']}
reader_headers={'Authorization':'Bearer '+_new_session(reader,Response())['access_token']}
repository=SatelliteJobs(database)
worker_role='satellite_worker_'+uuid4().hex[:12]
with database.connection() as connection:
    connection.execute(sql.SQL('CREATE ROLE {}').format(sql.Identifier(worker_role)))
    connection.execute(sql.SQL('GRANT USAGE ON SCHEMA public,satellite TO {}').format(sql.Identifier(worker_role)))
    connection.execute(sql.SQL('GRANT SELECT ON public.lakes,public.stations TO {}').format(sql.Identifier(worker_role)))
    connection.execute(sql.SQL('GRANT SELECT,INSERT,UPDATE ON satellite.acquisition_jobs,satellite.acquisition_results,satellite.acquisition_worker TO {}').format(sql.Identifier(worker_role)))
class WorkerDatabase:
    @contextmanager
    def connection(self):
        with database.connection() as connection:
            connection.execute(sql.SQL('SET LOCAL ROLE {}').format(sql.Identifier(worker_role)))
            yield connection
limited_repository=SatelliteJobs(WorkerDatabase())
with database.connection() as connection:
    lake=connection.execute("SELECT id FROM public.lakes WHERE name='Lago Panguipulli'").fetchone()['id']
    originals=connection.execute('SELECT count(*) AS n FROM scientific.backprop_estimates').fetchone()['n']
    original_users=connection.execute('SELECT id,role,status FROM public.users ORDER BY id').fetchall()
path=f'/api/v1/lakes/{lake}/satellite-jobs'
period={'start_date':'2026-11-19','end_date':'2026-11-21'}
settings.satellite_acquisition_enabled=True
with TestClient(app) as http:
    assert http.post(path,headers={**reader_headers,'X-Idempotency-Key':str(uuid4())},json=period).status_code==403
    assert http.post(path,headers={**headers,'X-Idempotency-Key':str(uuid4())},json=period).status_code==503
    repository.heartbeat()
    request_headers={**headers,'X-Idempotency-Key':str(uuid4())}
    def submit():
        return http.post(path,headers=request_headers,json=period)
    with ThreadPoolExecutor(max_workers=2) as pool:
        responses=list(pool.map(lambda _:submit(),range(2)))
    assert [r.status_code for r in responses]==[202,202]
    job_id=responses[0].json()['id']
    assert 'T' in responses[0].json()['created_at']
    assert responses[1].json()['id']==job_id
    assert http.post(path,headers={**headers,'X-Idempotency-Key':str(uuid4())},json=period).status_code==409
    assert http.post(path,headers=request_headers,json={**period,'end_date':'2026-11-22'}).status_code==409
    with ThreadPoolExecutor(max_workers=2) as pool:
        claims=list(pool.map(lambda _:repository.claim(),range(2)))
    assert sum(job is not None for job in claims)==1
    first=next(job for job in claims if job)
    # Expired claim is recovered and its previous fencing token cannot publish.
    with database.connection() as connection:
        connection.execute("UPDATE satellite.acquisition_jobs SET lease_until=now()-interval '1 minute' WHERE id=%s",(job_id,))
    reclaimed=repository.claim()
    assert reclaimed['attempts']==2 and reclaimed['lease_token']!=first['lease_token']
    try:
        repository.finish(first,[],{})
    except AcquisitionError as error:
        assert error.code=='lease_lost'
    else:
        raise AssertionError('Stale worker published')
    repository.fail(reclaimed,AcquisitionError('test_interruption',retryable=True))
    with database.connection() as connection:
        connection.execute("UPDATE satellite.acquisition_jobs SET lease_until=now()-interval '1 minute' WHERE id=%s",(job_id,))
    class Provider:
        def search(self,station,start,end): return [SCENE]
        def acquire(self,station,scene):
            x,y,bounds=grid(*station['point']['coordinates'])
            bands,quality=screen_pixels(raster(),x,y,from_origin(bounds[0],bounds[3],20,20))
            data=raster_bytes(station)
            return {'raster':data,'raster_sha256':hashlib.sha256(data).hexdigest(),
                    'bands':bands,'quality':quality,'provenance':{'scene_id':scene.id}}
        def close(self): pass
    assert consume_once(limited_repository,Provider,BackpropModel(load_bundle()[1]))
    listed=http.get(path,headers=reader_headers)
    assert listed.status_code==200
    completed=next(j for j in listed.json()['items'] if j['id']==job_id)
    assert completed['status']=='succeeded'
    assert 'T' in completed['finished_at']
    assert completed['summary']['estimates_created']==4
    assert 'requested_by' not in completed and 'peer_hash' not in completed and 'lease_token' not in completed
    result=http.get(f'/api/v1/lakes/{lake}/estimates?include_satellite=true',headers=reader_headers).json()
    assert result['scope']=='historical_and_satellite_points'
    assert len([p for p in result['items'] if p.get('source')=='satellite_acquisition'])==4
    assert len(result['measurements'])==1
    legacy=http.get(f'/api/v1/lakes/{lake}/estimates',headers=reader_headers).json()
    assert legacy['scope']=='historical_dataset_points' and len(legacy['items'])==1
    # Repeating with a new key consumes no raster requests and publishes no duplicates.
    again=http.post(path,headers={**headers,'X-Idempotency-Key':str(uuid4())},json=period)
    assert again.status_code==202
    class CachedProvider(Provider):
        def acquire(self,station,scene): raise AssertionError('Duplicate download')
    assert consume_once(repository,CachedProvider,BackpropModel(load_bundle()[1]))
    repeated=http.get(path,headers=reader_headers).json()['items'][0]
    assert repeated['summary']['already_available']==4
    with database.connection() as connection:
        assert connection.execute('SELECT count(*) AS n FROM scientific.backprop_estimates').fetchone()['n']==originals
        assert connection.execute('SELECT id,role,status FROM public.users ORDER BY id').fetchall()==original_users
        acquisition_count=connection.execute('SELECT count(*) AS n FROM satellite.acquisition_results').fetchone()['n']
    assert acquisition_count==4
    # A late station mismatch rolls back even rows inserted earlier in the batch.
    repository.submit(lake,writer['id'],uuid4(),'test-peer',date(2026,11,19),date(2026,11,21))
    atomic_job=repository.claim()
    station=repository.stations(lake)[0]
    from domain.satellite_acquisition import Scene
    new_scene=Scene(SCENE.id.replace('20261120','20261121'),SCENE.acquired_at,5)
    raw=Provider().acquire(station,new_scene)
    valid={**raw,'id':uuid4(),'station_id':station['id'],'scene':new_scene,'prediction':None}
    invalid={**raw,'id':uuid4(),'station_id':uuid4(),'scene':new_scene,'prediction':None}
    try:
        repository.finish(atomic_job,[valid,invalid],{})
    except AcquisitionError as error:
        assert error.code=='station_unavailable'
    else:
        raise AssertionError('Invalid station accepted')
    with database.connection() as connection:
        assert connection.execute('SELECT count(*) AS n FROM satellite.acquisition_results').fetchone()['n']==4
    repository.fail(atomic_job,AcquisitionError('station_unavailable'))
    # Four accepted jobs per account per day; persist across repository instances.
    for _ in range(1):
        created=repository.submit(lake,writer['id'],uuid4(),'test-peer',date(2026,11,19),date(2026,11,21))
        claimed=repository.claim()
        repository.finish(claimed,[],{'estimates_created':0})
    try:
        SatelliteJobs(database).submit(lake,writer['id'],uuid4(),'test-peer',date(2026,11,19),date(2026,11,21))
    except JobLimit:
        pass
    else:
        raise AssertionError('Daily quota bypassed')
print('Satellite PostgreSQL: authorization, idempotency, concurrency, leases, inference and quotas OK')
"""
    environment = {
        **os.environ,
        "DATABASE_URL": dsn,
        "ENVIRONMENT": "test",
        "STORAGE_ROOT": str(tmp_path),
        "JWT_SECRET": "satellite-test-signing-key-xxxxxxxxxxxxxxxxxxxxxxxx",
    }
    result = subprocess.run(
        [sys.executable, "-c", script], env=environment, capture_output=True, text=True
    )
    assert result.returncode == 0, result.stdout + result.stderr
