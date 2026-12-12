"""从本实验室冻结证据生成演练报告。不查现用接线或驱动，不参与采用、补偿或证书。"""
import csv
import math
import re
from datetime import datetime, timezone
from io import BytesIO, StringIO
from typing import Literal
from uuid import UUID
from xml.sax.saxutils import escape

from fastapi import HTTPException
from pydantic import BaseModel
from sqlalchemy import literal, or_, select, union_all

from app.hal.propsim_f64 import RealPropsimF64Driver
from app.hal.rs_fsva import FsvaScpi
from app.models.diagnostic_run import DiagnosticRun
from app.models.vrt_conducted_rehearsal import VrtConductedRehearsal
from app.schemas.route_batch import BatchJobRecord
from app.services.calibration import route_batch_jobs as jobs
from app.services.calibration.fixed_route_acquisition import calculate_sample_losses
from app.services.calibration.fixed_route_simulation import model_quantities
from app.services.calibration.route_batch_plan import _digest
from app.services.road_test.conducted_rehearsal import load_rehearsal

Kind = Literal["batch", "conducted"]
NOTICE = "模拟演练，非实测，不是校准证书"


class RehearsalSample(BaseModel):
    received_dbm: float
    source_before_dbm: float | None = None
    source_after_dbm: float | None = None
    host_time: datetime | None = None


class RehearsalRow(BaseModel):
    label: str
    frequency_mhz: float
    input_source: str
    input_label: str
    loss_db: float | None
    samples: list[RehearsalSample]
    # 通路的接收线缆损耗与传导的本次模拟输入不是同一量。
    run_id: UUID | None = None
    chain_id: str | None = None
    reference_antenna: str | None = None
    requested_power_dbm: float | None = None
    receive_cable_loss_db: float | None = None
    receive_cable_source: str | None = None
    expected_loss_db: float | None = None
    sample_std_db: float | None = None
    cable_id: str | None = None
    input_loss_db: float | None = None


class RehearsalSummary(BaseModel):
    kind: Kind
    id: UUID
    lab_id: UUID
    created_at: datetime
    status: str = "incomplete"
    completed: int = 0
    total: int | None = None
    complete: bool = False
    formal_eligible: Literal[False] = False
    reason: str | None = None


class RehearsalPage(BaseModel):
    total: int
    items: list[RehearsalSummary]


class RehearsalDetail(RehearsalSummary):
    notice: str = NOTICE
    scope: str = ""
    method: str
    source: str | None = None
    rows: list[RehearsalRow]


def _utc(value):
    return value.astimezone(timezone.utc) if value.tzinfo else value.replace(tzinfo=timezone.utc)


def _batch_filter(lab_id):
    # 常规批（即使驱动恰为模拟）没有明确的演练输入，不列为演练记录。
    return (DiagnosticRun.lab_profile_id == lab_id, DiagnosticRun.kind == "scpi_sequence",
            DiagnosticRun.target_name == jobs.TARGET,
            or_(DiagnosticRun.params["mock_model"].as_string() == "full_route_v1",
                DiagnosticRun.params["mock_inputs"][0]["chain_id"].as_string().is_not(None)))


def history(db, lab_id, offset, limit):
    # 先分页编号，避免把整库冻结清单、凭据与样本一起载入。时间相同时按类型和编号稳定排序。
    cable = VrtConductedRehearsal
    index = union_all(
        select(DiagnosticRun.run_at.label("at"), literal("batch").label("kind"),
               DiagnosticRun.id).where(*_batch_filter(lab_id)),
        select(cable.created_at, literal("conducted"), cable.id).where(cable.lab_id == lab_id),
    ).subquery()
    page = db.query(index).order_by(index.c.at.desc(), index.c.kind, index.c.id.desc())
    entries = page.offset(offset).limit(limit).all()
    return RehearsalPage(total=page.order_by(None).count(), items=[
        RehearsalSummary.model_validate(detail(db, lab_id, row.kind, row.id), from_attributes=True)
        for row in entries
    ])


def detail(db, lab_id, kind, record_id):
    if kind == "conducted":
        return _conducted(db, lab_id, record_id)
    parent = db.query(DiagnosticRun).filter(*_batch_filter(lab_id), DiagnosticRun.id == record_id).one_or_none()
    if not parent:
        raise HTTPException(404, "本实验室没有这条通路演练记录。")
    report = RehearsalDetail(
        kind=kind, id=record_id, lab_id=lab_id, created_at=_utc(parent.run_at), rows=[],
        method="每个样本取源端前后功率的均值，减去接收功率和接收线缆损耗，再对各样本求均值。期望值不参与计算。",
    )
    try:
        _batch(db, parent, report)
    except (ValueError, TypeError, KeyError, AttributeError, OverflowError):
        report.reason = "批次清单或来源缺损，无法核对完整范围。"
    return report


