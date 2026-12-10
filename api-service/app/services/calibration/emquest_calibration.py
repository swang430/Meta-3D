"""EMQuest 输出校准导入、逐路核对、审核、不可变采用、撤销与缺口分析服务。

核心原则：
1. 只采用输出表中的 External Gain，保留原符号、单位、端口、极化和频点，不取绝对值；
2. 原始测量时间与换件生效时间独立比较，不拿导入时间或审核时间替代原始测量时间；
3. 参考面未对齐、补偿施加位置不明或存在重复补偿风险时，一律保留 pending_review（待核对）；
4. 不生成虚构的 F64 交互记录，不通过改标志位绕过现场审核。
"""
from __future__ import annotations

import copy
import hashlib
import json
import math
from datetime import datetime, timezone
from uuid import UUID, uuid4

from sqlalchemy import update
from sqlalchemy.exc import IntegrityError, OperationalError

from app.models.emquest_calibration import (
    EmquestOutputImport,
    EmquestRouteAdoption,
    EmquestRouteRevocation,
    EmquestRouteReview,
    EmquestRouteSelection,
)
from app.models.lab_profile import LabProfile
from app.models.switch_topology import SwitchTopology
from app.schemas.emquest_calibration import (
    ConfirmEmquestAdoptionRequest,
    EmquestAdoptionPreview,
    EmquestAdoptionRecord,
    EmquestCoverageGapReport,
    EmquestCoverageGapRow,
    EmquestImportDetail,
    EmquestImportSummary,
    EmquestRevocationRecord,
    EmquestRouteReviewSummary,
    RevokeEmquestAdoptionRequest,
    UpsertEmquestRouteReviewRequest,
)
from app.schemas.route_calibration import RouteSelection
from app.services.calibration.emquest_parser import (
    MAX_AUXILIARY_BYTES,
    canonical_freq_key,
    parse_emquest_output_csv,
)
from app.services.calibration.replacement import (
    current_events,
    describe_conflict,
    lock_chamber,
    replacement_conflict,
)
from app.services.calibration.route_calibration import (
    RouteApplicationConflict,
    RouteScopeConflict,
    list_individual_route_selections,
    resolve_explicit_route_selection,
)

OUTPUT_ROLES = {"output_v", "output_h", "output_mixed"}


def _freq_key(freq_mhz: float) -> str:
    return canonical_freq_key(freq_mhz)


def _ensure_aware(dt: datetime | None) -> datetime | None:
    if dt is None:
        return None
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def _validate_lab_topology_mode(db, lab_id: UUID, topology_id: UUID, operating_mode: str):
    lab = db.get(LabProfile, lab_id)
    topology = db.get(SwitchTopology, topology_id)
    if lab is None or topology is None:
        raise LookupError("实验室或接线图不存在")
    if topology.chamber_id != lab.chamber_config_id:
        raise RouteScopeConflict("所选接线图不属于当前实验室绑定的暗室")
    if not lab.is_active or not topology.is_active:
        raise ValueError("实验室或接线图已停用")
    modes = {m.get("id") for m in (topology.operating_modes or []) if isinstance(m, dict)}
    if operating_mode not in modes or operating_mode == "calibration":
        raise ValueError("请选择已保存的正常测试模式")
    return lab, topology


def _import_summary(row: EmquestOutputImport, *, duplicate_of: UUID | None = None) -> EmquestImportSummary:
    meta = row.metadata_json or {}
    header = meta.get("header") or {}
    eg = row.external_gain_json or {}
    return EmquestImportSummary(
        id=row.id,
        lab_id=row.lab_id,
        batch_key=row.batch_key,
        topology_id=row.topology_id,
        topology_revision=row.topology_revision,
        operating_mode=row.operating_mode,
        role=row.role,
        filename=row.filename,
        sha256=row.sha256,
        polarization_hint=row.polarization_hint,
        measured_at=_ensure_aware(row.measured_at),
        duplicate_of_import_id=duplicate_of if duplicate_of is not None else meta.get("duplicate_of_import_id"),
        ports=list(eg.get("ports") or []),
        frequencies_mhz=[float(f) for f in (eg.get("frequencies_mhz") or [])],
        test_method=header.get("test_method"),
        test_start_time_raw=header.get("test_start_time_raw"),
        test_end_time_raw=header.get("test_end_time_raw"),
        header_time_has_tz=bool(meta.get("header_time_has_tz", False)),
        consistency_notes=list(meta.get("consistency_notes") or []),
        found_sections=list(meta.get("found_sections") or []),
        imported_at=_ensure_aware(row.imported_at),
        imported_by=row.imported_by,
    )


def _import_detail(row: EmquestOutputImport) -> EmquestImportDetail:
    summary = _import_summary(row)
    meta = row.metadata_json or {}
    header = meta.get("header") or {}
    eg = row.external_gain_json or {}
    return EmquestImportDetail(
        **summary.model_dump(),
        external_gain_values=copy.deepcopy(eg.get("values") or {}),
        auxiliary_sections=copy.deepcopy(meta.get("auxiliary_sections") or {}),
        comments=header.get("comments"),
    )


