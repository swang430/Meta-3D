import json
import traceback
from pathlib import Path

from playwright.sync_api import expect


class Evidence:
    def __init__(self, out, mpdb, design):
        self.out, self.mpdb, self.design = map(Path, (out, mpdb, design))
        self.out.mkdir(parents=True, exist_ok=True)
        self.results = []
        expect.set_options(timeout=20000)

    def check_notice(self, task, name, historical=False):
        """按执行编号比对用户看到的完成通知及该页收到的分阶段状态。"""
        terminal = self.read(name + "-terminal")
        ident = terminal["execution_id"]
        stages = [
            p["type"] for p in terminal["phase_progress"] if p["status"] != "success"
        ]
        text = (self.out / (task + ".txt")).read_text()
        messages = [line for line in text.splitlines() if ident[:8] in line]
        failure = stages and any("全部通过" in msg for msg in messages)
        skipped = sum(p["status"] == "skipped" for p in terminal["phase_progress"])
        completed = sum(p["status"] == "success" for p in terminal["phase_progress"])
        expected = not failure and len(messages) == 1 and f"完成 {completed} 个阶段，跳过 {skipped} 个阶段。本次未取得正式判定" in messages[0]
        if historical:
            expected = bool(failure and "MIMO_OTA_REFERENCE" in stages and any("5 相位全部通过" in m for m in messages))
        row = {
            "task": task + ("-旧版误报复现" if historical else "-notice"),
            "status": "通过" if expected else "未通过",
            "execution_id": ident,
            "messages": messages,
            "non_success_phases": stages,
        }
        self.results.append(row)
        self.save(task + "-notice-status", row)
        self.save("results", self.results)
        return row

    def save(self, key, value):
        (self.out / (key + ".json")).write_text(
            json.dumps(value, ensure_ascii=False, indent=2)
        )

    def read(self, key):
        return json.loads((self.out / (key + ".json")).read_text())

    def capture(self, page, key):
        page.screenshot(
            path=self.out / (key + ".png"), animations="disabled", timeout=12000
        )
        (self.out / (key + ".txt")).write_text(page.locator("body").inner_text())

    def check_regular_history(self, page, name, ident):
        """用例启动前已加载历史列表；不点刷新，直接核对本次执行与详情。"""
        terminal = self.read(name + "-terminal")
        assert terminal["execution_id"] == ident
        done = sum(p["status"] == "success" for p in terminal["phase_progress"])
        skipped = sum(p["status"] == "skipped" for p in terminal["phase_progress"])
        page.get_by_role("tab", name="执行历史", exact=True).click()
        row = page.get_by_role("row").filter(has_text=name + " [执行 ").first
        expect(row).to_contain_text(f"成功 {done} / 共 5")
        with page.expect_response(
            lambda r: r.url.endswith("/cases/executions/" + ident)
        ) as detail:
            row.locator("button:has(svg.tabler-icon-file-text)").click()
        assert detail.value.ok
        dialog = page.get_by_role("dialog", name="执行详情")
        expect(dialog).to_contain_text(f"跳过 {skipped} 个阶段")
        self.capture(page, name + "-history")

    def check(self, browser, url, key, func, *args, storage=None):
        with browser.new_context(
            viewport={"width": 1480, "height": 1000},
            locale="zh-CN",
            storage_state=storage if storage and storage.exists() else None,
        ) as ctx:
            page = ctx.new_page()
            page.set_default_timeout(25000)
            errors = []
            page.on("pageerror", lambda exc: errors.append(str(exc)))
            try:
                page.goto(url, wait_until="commit", timeout=90000)
                page.get_by_role("tab", name="主控台", exact=True).wait_for(
                    timeout=180000
                )
                value = func(page, self, *args)
                self.capture(page, key)
                # 先保留结束通知；上一版只采集历史行为，不要求它已有新界面。
                if key in ("execute-nr", "execute-lte", "rerun"):
                    self.check_regular_history(page, args[0], value)
                if storage:
                    ctx.storage_state(path=storage)
                row = {"task": key, "status": "通过", "result": value}
            except Exception as err:  # noqa: BLE001 -- 留下故障现场，继续独立路径。
                try:
                    self.capture(page, key + "-stopped")
                except Exception as capture_error:  # noqa: BLE001 -- 页面崩溃仍须记录原始失败。
                    errors.append(f"故障画面留存失败：{capture_error}")
                row = {
                    "task": key,
                    "status": "未通过",
                    "reason": str(err),
                    "trace": traceback.format_exc(),
                    "page_errors": errors,
                }
            self.results.append(row)
            self.save(key + "-status", row)
            self.save("results", self.results)
            print(
                key,
                row["status"],
                str(row.get("result") or row.get("reason", ""))[:250],
                flush=True,
            )
            return row