def _conducted(db, lab_id, record_id):
    saved = db.query(VrtConductedRehearsal).filter_by(id=record_id, lab_id=lab_id).one_or_none()
    if not saved:
        raise HTTPException(404, "本实验室没有这条传导演练记录。")
    report = RehearsalDetail(
        kind="conducted", id=record_id, lab_id=lab_id, created_at=_utc(saved.created_at), rows=[],
        method="虚拟参考功率 0 dBm 减去五个接收样本的算术均值（按 dBm 计算）。仅含物理电缆，不含模拟器内部信道。",
    )
    try:
        data = load_rehearsal(db, lab_id, record_id)
    except HTTPException as exc:
        if exc.status_code != 409:
            raise
        report.reason = exc.detail
        return report
    report.source = data["source"]
    scope = data["scope"]
    asset = scope.get("asset") if isinstance(scope.get("asset"), dict) else {}
    report.scope = (f'场景：{scope.get("scenario_id") or "未记录"} · 工程：{asset.get("name") or "未记录"} · '
                    f'接线：{scope.get("topology_id") or "未记录"} · 带宽 {data["bandwidth_mhz"]:g} MHz\n'
                    f'工程文件摘要（SHA-256）：{asset.get("sha256") or "未记录"}\n演练摘要：{data["sha256"]}')
    report.total = len(data["rows"])
    for row in data["rows"]:
        if (row["source"] == "missing" or row["loss_db"] is None or row["input_loss_db"] is None
                or len(row["samples_dbm"]) != 5):
            continue
        start, end = ("基站", "仿真器输入") if row["segment"] == "tx" else ("仿真器输出", "终端")
        label = f'{start} {row["source_port"]} → {end} {row["target_port"]} · {row["cable_id"]}'
        report.rows.append(RehearsalRow(
            label=label, frequency_mhz=data["frequency_mhz"], cable_id=row["cable_id"],
            input_source=row["source"], input_label="拓扑设定" if row["source"] == "topology" else "手填模拟值",
            input_loss_db=row["input_loss_db"], loss_db=row["loss_db"],
            samples=[RehearsalSample(received_dbm=v) for v in row["samples_dbm"]],
        ))
    report.completed = len(report.rows)
    if report.completed == report.total:
        report.complete, report.status = True, "completed"
    else:
        report.reason = "传导演练的样本、损耗或来源不完整。"
    return report


def _same_inputs(request, plan):
    """预览摘要只覆盖冻结计划，原批输入需与计划逐项比对。"""
    refs = {(r.chain_id, r.frequency_mhz): r for r in request.references}
    inputs = {(m.chain_id, m.frequency_mhz): m for m in request.mock_inputs or ()}
    for item in plan.items:
        child = item.request
        key = child.chain_id, child.frequency_mhz
        ref = refs.pop(key, None)
        mock = inputs.get(key)
        if (not ref or request.topology_id != child.topology_id
                or request.requested_power_dbm != child.requested_power_dbm
                or request.sample_count != child.sample_count or request.mock_model != child.mock_model
                or ref.reference_antenna != child.reference_antenna
                or ref.receive_cable_loss_db != child.receive_cable_loss_db
                or ref.receive_cable_source != child.receive_cable_source
                or bool(mock) != bool(child.mock_input)
                or mock and (mock.samples != child.mock_input.samples
                             or mock.expected_loss_db != child.mock_input.expected_loss_db)):
            return False
    return not refs