def import_emquest_files(
    db,
    *,
    lab_id: UUID,
    topology_id: UUID,
    operating_mode: str,
    files: list[tuple[str, str, bytes]],
    tz_offset_minutes: int | None = None,
    batch_key: UUID | None = None,
    actor: str | None = None,
) -> tuple[UUID, list[EmquestImportSummary], list[str]]:
    """导入同批 EMQuest 输出 CSV 与关联资料。同一原件再次导入时能识别并提示。"""
    if not files:
        raise ValueError("请至少选择一个文件上传")
    _, topology = _validate_lab_topology_mode(db, lab_id, topology_id, operating_mode)
    effective_batch = batch_key or uuid4()

    created_summaries: list[EmquestImportSummary] = []
    duplicate_notices: list[str] = []

    for role, filename, raw in files:
        if not filename or not filename.strip():
            raise ValueError("上传文件缺少文件名")
        clean_name = filename.strip()
        digest = hashlib.sha256(raw).hexdigest()

        existing_same_scope = (
            db.query(EmquestOutputImport)
            .filter_by(
                lab_id=lab_id,
                topology_id=topology.id,
                operating_mode=operating_mode,
                sha256=digest,
            )
            .order_by(EmquestOutputImport.imported_at.asc())
            .first()
        )
        existing_any = (
            existing_same_scope
            or db.query(EmquestOutputImport)
            .filter_by(lab_id=lab_id, sha256=digest)
            .order_by(EmquestOutputImport.imported_at.asc())
            .first()
        )

        if role in OUTPUT_ROLES:
            parsed = parse_emquest_output_csv(
                clean_name,
                raw,
                tz_offset_minutes=tz_offset_minutes,
            )
            pol_hint = (
                "V"
                if role == "output_v"
                else "H"
                if role == "output_h"
                else parsed.get("polarization_hint")
            )
            measured_at = parsed.get("measured_at")
            metadata_json = {
                "header": parsed["header"],
                "header_time_has_tz": parsed["header_time_has_tz"],
                "auxiliary_sections": parsed["auxiliary_sections"],
                "consistency_notes": parsed["consistency_notes"],
                "found_sections": parsed["found_sections"],
                "duplicate_of_import_id": str(existing_any.id) if existing_any else None,
            }
            external_gain_json = parsed["external_gain"]
        else:
            if not raw or len(raw) > MAX_AUXILIARY_BYTES:
                raise ValueError(f"关联资料 {clean_name} 为空或超过 20 MiB 限制")
            pol_hint = None
            measured_at = None
            metadata_json = {
                "header": {},
                "header_time_has_tz": False,
                "auxiliary_sections": {},
                "consistency_notes": [],
                "found_sections": [],
                "byte_size": len(raw),
                "duplicate_of_import_id": str(existing_any.id) if existing_any else None,
            }
            external_gain_json = None

        if existing_same_scope is not None:
            duplicate_notices.append(
                f"文件 {clean_name}（摘要 {digest[:12]}…）与已导入原件 {existing_same_scope.filename}（记录 {existing_same_scope.id}）内容完全一致，已复用原件记录。"
            )
            created_summaries.append(_import_summary(existing_same_scope, duplicate_of=existing_same_scope.id))
            continue
        if existing_any is not None:
            duplicate_notices.append(
                f"文件 {clean_name}（摘要 {digest[:12]}…）与本实验室其他接线图/模式下已导入原件 {existing_any.filename}（记录 {existing_any.id}）内容一致，已为当前接线与模式建立独立记录。"
            )

        row = EmquestOutputImport(
            id=uuid4(),
            lab_id=lab_id,
            batch_key=effective_batch,
            topology_id=topology.id,
            topology_revision=topology.revision,
            operating_mode=operating_mode,
            role=role,
            filename=clean_name,
            sha256=digest,
            polarization_hint=pol_hint,
            measured_at=measured_at,
            metadata_json=metadata_json,
            external_gain_json=external_gain_json,
            raw=raw,
            imported_by=actor,
        )
        db.add(row)
        db.flush()
        created_summaries.append(_import_summary(row))

    db.commit()
    return effective_batch, created_summaries, duplicate_notices


def list_emquest_imports(
    db,
    lab_id: UUID,
    *,
    topology_id: UUID | None = None,
    operating_mode: str | None = None,
) -> list[EmquestImportSummary]:
    if db.get(LabProfile, lab_id) is None:
        raise LookupError("实验室不存在")
    query = db.query(EmquestOutputImport).filter_by(lab_id=lab_id)
    if topology_id is not None:
        query = query.filter_by(topology_id=topology_id)
    if operating_mode is not None:
        query = query.filter_by(operating_mode=operating_mode)
    rows = query.order_by(EmquestOutputImport.imported_at.desc()).all()
    return [_import_summary(row) for row in rows]


def get_emquest_import_detail(db, lab_id: UUID, import_id: UUID) -> EmquestImportDetail:
    row = db.query(EmquestOutputImport).filter_by(id=import_id, lab_id=lab_id).one_or_none()
    if row is None:
        raise LookupError("当前实验室找不到这份 EMQuest 导入原件")
    return _import_detail(row)


def _compute_net_loss_and_missing(
    req: UpsertEmquestRouteReviewRequest,
    external_gain_db: float,
    measured_at: datetime | None,
    selection: RouteSelection,
    events: list,
    *,
    import_measured_at: datetime | None = None,
    import_role: str | None = None,
) -> tuple[float | None, list[str], list[str], dict]:
    """服务端权威计算净损耗、缺项与换件阻断；绝不轻信客户端状态。"""
    missing: list[str] = []
    replacement_blockers: list[str] = []

    # 极化一致性硬门禁：明确登记为单极化（output_v / output_h）的原件，必须与目标通路极化一致；
    # output_mixed 保留人工逐端口核对。
    route_pol = (selection.polarization or "").strip().upper()
    if import_role == "output_v" and route_pol not in ("V", "VERTICAL"):
        missing.append(
            f"导入原件已明确登记为垂直极化（output_v），不能匹配到极化为 {selection.polarization or '未知'} 的通路 {selection.chain_id}"
        )
    elif import_role == "output_h" and route_pol not in ("H", "HORIZONTAL"):
        missing.append(
            f"导入原件已明确登记为水平极化（output_h），不能匹配到极化为 {selection.polarization or '未知'} 的通路 {selection.chain_id}"
        )

    if not req.link_endpoints_verified or not (req.link_endpoints_note or "").strip():
        missing.append("未核对链路两端（起点物理输出口到参考天线输出接头）及依据")
    if not req.pa_state_verified or not (req.pa_state_note or "").strip():
        missing.append("未核对功放工作状态及增益设置")
    if not (req.reference_antenna_description or "").strip():
        missing.append("缺少参考天线型号/序列号说明")
    if not (req.reference_antenna_position or "").strip():
        missing.append("缺少参考天线测试位置与极化朝向记录")
    if req.loopback_correction_status == "unknown" or not (req.loopback_correction_note or "").strip():
        missing.append("未核对环回线修正状态及依据")
    if not (req.validity_basis or "").strip():
        missing.append("缺少覆盖频点与历史记录有效性依据")

    basis_text = (req.measured_at_basis or "").strip()
    if measured_at is None:
        missing.append("缺少有依据的原始测量时间（带时区），无法与换件生效时间比较")
    else:
        if import_measured_at is None:
            if not basis_text:
                missing.append("原件无测量时间头，人工填写的原始测量时间缺少核查依据")
        elif measured_at != import_measured_at:
            if not basis_text or basis_text == "CSV 文件头原始测量时间":
                missing.append("修改了原件测量时间，必须填写具体核查依据，不能沿用文件头时间标签")
            if abs((measured_at - import_measured_at).total_seconds()) > 24 * 3600:
                missing.append("人工填写的测量时间与原件文件头时间相差超过 24 小时，不能借覆盖时间绕过换件失效判断")

        if events:
            conflict = replacement_conflict(
                events,
                selection.topology_id,
                selection.operating_mode,
                selection.chain_id,
                selection.route_digest,
                measured_at,
            )
            if conflict is not None:
                replacement_blockers.append(describe_conflict(selection.chain_id, conflict))
            elif import_measured_at is not None and measured_at != import_measured_at:
                orig_conflict = replacement_conflict(
                    events,
                    selection.topology_id,
                    selection.operating_mode,
                    selection.chain_id,
                    selection.route_digest,
                    import_measured_at,
                )
                # 只要原件测量时间揭示了换件冲突，无论人工修改时间与原件相差多久（即使同一天内），
                # 均无条件保留冲突阻断，必须由换线后的独立新原件重新导入才能解除。
                if orig_conflict is not None:
                    replacement_blockers.append(describe_conflict(selection.chain_id, orig_conflict))

    # 参考面对齐与净损耗换算（保留有符号值，绝不取绝对值）
    net_loss_db: float | None = None
    plane_detail: dict = {
        "alignment": req.reference_plane_alignment,
        "evidence": (req.reference_plane_evidence or "").strip() or None,
        "external_gain_db": external_gain_db,
        "reference_antenna_gain_db": req.reference_antenna_gain_db,
        "reference_antenna_correction_sign": req.reference_antenna_correction_sign,
        "reference_antenna_gain_source": (req.reference_antenna_gain_source or "").strip() or None,
    }
    if req.reference_plane_alignment == "already_at_reference_antenna_output":
        if not (req.reference_plane_evidence or "").strip():
            missing.append("已声明历史量值直接对应参考天线输出接头，但缺少核查依据")
        else:
            # 外部增益为负表示衰减、为正表示净放大；净损耗 = -external_gain_db
            net_loss_db = -float(external_gain_db)
            plane_detail["formula"] = "net_loss_db = -external_gain_db"
    elif req.reference_plane_alignment == "restored_with_antenna_gain":
        if req.reference_antenna_gain_db is None or not math.isfinite(req.reference_antenna_gain_db):
            missing.append("未提供该频点的参考天线增益数值，无法还原至参考天线输出接头")
        elif req.reference_antenna_correction_sign is None:
            missing.append("未说明 EMQuest 历史修正中参考天线增益的加减符号方向")
        elif not (req.reference_antenna_gain_source or "").strip():
            missing.append("缺少参考天线增益资料出处（文件/证书及频点依据）")
        elif not (req.reference_plane_evidence or "").strip():
            missing.append("缺少参考面还原核查说明")
        else:
            if req.reference_antenna_correction_sign == "subtracted_in_emquest":
                # EMQuest 减去了参考天线增益，还原到参考天线输出接头需加回该增益
                restored_external_gain = float(external_gain_db) + float(req.reference_antenna_gain_db)
                plane_detail["formula"] = "net_loss_db = -(external_gain_db + reference_antenna_gain_db)"
            else:
                restored_external_gain = float(external_gain_db) - float(req.reference_antenna_gain_db)
                plane_detail["formula"] = "net_loss_db = -(external_gain_db - reference_antenna_gain_db)"
            plane_detail["restored_external_gain_db"] = restored_external_gain
            net_loss_db = -restored_external_gain
    else:
        missing.append("参考面尚未对齐至参考天线输出接头（须查明历史参考天线增益修正的符号、数值与用途）")

    # 补偿施加位置与查重
    if req.compensation_location == "unknown":
        missing.append("补偿实际施加位置不明（须查明仪器、工程文件或软件是否已补过同一段）")
    elif req.compensation_location != "channel_engine_only":
        missing.append(
            f"检测到补偿施加位置为 {req.compensation_location}（非仅由本系统信道引擎施加），存在重复补偿风险，不得正式采用"
        )
    elif not req.duplicate_compensation_checked or not (req.compensation_location_evidence or "").strip():
        missing.append("未完成防重复补偿查重确认或缺少核查依据")

    return net_loss_db, missing, replacement_blockers, plane_detail


