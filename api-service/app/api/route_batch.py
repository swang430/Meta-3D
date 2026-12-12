"""实验室隔离的逐通路批采集；预览零I/O，取消仅提交请求。"""
from uuid import UUID

from fastapi import APIRouter, Depends, Header, HTTPException, Query
from fastapi.responses import JSONResponse
from pydantic import ValidationError
from sqlalchemy.orm import Session

from app.db.database import get_db
from app.models.diagnostic_run import DiagnosticRun
from app.models.lab_profile import LabProfile
from app.schemas.route_batch import (BatchPlanRequest, BatchPlan, BatchContinueRequest, BatchJobRecord,
    BatchProgress, BatchReceipt, BatchStartConflict, BatchJobItem, BatchSwitchStep)
from app.schemas.fixed_route_acquisition import FixedRouteRecord
from app.services.calibration import route_batch_jobs as jobs
from app.services.calibration.fixed_route_jobs import AcquisitionBusy
from app.services.calibration.route_batch_plan import build_batch_plan
from app.services.calibration.route_calibration import RouteScopeConflict
from app.services.instrument_hal_service import get_hal_service

router=APIRouter(prefix='/lab-profiles',tags=['拓扑逐通路批采集'])
BASE='/{lab_profile_id}/route-calibration-batches'


def _lab(db,lab_id):
    if db.get(LabProfile,lab_id) is None:
        raise HTTPException(404,'实验室配置不存在')


def _row(db,lab_id,job_id):
    row=db.query(DiagnosticRun).filter_by(id=job_id,lab_profile_id=lab_id,
        target_name=jobs.TARGET,kind='scpi_sequence').one_or_none()
    if row is None:
        raise HTTPException(404,'本实验室中没有此批记录')
    return row


def _matches_frozen_items(value):
    """精简历史会裁去计划；不能用剩余进度项自证完整。"""
    plan=value.get('plan')
    frozen=plan.get('items') if isinstance(plan,dict) else None
    if not isinstance(frozen,list) or not frozen or len(frozen)!=len(value['items']):
        return False
    seen=set()
    for expected,actual in zip(frozen,value['items']):
        ident=actual.get('item_id')
        if (not isinstance(ident,str) or not ident.strip() or ident in seen or
                not isinstance(expected,dict) or expected.get('item_id')!=ident or
                not isinstance(expected.get('request'),dict) or expected['request']!=actual.get('request')):
            return False
        seen.add(ident)
    return True


def _record(db,row, *, compact=False):
    """序列化缺损历史只显示unknown，不重建计划或释放证明。"""
    try:
        value=jobs.read_record(db,row)
        if not compact:
            return BatchJobRecord.model_validate(value)
        if _matches_frozen_items(value):
            return BatchJobRecord.model_validate({**value,'plan':None})
    except LookupError as exc:
        raise HTTPException(404,str(exc)) from exc
    except ValidationError:
        pass  # 与清单不一致一样，返回未核实记录。
    return BatchJobRecord(job_id=row.id,lab_id=row.lab_profile_id,status='incomplete',
        finalization_committed=False,f64_control_released=None,items=[],error='批审计记录缺损，需现场核验')


