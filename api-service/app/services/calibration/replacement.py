"""按登记时的物理接线核对换件影响，只用于新采用及新执行。"""
from datetime import datetime, timezone

from sqlalchemy import update

from app.models.chamber import ChamberConfiguration
from app.models.lab_profile import LabProfile
from app.models.route_calibration import CalibrationReplacement, RouteCalibrationApplication, RouteCalibrationSelection
from app.models.switch_topology import SwitchTopology
from app.services.calibration.route_calibration import list_individual_route_selections


def lock_chamber(db, chamber_id, *, writing):
    """正式选源与登记在同一个暗室上排序，事务提交后释放。"""
    if db.get_bind().dialect.name == 'sqlite':
        db.execute(update(ChamberConfiguration).where(ChamberConfiguration.id == chamber_id)
                   .values(id=ChamberConfiguration.id, updated_at=ChamberConfiguration.updated_at).execution_options(synchronize_session=False))
    else:
        db.query(ChamberConfiguration.id).filter_by(id=chamber_id).with_for_update(read=not writing).one()


def preview_impact(db, lab_id, topology_id, revision, part):
    lab = db.get(LabProfile, lab_id)
    graph = db.get(SwitchTopology, topology_id)
    if not lab or not lab.is_active or not graph or not graph.is_active or graph.chamber_id != lab.chamber_config_id:
        raise ValueError('请选择本实验室当前暗室的活动接线图')
    if graph.revision != revision:
        raise ValueError('接线图已变更，请刷新后重新预览')
    kind, _, key = part.partition(':')
    parts = graph.connections if kind == 'edge' else graph.nodes if kind == 'node' else []
    selected = next((item for item in parts if item['id'] == key), None)
    if selected is None:
        raise ValueError('接线图中找不到所选部件')
    ref_part = (selected.get('type') in {'reference_antenna','receive_cable','air_path','signal_analyzer'}
                or selected.get('connection_scope') == 'calibration'
                or (selected.get('params') or {}).get('connection_scope') == 'calibration'
                or any(mode['id']=='calibration' and key in mode.get('active_connections',[]) for mode in graph.operating_modes) and kind=='edge')
    # 采用时冻结的参考件说明和已扣除线损只从采用原文读取。
    applications = (db.query(RouteCalibrationApplication).join(RouteCalibrationSelection,
        RouteCalibrationSelection.application_id==RouteCalibrationApplication.id)
        .filter(RouteCalibrationSelection.lab_profile_id==lab_id,
                RouteCalibrationSelection.topology_id==topology_id).all())
    from app.models.emquest_calibration import EmquestRouteAdoption, EmquestRouteSelection
    emquest_adoptions = (db.query(EmquestRouteAdoption).join(EmquestRouteSelection,
        EmquestRouteSelection.adoption_id==EmquestRouteAdoption.id)
        .filter(EmquestRouteSelection.lab_profile_id==lab_id,
                EmquestRouteSelection.topology_id==topology_id).all())
    routes, warnings = [], []
    for mode in graph.operating_modes:
        if mode['id'] == 'calibration':
            continue
        try:
            paths = list_individual_route_selections(db, lab_id, topology_id, mode['id'])
        except (LookupError, ValueError) as exc:
            warnings.append(f'{mode["name"]}的接线范围待核对：{exc}')
            continue
        for path in paths:
            normal = path.connection_ids if kind == 'edge' else path.node_ids
            reference = path.calibration_connection_ids if kind == 'edge' else path.calibration_node_ids
            owners = [c.get('loss_owner_connection_id') for c in path.connections+path.calibration_connections]
            if key in normal:
                status, reason = 'affected', '测试接线经过所选部件'
            elif key in reference:
                status, reason = 'affected', '校准时使用了这段参考接线，请核对原测量已扣除的补偿'
            elif kind == 'edge' and key in owners:
                status, reason = 'affected', '该通路的损耗来自所选接线'
            elif ref_part and not path.calibration_connection_ids:
                status, reason = 'unknown', '缺少参考接线记录，无法确认是否用过该部件'
            else:
                status, reason = 'unaffected', '所存测试与参考接线均未经过该部件'
            sources = []
            for application in applications:
                saved = application.record
                snapshot = saved.get('selection_snapshot', {})
                if snapshot.get('chain_id') != path.chain_id or snapshot.get('operating_mode') != mode['id']:
                    continue
                reference_data = saved.get('reference_snapshot', {})
                sources.append(dict(application_id=str(application.id), frequency_mhz=saved.get('frequency_mhz'),
                    reference=reference_data.get('receive_cable_source'), deducted_db=reference_data.get('receive_cable_loss_db')))
                if status=='unaffected' and snapshot.get('route_digest')!=path.route_digest:
                    status, reason = 'unknown', '采用时的接线与现图不同，旧测量的部件范围待核对'
            for adoption in emquest_adoptions:
                saved = adoption.record
                snapshot = saved.get('selection_snapshot', {})
                if snapshot.get('chain_id') != path.chain_id or snapshot.get('operating_mode') != mode['id']:
                    continue
                sources.append(dict(application_id=str(adoption.id), frequency_mhz=saved.get('frequency_mhz'),
                    reference=f"EMQuest 导入 {saved.get('import_filename')} ({str(saved.get('import_sha256') or '')[:12]})",
                    deducted_db=None))
                if status=='unaffected' and snapshot.get('route_digest')!=path.route_digest:
                    status, reason = 'unknown', '采用时的接线与现图不同，旧导入记录的部件范围待核对'
            sources.sort(key=lambda row:row['application_id'])
            routes.append(dict(mode=mode['id'], chain_id=path.chain_id, digest=path.route_digest,
                               ce_port=path.ce_port, probe_id=path.probe_id, polarization=path.polarization,
                               status=status, reason=reason, sources=sources))
    if not any(row['status']=='affected' for row in routes):
        warnings.append('保存的接线没有指向该部件的通路，请补核实际范围。')
        for row in routes:
            row.update(status='unknown', reason='所选部件与现有通路的对应关系待核对')
    return dict(routes=routes, warnings=warnings)


