"""演练报告走只读 HTTP；用实际批采集和传导演练服务产生冻结证据。"""
import csv
from copy import deepcopy
from io import BytesIO, StringIO
from uuid import UUID, uuid4

import pytest
from pypdf import PdfReader

from app.models.calibration import CalibrationCertificate
from app.models.diagnostic_run import DiagnosticRun
from app.models.route_calibration import RouteCalibrationApplication, RouteCalibrationSelection
from app.models.vrt_conducted_rehearsal import VrtConductedRehearsal
from app.models.vrt_port_calibration import VrtPortCalibration
from app.services.road_test.conducted_rehearsal import preview_rehearsal, save_rehearsal
from tests.test_mock_batch_workflow import (
    automatic, batch_mock, batch_wait, chamber, client, configured, db_session,
    lab_profile, preview, root, topology_two_chains,
)
from tests.test_pc04a13_shared_transaction import fast


def reports(lab):
    return f"/api/v1/lab-profiles/{lab}/calibration-rehearsals"


def conducted(db, lab, prefix=""):
    ports = [dict(tx=i, input_port=i, output_port=j, rx=j, tx_cable=prefix + f"=A{i}",
                  tx_loss_db=None, rx_cable=f"RX{j}", rx_loss_db=.3)
             for i in (1, 2) for j in (1, 2)]
    scope = dict(scenario_id="highway-high-speed-001", topology_id=str(uuid4()), device_configuration_key="b41")
    if not prefix:
        scope["asset"] = {"name": "工程演练.smu", "sha256": "87" * 32}
    reference = dict(lab_id=str(lab), ports=ports, frequency_mhz=2565., bandwidth_mhz=20.)
    data = preview_rehearsal(scope, reference, {prefix + "=A1": 1, prefix + "=A2": 0})
    return save_rehearsal(db, data, data["sha256"], uuid4())


@pytest.fixture
def batch(client, configured, topology_two_chains, batch_mock):
    url = root(configured)
    request = automatic(topology_two_chains)
    request["references"][0]["receive_cable_source"] = "+1,2"
    body = preview(client, url, request)
    response = client.post(url, json=body, headers={"Idempotency-Key": str(uuid4())})
    assert response.status_code == 202, response.text
    return batch_wait(client, url + "/" + response.json()["job_id"], "completed")


def counts(db):
    return [db.query(model).count() for model in (
        CalibrationCertificate, VrtPortCalibration, RouteCalibrationApplication, RouteCalibrationSelection,
    )]


def test_report(client, db_session, configured, batch):
    before = counts(db_session)
    url = reports(configured.id)
    old = conducted(db_session, configured.id)
    for _ in range(20):
        conducted(db_session, configured.id)
    page = client.get(url + "?offset=20&limit=2")
    assert page.status_code == 200, page.text
    assert page.json()["total"] == 22
    assert {r["id"] for r in page.json()["items"]} == {batch["job_id"], old["id"]}
    for kind, ident, count, source, samples in [
        ("batch", batch["job_id"], 2, "operator_supplied_synthetic", 4),
        ("conducted", old["id"], 4, "simulated_port_rehearsal", 20),
    ]:
        path = f"{url}/{kind}/{ident}"
        report = client.get(path).json()
        assert report["id"] == ident and report["complete"] and report["formal_eligible"] is False
        assert report["completed"] == report["total"] == len(report["rows"]) == count
        assert report["created_at"].endswith(("Z", "+00:00"))
        assert report == client.get(path).json()
        pdf = client.get(path + "/pdf")
        assert pdf.status_code == 200 and pdf.headers["content-type"] == "application/pdf"
        pages = PdfReader(BytesIO(pdf.content)).pages
        assert pages and all("模拟演练，非实测，不是校准证书" in p.extract_text() for p in pages)
        assert ident in pages[0].extract_text()
        response = client.get(path + "/csv")
        rows = list(csv.DictReader(StringIO(response.content.decode("utf-8-sig"))))
        assert len(rows) == samples
        assert all(r["formal_eligible"] == "false" and r["simulation_input_source"] == source
                   and r["record_id"] == ident for r in rows)
        if kind == "batch":
            assert {r["net_loss_db"] for r in rows} == {"29.0"}
            assert "'+1,2" in {r["receive_cable_source"] for r in rows}
            assert {r["expected_loss_db"] for r in rows} == {"999.0"}
        else:
            for phrase in ("工程演练.smu", "工程文件摘要（SHA-256）", "87" * 32, "演练摘要", old["sha256"]):
                assert phrase in report["scope"] and phrase in rows[0]["scope"]
                assert phrase in "".join("".join(p.extract_text().split()) for p in pages)
            assert rows[0]["cable_id"] == "'=A1" and rows[0]["received_dbm"] == "-1.1"
            assert {r["input_source"] for r in rows} == {"topology", "manual"}
    assert counts(db_session) == before


