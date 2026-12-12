import hashlib
import json
import re
from pathlib import Path
from zipfile import ZipFile

from playwright.sync_api import expect

LAB = "PC06A2入口甲"
RT_LAB = "隔离模拟实验室"


def tab(page, name):
    page.get_by_role("tab", name=name, exact=True).click()


def button(scope, name):
    return scope.get_by_role("button", name=name, exact=True)


def choose(page, scope, label, option):
    field = scope.get_by_role("textbox", name=label, exact=True)
    current = field.input_value()
    if label != "本次采用的接线图" and (
        current == option or isinstance(option, re.Pattern) and option.search(current)
    ):
        return
    field.click()
    page.get_by_role("option", name=option, exact=isinstance(option, str)).click()


def cal_workspace(page):
    choose(page, page, "当前 LabProfile", re.compile(LAB))
    tab(page, "系统校准")
    button(page, "首次校准系统").click()
    expect(page.get_by_text("请选择已保存的接线图。", exact=True)).to_be_visible()
    choose(page, page, "本次采用的接线图", re.compile("显式路径甲"))
    expect(page.get_by_text("在已保存的接线图中匹配到 2 条通路。")).to_be_visible()


def calibration(page, run, frequency, chain):
    cal_workspace(page)
    tab(page, "采集与导入数据")
    page.get_by_text("外接信号源实测", exact=True).click()
    panel = page.get_by_test_id("external-source-calibration-panel")
    panel.locator("summary").click()
    choose(page, panel, "待补测物理通路", re.compile(chain))
    panel.get_by_label("目标频点列表（MHz，逗号分隔）").fill(str(frequency))
    button(panel, "生成接法指引并开始任务（模拟演练）").click()
    session = panel.get_by_test_id("external-source-active-session")
    confirm = session.get_by_label("已确认停发并按图改接外部信号源至被测通路注入接头")
    confirm.check()
    measure = button(session, "执行被测通路测量并计算")
    measure.click()
    expect(session.get_by_text("缺少目标频点", exact=False)).to_be_visible()
    run.capture(page, f"cal-{frequency}-missing")
    button(session, "执行参考测量（记录注入点实际功率）").click()
    expect(session.get_by_test_id("safe-rewire-prompt")).to_be_visible()
    confirm.check()
    with page.expect_response(
        lambda r: r.request.method == "POST" and "external-source" in r.url
    ) as received:
        measure.click()
    data = received.value.json()
    assert data["chain_id"] == chain and set(data["route_readings"]) == {
        str(frequency)
    }, data
    assert (
        data["measurement_provenance"] == "simulated"
        and data["formal_adoption_eligible"] is False
    )
    reading = data["route_readings"][str(frequency)]
    assert (
        reading["net_loss_db"] is not None
        and reading["injected_power_dbm"]
        == data["reference_readings"][str(frequency)]["injected_power_dbm"]
    )
    expect(session.get_by_text("采集完成（模拟演练）")).to_be_visible()
    expect(session.get_by_text(str(frequency), exact=True).last).to_be_visible()
    run.save(f"cal-{frequency}", data)
    return data["id"]


def case_library(page):
    tab(page, "测试管理")
    tab(page, "测试用例库")


def card(page, name):
    page.get_by_placeholder("搜索用例名称、标签...").fill(name)
    heading = page.get_by_role("button", name=re.compile("界面回归"))
    if heading.get_attribute("aria-expanded") == "false":
        heading.click()
    return (
        page.locator(".mantine-Paper-root")
        .filter(has=page.get_by_text(name, exact=True))
        .last
    )


def edit_case(page, name):
    card(page, name).locator("button:has(svg.tabler-icon-edit)").click()
    return page.get_by_role("dialog", name=re.compile("编辑 TestCase"))