@router.post(BASE+'/preview',response_model=BatchPlan)
def preview(lab_profile_id: UUID,request: BatchPlanRequest,db: Session=Depends(get_db)):
    try:
        return build_batch_plan(db,lab_profile_id,request,get_hal_service())
    except RouteScopeConflict as exc:
        raise HTTPException(409,str(exc)) from exc
    except LookupError as exc:
        raise HTTPException(404,str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(422,str(exc)) from exc


@router.post(BASE,response_model=BatchJobRecord,status_code=202,responses={409:{"model":BatchStartConflict}})
async def start(lab_profile_id: UUID,request: BatchPlanRequest,
        idempotency_key: UUID=Header(alias='Idempotency-Key'),db: Session=Depends(get_db)):
    _lab(db,lab_profile_id)
    try:
        value=await jobs.start(db,lab_profile_id,request,idempotency_key=idempotency_key)
        return _record(db,_row(db,lab_profile_id,UUID(value['job_id'])))
    except jobs.BatchNotStartedBusy as exc:
        refusal=BatchStartConflict(detail=str(exc),code='batch_not_started_busy')
        return JSONResponse(status_code=409,content=refusal.model_dump())
    except (AcquisitionBusy,RouteScopeConflict) as exc:
        raise HTTPException(409,str(exc)) from exc
    except LookupError as exc:
        raise HTTPException(404,str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(422,str(exc)) from exc


@router.get(BASE,response_model=list[BatchJobRecord])
def history(lab_profile_id: UUID,limit: int=Query(20,ge=1,le=100),db: Session=Depends(get_db),compact: bool=False):
    _lab(db,lab_profile_id)
    rows=db.query(DiagnosticRun).filter_by(lab_profile_id=lab_profile_id,target_name=jobs.TARGET,
        kind='scpi_sequence').order_by(DiagnosticRun.run_at.desc(),DiagnosticRun.id.desc()).limit(limit).all()
    return [_record(db,row,compact=compact) for row in rows]


@router.post(BASE+'/receipt',response_model=BatchReceipt)
def receipt(lab_profile_id: UUID,request: BatchPlanRequest,
        idempotency_key: UUID=Header(alias='Idempotency-Key'),db: Session=Depends(get_db)):
    """只读核对原请求；使用请求体，避免将整份样本放进网址。"""
    try:
        state,row=jobs.receipt(db,lab_profile_id,request,idempotency_key)
    except ValueError as exc:
        raise HTTPException(409,str(exc)) from exc
    return BatchReceipt(lab_id=lab_profile_id,idempotency_key=idempotency_key,state=state,
        job_id=row.id if row else None)


@router.get(BASE+'/{job_id}/progress',response_model=BatchProgress)
def lightweight_progress(lab_profile_id: UUID,job_id: UUID,db: Session=Depends(get_db)):
    row=_row(db,lab_profile_id,job_id)
    try:
        return BatchProgress.model_validate(jobs.read_record(db,row))
    except LookupError as exc:
        raise HTTPException(404,str(exc)) from exc
    except ValidationError as exc:
        raise HTTPException(409,'批次进度缺损，请重新核对') from exc


def _legacy_preview_only(parent, value, raw, record):
    """只读识别旧 collect_fixed_route 的合成样本预览；不推断仪器清理。"""
    from app.hal.propsim_f64 import RealPropsimF64Driver
    from app.hal.rs_fsva import fixed_route_spectrum_commands

    result = record.result
    try:
        if not (parent.success and not parent.error_message and value['status'] == 'completed'
                and not value.get('error') and value['cancel_requested'] is False
                and value['persistence_failed'] is False and value['finalization_committed'] is True
                and value['f64_control_released'] is None and value['all_started_cleanup_confirmed'] is False
                and record.batch_context and not record.batch_context.active
                and isinstance(value['request'], dict) and 'auto_virtual_steps' not in value['request']
                and raw['version'] == 2 and 'receive_cable_calibration' not in raw
                and 'mock_model' not in raw['request'] and result.request.mock_input is not None
                and raw['simulation_input_source'] == 'operator_supplied_synthetic'
                and set(raw['states']) == {'batch_job_id','batch_item_id','lease_id',
                                           'batch_finalization_id','f64_control_released'}):
            return False
        # 旧版逐个复制自备样本，仅附加主机时间；不能用缺损或改过的结果代替。
        supplied = [sample.model_dump() for sample in result.request.mock_input.samples]
        if [sample.model_dump(exclude={'host_time'}) for sample in result.samples] != supplied:
            return False
        config = raw['configuration']
        binding = config['binding']
        if not (binding['execution_mode'] == 'simulated' and binding['runtime_driver']['simulated'] is True
                and config['analyzer_binding']['driver_mode'] in ('mock','auto') and config['chain']['ce_port']):
            return False
        port = RealPropsimF64Driver._ce_port_to_output_num(config['chain']['ce_port'])
        tone = 'pc04_' + record.run_id.hex
        hz = result.request.frequency_mhz * 1e6
        # 与旧采集器一致：F64 User Reference §20.4.5.22、§20.4.9.3/.2。
        # 仅比较预览文本；不建立连接，也不将命令当作成功回执。
        expected = [
            *RealPropsimF64Driver.calibration_tone_commands(port, tone, hz, result.request.requested_power_dbm),
            f'OUTPut:MEASure:RESult:GET? {port},1', *fixed_route_spectrum_commands(hz),
            f'OUTPut:INTERFerence:STatus {tone},0', f'OUTPut:INTERFerence:REMove {tone}']
        return ([e['command'] for e in raw['exchanges']] == expected
                and all(e['response'] is None for e in raw['exchanges']))
    except (KeyError, TypeError, ValueError):
        return False


@router.get(BASE+'/{job_id}/children',response_model=list[FixedRouteRecord])
def children(lab_profile_id: UUID,job_id: UUID,run_ids: list[UUID]=Query(min_length=1,max_length=100),
             db: Session=Depends(get_db)):
    """同次读取只解析一次所属父批；不合并其它批次，不从旧缓存推断最终身份。"""
    parent=_row(db,lab_profile_id,job_id)
    try:
        value=jobs._payload(parent,readonly=True)
    except ValueError as exc:
        raise HTTPException(409,'批次记录损坏，无法核对子项') from exc
    parents={(lab_profile_id,job_id):value}
    started=[item for item in value['items'] if item.get('run_id')]
    by_run={item['run_id']:item for item in started}
    if len(set(run_ids))!=len(run_ids) or any(str(ident) not in by_run for ident in run_ids):
        raise HTTPException(404,'本批次中没有对应的唯一采集记录')
    if len(by_run)!=len(started):
        raise HTTPException(409,'批次中有重复的采集记录')
    rows=db.query(DiagnosticRun).filter_by(lab_profile_id=lab_profile_id,target_name=jobs.single.TARGET,
        kind='scpi_sequence').filter(DiagnosticRun.id.in_(run_ids)).all()
    if len(rows)!=len(run_ids):
        raise HTTPException(404,'本批次采集记录不完整')
    records=[]
    frozen=None
    for row in rows:
        context=jobs.batch_child_context(db,row,parents=parents)
        if not context or context.get('job_id')!=str(job_id):
            raise HTTPException(409,'采集记录与本批次不一致')
        # 精简历史没有计划，轻量进度没有最新开关回执；从同次读取的原批次核对。
        progress=by_run[str(row.id)]
        raw=row.sequence_evidence['extra']['fixed_route_acquisition']
        item=None
        if progress['status']=='simulated' or raw.get('status')=='simulated':
            try:
                if frozen is None:
                    if not _matches_frozen_items(value):
                        raise ValueError
                    frozen={item['item_id']:item for item in value['plan']['items']}
                item=BatchJobItem.model_validate(progress)
                steps=[BatchSwitchStep.model_validate(step) for step in frozen[item.item_id]['switch_steps']]
                if not row.success or not jobs.simulation_evidence_matches(raw,job_id,item,steps):
                    raise ValueError
            except (ValueError,KeyError,TypeError) as exc:
                raise HTTPException(409,'模拟采集的原始记录或开关回执与批次不一致') from exc
        record=jobs.single.record(row,batch_context=context)
        if not record.result or (value.get('finalization_committed') and (
                not value.get('finalization_id') or
                value['finalization_id']!=record.result.states.get('batch_finalization_id'))):
            raise HTTPException(409,'采集记录与最终提交编号不一致')
        if record.status=='simulated':
            if item is None or record.result.request!=item.request:
                raise HTTPException(409,'模拟请求与批次不一致')
            if not jobs._simulation_cleanup_confirmed(record.result):
                if not _legacy_preview_only(parent, value, raw, record):
                    raise HTTPException(409,'模拟仪器来源或清理状态未核实')
                record.batch_context.legacy_preview_only = True
        records.append(record)
    return records


@router.get(BASE+'/{job_id}',response_model=BatchJobRecord)
def progress(lab_profile_id: UUID,job_id: UUID,db: Session=Depends(get_db)):
    return _record(db,_row(db,lab_profile_id,job_id))


@router.post(BASE+'/{job_id}/continue',response_model=BatchJobRecord)
async def continue_job(lab_profile_id: UUID,job_id: UUID,request: BatchContinueRequest,db: Session=Depends(get_db)):
    row=_row(db,lab_profile_id,job_id)
    try:
        jobs.continue_job(db,lab_profile_id,job_id,**request.model_dump())
    except AcquisitionBusy as exc:
        raise HTTPException(409,str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(422,str(exc)) from exc
    return _record(db,row)


@router.post(BASE+'/{job_id}/cancel',response_model=BatchJobRecord)
async def cancel(lab_profile_id: UUID,job_id: UUID,db: Session=Depends(get_db)):
    row=_row(db,lab_profile_id,job_id)
    try:
        jobs.request_cancel(job_id)
    except AcquisitionBusy as exc:
        raise HTTPException(409,str(exc)) from exc
    return _record(db,row)
