"""P2-151：通过生产 HTTP 启动、查询、核对；只使用隔离库和模拟驱动。"""
from copy import deepcopy
from uuid import UUID, uuid4

import pytest

from app.models.diagnostic_run import DiagnosticRun
from app.models.instrument import InstrumentCategory, InstrumentConnection, InstrumentModel
from tests.test_rf_chain_resolver import chamber, topology_two_chains, lab_profile
from tests.test_pc_04a_fixed_route_api import configured, client
from tests.test_pc04a8_mock_safety import batch_mock, batch_body, batch_wait
from tests.test_pc06a1_batch_api import db_session, root, continuation
from tests.test_pc06a1_batch_plan import shared_switch


def automatic(topo):
    body = batch_body(topo, ('conn_p0v', 'conn_p0h'))
    body['auto_virtual_steps'] = True
    for ref in body['references']:
        ref['reference_antenna'] = '虚拟中心'
    return body


def preview(client, url, body):
    response = client.post(url + '/preview', json=body)
    assert response.status_code == 200, response.text
    return dict(body, preview_digest=response.json()['preview_digest'])


def test_legacy_preview_history_is_read_only(client, configured, db_session, topology_two_chains, batch_mock):
    from app.hal.propsim_f64 import RealPropsimF64Driver
    from app.hal.rs_fsva import fixed_route_spectrum_commands

    url = root(configured)
    body = preview(client, url, batch_body(topology_two_chains))
    ident = client.post(url, json=body, headers={'Idempotency-Key': str(uuid4())}).json()['job_id']
    path = url + '/' + ident
    waiting = batch_wait(client, path, 'waiting_manual')
    assert client.post(path + '/continue', json=continuation(waiting)).status_code == 200
    run = batch_wait(client, path, 'completed')['items'][0]['run_id']
    parent = db_session.get(DiagnosticRun, UUID(ident))
    child = db_session.get(DiagnosticRun, UUID(run))
    before = deepcopy(parent.sequence_evidence)
    before['extra']['route_calibration_batch']['request'].pop('auto_virtual_steps')
    parent.sequence_evidence = before
    old = deepcopy(child.sequence_evidence)
    raw = old['extra']['fixed_route_acquisition']
    raw['states'] = {key: raw['states'][key] for key in (
        'batch_job_id', 'lease_id', 'batch_item_id', 'batch_finalization_id', 'f64_control_released')}
    raw['request'].pop('mock_model', None)
    raw.pop('receive_cable_calibration', None)
    # 旧版 collect_fixed_route 的预览顺序；无应答、无真实停发凭据。
    tone = 'pc04_' + UUID(run).hex
    port = RealPropsimF64Driver._ce_port_to_output_num(raw['configuration']['chain']['ce_port'])
    hz = raw['request']['frequency_mhz'] * 1e6
    commands = [*RealPropsimF64Driver.calibration_tone_commands(str(port), tone, hz, raw['request']['requested_power_dbm']),
                f'OUTPut:MEASure:RESult:GET? {port},1', *fixed_route_spectrum_commands(hz),
                f'OUTPut:INTERFerence:STatus {tone},0', f'OUTPut:INTERFerence:REMove {tone}']
    raw['exchanges'] = [dict(raw['exchanges'][0], command=cmd, response=None) for cmd in commands]
    child.sequence_evidence = old
    db_session.commit()
    read = lambda: client.get(path + '/children', params={'run_ids': [run]})
    response = read()
    assert response.status_code == 200, response.text
    result = response.json()[0]
    assert result['batch_context']['legacy_preview_only'] and not result['batch_context']['finalized']
    assert result['result']['cleanup_confirmed'] is None and not result['formal_eligible']
    assert 'simulated_cleanup_confirmed' not in result['result']['states']
    db_session.refresh(parent)
    db_session.refresh(child)
    assert parent.sequence_evidence == before and child.sequence_evidence == old
    for change in (
        lambda r: r.pop('samples'),
        lambda r: r['samples'][0].update(received_dbm=-92.75),
        lambda r: r['states'].update(simulated_cleanup_confirmed=False),
        lambda r: r['states'].update(measurement_provenance=None),
        lambda r: r['states'].update(batch_finalization_id='other'),
        lambda r: r['request'].update(mock_model=None),
        lambda r: r['configuration']['binding']['runtime_driver'].update(simulated=False),
        lambda r: r['exchanges'][0].update(simulated=False),
        lambda r: r['exchanges'][0].update(response='1'),
        lambda r: r['exchanges'].pop(),
    ):
        damaged = deepcopy(old)
        change(damaged['extra']['fixed_route_acquisition'])
        child.sequence_evidence = damaged
        db_session.commit()
        assert read().status_code == 409