def _review_summary(row: EmquestRouteReview, imp: EmquestOutputImport | None = None) -> EmquestRouteReviewSummary:
    payload = row.review_payload or {}
    return EmquestRouteReviewSummary(
        id=row.id,
        lab_id=row.lab_id,
        import_id=row.import_id,
        import_filename=imp.filename if imp else str(payload.get("import_filename") or ""),
        import_sha256=imp.sha256 if imp else str(payload.get("import_sha256") or ""),
        batch_key=row.batch_key,
        topology_id=row.topology_id,
        operating_mode=row.operating_mode,
        chain_id=row.chain_id,
        route_digest=row.route_digest,
        ce_port=row.ce_port,
        probe_id=row.probe_id,
        polarization=row.polarization,
        file_port=row.file_port,
        frequency_mhz=row.frequency_mhz,
        external_gain_db=row.external_gain_db,
        net_loss_db=row.net_loss_db,
        measured_at=_ensure_aware(row.measured_at),
        status=row.status,
        missing_items=list(payload.get("missing_items") or []),
        replacement_blockers=list(payload.get("replacement_blockers") or []),
        review_payload=copy.deepcopy(payload),
        version=row.version,
        reviewed_at=_ensure_aware(row.reviewed_at),
        reviewed_by=row.reviewed_by,
        imported_at=_ensure_aware(imp.imported_at) if imp else None,
        created_at=_ensure_aware(row.created_at),
        updated_at=_ensure_aware(row.updated_at),
    )