def make_case(page, run, tech, name, *, copy_from=None):
    case_library(page)
    button(page, "新建用例").click()
    dlg = page.get_by_role("dialog", name=re.compile("新建测试用例"))
    dlg.get_by_label("名称", exact=False).first.fill(name)
    if copy_from:
        choose(page, dlg, "起点", copy_from)
    if dlg.get_by_role("textbox", name="LabProfile", exact=True).input_value() != LAB:
        choose(page, dlg, "LabProfile", LAB)
    dlg.get_by_label("类别").fill("界面回归")
    button(dlg, "创建并配置参数").click()
    editor = page.get_by_role("dialog", name=re.compile("编辑 TestCase"))
    field = editor.get_by_label("无线制式")
    if tech == "LTE":
        if copy_from:
            expect(field).to_have_value("LTE")
            expect(editor.get_by_label("LTE DL EARFCN")).to_have_value("1575")
        else:
            choose(page, editor, "无线制式", "LTE")
        editor.get_by_label("频段 Band").fill("B3")
        editor.get_by_label("LTE DL EARFCN").fill("1575")
        freq, bw = 1842.5, 10 if copy_from else 20
    else:
        expect(field).to_have_value("5G NR")
        editor.get_by_label("频段 Band").fill("N78")
        freq, bw = 3549.99, 40
    editor.get_by_label("中心频率 (MHz)").fill(str(freq))
    editor.get_by_label("带宽", exact=True).fill(str(bw))
    editor.get_by_label("每方位请求窗口数").fill("1")
    with page.expect_response(
        lambda r: r.request.method == "PATCH" and "/cases/" in r.url
    ) as saved:
        button(editor, "保存").click()
    result = saved.value
    assert result.ok, result.text()
    saved_data = result.json()
    run.save(name + "-saved", saved_data)
    expect(editor).not_to_be_visible()
    page.reload(wait_until="commit", timeout=90000)
    case_library(page)
    editor = edit_case(page, name)
    expect(editor.get_by_label("无线制式")).to_have_value(tech)
    assert float(editor.get_by_label("中心频率 (MHz)").input_value()) == freq
    assert (
        float(
            editor.get_by_label("带宽", exact=True).input_value().removesuffix(" MHz")
        )
        == bw
    )
    expect(editor.get_by_label("频段 Band")).to_have_value(
        "B3" if tech == "LTE" else "N78"
    )
    run.capture(page, name + "-reopen")
    return saved_data["id"]


def execute_case(page, run, name):
    case_library(page)
    card(page, name).locator("button:has(svg.tabler-icon-player-play)").click()
    dlg = page.get_by_role("dialog", name="确认执行测试用例")
    with page.expect_response(
        lambda r: r.url.endswith("/execute") and r.request.method == "POST"
    ) as accepted:
        button(dlg, "开始执行").click()
    assert accepted.value.ok, accepted.value.text()
    ident = accepted.value.json()["execution_id"]
    run.save(name + "-launch", accepted.value.json())
    for _ in range(150):
        with page.expect_response(
            lambda r: r.url.endswith("/cases/executions/" + ident), timeout=15000
        ) as polled:
            pass
        data = polled.value.json()
        if data.get("status") not in ("running", "pending"):
            break
    run.save(name + "-terminal", data)
    assert data["status"] == "completed", (
        ident,
        data.get("failed_phase"),
        data.get("error_message"),
    )
    notice = (
        page.locator(".mantine-Notification-root")
        .filter(has_text=ident[:8])
        .filter(has_text="用例执行完成")
    )
    expect(notice.first).to_be_visible()
    assert data["execution_evidence_outcome"]["formal_eligible"] is False
    # 仅核对本次界面启动的执行；读连接无法修改库。
    import sqlite3
    from contextlib import closing

    with closing(sqlite3.connect(f"file:{run.database}?mode=ro", uri=True)) as db:
        row = db.execute(
            "select config, validation_details from test_executions where id=?",
            (ident.replace("-", ""),),
        ).fetchone()
    cfg, details = map(json.loads, row)
    bs = cfg["base_station_execution_evidence"]
    setting = bs["requested_config"]["payload"]
    carrier = run.read(name + "-saved")["configuration"]["component_carriers"][0]
    assert bs["execution_mode"] == "simulated" and details["verdict"] == "UNKNOWN"
    assert (
        setting["radio_technology"] == carrier["radio_technology"]
        and setting["frequency_mhz"] == carrier["frequency_hz"] / 1e6
    )
    assert (
        setting["bandwidth_mhz"] == carrier["bandwidth_mhz"]
        and setting["band"].upper() == carrier["band"].upper()
    )
    cal = cfg["route_calibration_freeze"]
    assert cal["frequency_mhz"] == setting["frequency_mhz"]
    assert all(
        r["source_id"] is None and r["value_db"] is None for r in cal["route_entries"]
    )
    run.save(
        name + "-settings",
        {
            "execution_id": ident,
            "applied_simulation_input": setting,
            "verdict": details["verdict"],
            "calibration": cal,
        },
    )
    return ident


