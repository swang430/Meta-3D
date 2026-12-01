"""换件后新执行重新选择来源，保留旧执行和未经过该部件的通路。"""
import copy
from datetime import datetime, timezone
from uuid import uuid4

import pytest
from tests.test_pc04a2_route_application import db_session, payload, confirm
from tests.test_pc04a2_route_freeze import launch, entries, legacy
from tests.test_pc04a2_route_eligibility import preview, real_capture
from tests.test_rf_chain_resolver import chamber, topology_two_chains, lab_profile
from tests.test_pc_04a_fixed_route_api import client, configured


@pytest.mark.asyncio
async def test_replaced_cable_blocks_old_capture_and_legacy_fallback(
        client, configured, topology_two_chains, real_capture, legacy, db_session, launch):
    capture = real_capture()
    adopted = confirm(client, configured, payload(client, configured, capture)).json()
    before = await launch()
    frozen = copy.deepcopy(before.config['route_calibration_freeze'])
    base = f'/api/v1/lab-profiles/{configured.id}/calibration-replacements'
    selection = dict(topology_id=str(topology_two_chains.id), revision=topology_two_chains.revision,
                     part='edge:conn_p0v')
    check = client.get(base+'/preview', params=selection)
    assert check.status_code == 200, check.text
    rows = {r['chain_id']:r['status'] for r in check.json()['routes']}
    assert rows == {'conn_p0v':'affected','conn_p0h':'unaffected'}
    body = dict(**selection, effective_at=datetime.now(timezone.utc).isoformat(),
                previous_part='旧馈线A', new_part='新馈线B', request_id=str(uuid4()), preview_digest=check.json()["digest"], confirmed=True)
    posted = client.post(base,json=body)
    assert posted.status_code == 201, posted.text
    assert client.post(base,json=body).json()['id'] == posted.json()['id']
    assert client.post(base,json={**body,'new_part':'另一条线'}).status_code == 409
    assert not preview(client, configured, capture).json()['eligibility']['eligible_for_adoption']
    # 已创建的执行在测量前重新核现场变化，原执行快照仍然保留。
    from app.services.mimo_ota.path_loss_preflight import evaluate_path_loss_preflight
    verdict = evaluate_path_loss_preflight(db_session,before,chamber_id=configured.chamber_config_id,
        frequency_mhz=2595,operating_mode='mimo_ota',precheck_strict_cal=True,channel_emulator_execution_mode='real')
    assert verdict.blocker and posted.json()['id'] in verdict.blocker
    assert verdict.application['status']=='not_applied'
    now = entries(await launch())
    assert now['conn_p0v']['source_kind'] == 'unavailable'
    assert now['conn_p0h']['source_id'] == str(legacy.id)
    assert entries(before)['conn_p0v']['source_id'] == adopted['id']
    db_session.refresh(before)
    assert before.config['route_calibration_freeze'] == frozen
    # 精确构造先换件、后采集的顺序，避免 SQLite 秒级时间戳藏起边界。
    from datetime import timedelta
    fresh = real_capture('-20', '-10')
    fresh.run_at = datetime.fromisoformat(body['effective_at']) + timedelta(microseconds=1)
    db_session.commit()
    replacement = confirm(client, configured, payload(client, configured, fresh))
    assert replacement.status_code == 201, replacement.text
    assert entries(await launch())['conn_p0v']['source_id'] == replacement.json()['id']