def _batch(db, parent, report):
    value = jobs.record(db, parent)
    batch = BatchJobRecord.model_validate(value)
    plan, request = batch.plan, batch.request
    if not plan or not request or not (request.mock_inputs or request.mock_model):
        raise ValueError
    # 摘要按预览时的原始字段复查；不把新版默认选项写回旧记录。
    payload = {k: v for k, v in value["plan"].items() if k not in ("preview_digest", "formal_eligible")}
    if (parent.params != value["request"] or plan.lab_profile_id != parent.lab_profile_id
            or plan.topology_id != request.topology_id or value["plan"].get("formal_eligible") is not False
            or not (_digest(payload) == plan.preview_digest == batch.preview_digest == request.preview_digest)
            or not _same_inputs(request, plan)
            or len({item.item_id for item in plan.items}) != len(plan.items)):
        raise ValueError
    report.status = batch.status
    report.total = len(plan.items)
    report.source = "model_synthetic" if request.mock_model else "operator_supplied_synthetic"
    report.scope = (f"接线 {plan.topology_id} · {len(request.chain_ids)} 条通路 × "
                    f"{len(request.frequencies_mhz)} 个频点 · 预览摘要 {plan.preview_digest}")
    started = [item.run_id for item in batch.items if item.run_id]
    children = {row.id: row for row in db.query(DiagnosticRun).filter_by(
        lab_profile_id=report.lab_id, target_name=jobs.single.TARGET, kind="scpi_sequence",
    ).filter(DiagnosticRun.id.in_(started))}
    parents = {(report.lab_id, report.id): value}
    for frozen, item in zip(plan.items, batch.items):
        row = children.get(item.run_id)
        if not row or item.status != "simulated" or frozen.item_id != item.item_id or frozen.request != item.request:
            continue
        try:
            result = _child(db, row, parents, report, frozen, item, batch)
        except (ValueError, TypeError, KeyError, AttributeError, OverflowError):
            continue  # 只展示能独立核实的项目；整个批次不再允许完整导出。
        if result:
            report.rows.append(result)
    report.completed = sum(row.loss_db is not None for row in report.rows)
    # 模拟的控制释放为空，不复用真机可采用的 finalized 判据，不宣称已现场停发。
    if (batch.status == "completed" and parent.success and not jobs.job_activity(parent.id)[0]
            and value.get("cancel_requested") is False and value.get("persistence_failed") is False
            and value.get("finalization_committed") is True and batch.finalization_id and batch.lease_id
            and value["f64_control_released"] is None and value.get("all_started_cleanup_confirmed") is False
            and not batch.error and len(set(started)) == len(batch.items) == report.completed == report.total):
        report.complete = True
    else:
        report.reason = batch.error or next((item.error for item in batch.items if item.error), None) or (
            "批次尚未完成，或最终提交、模拟来源、样本与损耗未全部核实。只能查看已核实的部分。")


def _sample_exchanges_match(result, ce_port):
    """只核对已存模拟交互，顺序与固定通路采集事务相同；不连接任何驱动。"""
    analyzer = result.configuration["analyzer_instrument_id"]
    sources = {e.instrument_id for e in result.exchanges if e.instrument_id != analyzer}
    if not isinstance(analyzer, str) or not analyzer.strip() or len(sources) != 1:
        return False
    source = sources.pop()
    # 同 fixed_route_acquisition：PROPSIM User Reference Rev10.2 §20.4.1.5、§20.4.5.22；
    # 分析仪读数沿用 capture_fixed_route_power（FSV/A3000 1178.8520.02─16 p883–885）。
    identities = [e.response for e in result.exchanges if e.instrument_id == source and e.command == "*IDN?"]
    if not source.strip() or not result.states.get("f64_identity") or identities != [result.states["f64_identity"]]:
        return False
    output = RealPropsimF64Driver._ce_port_to_output_num(ce_port)
    power = f"OUTPut:MEASure:RESult:GET? {output},1"
    readings = [(e.instrument_id, e.command, float(e.response)) for e in result.exchanges
                if e.command in (power, FsvaScpi.READ_CHP)]
    expected = []
    for sample in result.samples:
        expected.extend([(source, power, sample.source_before_dbm),
                         (analyzer, FsvaScpi.READ_CHP, sample.received_dbm),
                         (source, power, sample.source_after_dbm)])
    return readings == expected


def _switch_receipts_match(batch, item, steps):
    """模拟步骤只保存命令预览，不要求真实位置回读或现场确认。"""
    if len(item.switch_receipts) != len(steps):
        return False
    for receipt, step in zip(item.switch_receipts, steps):
        if (receipt.get("simulated") is not True or receipt.get("error")
                or receipt.get("kind") != "command_preview" or not receipt.get("command")
                or receipt.get("job_id") != str(batch.job_id) or receipt.get("item_id") != item.item_id
                or receipt.get("path_name") != step.path_name or receipt.get("node_id") != step.node_id
                or receipt.get("connection_id") != str(step.connection_id) or receipt.get("endpoint") != step.endpoint
                or receipt.get("category_id") != str(step.category_id)
                or receipt.get("instrument_model_id") != str(step.instrument_model_id)):
            return False
    return True