def wrong_adapter(page, run, name):
    case_library(page)
    card(page, name).locator("button:has(svg.tabler-icon-player-play)").click()
    dlg = page.get_by_role("dialog", name="确认执行测试用例")
    with page.expect_response(
        lambda r: r.url.endswith("/execute") and r.request.method == "POST"
    ) as attempt:
        button(dlg, "开始执行").click()
    reason = attempt.value.json()["detail"]
    assert (
        not attempt.value.ok
        and "requested RAT 'lte' is not implemented by adapter 'uxm'" in reason
    )
    run.save("incompatible-adapter", {"reason": reason, "http": attempt.value.status})
    return reason


def report_calibration(page, run):
    setup = run.read("conducted-report")["conducted_setup"]
    tab(page, "数据归档与报告")
    tab(page, "我的报告")
    assert setup.get("calibration"), (
        "此次模拟传导报告没有逐端口校准记录，界面提示历史追溯未生成，无法核实适用校准。"
    )
    ref = setup["calibration"]
    assert ref["mock_only"] and ref["formal_eligible"] is False
    assert ref["frequency_mhz"] == 2565 and ref["bandwidth_mhz"] == 100
    assert len(ref["ports"]) == 8 and len({(p["tx"], p["rx"]) for p in ref["ports"]}) == 8
    assert all(p["tx_cable"] and p["rx_cable"] and p["tx_loss_db"] is not None and p["rx_loss_db"] is not None for p in ref["ports"])
    from pypdf import PdfReader
    pages = PdfReader(run.out / "conducted-archive.pdf").pages
    document = "\n".join(p.extract_text() for p in pages)
    assert "逐端口模拟校准参考" in document
    assert setup["lab_profile_id"] == ref["lab_id"]
    assert ref == run.read("conducted-execution")["config"]["conducted"]["calibration"]
    for row in ref["ports"]:
        assert (row["tx_loss_db"], row["rx_loss_db"]) == (0.5, 0.3)
        assert row["tx_cable"] in document and row["rx_cable"] in document
    return ref


def guide_shot(page, run, mode, step, control):
    """保存操作员点下一步之前的浏览器画面。"""
    expect(control).to_be_visible()
    control.evaluate("(element) => element.scrollIntoView({block: 'center', behavior: 'instant'})")
    page.screenshot(path=run.out / f"guide-{mode}-{step}.png", animations="disabled")