def test_same_request_one_batch(client, configured, db_session, topology_two_chains, batch_mock):
    url = root(configured)
    body = preview(client, url, batch_body(topology_two_chains))
    headers = {'Idempotency-Key': str(uuid4())}
    receipt = lambda: client.post(url + '/receipt', json=body, headers=headers)
    assert receipt().json()['state'] == 'unknown'
    assert db_session.query(DiagnosticRun).count() == 0
    first = client.post(url, json=body, headers=headers).json()
    ident = first['job_id']
    assert receipt().json()['state'] == 'committed' and receipt().json()['job_id'] == ident
    assert client.post(url, json=body, headers=headers).json()['job_id'] == ident
    assert db_session.query(DiagnosticRun).count() == 1
    assert client.post(url + '/receipt', json=dict(body, requested_power_dbm=-21), headers=headers).status_code == 409
    waiting = batch_wait(client, url + '/' + ident, 'waiting_manual')
    assert client.post(url + '/' + ident + '/continue', json=continuation(waiting)).status_code == 200
    final = batch_wait(client, url + '/' + ident, 'completed')
    # 老记录没有新字段，不能因此变成不同请求，也不能给它补上自动继续授权。
    parent = db_session.get(DiagnosticRun, UUID(ident))
    evidence = deepcopy(parent.sequence_evidence)
    evidence['extra']['route_calibration_batch']['request'].pop('auto_virtual_steps', None)
    parent.sequence_evidence = evidence
    db_session.commit()
    assert receipt().json()['job_id'] == final['job_id']
    assert client.post(url, json=dict(body, auto_virtual_steps=True), headers=headers).status_code == 409
    assert client.get(url, params={'compact': True}).json()[0]['plan'] is None


def test_compact_history_checks_frozen_items(client, configured, db_session, topology_two_chains, batch_mock):
    jobs, _ = batch_mock
    url = root(configured)
    body = preview(client, url, automatic(topology_two_chains))
    ident = client.post(url, json=body, headers={'Idempotency-Key': str(uuid4())}).json()['job_id']
    path = url + '/' + ident
    batch_wait(client, path + '/progress', 'completed')
    summary = client.get(url, params={'compact': True}).json()[0]
    assert summary['finalization_committed'] and summary['plan'] is None and len(summary['items']) == 2
    parent = db_session.get(DiagnosticRun, UUID(ident))
    original = jobs._payload(parent)
    for fault in ('truncated', 'reordered', 'duplicate', 'wrong_request', 'empty', 'no_items', 'bad_item', 'missing'):
        saved = deepcopy(original)
        items, frozen = saved['items'], saved['plan']['items']
        if fault == 'truncated':
            items.pop()
        elif fault == 'reordered':
            items.reverse()
        elif fault == 'duplicate':
            items[1]['item_id'] = frozen[1]['item_id'] = frozen[0]['item_id']
        elif fault == 'wrong_request':
            items[1]['request'] = items[0]['request']
        elif fault == 'empty':
            items.clear()
            frozen.clear()
        elif fault == 'no_items':
            del saved['plan']['items']
        elif fault == 'bad_item':
            frozen[1] = None
        else:
            del saved['plan']
        jobs._save_parent(parent, saved)
        db_session.commit()
        evidence = deepcopy(parent.sequence_evidence)
        response = client.get(url, params={'compact': True})
        assert response.status_code == 200
        record = response.json()[0]
        assert record['status'] == 'incomplete', fault
        assert not record['finalization_committed'] and record['f64_control_released'] is None
        db_session.refresh(parent)
        assert parent.sequence_evidence == evidence


async def test_receipt_during_validation_does_not_dispatch(db_session, configured, topology_two_chains, batch_mock):
    import asyncio
    from app.schemas.route_batch import BatchPlanRequest
    jobs, hal = batch_mock
    body = BatchPlanRequest.model_validate(batch_body(topology_two_chains))
    plan = jobs.build_batch_plan(db_session, configured.id, body, hal)
    request = body.model_copy(update={'preview_digest': plan.preview_digest})
    key = uuid4()
    task = asyncio.create_task(jobs.start(db_session, configured.id, request, idempotency_key=key))
    try:
        await asyncio.sleep(0)
        assert jobs.receipt(db_session, configured.id, request, key) == ('checking', None)
        with pytest.raises(jobs.single.AcquisitionBusy):
            await jobs.start(db_session, configured.id, request, idempotency_key=key)
        assert db_session.query(DiagnosticRun).count() == 0
        await task
        assert db_session.query(DiagnosticRun).filter_by(target_name=jobs.TARGET).count() == 1
    finally:
        if not task.done():
            task.cancel()
            await asyncio.gather(task,return_exceptions=True)
        await jobs.shutdown_route_batch_jobs()