def _child(db, row, parents, report, frozen, item, batch):
    ctx = jobs.batch_child_context(db, row, parents=parents)
    if not ctx or ctx.get("job_id") != str(report.id):
        return None
    # 原始状态必须就是模拟，不能将旧详情的兼容降级（completed → simulated）当作凭据。
    raw = row.sequence_evidence["extra"]["fixed_route_acquisition"]
    result = jobs.single.record(row, batch_context=ctx).result
    req = item.request
    if (not result or not row.success or result.error or item.error or raw["status"] != "simulated"
            or raw["formal_eligible"] is not False or raw["cleanup_confirmed"] is not None
            or result.version != 2 or result.request != req or row.params != raw["request"]
            or result.states.get("batch_item_id") != item.item_id
            or (batch.finalization_committed and (not batch.finalization_id
                or result.states.get("batch_finalization_id") != batch.finalization_id))
            or raw["states"]["f64_control_released"] is not None
            or result.configuration["snapshot"]["digest"] != req.configuration_digest
            or result.configuration["snapshot"]["payload"] != frozen.configuration_scope.payload.model_dump(mode="json")
            or result.configuration["route_selection"] != frozen.route_selection.model_dump(mode="json")
            or result.configuration["binding"]["lab_profile_id"] != str(report.lab_id)
            or result.configuration["analyzer_binding"]["driver_mode"] not in ("mock", "auto")
            or not jobs._simulation_cleanup_confirmed(result) or result.simulation_input_source != report.source
            or any(event["simulated"] is not True or event.get("error") for event in raw["exchanges"])
            or not _switch_receipts_match(batch, item, frozen.switch_steps)
            or len(result.samples) != req.sample_count or any(not s.get("host_time") for s in raw["samples"])
            or not _sample_exchanges_match(result, frozen.route_selection.ce_port)):
        return None
    cable = result.receive_cable_calibration
    if req.mock_model:
        # 只解析本次冻结的接线与模型参数；不按当前接线重做观测。
        _, values, identity = model_quantities(result.configuration, req)
        if (not cable or raw["receive_cable_calibration"]["simulated"] is not True
                or cable.lab_profile_id != report.lab_id
                or any(getattr(cable, key) != value for key, value in identity.items())
                or not math.isclose(cable.source_power_dbm - cable.received_power_dbm, cable.loss_db, abs_tol=1e-12)
                or not math.isclose(cable.loss_db, values[("node", identity["cable_node_id"])], abs_tol=1e-12)):
            return None
        observation = db.query(DiagnosticRun).filter_by(
            id=cable.run_id, lab_profile_id=report.lab_id, kind="scpi_sequence",
            target_name="simulated_receive_cable_calibration", success=True,
        ).one_or_none()
        if (not observation or observation.params != identity
                or observation.sequence_evidence["extra"]["receive_cable_calibration"] != raw["receive_cable_calibration"]):
            return None
        loss, source = cable.loss_db, str(cable.run_id)
    else:
        if (cable or not req.mock_input or any(
                sample.model_dump(exclude={"host_time"}) != expected.model_dump()
                for sample, expected in zip(result.samples, req.mock_input.samples))):
            return None
        loss, source = req.receive_cable_loss_db, req.receive_cable_source
    if calculate_sample_losses(result.samples, loss, source) != (result.net_loss_db, result.sample_std_db):
        return None
    return RehearsalRow(
        label=f"{req.chain_id} · {frozen.route_selection.ce_port}", chain_id=req.chain_id, run_id=row.id,
        input_source=report.source, input_label="完整模型" if cable else "自备合成样本",
        frequency_mhz=req.frequency_mhz, requested_power_dbm=req.requested_power_dbm,
        reference_antenna=req.reference_antenna, receive_cable_loss_db=loss, receive_cable_source=source,
        expected_loss_db=req.mock_input.expected_loss_db if req.mock_input else None,
        sample_std_db=result.sample_std_db, loss_db=result.net_loss_db,
        samples=[RehearsalSample(**s.model_dump()) for s in result.samples],
    )


def _safe_cell(value):
    # 文本转义；功率、损耗等真正的负数仍是数值，缺失保持空白。
    if isinstance(value, str) and re.match(r"^[\s\ufeff\x00-\x1f]*[=+@＝＋－＠-]", value):
        return "'" + value
    return value