def build_project(page, run, mode):
    tab(page, "信道工作台")
    page.locator("label").get_by_text("RT 动态", exact=True).click()
    panel = page.get_by_role("heading", name="从 MPDB 创建信道工程").locator(
        "xpath=../.."
    )
    with page.expect_response(
        lambda r: r.url.endswith("/mpdb-projects/import"), timeout=90000
    ) as loaded:
        panel.locator("input[type=file]").first.set_input_files(run.mpdb)
    assert loaded.value.ok, loaded.value.text()
    src = loaded.value.json()
    assert len(src["timing"]["tx_ports"]) == 4 and len(src["timing"]["rx_ports"]) == 2
    if mode == "ota":
        panel.get_by_text("空口（OTA）", exact=True).click()
        panel.locator("input[type=file]").last.set_input_files(run.design)
        if not src["timing"]["source_times_s"]:
            choose(page, panel, "播放时间的依据", re.compile("假定恒速"))
            panel.get_by_label("操作员假定的恒定速度").fill("5")
    elif src["clustering"] == "missing":
        choose(
            page,
            panel,
            "这份数据没有已收录的射线分组，请选择分组方式",
            re.compile("按每帧共享"),
        )
    guide_shot(page, run, mode, "01-build", button(panel, "生成信道工程"))
    with page.expect_response(
        lambda r: r.url.endswith("/build") and r.request.method == "POST",
        timeout=900000,
    ) as generated:
        button(panel, "生成信道工程").click()
    assert generated.value.ok, generated.value.text()[:1000]
    data = generated.value.json()
    expect(panel.get_by_role("link", name="下载工程")).to_be_visible()
    guide_shot(page, run, mode, "02-download", panel.get_by_role("link", name="下载工程"))
    with page.expect_download(timeout=180000) as dl:
        panel.get_by_role("link", name="下载工程").click()
    package = Path(dl.value.path())
    with package.open("rb") as stream:
        digest = hashlib.file_digest(stream, "sha256").hexdigest()
    with ZipFile(package) as z:
        assert z.testzip() is None
        count = sum(s.endswith(".asc") for s in z.namelist())
    assert count == (8 if mode == "conducted" else 256), count
    project_id = Path(data["download_url"]).stem
    run.save(
        mode + "-build",
        {
            "project_id": project_id,
            "download_url": data["download_url"],
            "source": src["source_sha256"],
            "package_sha256": digest,
            "asc_files": count,
            "source_frames": len(src["timing"]["frame_ids"]),
        },
    )
    return project_id