def upsert_emquest_route_review(
    db,
    *,
    lab_id: UUID,
    request: UpsertEmquestRouteReviewRequest,
    actor: str | None = None,
) -> EmquestRouteReviewSummary:
    """保存或更新单条通路单频点的映射与核对记录。证据不足时强制保持 pending_review。"""
    _validate_lab_topology_mode(db, lab_id, request.topology_id, request.operating_mode)
    imp = db.query(EmquestOutputImport).filter_by(id=request.import_id, lab_id=lab_id).one_or_none()
    if imp is None:
        raise LookupError("当前实验室找不到所选的 EMQuest 输出导入原件")
    if imp.role not in OUTPUT_ROLES or not isinstance(imp.external_gain_json, dict):
        raise ValueError("所选文件不是输出校准 CSV，不能提取逐路外部增益")

    eg_values = imp.external_gain_json.get("values") or {}
    port_key = str(request.file_port)
    if port_key not in eg_values:
        raise ValueError(f"文件 {imp.filename} 的 External Gain 数据段中不存在输出端口 {request.file_port}")
    freq_key = _freq_key(request.frequency_mhz)
    port_map = eg_values[port_key]
    if freq_key not in port_map:
        available_freqs = ", ".join(sorted(port_map.keys()))
        raise ValueError(
            f"文件 {imp.filename} 端口 {request.file_port} 缺少 {freq_key} MHz 的实测外部增益（该文件实测频点：{available_freqs} MHz）"
        )
    external_gain_db = float(port_map[freq_key])

    # 核对目标拓扑中的实际物理通路
    routes = list_individual_route_selections(db, lab_id, request.topology_id, request.operating_mode)
    selection = next((r for r in routes if r.chain_id == request.chain_id), None)
    if selection is None:
        raise ValueError(f"在当前保存接线图的模式 {request.operating_mode} 中找不到通路 {request.chain_id}")

    # 核对关联的辅助文件都属于同实验室
    if request.related_import_ids:
        found_ids = {
            row[0]
            for row in db.query(EmquestOutputImport.id)
            .filter(
                EmquestOutputImport.lab_id == lab_id,
                EmquestOutputImport.id.in_(request.related_import_ids),
            )
            .all()
        }
        missing_related = [str(rid) for rid in request.related_import_ids if rid not in found_ids]
        if missing_related:
            raise ValueError(f"以下关联资料不属于当前实验室或不存在：{', '.join(missing_related)}")

    imp_measured_at = _ensure_aware(imp.measured_at)
    measured_at = request.measured_at or imp_measured_at
    used_header_time = request.measured_at is None and imp_measured_at is not None
    events = current_events(db, selection.chamber_id)
    net_loss_db, missing_items, replacement_blockers, plane_detail = _compute_net_loss_and_missing(
        request,
        external_gain_db,
        measured_at,
        selection,
        events,
        import_measured_at=imp_measured_at,
        import_role=imp.role,
    )

    # 服务端裁决最终状态：缺项或换件冲突时绝不允许升级为 approved
    if request.desired_status == "rejected":
        final_status = "rejected"
    elif request.desired_status == "approved" and not missing_items and not replacement_blockers and net_loss_db is not None:
        final_status = "approved"
    else:
        final_status = "pending_review"

    now = datetime.now(timezone.utc)
    payload = {
        "import_filename": imp.filename,
        "import_sha256": imp.sha256,
        "measured_at_basis": (request.measured_at_basis or "").strip() or (
            "CSV 文件头原始测量时间" if used_header_time else None
        ),
        "link_endpoints_verified": request.link_endpoints_verified,
        "link_endpoints_note": (request.link_endpoints_note or "").strip() or None,
        "pa_state_verified": request.pa_state_verified,
        "pa_state_note": (request.pa_state_note or "").strip() or None,
        "reference_antenna_description": (request.reference_antenna_description or "").strip() or None,
        "reference_antenna_position": (request.reference_antenna_position or "").strip() or None,
        "loopback_correction_status": request.loopback_correction_status,
        "loopback_correction_note": (request.loopback_correction_note or "").strip() or None,
        "validity_basis": (request.validity_basis or "").strip() or None,
        "reference_plane": plane_detail,
        "compensation_location": {
            "location": request.compensation_location,
            "duplicate_compensation_checked": request.duplicate_compensation_checked,
            "evidence": (request.compensation_location_evidence or "").strip() or None,
        },
        "related_import_ids": [str(rid) for rid in request.related_import_ids],
        "reviewer_note": (request.reviewer_note or "").strip() or None,
        "missing_items": missing_items,
        "replacement_blockers": replacement_blockers,
        "desired_status_requested": request.desired_status,
    }

    existing = (
        db.query(EmquestRouteReview)
        .filter_by(
            lab_id=lab_id,
            topology_id=selection.topology_id,
            operating_mode=selection.operating_mode,
            import_id=imp.id,
            chain_id=selection.chain_id,
            frequency_mhz=request.frequency_mhz,
        )
        .one_or_none()
    )
    if existing is None:
        row = EmquestRouteReview(
            id=uuid4(),
            lab_id=lab_id,
            import_id=imp.id,
            batch_key=imp.batch_key,
            topology_id=selection.topology_id,
            operating_mode=selection.operating_mode,
            chain_id=selection.chain_id,
            route_digest=selection.route_digest,
            ce_port=selection.ce_port,
            probe_id=selection.probe_id,
            polarization=selection.polarization,
            file_port=request.file_port,
            frequency_mhz=request.frequency_mhz,
            external_gain_db=external_gain_db,
            net_loss_db=net_loss_db,
            measured_at=measured_at,
            status=final_status,
            review_payload=payload,
            version=1,
            reviewed_at=now if final_status in ("approved", "rejected") else None,
            reviewed_by=actor if final_status in ("approved", "rejected") else None,
            created_at=now,
            updated_at=now,
        )
        db.add(row)
    else:
        existing.route_digest = selection.route_digest
        existing.ce_port = selection.ce_port
        existing.probe_id = selection.probe_id
        existing.polarization = selection.polarization
        existing.file_port = request.file_port
        existing.external_gain_db = external_gain_db
        existing.net_loss_db = net_loss_db
        existing.measured_at = measured_at
        existing.status = final_status
        existing.review_payload = payload
        existing.version = existing.version + 1
        existing.reviewed_at = now if final_status in ("approved", "rejected") else None
        existing.reviewed_by = actor if final_status in ("approved", "rejected") else None
        existing.updated_at = now
        row = existing

    db.commit()
    db.refresh(row)
    return _review_summary(row, imp)


def list_emquest_route_reviews(
    db,
    lab_id: UUID,
    *,
    topology_id: UUID | None = None,
    operating_mode: str | None = None,
    import_id: UUID | None = None,
) -> list[EmquestRouteReviewSummary]:
    if db.get(LabProfile, lab_id) is None:
        raise LookupError("实验室不存在")
    query = db.query(EmquestRouteReview).filter_by(lab_id=lab_id)
    if topology_id is not None:
        query = query.filter_by(topology_id=topology_id)
    if operating_mode is not None:
        query = query.filter_by(operating_mode=operating_mode)
    if import_id is not None:
        query = query.filter_by(import_id=import_id)
    rows = query.order_by(EmquestRouteReview.updated_at.desc()).all()
    imp_ids = {r.import_id for r in rows}
    imps = (
        {
            imp.id: imp
            for imp in db.query(EmquestOutputImport).filter(EmquestOutputImport.id.in_(imp_ids)).all()
        }
        if imp_ids
        else {}
    )
    return [_review_summary(row, imps.get(row.import_id)) for row in rows]