def csv_bytes(report):
    output = StringIO(newline="")
    writer = csv.writer(output)
    writer.writerow(["record_id", "kind", "lab_profile_id", "created_at", "run_id", "chain_id", "cable_id",
                     "path", "frequency_mhz", "input_source", "input_loss_db", "reference_antenna",
                     "requested_power_dbm", "sample_index", "source_before_dbm", "received_dbm",
                     "source_after_dbm", "receive_cable_loss_db", "receive_cable_source", "expected_loss_db",
                     "net_loss_db", "sample_std_db", "simulation_input_source", "formal_eligible", "host_time",
                     "scope", "method", "notice"])
    for row in report.rows:
        for i, sample in enumerate(row.samples, 1):
            writer.writerow(map(_safe_cell, [
                report.id, report.kind, report.lab_id, report.created_at.isoformat(), row.run_id, row.chain_id,
                row.cable_id, row.label, row.frequency_mhz, row.input_source, row.input_loss_db, row.reference_antenna,
                row.requested_power_dbm, i, sample.source_before_dbm, sample.received_dbm, sample.source_after_dbm,
                row.receive_cable_loss_db, row.receive_cable_source, row.expected_loss_db, row.loss_db,
                row.sample_std_db, report.source, "false", sample.host_time, report.scope, report.method, NOTICE,
            ]))
    return output.getvalue().encode("utf-8-sig")


def _db(value):
    # 只格式化阅读值；非零小量不能显示成零，CSV 保留完整数值。
    return f"{value:.4e}" if 0 < abs(value) < 1e-4 else f"{value:.4f}"


def pdf_bytes(report):
    from reportlab.lib.pagesizes import A4
    from reportlab.lib.styles import ParagraphStyle
    from reportlab.platypus import Paragraph, SimpleDocTemplate
    from app.services.pdf_generator import REPORT_FONT, REPORT_BOLD_FONT

    output = BytesIO()
    document = SimpleDocTemplate(output, pagesize=A4, topMargin=75, bottomMargin=48,
                                 leftMargin=36, rightMargin=36, title=NOTICE)
    heading = ParagraphStyle("heading", fontName=REPORT_BOLD_FONT, fontSize=11, leading=17,
                             spaceBefore=8, keepWithNext=True, textColor="#154769", wordWrap="CJK")
    normal = ParagraphStyle("normal", fontName=REPORT_FONT, fontSize=9, leading=15, wordWrap="CJK")
    kind = "通路批量演练" if report.kind == "batch" else "传导端口演练"

    def header(canvas, doc):
        canvas.setFillColorRGB(.72, .22, .06)
        canvas.setFont(REPORT_BOLD_FONT, 14)
        canvas.drawString(42, A4[1]-36, NOTICE)
        canvas.setFillColorRGB(.1, .2, .33)
        canvas.setFont(REPORT_FONT, 9)
        canvas.drawString(42, A4[1]-54, f"{kind}  {report.id}    已完成 {report.completed}/{report.total}")
        canvas.drawRightString(A4[0]-42, A4[1]-54, f"第 {doc.page} 页")

    story = [Paragraph(f"实验室 {report.lab_id}　{report.created_at.isoformat()}（UTC）", normal),
             Paragraph(escape(report.scope).replace("\n", "<br/>"), normal), Paragraph(report.method, normal)]
    for index, row in enumerate(report.rows, 1):
        story.append(Paragraph(escape(f"{index}. {row.label}　{row.frequency_mhz} MHz　损耗 {_db(row.loss_db)} dB"), heading))
        if row.chain_id:
            info = (f"{row.input_label} · {row.run_id} · 请求功率 {row.requested_power_dbm} dBm · "
                    f"参考位置 {row.reference_antenna} · 接收线缆 {_db(row.receive_cable_loss_db)} dB（{row.receive_cable_source}）"
                    f" · 标准差 {_db(row.sample_std_db)} dB")
            if row.expected_loss_db is not None:
                info += f" · 期望损耗 {_db(row.expected_loss_db)} dB"
            samples = "源端前 / 接收 / 源端后（dBm）：" + "；".join(
                f"{s.source_before_dbm} / {s.received_dbm} / {s.source_after_dbm}" for s in row.samples)
        else:
            info = f"{row.input_label}：{_db(row.input_loss_db)} dB"
            samples = "接收样本（dBm）：" + "、".join(str(s.received_dbm) for s in row.samples)
        story.extend([Paragraph(escape(info), normal), Paragraph(samples, normal)])
    document.build(story, onFirstPage=header, onLaterPages=header)
    return output.getvalue()