def project_test(page, run, mode):
    built = run.read(mode + "-build")
    case_library(page)
    tab(page, "虚拟路测")
    button(page, "选择测试信道").click()
    if mode == "ota":
        page.locator("label").get_by_text("OTA", exact=True).click()
    choose(page, page, "测试信道", re.compile(built["project_id"][:8]))
    choose(page, page, "本次测试场景", re.compile("Highway High Speed"))
    name = "界面回归-" + mode
    page.get_by_label("场景版本名称").fill(name)
    guide_shot(page, run, mode, "03-scene", button(page, "保存版本并准备测试"))
    with page.expect_response(
        lambda r: r.url.endswith("/scene") and r.request.method == "POST"
    ) as archived:
        button(page, "保存版本并准备测试").click()
    assert archived.value.ok, archived.value.text()
    scene = archived.value.json()
    assert (
        scene["package_sha256"] == built["package_sha256"]
        and scene["source_sha256"] == built["source"]
    )
    run.save(mode + "-version", scene)
    choose(page, page, "实验室", RT_LAB)
    configure = button(
        page, "配置本次传导测试" if mode == "conducted" else "配置本次空口模拟测试"
    )
    if mode == "ota":
        reason = page.get_by_text(
            "实验室尚未登记与此版本匹配的空口模拟播放清单。", exact=True
        )
        expect(configure.or_(reason)).to_be_visible()
        if reason.is_visible():
            raise AssertionError(reason.inner_text())
    guide_shot(page, run, mode, "04-lab", configure)
    configure.click()
    dlg = page.get_by_role(
        "dialog",
        name="传导测试准备与执行" if mode == "conducted" else "辐射测试准备与执行",
    )
    dlg.get_by_label("调整本次网络、终端、业务和指标").check()
    dlg.get_by_label("本次频段").fill("n41")
    dlg.get_by_label("中心频率（MHz）", exact=True).fill("2565")
    guide_shot(page, run, mode, "05-network", dlg.get_by_label("中心频率（MHz）", exact=True))
    if mode == "conducted":
        dlg.get_by_label("从起点开始模拟播放的秒数", exact=False).fill("1")
    else:
        panel = dlg.locator("details").filter(has_text="登记这套接线的模拟校准范围")
        panel.locator("summary").click()
        name = "原工程 2565 MHz 探头模拟参考"
        for label, val in (("模拟校准名称", name), ("最低频率（MHz）", 2480),
                           ("最高频率（MHz）", 2650), ("支持带宽（MHz）", 100),
                           ("测试区直径（米）", 2), ("模拟校准有效至（本地时间）", "2099-11-01T12:00")):
            panel.get_by_label(label).fill(str(val))
        guide_shot(page, run, mode, "06-cal", button(panel, "保存模拟校准"))
        button(panel, "保存模拟校准").click()
        expect(dlg.get_by_role("textbox", name="本次使用的暗室校准")).to_have_value(re.compile(name))
    run.capture(page, mode + "-prepare")
    with page.expect_response(
        lambda r: (
            r.url.endswith("/" + mode + "/executions") and r.request.method == "POST"
        )
    ) as saved:
        button(dlg, "保存准备记录").click()
    assert saved.value.ok, saved.value.text()
    record = saved.value.json()
    snapshot = record["config"][mode]
    ident = record["execution_id"]
    run.save(mode + "-execution", record)
    assert snapshot["ready"], snapshot["reasons"]
    assert snapshot["ready"] and snapshot["binding"]["execution_mode"] == "simulated"
    assert snapshot["road_project"]["version"] == scene["version"]
    guide_shot(page, run, mode, "07-start", button(dlg, "启动传导测试" if mode == "conducted" else "启动辐射测试"))
    button(dlg, "启动传导测试" if mode == "conducted" else "启动辐射测试").click()
    expect(dlg.get_by_text(f"执行编号 {ident} · 服务端状态 执行完成")).to_be_visible(
        timeout=180000
    )
    guide_shot(page, run, mode, "08-finish", button(dlg, "查看报告"))
    with page.expect_response(
        lambda r: r.url.endswith("/" + ident + "/report")
    ) as reported:
        button(dlg, "查看报告").click()
    expect(page.get_by_role("dialog", name="测试报告", exact=True)).to_be_visible()
    data = reported.value.json()
    run.save(mode + "-report", data)
    setup = data[mode + "_setup"]
    assert data["execution_id"] == ident and data["status"] == "completed"
    for key in (
        "road_project",
        "lab_profile_id",
        "operating_frequency_mhz",
        "topology_id" if mode == "conducted" else "probe_mapping",
        "test_settings",
        "binding",
    ):
        assert key in setup and setup[key] == snapshot[key], key
    if mode == "ota":
        assert setup["calibration"] == snapshot["calibration"] and setup["calibration"]["mock_only"]
        assert len(setup["probe_mapping"]) == 32 and len(snapshot["asset"]["links"]) == 128
    assert data["overall_result"] == "undetermined" and data["pass_rate"] is None
    assert data["observations"] and all(
        x["provenance"] in ("simulated", "unverified") for x in data["observations"]
    )
    guide_shot(page, run, mode, "09-report", page.get_by_role("dialog", name="测试报告", exact=True).get_by_text("测试报告", exact=True).first)
    run.capture(page, mode + "-report")
    page.keyboard.press("Escape")
    button(dlg, "归档报告").click()
    guide_shot(page, run, mode, "10-archive", dlg.get_by_role("link", name="下载归档报告"))
    with page.expect_download() as dl:
        dlg.get_by_role("link", name="下载归档报告").click()
    pdf = run.out / (mode + "-archive.pdf")
    dl.value.save_as(pdf)
    run.save(
        mode + "-archive",
        {
            "id": dlg.get_by_role("link", name="下载归档报告")
            .get_attribute("href")
            .split("/")[-2],
            "execution_id": ident,
            "sha256": hashlib.sha256(pdf.read_bytes()).hexdigest(),
        },
    )
    from pypdf import PdfReader

    reader = PdfReader(pdf)
    assert "未判定" in reader.pages[0].extract_text()
    document = "\n".join(sheet.extract_text() for sheet in reader.pages)
    assert "模拟" in document and scene["version"][:8] in document
    return ident


