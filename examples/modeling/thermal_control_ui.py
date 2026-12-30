"""Local Workbench thermal panel, recovery trace and exact native dataset export."""

import argparse
import json
from pathlib import Path
from urllib.parse import urlparse

from playwright.sync_api import sync_playwright

from examples.modeling.thermal_recovery_study import inputs
from space_env.industrial.agent import prepare_training
from space_env.simulation.snapshot import canonical_json
from space_env.tasks.geodata_adaptive import compile_geo_adaptive


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--base-url", default="http://127.0.0.1:8908")
    p.add_argument("--output", type=Path, required=True)
    p.add_argument("--event-wait", action="store_true")
    p.add_argument("--browser-executable")
    a = p.parse_args()
    url = urlparse(a.base_url)
    if (
        url.scheme != "http"
        or url.hostname not in {"localhost", "127.0.0.1"}
        or url.path
        or url.query
        or url.fragment
        or url.username
        or url.password
    ):
        p.error("local HTTP origin required")
    a.output.mkdir(parents=True, exist_ok=False)
    rows = []
    with sync_playwright() as pw:
        browser = pw.chromium.launch(
            headless=True, executable_path=a.browser_executable, args=["--no-sandbox"]
        )
        page = browser.new_page(viewport={"width": 1440, "height": 1000})
        errors = []
        external = []
        page.on("pageerror", lambda e: errors.append(str(e)))
        page.on(
            "request",
            lambda r: (
                external.append(r.url)
                if urlparse(r.url).hostname not in {url.hostname, None}
                else None
            ),
        )
        for profile in ["heated", "reserve"]:
            expected = profile == "heated"
            values = list(inputs(profile))
            if a.event_wait:
                values[3]["event_wait"] = {}
            case = compile_geo_adaptive(*values)
            path = a.output / (profile + "-case.json")
            path.write_text(canonical_json(case))
            page.goto(a.base_url + "/mission-workflows")
            page.locator("#compact-transport").check()
            page.locator("#geographic-file").set_input_files(path)
            page.locator("#import-geographic").click()
            page.locator("#thermal-panel").wait_for(state="visible")
            assert page.locator(".thermal-node").count() == 2
            assert (
                "Ниже холодового предела"
                in page.locator("#thermal-panel").text_content()
            )
            page.screenshot(
                path=str(a.output / (profile + "-initial.png")), full_page=True
            )
            page.locator("#run").click()
            page.locator("#result").wait_for(state="visible", timeout=240000)
            assert page.locator("#error").text_content() == ""
            if expected:
                assert "Рабочий режим" in page.locator("#thermal-panel").text_content()
            else:
                assert (
                    "Запрошен, питание не выделено"
                    in page.locator("#thermal-panel").text_content()
                )
            page.screenshot(
                path=str(a.output / (profile + "-terminal.png")), full_page=True
            )
            page.set_viewport_size({"width": 390, "height": 844})
            assert page.evaluate(
                "document.documentElement.scrollWidth <= window.innerWidth"
            )
            page.screenshot(
                path=str(a.output / (profile + "-mobile.png")), full_page=True
            )
            page.set_viewport_size({"width": 1440, "height": 1000})
            with page.expect_download() as downloaded:
                page.locator("#download").click()
            ep = a.output / (profile + "-episode.json")
            downloaded.value.save_as(ep)
            record = json.loads(ep.read_text())["record"]
            assert record["metrics"]["success"] == expected
            if a.event_wait:
                assert any(
                    "event_wait" in e["response"].get("feedback", {})
                    for e in record["events"]
                )
            assert "thermal" in str(record["messages"])
            recovered = [
                json.loads(e["arguments"])["action"].get("recover_actor")
                for e in record["events"]
            ]
            assert recovered.count("a") == int(expected)
            with page.expect_download(timeout=240000) as downloaded:
                page.locator("#training").click()
            training = a.output / (profile + "-training.json")
            downloaded.value.save_as(training)
            data = json.loads(training.read_text())
            assert data["verified"]["valid"]
            prepared = prepare_training(record)
            assert canonical_json(data["rows"]) == canonical_json(prepared["rows"])
            assert set(data["rows"]) == ({"rl", "sft"} if expected else {"rl"})
            rows.append(
                {
                    "profile": profile,
                    "success": expected,
                    "recoveries": recovered.count("a"),
                    "formats": list(data["rows"]),
                    "native_replay": True,
                    "download_rows_exact": True,
                }
            )
            page.locator("#close").click()
            page.wait_for_function(
                "!document.querySelector('#import-geographic').disabled"
            )
        browser.close()
        assert not errors and not external
    result = {
        "valid": True,
        "rows": rows,
        "page_errors": errors,
        "external_requests": external,
        "mobile_no_overflow": True,
        "scope": "Synthetic declared node limits and paid native heaters; no hardware calibration, weather/imagery data, inference or training.",
    }
    (a.output / "browser-result.json").write_text(canonical_json(result))
    print(canonical_json(result), flush=True)


if __name__ == "__main__":
    main()