def test_every_page_and_csv_whitespace(client, db_session, configured):
    saved = conducted(db_session, configured.id, "\u2003=" + "线缆" * 680)
    path = reports(configured.id) + "/conducted/" + saved["id"]
    assert "工程文件摘要（SHA-256）：未记录" in client.get(path).json()["scope"]
    pages = PdfReader(BytesIO(client.get(path + "/pdf").content)).pages
    assert len(pages) > 1
    assert all("模拟演练，非实测，不是校准证书" in p.extract_text() for p in pages)
    rows = csv.DictReader(StringIO(client.get(path + "/csv").content.decode("utf-8-sig")))
    assert next(rows)["cable_id"].startswith("'\u2003=")


def test_precision(client, configured, topology_two_chains, batch_mock):
    url = root(configured)
    request = automatic(topology_two_chains)
    for mock, diff in zip(request["mock_inputs"], (.1, .000001)):
        mock["samples"][0]["received_dbm"] -= diff
    body = preview(client, url, request)
    first = client.post(url, json=body, headers={"Idempotency-Key": str(uuid4())}).json()
    batch_wait(client, url + "/" + first["job_id"], "completed")
    path = reports(configured.id) + "/batch/" + first["job_id"]
    pdf = PdfReader(BytesIO(client.get(path + "/pdf").content))
    text = "".join("".join(p.extract_text().split()) for p in pdf.pages)
    assert "标准差0.0707dB" in text and "标准差7.0711e-07dB" in text
    rows = csv.DictReader(StringIO(client.get(path + "/csv").content.decode("utf-8-sig")))
    assert max(float(r["sample_std_db"]) for r in rows) == pytest.approx(.07071067811865)


def partial(client, path):
    response = client.get(path)
    assert response.status_code == 200
    detail = response.json()
    assert not detail["complete"] and detail["reason"]
    for suffix in ("/csv", "/pdf"):
        assert client.get(path + suffix).status_code == 409
    return detail


def test_scope_and_partial(client, db_session, configured, batch):
    record = conducted(db_session, configured.id)
    for kind, ident in [("batch", batch["job_id"]), ("conducted", record["id"])]:
        for suffix in ("", "/csv", "/pdf"):
            assert client.get(f"{reports(uuid4())}/{kind}/{ident}{suffix}").status_code == 404
    url = reports(configured.id)
    child = db_session.get(DiagnosticRun, UUID(batch["items"][0]["run_id"]))
    original = deepcopy(child.sequence_evidence)
    for damage in ("final", "lease", "source", "binding", "exchange", "sample", "result", "status", "snapshot"):
        evidence = deepcopy(original)
        value = evidence["extra"]["fixed_route_acquisition"]
        if damage == "final":
            value["states"]["batch_finalization_id"] = "different"
        elif damage == "lease":
            value["states"]["lease_id"] = "different"
        elif damage == "source":
            value.pop("simulation_input_source")
        elif damage == "binding":
            value["configuration"]["binding"]["runtime_driver"]["simulated"] = False
        elif damage == "exchange":
            value["exchanges"][0]["simulated"] = False
        elif damage == "sample":
            value["samples"].pop()
        elif damage == "result":
            value["net_loss_db"] = 0
        elif damage == "snapshot":
            value["configuration"]["snapshot"]["digest"] = "a" * 64
        else:
            value["status"] = "completed"
        child.sequence_evidence = evidence
        db_session.commit()
        detail = partial(client, url + "/batch/" + batch["job_id"])
        assert detail["completed"] == 1 and detail["rows"][0]["loss_db"] == 29, damage
        db_session.refresh(child)
        assert child.sequence_evidence == evidence
    row = db_session.get(VrtConductedRehearsal, UUID(record["id"]))
    row.evidence = {**row.evidence, "rows": []}
    db_session.commit()
    partial(client, url + "/conducted/" + record["id"])
    assert not any(r["complete"] for r in client.get(url).json()["items"])


def test_history_and_interruption(client, db_session, configured, batch, batch_mock):
    jobs, _ = batch_mock
    parent = db_session.get(DiagnosticRun, UUID(batch["job_id"]))
    url = reports(configured.id)
    path = url + "/batch/" + batch["job_id"]
    saved = jobs._payload(parent)
    saved["request"].pop("auto_virtual_steps", None)
    for item in saved["items"]:
        item.pop("virtual_step", None)
    parent.params = deepcopy(saved["request"])
    jobs._save_parent(parent, saved)
    db_session.commit()
    assert client.get(path + "/csv").status_code == 200
    for changes in [dict(status="running"), dict(status="cancelled"), dict(status="failed"),
                    dict(finalization_committed=False), dict(items=saved["items"][:1])]:
        jobs._save_parent(parent, {**saved, **changes})
        db_session.commit()
        detail = partial(client, path)
        if changes.get("status") == "running":
            assert detail["status"] == "interrupted"
    changed = deepcopy(saved)
    changed["request"]["mock_inputs"][0]["samples"][0]["received_dbm"] = 0
    parent.params = deepcopy(changed["request"])
    jobs._save_parent(parent, changed)
    db_session.commit()
    partial(client, path)
    parent.params = {**saved["request"], "mock_inputs": None}
    db_session.commit()
    assert client.get(url).json()["total"] == 0
    assert client.get(path).status_code == 404