def draft(page, run, action):
    if action == "create":
        expect(page.get_by_text("暂无执行记录", exact=True)).to_be_visible()
        choose(page, page, "当前 LabProfile", re.compile(LAB))
        tab(page, "系统校准")
        button(page, "更换部件后复校").click()
        expect(page.get_by_text("请选择已保存的接线图。", exact=True)).to_be_visible()
        choose(page, page, "本次采用的接线图", re.compile("显式路径甲"))
        choose(page, page, "更换的部件或接线", re.compile("fixed-v"))
        run.capture(page, "draft-before")
    else:
        choose(page, page, "当前 LabProfile", re.compile(LAB))
        tab(page, "系统校准")
    button(page, "继续上次校准").click()
    expect(page.get_by_role("textbox", name="本次采用的接线图")).to_have_value(
        re.compile("显式路径甲")
    )
    expect(page.get_by_role("textbox", name="更换的部件或接线")).to_have_value(
        re.compile("fixed-v")
    )
    return "显式路径甲 · 换件草稿 fixed-v"


def copied_case(page, run):
    return make_case(page, run, "LTE", "从上一版复制的用例", copy_from="上一版 LTE")


def sources(page, run):
    cal_workspace(page)
    tab(page, "目标频点校准来源")
    panel = page.get_by_test_id("route-availability")
    for freq in (1842, 3500, 2565):
        panel.get_by_label("目标频率（MHz）").fill(str(freq))
        with page.expect_response(
            lambda r: (
                "route-calibration-availability" in r.url
                or ("availability" in r.url and r.request.method == "GET")
            )
        ) as response:
            button(panel, "查询目标来源").click()
        d = response.value.json()
        run.save("sources-" + str(freq), d)
        assert (
            d["frequency_mhz"] == freq
            and d["required_chain_count"] == 2
            and d["covered_chain_count"] == 0
        ), d
        assert {r["chain_id"] for r in d["routes"]} == {"fixed-v", "fixed-h"} and all(
            r["reason"] and r["source_kind"] == "unavailable" for r in d["routes"]
        )
        expect(panel.get_by_text("无可用来源", exact=False)).to_have_count(2)
        run.capture(page, "sources-" + str(freq))
    return "三次查询均指出两条链路没有可用的正式校准"


def old_report(page, run):
    """由报告列表下载，核对服务端请求所用的旧报告编号和 PDF 原始字节。"""
    old = json.loads((run.out.parent / "previous/conducted-archive.json").read_text())
    tab(page, "数据归档与报告")
    tab(page, "我的报告")
    # 两次运行各自可能归档；按列表里的下载入口核对归档编号。
    entries = page.locator("tr").filter(
        has=page.locator("button:has(svg.tabler-icon-download)")
    )
    expect(entries.first).to_be_visible(timeout=60000)
    for row in entries.all():
        with page.expect_download() as dl:
            row.locator("button:has(svg.tabler-icon-download)").click()
        if old["id"] in dl.value.suggested_filename:
            digest = hashlib.sha256(Path(dl.value.path()).read_bytes()).hexdigest()
            assert digest == old["sha256"]
            run.save(
                "old-report-verified", dict(old, download=dl.value.suggested_filename)
            )
            return old["id"]
    raise AssertionError("我的报告中未能下载原归档编号")


def replacement(page, run):
    choose(page, page, "当前 LabProfile", re.compile(LAB))
    tab(page, "系统校准")
    button(page, "更换部件后复校").click()
    expect(page.get_by_text("请选择已保存的接线图。", exact=True)).to_be_visible()
    choose(page, page, "本次采用的接线图", re.compile("显式路径甲"))
    choose(page, page, "更换的部件或接线", re.compile("fixed-v"))
    panel = page.get_by_test_id("replacement-impact")
    expect(panel.get_by_role("cell").filter(has_text="需复校 · ")).to_have_count(1)
    expect(panel.get_by_role("cell").filter(has_text="可沿用原记录 · ")).to_have_count(
        1
    )
    panel.get_by_label("拆下部件的标识").fill("模拟旧线")
    panel.get_by_label("装入部件的标识").fill("模拟新线")
    from datetime import datetime

    panel.get_by_label("换件生效时间（本地时间）").fill(
        datetime.now().strftime("%Y-%m-%dT%H:%M")
    )
    panel.get_by_role("checkbox").check()
    button(panel, "登记本次换件").click()
    expect(panel.get_by_text("已登记换件。", exact=False)).to_be_visible()
    return "fixed-v 更换后需复校，另一条通路独立显示"
