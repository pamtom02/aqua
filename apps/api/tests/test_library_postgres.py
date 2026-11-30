"""Full Core library workflow in a fresh disposable PostgreSQL database."""

import os
import subprocess
import sys

import pytest

pytestmark = pytest.mark.postgres


def test_library_reports_isolation_and_publication(tmp_path):
    dsn = os.environ.get("TEST_DATABASE_URL")
    if not dsn:
        pytest.skip("TEST_DATABASE_URL is not set")
    script = r"""
from uuid import uuid4
from hashlib import sha256
from concurrent.futures import ThreadPoolExecutor
from fastapi import Response
from fastapi.testclient import TestClient
from app.start import prepare
prepare()
from app.main import app
from app.auth import create_user,_new_session
from app.database import database
from app.config import settings
from tools.verify_recovery import verify_recovery
from jsonschema import Draft202012Validator
import json
from pathlib import Path

actors={}
for name,role in [('author','investigador'),('reviewer','supervisor'),('reader','auditor'),('outsider','investigador')]:
    user=create_user(str(uuid4())+'@example.invalid','Test-library-password-893472!','Synthetic '+name,role)
    actors[name]={'user':user,'headers':{'Authorization':'Bearer '+_new_session(user,Response())['access_token']}}
with database.connection() as connection:
    org_a=connection.execute("INSERT INTO public.organizations(name,identifier) VALUES('Library A',%s) RETURNING id",(str(uuid4()),)).fetchone()['id']
    org_b=connection.execute("INSERT INTO public.organizations(name,identifier) VALUES('Library B',%s) RETURNING id",(str(uuid4()),)).fetchone()['id']
    for name in actors:
        connection.execute('INSERT INTO public.memberships(user_id,organization_id,role) VALUES(%s,%s,%s)',
            (actors[name]['user']['id'],org_b if name=='outsider' else org_a,'member' if name=='reader' else 'admin'))
    lake=connection.execute("SELECT id FROM public.lakes WHERE name='Lago Panguipulli'").fetchone()['id']
    estimate=connection.execute('SELECT id FROM scientific.backprop_estimates WHERE lake_id=%s LIMIT 1',(lake,)).fetchone()['id']
    official=connection.execute('INSERT INTO dataset.datasets(id,name,organization_id) VALUES(%s,%s,%s) RETURNING id',
                                (uuid4(),'Synthetic official dataset; must remain intact',org_a)).fetchone()['id']
    connection.execute("INSERT INTO dataset.versions(id,dataset_id,version_number,status,state) VALUES(%s,%s,1,'PUBLISHED','PUBLISHED')",(uuid4(),official))
    dataset_before=connection.execute('SELECT to_jsonb(v) AS data FROM dataset.versions v ORDER BY id').fetchall()
metadata={'title':'Synthetic reference','author':None,'resource_type':'protocol','license':'CC0-1.0',
          'source_url':'https://example.invalid/reference','lake_id':str(lake),'visibility':'organization','description':'Pilot fixture, no environmental claims.'}
base='/api/v1/library/resources'
author=actors['author']['headers']
reviewer=actors['reviewer']['headers']
reader=actors['reader']['headers']
outsider=actors['outsider']['headers']

def ok(response,status=200):
    assert response.status_code==status,('Unexpected HTTP status',response.status_code)
    return response.json()

contract=json.loads(Path('contracts/openapi.json').read_text(encoding='utf8'))
def validate_response(response,path,method='get'):
    schema=contract['paths'][path][method]['responses'][str(response.status_code)]['content']['application/json']['schema']
    Draft202012Validator({**schema,'components':contract['components']}).validate(response.json())

with TestClient(app) as http:
    assert http.post(base,json={**metadata,'organization_id':str(org_a)}).status_code==401
    assert http.post(base,headers=reader,json={**metadata,'organization_id':str(org_a)}).status_code==403
    assert http.post(base,headers=outsider,json={**metadata,'organization_id':str(org_a)}).status_code==403
    created_response=http.post(base,headers=author,json={**metadata,'organization_id':str(org_a)})
    created=ok(created_response,201)
    validate_response(created_response,base,'post')
    resource,version=created['resource_id'],created['id']
    path=f'{base}/{resource}/versions/{version}'
    assert created['number']==1 and created['is_official_dataset'] is False
    assert http.get(path,headers=outsider).status_code==404
    assert ok(http.get(base,headers=outsider))['total']==0
    assert http.get(path,headers=reader).status_code==404
    assert http.post(path+'/reviews',headers=author,json={'expected_revision':1}).status_code==409
    def never_read():
        raise AssertionError('Unauthorized upload consumed a body')
        yield b''
    assert http.put(path+'/file?filename=ref.md&expected_revision=1',headers={**outsider,'Content-Type':'text/plain'},content=never_read()).status_code in {403,404}
    assert http.put(path+'/file?filename=ref.html&expected_revision=1',headers={**author,'Content-Type':'text/plain'},content=b'<h1>bad type</h1>').status_code==400
    content=b'# Synthetic reference\nSource and license: CC0-1.0.\n'
    uploaded=ok(http.put(path+'/file?filename=reference.md&expected_revision=1',headers={**author,'Content-Type':'text/plain'},content=content))
    assert uploaded['revision']==2 and uploaded['file']['checksum']==sha256(content).hexdigest()
    downloaded=http.get(path+'/file',headers=author)
    assert downloaded.content==content and downloaded.headers['x-content-sha256']==sha256(content).hexdigest()
    review=ok(http.post(path+'/reviews',headers=author,json={'expected_revision':2}),201)
    decision=f"/api/v1/library/reviews/{review['id']}/decision"
    assert http.post(decision,headers=author,json={'expected_revision':2,'decision':'approved','reason':'Self review denied'}).status_code==403
    assert http.post(decision,headers=outsider,json={'expected_revision':2,'decision':'approved','reason':'Foreign review denied'}).status_code in {403,404}
    approved=ok(http.post(decision,headers=reviewer,json={'expected_revision':2,'decision':'approved','reason':'Synthetic quality check complete'}))
    assert approved['status']=='approved'
    assert http.post(decision,headers=reviewer,json={'expected_revision':2,'decision':'rejected','reason':'Already resolved'}).status_code==409
    assert http.post(path+'/publish',headers=outsider,json={'expected_revision':2,'expected_selected_version_id':version}).status_code in {403,404}
    published=ok(http.post(path+'/publish',headers=author,json={'expected_revision':2,'expected_selected_version_id':version}))
    assert published['status']=='published' and published['published_by']==str(actors['author']['user']['id'])
    assert ok(http.get(path,headers=reader))['file']['checksum']==sha256(content).hexdigest()
    assert http.get(path+'/file',headers=outsider).status_code==404
    assert http.patch(path,headers=author,json={**metadata,'title':'Not allowed','expected_revision':2}).status_code==409
    assert http.put(path+'/file?filename=reference.md&expected_revision=2',headers={**author,'Content-Type':'text/plain'},content=b'new').status_code==409
    second=ok(http.post(f'{base}/{resource}/versions',headers=author,json={**metadata,'title':'Second draft'}),201)
    assert second['number']==2 and second['id']!=version
    reader_detail=ok(http.get(f'{base}/{resource}',headers=reader))
    assert reader_detail['id']==version and reader_detail['selected_version_id']==version
    assert second['id'] not in str(ok(http.get(base,headers=reader)))
    # A late approval of an earlier version never changes the selected draft.
    assert http.post(path+'/publish',headers=author,json={'expected_revision':2,'expected_selected_version_id':version}).status_code==409
    assert ok(http.get(f'{base}/{resource}',headers=author))['id']==second['id']
    assert ok(http.get(path,headers=author))['title']==metadata['title']
    # Reports resolve evidence on the server, reject mismatched dataset versions,
    # and keep private/organization reports out of foreign identifiers and lists.
    report_data={'organization_id':str(org_a),'estimate_id':str(estimate),'title':'<script>no execution</script>',
        'method':'MLP from persisted model','limitations':'Experimental; no toxicity or safe-water claim.',
        'resource_version_ids':[version],'visibility':'organization'}
    assert http.post('/api/v1/reports',headers=author,json={**report_data,'expected_dataset_version':'wrong-version'}).status_code==409
    report=ok(http.post('/api/v1/reports',headers=author,json=report_data),201)
    report_path='/api/v1/reports/'+report['id']
    assert report['payload']['references']['result']['id']==str(estimate)
    assert report['payload']['references']['model']['available']
    assert report['payload']['references']['dataset']['available']
    assert ok(http.get(report_path,headers=reader))['id']==report['id']
    assert http.get(report_path,headers=outsider).status_code==404
    assert ok(http.get('/api/v1/reports',headers=outsider))['items']==[]
    exported=http.get(report_path+'/export',headers=reader)
    assert exported.status_code==200 and '<script>' not in exported.text
    assert 'https://api-aquabloom.inf.uct.cl/api/v1/reports/' in exported.text
    index=ok(http.get(report_path+'/references',headers=reader))
    assert index['references']['scene']['available'] and 'processing' in index['missing_references']
    assert http.get(report_path+'/references/model',headers=reader).status_code==200
    private=ok(http.post('/api/v1/reports',headers=author,json={**report_data,'visibility':'private'}),201)
    assert http.get('/api/v1/reports/'+private['id'],headers=reader).status_code==404
    disposable_report=ok(http.post('/api/v1/reports',headers=author,json={**report_data,'visibility':'private'}),201)
    assert http.delete('/api/v1/reports/'+disposable_report['id'],headers=outsider).status_code==404
    assert http.delete('/api/v1/reports/'+disposable_report['id'],headers=author).status_code==204
    assert http.get('/api/v1/reports/'+disposable_report['id'],headers=author).status_code==404
    # Moderation is an org-admin decision with a minimal immutable audit event.
    resource_report=ok(http.post(path+'/reports',headers=reader,json={'reason':'Synthetic report for review'}),201)
    moderation='/api/v1/library/resource-reports/'+resource_report['id']+'/resolve'
    assert http.post(moderation,headers=outsider,json={'reason':'Not permitted'}).status_code in {403,404}
    resolved=ok(http.post(moderation,headers=reviewer,json={'reason':'Synthetic review complete; no issue found.'}))
    assert resolved['status']=='resolved' and resolved['resolved_by']==str(actors['reviewer']['user']['id'])
    audit=ok(http.get(f'{base}/{resource}/audit',headers=author))['items']
    assert {'review_approved','version_published','resource_report_resolved'}<={event['action'] for event in audit}
    assert all(event['correlation_id'] for event in audit)
    assert 'Synthetic report for review' not in str(audit)
    # Visible lake filter is applied before pagination.
    assert ok(http.get(base+'?lake_id='+str(lake),headers=reader))['total']==1
    assert ok(http.get(base+'?lake_id='+str(uuid4()),headers=reader))['total']==0
    validate_response(http.get(base,headers=reader),base)
    validate_response(http.get('/api/v1/lakes/'+str(lake)+'/estimates',headers=reader),'/api/v1/lakes/{lake_id}/estimates')
    validate_response(http.get(report_path,headers=reader),'/api/v1/reports/{report_id}')
    # The approval of an old pending review leaves a newer selected draft intact.
    older=ok(http.post(base,headers=author,json={**metadata,'organization_id':str(org_a),'visibility':'private'}),201)
    old_path=f"{base}/{older['resource_id']}/versions/{older['id']}"
    ok(http.put(old_path+'/file?filename=old.md&expected_revision=1',headers={**author,'Content-Type':'text/plain'},content=b'Older review fixture'))
    old_review=ok(http.post(old_path+'/reviews',headers=author,json={'expected_revision':2}),201)
    newer=ok(http.post(f"{base}/{older['resource_id']}/versions",headers=author,json=metadata),201)
    ok(http.post(f"/api/v1/library/reviews/{old_review['id']}/decision",headers=reviewer,
        json={'expected_revision':2,'decision':'approved','reason':'Review of the exact older version'}))
    assert ok(http.get(f"{base}/{older['resource_id']}",headers=author))['id']==newer['id']
    assert http.post(old_path+'/publish',headers=author,json={'expected_revision':2,'expected_selected_version_id':older['id']}).status_code==409
    # Concurrent creation never overwrites an earlier immutable version.
    def another_version(_):
        with TestClient(app) as parallel:
            return parallel.post(f'{base}/{resource}/versions',headers=author,json=metadata)
    with ThreadPoolExecutor(max_workers=2) as pool:
        concurrent=list(pool.map(another_version,range(2)))
    assert [response.status_code for response in concurrent]==[201,201]
    assert sorted(response.json()['number'] for response in concurrent)==[3,4]
    assert ok(http.get(path,headers=reader))['title']==metadata['title']
    latest=max((response.json() for response in concurrent),key=lambda version:version['number'])
    draft_file=f"{base}/{resource}/versions/{latest['id']}/file?filename=disposable.md&expected_revision=1"
    ok(http.put(draft_file,headers={**author,'Content-Type':'text/plain'},content=b'Disposable private draft'))
    draft_delete=f"{base}/{resource}/versions/{latest['id']}/file?expected_revision=2"
    assert http.delete(draft_delete,headers=author).status_code==204
    assert http.delete(path+'/file?expected_revision=2',headers=author).status_code==409
    # Sensitive org moderation requires personal MFA and a recent session in production.
    settings.environment='production'
    denied=http.post(moderation,headers=reviewer,json={'reason':'MFA required'})
    assert denied.status_code==403
    with database.connection() as connection:
        connection.execute("UPDATE public.auth_sessions SET mfa_verified=true,created_at=now()-interval '6 minutes' WHERE user_id=%s",
                           (actors['reviewer']['user']['id'],))
    assert http.post(moderation,headers=reviewer,json={'reason':'Recent authentication required'}).status_code==401
    with database.connection() as connection:
        connection.execute('UPDATE public.auth_sessions SET created_at=now() WHERE user_id=%s',(actors['reviewer']['user']['id'],))
    assert http.post(moderation,headers=reviewer,json={'reason':'Already resolved after MFA'}).status_code==409
    settings.environment='test'
    with database.connection() as connection:
        pilot_events=connection.execute("SELECT action,details FROM public.audit_logs WHERE resource_type='pilot_report'").fetchall()
        assert {'pilot_report_created','pilot_report_deleted'}<={event['action'] for event in pilot_events}
        assert all(set(event['details'])=={'correlation_id'} for event in pilot_events)
        connection.execute("INSERT INTO library.resource_reports(id,version_id,reported_by,reason) SELECT gen_random_uuid(),%s,%s,'Synthetic quota test' FROM generate_series(1,100)",
                           (version,actors['reader']['user']['id']))
    assert http.post(path+'/reports',headers=reader,json={'reason':'Quota exceeded'}).status_code==409
    with database.connection() as connection:
        account_key=sha256(('library:account:'+str(actors['author']['user']['id'])).encode()).hexdigest()
        connection.execute('UPDATE public.login_attempts SET attempts=60 WHERE key=%s',(account_key,))
    assert http.post(base,headers=author,json={**metadata,'organization_id':str(org_a)}).status_code==429
recovery=verify_recovery()
assert recovery['status']=='passed' and recovery['restored_sessions']==0
assert recovery['record_counts']['pilot_reports']>=2 and recovery['record_counts']['library_files']>=2
with database.connection() as connection:
    assert connection.execute('SELECT to_jsonb(v) AS data FROM dataset.versions v ORDER BY id').fetchall()==dataset_before
    assert connection.execute('SELECT count(*) AS n FROM library.versions WHERE resource_id=%s',(resource,)).fetchone()['n']==4
print('Library and reports: workflow, versions, isolation, files, audit, provenance and unchanged Dataset OK')
"""
    environment = {
        **os.environ,
        "DATABASE_URL": dsn,
        "ENVIRONMENT": "test",
        "STORAGE_ROOT": str(tmp_path),
        "JWT_SECRET": "library-test-signing-key-xxxxxxxxxxxxxxxxxxxxxxxxxxxx",
    }
    result = subprocess.run(
        [sys.executable, "-c", script], env=environment, capture_output=True, text=True
    )
    assert result.returncode == 0, result.stdout + result.stderr