@pytest.mark.parametrize('fault', ['none', 'cleanup', 'cancel', 'binding', 'real_exchange', 'real_binding',
                                   'real_analyzer', 'real_status', 'release_failed'])
def test_virtual_steps(client, configured, db_session, topology_two_chains, batch_mock, fault, monkeypatch):
    jobs, hal = batch_mock
    url = root(configured)
    body = preview(client, url, automatic(topology_two_chains))
    original = jobs.collect_fixed_route
    async def collect(ce, sa, result, **kwargs):
        await original(ce, sa, result, **kwargs)
        if fault == 'cleanup':
            result.states.pop('simulated_cleanup_confirmed')
        if fault == 'real_exchange':
            result.exchanges[0].simulated = False
        if fault == 'real_binding':
            result.configuration['binding']['execution_mode'] = 'real'
        if fault == 'real_analyzer':
            result.configuration['analyzer_binding']['driver_mode'] = 'real'
        if fault == 'real_status':
            result.status = 'completed'
        if fault == 'release_failed':
            result.states['f64_control_released'] = False
        if fault == 'cancel':
            jobs.request_cancel(UUID(result.states['batch_job_id']))
        if fault == 'binding':
            with jobs.SessionLocal() as db:
                db.query(InstrumentConnection).update({'endpoint': 'changed'})
                db.commit()
    monkeypatch.setattr(jobs, 'collect_fixed_route', collect)
    response = client.post(url, json=body, headers={'Idempotency-Key': str(uuid4())})
    assert response.status_code == 202, response.text
    path = url + '/' + response.json()['job_id']
    final = batch_wait(client, path + '/progress', {
        'none': 'completed', 'cleanup': 'cleanup_unconfirmed', 'cancel': 'cancelled', 'binding': 'paused_failure',
        'real_exchange': 'cleanup_unconfirmed', 'real_binding': 'cleanup_unconfirmed', 'real_analyzer': 'cleanup_unconfirmed',
        'real_status': 'cleanup_unconfirmed', 'release_failed': 'cleanup_unconfirmed',
    }[fault])
    assert 'plan' not in final and 'request' not in final['items'][0]
    ids = [item['run_id'] for item in final['items'] if item['run_id']]
    if fault != 'none':
        assert len(ids) == 1 and not final['items'][1]['virtual_step']
        return
    assert len(ids) == 2 and all(item['virtual_step'] for item in final['items'])
    assert final['finalization_committed'] and final['f64_control_released'] is None
    children = client.get(path + '/children', params={'run_ids': ids}).json()
    assert len(children) == 2
    for child in children:
        assert child['status'] == 'simulated' and child['result']['net_loss_db'] == 29
        assert child['result']['states']['batch_finalization_id'] == final['finalization_id']
    assert client.get(path + '/children', params={'run_ids': [str(uuid4())]}).status_code == 404
    # 固定通路历史同时显示本批两条记录，初读和观察退出后的复核各只需查一次父批。
    from sqlalchemy import event
    queries = []
    def observe(conn, cursor, statement, parameters, context, many):
        if 'FROM diagnostic_runs' in statement and response.json()['job_id'].replace('-', '') in parameters:
            queries.append(statement)
    engine = db_session.get_bind()
    event.listen(engine, 'before_cursor_execute', observe)
    try:
        history=client.get(f'/api/v1/lab-profiles/{configured.id}/fixed-route-acquisitions').json()
        assert {item['run_id'] for item in history} == set(ids)
        assert len(queries) <= 2
    finally:
        event.remove(engine, 'before_cursor_execute', observe)


def test_busy_before_dispatch_is_not_a_key_conflict(client, configured, topology_two_chains, batch_mock, db_session):
    jobs, _ = batch_mock
    url = root(configured)
    body = preview(client, url, batch_body(topology_two_chains))
    headers = {'Idempotency-Key': str(uuid4())}
    token = jobs.try_acquire_unsafe_diagnostic('busy-test')
    assert token
    try:
        response = client.post(url, json=body, headers=headers)
        assert response.status_code == 409
        assert response.json().get('code') == 'batch_not_started_busy'
        assert client.post(url + '/receipt', json=body, headers=headers).json()['state'] == 'unknown'
        assert db_session.query(DiagnosticRun).count() == 0
    finally:
        assert jobs.release_unsafe_diagnostic(token)
    assert client.post(url, json=body, headers=headers).status_code == 202
    conflict = client.post(url, json=dict(body, requested_power_dbm=-21), headers=headers)
    assert conflict.status_code == 409 and 'code' not in conflict.json()