def current_events(db, chamber_id):
    return db.query(CalibrationReplacement).filter_by(chamber_id=chamber_id).all()


def replacement_conflict(events, topology_id, mode, chain_id, digest, measured_at):
    """在旧测量与新执行之间生效的换件，不能由较晚的确认时间消除。"""
    if measured_at is not None and measured_at.tzinfo is None:
        measured_at = measured_at.replace(tzinfo=timezone.utc)
    now = datetime.now(timezone.utc)
    for event in events:
        effective = datetime.fromisoformat(event.request['effective_at'])
        if effective > now or (measured_at is not None and measured_at > effective):
            continue
        rows = [r for r in event.impact['routes'] if str(event.topology_id)==str(topology_id)
                and r['mode']==mode and r['chain_id']==chain_id and r['digest']==digest]
        if len(rows)!=1 or rows[0]['status']=='unknown':
            return 'replacement_scope_unknown', event
        if rows[0]['status']=='affected':
            return 'component_replaced', event
    return None


def replacement_reason(events, topology_id, mode, chain_id, digest, measured_at):
    conflict = replacement_conflict(events, topology_id, mode, chain_id, digest, measured_at)
    return conflict[0] if conflict else None


def describe_conflict(chain_id, conflict):
    reason, event = conflict
    action = ('接线经过更换的部件，须复测' if reason == 'component_replaced' else
              '缺少与该登记一致的接线图、模式或通路记录，请核对实际接线')
    return (f"通路 {chain_id}：{action}。换件登记 {event.id}，"
            f"{event.request['previous_part']} → {event.request['new_part']}，生效时间 {event.request['effective_at']}。")