def _emquest_adoption_scope(review: EmquestRouteReview, selection: RouteSelection) -> tuple[dict, dict]:
    payload = review.review_payload or {}
    reference = {
        "reference_antenna_id": selection.reference_antenna_id,
        "identity_description": payload.get("reference_antenna_description"),
        "position_description": payload.get("reference_antenna_position"),
        "polarization": selection.polarization,
        "loopback_correction_status": payload.get("loopback_correction_status"),
        "loopback_correction_note": payload.get("loopback_correction_note"),
    }
    digest = hashlib.sha256(
        json.dumps(reference, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode()
    ).hexdigest()
    scope = {
        "lab_profile_id": selection.lab_profile_id,
        "topology_id": selection.topology_id,
        "operating_mode": selection.operating_mode,
        "chain_id": selection.chain_id,
        "frequency_mhz": review.frequency_mhz,
        "reference_identity_digest": digest,
    }
    return scope, reference


def lock_emquest_adoptions(db, adoption_ids) -> None:
    """对 EMQuest 采用行加锁以串行化冻结与撤销的提交次序（SQLite 写锁 / Postgres FOR UPDATE）。"""
    for adoption_id in sorted(set(adoption_ids), key=str):
        if db.get_bind().dialect.name == "sqlite":
            db.execute(
                update(EmquestRouteAdoption)
                .where(EmquestRouteAdoption.id == adoption_id)
                .values(id=EmquestRouteAdoption.id)
                .execution_options(synchronize_session=False)
            )
        else:
            db.query(EmquestRouteAdoption.id).filter_by(id=adoption_id).with_for_update().one()


def revoked_emquest_adoption_ids(db, lab_id: UUID) -> set[UUID]:
    return {
        row[0]
        for row in db.query(EmquestRouteRevocation.adoption_id)
        .filter_by(lab_profile_id=lab_id)
        .all()
    }


def _reverify_review_from_source(
    review: EmquestRouteReview,
    orig_val: float,
    selection: RouteSelection,
    events: list,
    *,
    import_measured_at: datetime | None = None,
    import_role: str | None = None,
) -> list[str]:
    """从保存的核对原文与原件数值重新校验，防止改库标志或篡改净损耗绕过审核。"""
    payload = review.review_payload or {}
    plane = payload.get("reference_plane") or {}
    comp = payload.get("compensation_location") or {}
    try:
        reconstructed = UpsertEmquestRouteReviewRequest(
            import_id=review.import_id,
            topology_id=review.topology_id,
            operating_mode=review.operating_mode,
            chain_id=review.chain_id,
            file_port=review.file_port,
            frequency_mhz=review.frequency_mhz,
            measured_at=_ensure_aware(review.measured_at),
            measured_at_basis=payload.get("measured_at_basis"),
            link_endpoints_verified=bool(payload.get("link_endpoints_verified")),
            link_endpoints_note=payload.get("link_endpoints_note"),
            pa_state_verified=bool(payload.get("pa_state_verified")),
            pa_state_note=payload.get("pa_state_note"),
            reference_antenna_description=payload.get("reference_antenna_description"),
            reference_antenna_position=payload.get("reference_antenna_position"),
            loopback_correction_status=payload.get("loopback_correction_status", "unknown"),
            loopback_correction_note=payload.get("loopback_correction_note"),
            validity_basis=payload.get("validity_basis"),
            reference_plane_alignment=plane.get("alignment", "unverified"),
            reference_plane_evidence=plane.get("evidence"),
            reference_antenna_gain_db=plane.get("reference_antenna_gain_db"),
            reference_antenna_correction_sign=plane.get("reference_antenna_correction_sign"),
            reference_antenna_gain_source=plane.get("reference_antenna_gain_source"),
            compensation_location=comp.get("location", "unknown"),
            duplicate_compensation_checked=bool(comp.get("duplicate_compensation_checked")),
            compensation_location_evidence=comp.get("evidence"),
            desired_status="approved",
        )
    except Exception as exc:
        return [f"核对原文结构损坏，不能绕过审核采用：{exc}"]

    recomputed_loss, missing_items, replacement_blockers, _ = _compute_net_loss_and_missing(
        reconstructed,
        float(orig_val),
        _ensure_aware(review.measured_at),
        selection,
        events,
        import_measured_at=import_measured_at,
        import_role=import_role,
    )
    errors = [*missing_items, *replacement_blockers]
    if recomputed_loss is None:
        errors.append("按原件重算参考面净损耗为空，不能采用")
    elif review.net_loss_db is None or not math.isclose(
        float(recomputed_loss), float(review.net_loss_db), rel_tol=1e-12, abs_tol=1e-9
    ):
        errors.append("核对记录中的净损耗与原件外部增益及参考面换算结果不一致")
    return errors


def preview_emquest_adoption(db, lab_id: UUID, review_id: UUID) -> EmquestAdoptionPreview:
    """只读预览 EMQuest 核对记录是否具备采用资格，实时重核当前接线和换件时间。"""
    review = db.query(EmquestRouteReview).filter_by(id=review_id, lab_id=lab_id).one_or_none()
    if review is None:
        raise LookupError("当前实验室找不到这条 EMQuest 核对记录")
    imp = db.get(EmquestOutputImport, review.import_id)
    summary = _review_summary(review, imp)
    warnings = [
        "选用截止时间由确认操作明确填写并校验，不是计量证书有效期",
        "EMQuest 历史导入属于已有记录复用，不替代现场独立复测与计量认证",
    ]
    blockers: list[str] = []
    selection: RouteSelection | None = None

    if review.status != "approved":
        blockers.append(f"当前审核状态为 {review.status}，只有审核有效（approved）的记录才可采用")
    if review.net_loss_db is None or not math.isfinite(review.net_loss_db):
        blockers.append("参考面未对齐或缺少有效净损耗数值")
    if summary.missing_items:
        blockers.extend(summary.missing_items)

    # 校验原件仍然存在且外部增益与原件一致（防数据库直接篡改标志绕过审核）
    orig_val = None
    if imp is None or not isinstance(imp.external_gain_json, dict):
        blockers.append("缺少对应的 EMQuest 导入原件")
    else:
        orig_val = (imp.external_gain_json.get("values") or {}).get(str(review.file_port), {}).get(_freq_key(review.frequency_mhz))
        if orig_val is None or not math.isclose(float(orig_val), float(review.external_gain_db), rel_tol=1e-12, abs_tol=1e-9):
            blockers.append("核对记录中的外部增益与导入原件不一致")
        if review.reviewed_at is None:
            blockers.append("缺少正式审核时间戳，不能靠修改数据库标志直接采用")

    # 重新核对当前接线图通路
    try:
        routes = list_individual_route_selections(db, lab_id, review.topology_id, review.operating_mode)
        matched = [r for r in routes if r.chain_id == review.chain_id]
        if len(matched) != 1:
            blockers.append("当前接线图中找不到对应通路")
        else:
            selection = matched[0]
            if selection.route_digest != review.route_digest:
                blockers.append("当前保存接线与核对时的通路摘要不一致，请重新核对")
    except (LookupError, ValueError) as exc:
        blockers.append(f"当前接线不可用：{exc}")

    # 从原件与核对原文完整重算必需核对项、参考面净损耗及换件冲突（彻底杜绝改库标志绕过）
    if selection is not None and orig_val is not None:
        events = current_events(db, selection.chamber_id)
        for item in _reverify_review_from_source(
            review,
            float(orig_val),
            selection,
            events,
            import_measured_at=_ensure_aware(imp.measured_at) if imp is not None else None,
            import_role=imp.role if imp is not None else None,
        ):
            if item not in blockers:
                blockers.append(item)
    elif _ensure_aware(review.measured_at) is None:
        blockers.append("缺少有依据的原始测量时间，无法判断是否晚于换件生效时间")

    current_adoption_id: UUID | None = None
    old_value: float | None = None
    if selection is not None:
        scope, _ = _emquest_adoption_scope(review, selection)
        pointer = db.query(EmquestRouteSelection).filter_by(**scope).one_or_none()
        if pointer is not None:
            current_adoption_id = pointer.adoption_id
            revoked = revoked_emquest_adoption_ids(db, lab_id)
            if pointer.adoption_id not in revoked:
                saved = db.get(EmquestRouteAdoption, pointer.adoption_id)
                if saved is not None:
                    prev = EmquestAdoptionRecord.model_validate(saved.record)
                    until = datetime.fromisoformat(
                        str(prev.coverage_snapshot["adoption_valid_until"]).replace("Z", "+00:00")
                    )
                    if until > datetime.now(timezone.utc):
                        old_value = prev.net_loss_db

    new_val = review.net_loss_db if not blockers else None
    delta = new_val - old_value if new_val is not None and old_value is not None else None
    return EmquestAdoptionPreview(
        review=summary,
        selection=selection,
        expected_current_adoption_id=current_adoption_id,
        old_value_db=old_value,
        new_net_loss_db=new_val,
        delta_db=delta,
        eligible_for_adoption=not blockers,
        blockers=blockers,
        warnings=warnings,
    )


def _replay_adoption(db, lab_id: UUID, request: ConfirmEmquestAdoptionRequest) -> EmquestAdoptionRecord | None:
    existing = (
        db.query(EmquestRouteAdoption)
        .filter_by(lab_profile_id=lab_id, idempotency_key=request.idempotency_key)
        .one_or_none()
    )
    if existing is None:
        return None
    if existing.request_payload != request.model_dump(mode="json"):
        raise RouteApplicationConflict("幂等键已用于不同的确认采用载荷")
    return EmquestAdoptionRecord.model_validate(existing.record)


def confirm_emquest_adoption(
    db,
    lab_id: UUID,
    request: ConfirmEmquestAdoptionRequest,
    actor: str | None = None,
) -> tuple[EmquestAdoptionRecord, bool]:
    """事务内复核后不可变追加采用记录并原子推进选择指针。"""
    try:
        db.expire_all()
        existing = _replay_adoption(db, lab_id, request)
        if existing is not None:
            return existing, False

        lab = db.get(LabProfile, lab_id)
        if lab and lab.chamber_config_id:
            lock_chamber(db, lab.chamber_config_id, writing=False)

        review = (
            db.query(EmquestRouteReview)
            .filter_by(id=request.review_id, lab_id=lab_id)
            .with_for_update()
            .one_or_none()
        )
        if review is None:
            raise LookupError("当前实验室找不到这条 EMQuest 核对记录")
        if review.version != request.review_version:
            raise RouteApplicationConflict("核对记录已被更新，请刷新预览后重新确认")

        preview = preview_emquest_adoption(db, lab_id, review.id)
        now = datetime.now(timezone.utc)
        if request.adoption_valid_until <= now:
            raise ValueError("操作员选用截止时间必须晚于本次确认时间")
        if (
            not preview.eligible_for_adoption
            or preview.selection is None
            or preview.new_net_loss_db is None
            or request.route_digest != preview.selection.route_digest
        ):
            raise ValueError("核对证据不满足采用条件：" + "；".join(preview.blockers or ["通路不匹配"]))

        imp = db.get(EmquestOutputImport, review.import_id)
        selection = preview.selection
        scope, reference = _emquest_adoption_scope(review, selection)
        pointer = db.query(EmquestRouteSelection).filter_by(**scope).one_or_none()
        previous_id = pointer.adoption_id if pointer else None
        if previous_id != request.expected_current_adoption_id:
            raise RouteApplicationConflict("当前采用指针已变化，请重新预览")

        ident = uuid4()
        payload = review.review_payload or {}
        record = EmquestAdoptionRecord(
            id=ident,
            predecessor_id=previous_id,
            review_id=review.id,
            review_version=review.version,
            import_id=imp.id,
            import_filename=imp.filename,
            import_sha256=imp.sha256,
            selection_snapshot=selection,
            file_port=review.file_port,
            frequency_mhz=review.frequency_mhz,
            external_gain_db=review.external_gain_db,
            net_loss_db=preview.new_net_loss_db,
            measured_at=_ensure_aware(review.measured_at),
            imported_at=_ensure_aware(imp.imported_at),
            reviewed_at=_ensure_aware(review.reviewed_at),
            coverage_snapshot={
                "frequency_mhz": review.frequency_mhz,
                "polarization": selection.polarization,
                "reference_identity_digest": scope["reference_identity_digest"],
                "adopted_at": now.isoformat(),
                "adoption_valid_until": request.adoption_valid_until.isoformat(),
                "validity_source": "operator_declared_adoption_window",
                "validity_basis": payload.get("validity_basis"),
            },
            reference_snapshot=reference,
            reference_plane_snapshot=copy.deepcopy(payload.get("reference_plane") or {}),
            compensation_location_snapshot=copy.deepcopy(payload.get("compensation_location") or {}),
            adoption_evidence_snapshot={
                "import_measured_at": (
                    _ensure_aware(imp.measured_at).isoformat()
                    if imp is not None and imp.measured_at is not None
                    else None
                ),
                "source_origin": "emquest_output_import",
                "import_id": str(imp.id),
                "import_filename": imp.filename,
                "import_sha256": imp.sha256,
                "review_id": str(review.id),
                "review_version": review.version,
                "measured_at": _ensure_aware(review.measured_at).isoformat(),
                "imported_at": _ensure_aware(imp.imported_at).isoformat(),
                "reviewed_at": _ensure_aware(review.reviewed_at).isoformat(),
                "evaluated_at": now.isoformat(),
                "method": "emquest_external_gain_import",
                "blockers": [],
                "warnings": preview.warnings,
                "measurement_provenance": "real",
                "certification_status": "unknown",
                "review_payload_snapshot": copy.deepcopy(payload),
            },
            operator_confirmed=True,
            certification_status="unknown",
            confirmed_at=now,
            confirmed_by=actor,
        )
        db.add(
            EmquestRouteAdoption(
                id=ident,
                lab_profile_id=lab_id,
                review_id=review.id,
                import_id=imp.id,
                topology_id=selection.topology_id,
                operating_mode=selection.operating_mode,
                chain_id=selection.chain_id,
                frequency_mhz=review.frequency_mhz,
                idempotency_key=request.idempotency_key,
                request_payload=request.model_dump(mode="json"),
                record=record.model_dump(mode="json"),
            )
        )
        db.flush()
        if pointer is None:
            db.add(EmquestRouteSelection(**scope, adoption_id=ident, version=1))
            db.flush()
        else:
            changed = db.execute(
                update(EmquestRouteSelection)
                .where(
                    EmquestRouteSelection.id == pointer.id,
                    EmquestRouteSelection.version == pointer.version,
                    EmquestRouteSelection.adoption_id == previous_id,
                )
                .values(adoption_id=ident, version=pointer.version + 1)
                .execution_options(synchronize_session=False)
            )
            if changed.rowcount != 1:
                raise RouteApplicationConflict("当前采用指针已被另一确认推进")
        db.commit()
        return record, True
    except RouteApplicationConflict:
        db.rollback()
        existing = _replay_adoption(db, lab_id, request)
        if existing is not None:
            return existing, False
        raise
    except (IntegrityError, OperationalError) as exc:
        db.rollback()
        if isinstance(exc, OperationalError) and not (
            db.get_bind().dialect.name == "sqlite" and "locked" in str(exc).lower()
        ):
            raise
        existing = _replay_adoption(db, lab_id, request)
        if existing is not None:
            return existing, False
        raise RouteApplicationConflict("当前采用发生并发冲突，请重新预览") from exc
    except Exception:
        db.rollback()
        raise


def list_emquest_adoptions(
    db,
    lab_id: UUID,
    *,
    topology_id: UUID | None = None,
    chain_id: str | None = None,
) -> list[EmquestAdoptionRecord]:
    if db.get(LabProfile, lab_id) is None:
        raise LookupError("实验室不存在")
    query = db.query(EmquestRouteAdoption).filter_by(lab_profile_id=lab_id)
    if topology_id is not None:
        query = query.filter_by(topology_id=topology_id)
    if chain_id is not None:
        query = query.filter_by(chain_id=chain_id)
    rows = query.all()
    return sorted(
        (EmquestAdoptionRecord.model_validate(r.record) for r in rows),
        key=lambda rec: rec.confirmed_at,
        reverse=True,
    )


def revoke_emquest_adoption(
    db,
    lab_id: UUID,
    adoption_id: UUID,
    body: RevokeEmquestAdoptionRequest,
    actor: str | None = None,
) -> tuple[EmquestRevocationRecord, bool]:
    """停止该次导入采用在后续执行中的选用，不影响历史已冻结执行。"""
    def _replay():
        existing = (
            db.query(EmquestRouteRevocation)
            .filter_by(lab_profile_id=lab_id, adoption_id=adoption_id)
            .one_or_none()
        )
        if existing is None:
            return None
        rec = EmquestRevocationRecord.model_validate(existing.record)
        if rec.reason == body.reason:
            return rec
        raise RouteApplicationConflict("该次导入采用已按另一理由撤销")

    try:
        adoption = (
            db.query(EmquestRouteAdoption)
            .filter_by(id=adoption_id, lab_profile_id=lab_id)
            .one_or_none()
        )
        if adoption is None:
            raise LookupError("当前实验室找不到这条 EMQuest 采用记录")
        lock_emquest_adoptions(db, [adoption.id])
        replayed = _replay()
        if replayed is not None:
            return replayed, False
        now = datetime.now(timezone.utc)
        ident = uuid4()
        record = EmquestRevocationRecord(
            id=ident,
            lab_profile_id=lab_id,
            adoption_id=adoption.id,
            review_id=adoption.review_id,
            reason=body.reason,
            revoked_at=now,
            revoked_by=actor,
        )
        db.add(
            EmquestRouteRevocation(
                id=ident,
                lab_profile_id=lab_id,
                adoption_id=adoption.id,
                review_id=adoption.review_id,
                record=record.model_dump(mode="json"),
            )
        )
        db.commit()
        return record, True
    except IntegrityError as exc:
        db.rollback()
        replayed = _replay()
        if replayed is not None:
            return replayed, False
        raise RouteApplicationConflict("并发撤销冲突，请刷新重试") from exc
    except Exception:
        db.rollback()
        raise


def build_emquest_coverage_gap_report(
    db,
    *,
    lab_id: UUID,
    topology_id: UUID,
    operating_mode: str,
    target_frequency_mhz: float,
) -> EmquestCoverageGapReport:
    """按当前接线图与目标频点，明确列出每条通路的沿用、缺端口、缺频点、待核对与需复测情况。"""
    _validate_lab_topology_mode(db, lab_id, topology_id, operating_mode)
    routes = list_individual_route_selections(db, lab_id, topology_id, operating_mode)
    events = current_events(db, routes[0].chamber_id) if routes else []

    reviews = (
        db.query(EmquestRouteReview)
        .filter_by(lab_id=lab_id, topology_id=topology_id, operating_mode=operating_mode)
        .order_by(EmquestRouteReview.updated_at.desc())
        .all()
    )
    imp_ids = {r.import_id for r in reviews}
    imps = (
        {
            imp.id: imp
            for imp in db.query(EmquestOutputImport).filter(EmquestOutputImport.id.in_(imp_ids)).all()
        }
        if imp_ids
        else {}
    )
    revoked = revoked_emquest_adoption_ids(db, lab_id)
    pointers = (
        db.query(EmquestRouteSelection)
        .filter_by(
            lab_profile_id=lab_id,
            topology_id=topology_id,
            operating_mode=operating_mode,
            frequency_mhz=target_frequency_mhz,
        )
        .all()
    )
    now = datetime.now(timezone.utc)

    rows: list[EmquestCoverageGapRow] = []
    checklist: list[str] = []
    counts = {
        "adopted": 0,
        "approved_not_adopted": 0,
        "pending_review": 0,
        "missing_port_mapping": 0,
        "missing_frequency": 0,
        "needs_retest_replaced": 0,
    }

    for route in routes:
        chain_reviews = [r for r in reviews if r.chain_id == route.chain_id]
        freq_reviews = [
            r for r in chain_reviews if math.isclose(r.frequency_mhz, target_frequency_mhz, rel_tol=0.0, abs_tol=1e-6)
        ]

        # 检查是否已有有效采用
        active_adoption: EmquestAdoptionRecord | None = None
        for pointer in [p for p in pointers if p.chain_id == route.chain_id]:
            if pointer.adoption_id in revoked:
                continue
            saved = db.get(EmquestRouteAdoption, pointer.adoption_id)
            if saved is None:
                continue
            rec = EmquestAdoptionRecord.model_validate(saved.record)
            until = datetime.fromisoformat(str(rec.coverage_snapshot["adoption_valid_until"]).replace("Z", "+00:00"))
            if rec.selection_snapshot.route_digest == route.route_digest and until > now:
                conflict = replacement_conflict(
                    events,
                    route.topology_id,
                    operating_mode,
                    route.chain_id,
                    route.route_digest,
                    _ensure_aware(rec.measured_at),
                )
                if conflict is None:
                    rec_imp = imps.get(rec.import_id)
                    raw_imp_ts = (
                        _ensure_aware(rec_imp.measured_at)
                        if rec_imp is not None and rec_imp.measured_at is not None
                        else (
                            datetime.fromisoformat(
                                str(rec.adoption_evidence_snapshot["import_measured_at"]).replace("Z", "+00:00")
                            )
                            if isinstance(rec.adoption_evidence_snapshot, dict)
                            and rec.adoption_evidence_snapshot.get("import_measured_at")
                            else None
                        )
                    )
                    if raw_imp_ts is not None:
                        conflict = replacement_conflict(
                            events,
                            route.topology_id,
                            operating_mode,
                            route.chain_id,
                            route.route_digest,
                            raw_imp_ts,
                        )
                if conflict is None:
                    active_adoption = rec
                    break

        if active_adoption is not None:
            counts["adopted"] += 1
            rows.append(
                EmquestCoverageGapRow(
                    chain_id=route.chain_id,
                    ce_port=route.ce_port,
                    probe_id=route.probe_id,
                    polarization=route.polarization,
                    route_digest=route.route_digest,
                    status="adopted",
                    file_port=active_adoption.file_port,
                    import_filename=active_adoption.import_filename,
                    import_sha256=active_adoption.import_sha256,
                    external_gain_db=active_adoption.external_gain_db,
                    net_loss_db=active_adoption.net_loss_db,
                    review_id=active_adoption.review_id,
                    adoption_id=active_adoption.id,
                    missing_items=[],
                    recommendation="已确认采用，可直接沿用",
                )
            )
            continue

        if not chain_reviews:
            counts["missing_port_mapping"] += 1
            msg = f"通路 {route.chain_id}（{route.ce_port} → 探头 {route.probe_id} {route.polarization} 极化）尚未建立文件端口映射"
            checklist.append(msg)
            rows.append(
                EmquestCoverageGapRow(
                    chain_id=route.chain_id,
                    ce_port=route.ce_port,
                    probe_id=route.probe_id,
                    polarization=route.polarization,
                    route_digest=route.route_digest,
                    status="missing_port_mapping",
                    missing_items=["未关联任何 EMQuest 文件端口"],
                    recommendation=msg,
                )
            )
            continue

        if not freq_reviews:
            counts["missing_frequency"] += 1
            have_freqs = sorted({f"{r.frequency_mhz:g}" for r in chain_reviews})
            msg = (
                f"通路 {route.chain_id}（{route.ce_port} → 探头 {route.probe_id} {route.polarization} 极化）"
                f"缺少 {target_frequency_mhz:g} MHz 实测频点（当前仅有 {', '.join(have_freqs)} MHz），须补测 {target_frequency_mhz:g} MHz"
            )
            checklist.append(msg)
            rows.append(
                EmquestCoverageGapRow(
                    chain_id=route.chain_id,
                    ce_port=route.ce_port,
                    probe_id=route.probe_id,
                    polarization=route.polarization,
                    route_digest=route.route_digest,
                    status="missing_frequency",
                    file_port=chain_reviews[0].file_port,
                    import_filename=imps[chain_reviews[0].import_id].filename if chain_reviews[0].import_id in imps else None,
                    import_sha256=imps[chain_reviews[0].import_id].sha256 if chain_reviews[0].import_id in imps else None,
                    missing_items=[f"缺少目标频点 {target_frequency_mhz:g} MHz 的外部增益数据"],
                    recommendation=msg,
                )
            )
            continue

        latest = freq_reviews[0]
        imp = imps.get(latest.import_id)
        conflict = (
            replacement_conflict(
                events,
                route.topology_id,
                operating_mode,
                route.chain_id,
                route.route_digest,
                _ensure_aware(latest.measured_at),
            )
            if latest.measured_at is not None
            else None
        )
        if conflict is None and imp is not None and imp.measured_at is not None:
            conflict = replacement_conflict(
                events,
                route.topology_id,
                operating_mode,
                route.chain_id,
                route.route_digest,
                _ensure_aware(imp.measured_at),
            )
        if conflict is not None:
            counts["needs_retest_replaced"] += 1
            reason_text = describe_conflict(route.chain_id, conflict)
            checklist.append(reason_text)
            rows.append(
                EmquestCoverageGapRow(
                    chain_id=route.chain_id,
                    ce_port=route.ce_port,
                    probe_id=route.probe_id,
                    polarization=route.polarization,
                    route_digest=route.route_digest,
                    status="needs_retest_replaced",
                    file_port=latest.file_port,
                    import_filename=imp.filename if imp else None,
                    import_sha256=imp.sha256 if imp else None,
                    external_gain_db=latest.external_gain_db,
                    net_loss_db=latest.net_loss_db,
                    review_id=latest.id,
                    missing_items=[reason_text],
                    recommendation=f"换件生效时间晚于原始测量时间，须在 {target_frequency_mhz:g} MHz 重新测量",
                )
            )
            continue

        if latest.status == "approved" and latest.route_digest == route.route_digest:
            counts["approved_not_adopted"] += 1
            rows.append(
                EmquestCoverageGapRow(
                    chain_id=route.chain_id,
                    ce_port=route.ce_port,
                    probe_id=route.probe_id,
                    polarization=route.polarization,
                    route_digest=route.route_digest,
                    status="approved_not_adopted",
                    file_port=latest.file_port,
                    import_filename=imp.filename if imp else None,
                    import_sha256=imp.sha256 if imp else None,
                    external_gain_db=latest.external_gain_db,
                    net_loss_db=latest.net_loss_db,
                    review_id=latest.id,
                    missing_items=[],
                    recommendation="审核有效，请确认采用并填写选用截止时间",
                )
            )
        elif latest.status == "rejected":
            checklist.append(f"通路 {route.chain_id} 在 {target_frequency_mhz:g} MHz 的导入记录已标记不采用，须补测")
            rows.append(
                EmquestCoverageGapRow(
                    chain_id=route.chain_id,
                    ce_port=route.ce_port,
                    probe_id=route.probe_id,
                    polarization=route.polarization,
                    route_digest=route.route_digest,
                    status="rejected",
                    file_port=latest.file_port,
                    import_filename=imp.filename if imp else None,
                    import_sha256=imp.sha256 if imp else None,
                    external_gain_db=latest.external_gain_db,
                    net_loss_db=latest.net_loss_db,
                    review_id=latest.id,
                    missing_items=["已标记不采用"],
                    recommendation="已标记不采用，须安排补测",
                )
            )
        else:
            counts["pending_review"] += 1
            items = list((latest.review_payload or {}).get("missing_items") or [])
            checklist.append(
                f"通路 {route.chain_id}（{target_frequency_mhz:g} MHz）待核对：{'；'.join(items[:2])}"
            )
            rows.append(
                EmquestCoverageGapRow(
                    chain_id=route.chain_id,
                    ce_port=route.ce_port,
                    probe_id=route.probe_id,
                    polarization=route.polarization,
                    route_digest=route.route_digest,
                    status="pending_review",
                    file_port=latest.file_port,
                    import_filename=imp.filename if imp else None,
                    import_sha256=imp.sha256 if imp else None,
                    external_gain_db=latest.external_gain_db,
                    net_loss_db=latest.net_loss_db,
                    review_id=latest.id,
                    missing_items=items,
                    recommendation="待补齐核对依据后再决定采用或补测",
                )
            )

    return EmquestCoverageGapReport(
        lab_profile_id=lab_id,
        topology_id=topology_id,
        operating_mode=operating_mode,
        target_frequency_mhz=target_frequency_mhz,
        total_routes=len(rows),
        adopted_count=counts["adopted"],
        approved_not_adopted_count=counts["approved_not_adopted"],
        pending_review_count=counts["pending_review"],
        missing_mapping_count=counts["missing_port_mapping"],
        missing_frequency_count=counts["missing_frequency"],
        needs_retest_count=counts["needs_retest_replaced"],
        rows=rows,
        retest_checklist=checklist,
    )