def test_virtual_steps_require_explicit_single_position(client, configured, topology_two_chains, batch_mock):
    url = root(configured)
    body = automatic(topology_two_chains)
    for invalid in [dict(body, auto_virtual_steps=1), dict(body, mock_inputs=None),
                    dict(batch_body(topology_two_chains, ('conn_p0v', 'conn_p0h')), auto_virtual_steps=True)]:
        assert client.post(url + '/preview', json=invalid).status_code == 422
    stale = preview(client, url, dict(body, auto_virtual_steps=False))
    assert client.post(url, json=dict(stale, auto_virtual_steps=True),
                       headers={'Idempotency-Key': str(uuid4())}).status_code == 422


def test_switch_never_auto_advances(client, configured, db_session, shared_switch, batch_mock):
    from app.hal.rf_switch import MockRfSwitch
    from tests.test_pc04a11_auto_mock import set_policy
    set_policy(db_session, configured, 'mock')
    batch_mock[1].drivers['rfSwitch'] = MockRfSwitch('switch', {})
    body = batch_body(shared_switch[0], ('ov',))
    preview(client, root(configured), body)
    assert client.post(root(configured) + '/preview', json=dict(body, auto_virtual_steps=True)).status_code == 422


def test_inactive_unrelated(client, configured, db_session, topology_two_chains, batch_mock):
    from app.services.calibration.configuration_scope import build_calibration_scope
    category = InstrumentCategory(category_key='signalGenerator', category_name='外置信号源', driver_mode='auto', is_active=False)
    db_session.add(category)
    db_session.flush()
    model = InstrumentModel(category_id=category.id, model='SMW200A', vendor='test', capabilities={})
    db_session.add(model)
    db_session.flush()
    category.selected_model_id = model.id
    db_session.add(InstrumentConnection(category_id=category.id, endpoint='192.0.2.25', created_by='test'))
    configured.instrument_bindings = [*configured.instrument_bindings, dict(category_id=str(category.id),
        instrument_model_id=str(model.id), connection_endpoint='192.0.2.25', driver_mode='auto')]
    db_session.commit()
    formal = build_calibration_scope(db_session, configured.id)
    assert formal.configuration_complete is False
    url = root(configured)
    body = preview(client, url, automatic(topology_two_chains))
    response = client.post(url, json=body, headers={'Idempotency-Key': str(uuid4())})
    assert response.status_code == 202, response.text
    assert '外置信号源' in str(response.json()['plan']['items'][0]['configuration_scope']['warnings'])
    batch_wait(client, url + '/' + response.json()['job_id'], 'completed')
    assert build_calibration_scope(db_session, configured.id) == formal
    db_session.query(InstrumentCategory).filter_by(category_key='signalAnalyzer').update({'is_active': False})
    db_session.commit()
    assert client.post(url + '/preview', json=automatic(topology_two_chains)).status_code == 422


def test_model_lists_each_missing_route(client, configured, topology_two_chains, batch_mock):
    body = dict(automatic(topology_two_chains), mock_model='full_route_v1', mock_inputs=None)
    for ref in body['references']:
        ref.update(receive_cable_loss_db=None, receive_cable_source=None)
    response = client.post(root(configured) + '/preview', json=body)
    assert response.status_code == 422
    detail = response.json()['detail']
    assert all(label in detail for label in ['conn_p0v', 'conn_p0h', '2595', '空气段', '接收线缆'])
    for chain, probe in [('conn_p0v', 'probe_0_v'), ('conn_p0h', 'probe_0_h')]:
        line = next(line for line in detail.splitlines() if chain in line)
        assert probe in line and '模拟增益' in line and '空气段' in line


@pytest.mark.parametrize('fault',['frequency','analyzer'])
def test_preview_rejects_start_constraints(client, configured, topology_two_chains, batch_mock, db_session, chamber, fault):
    body=automatic(topology_two_chains)
    if fault=='frequency':
        frequency=chamber.freq_max_mhz+1
        body['frequencies_mhz']=[frequency]
        for row in body['references']+body['mock_inputs']:
            row['frequency_mhz']=frequency
    else:
        sa=db_session.query(InstrumentCategory).filter_by(category_key='signalAnalyzer').one()
        db_session.get(InstrumentModel,sa.selected_model_id).model='unsupported'
        db_session.commit()
    response=client.post(root(configured)+'/preview',json=body)
    assert response.status_code==422
    assert ('频段' if fault=='frequency' else 'FSVA3000') in response.json()['detail']
    assert db_session.query(DiagnosticRun).count()==0
