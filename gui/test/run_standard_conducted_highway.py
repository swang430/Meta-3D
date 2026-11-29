"""用可见 Chrome 对实开工作台验收。分段可单独运行，避免因报告断言重复启动执行。"""
import argparse
from datetime import datetime
import json
import re
import subprocess
from pathlib import Path

from playwright.sync_api import sync_playwright
from vrt_cdl_conducted_workflow import generate_project, run_and_archive, select_highway, verify_original_package


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("phase", choices=["generate", "run"])
    parser.add_argument("directory", type=Path)
    parser.add_argument("--lab-name", required=True)
    parser.add_argument("--lab-id", required=True)
    args = parser.parse_args()
    out = args.directory
    out.mkdir(exist_ok=True, parents=True)

    def save(name, data):
        (out/name).write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")

    with sync_playwright() as p:
        browser = p.chromium.launch(channel="chrome", headless=False)
        page = browser.new_page(viewport={"width": 1480, "height": 960}, accept_downloads=True)
        page.set_default_timeout(45_000)
        try:
            page.goto("http://localhost:5173/")
            if args.phase == "generate":
                scene = generate_project(page, "高速道路 · CDL-C 四发两收")
                save("scene.json", scene)
                page.screenshot(path=str(out/"01-workbench.png"))
                with page.expect_download(timeout=180_000) as download:
                    page.get_by_role("link", name="下载八路 ASC 和工程清单").click()
                package = out/"original.zip"
                download.value.save_as(str(package))
                save("manifest-verified.json", verify_original_package(package, scene))
            else:
                scene = json.loads((out/"scene.json").read_text())
                manifest = json.loads((out/"manifest-verified.json").read_text())
                dialog = select_highway(page, scene, args.lab_name, out/"01-channel-picker.png")
                page.screenshot(path=str(out/"02-preparation.png"))
                record, report, receipt, download = run_and_archive(page, dialog, scene, manifest["links"], args.lab_id)
                for name, data in (("execution", record), ("report", report), ("archive", receipt)):
                    save(name+".json", data)
                pdf = out/"archive.pdf"
                download.save_as(str(pdf))
                text = subprocess.check_output(["pdftotext", "-raw", str(pdf), "-"]).decode()
                compact = "".join(text.split())
                assert scene["package_sha256"] in compact and "300.0ns" in compact
                assert scene["model_settings"]["delay_spread_source"] in compact
                assert all(link["sha256"] in compact for link in manifest["links"])
                archived = page.request.get("http://localhost:5173/api/v1/reports/" + receipt["id"])
                assert archived.ok
                metadata = archived.json()
                assert metadata["road_test_execution_id"] == record["execution_id"]
                stamp = re.search(r"归档时间[（(]UTC[）)][:：](\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(?:\.\d+)?Z)", compact)
                assert stamp, text[:220]
                assert datetime.fromisoformat(stamp[1].replace("Z", "+00:00")) == datetime.fromisoformat(
                    metadata["generated_at"].replace("Z", "+00:00")), (stamp[1], metadata["generated_at"])
                save("archive-clock.json", {"pdf_time": stamp[1], "stored_time": metadata["generated_at"],
                                            "execution": record["execution_id"], "archive": receipt["id"]})
                page.screenshot(path=str(out/"03-archive.png"))
        except Exception:
            page.screenshot(path=str(out/(args.phase+"-error.png")))
            (out/(args.phase+"-error.txt")).write_text(page.locator("body").inner_text())
            raise


if __name__ == "__main__":
    main()
