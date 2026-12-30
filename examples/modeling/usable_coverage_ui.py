"""Local browser qualification of geometric versus usable ACK coverage."""

import argparse
import json
from pathlib import Path
from urllib.parse import urlparse

from playwright.sync_api import sync_playwright

from examples.modeling.usable_coverage_study import inputs
from space_env.industrial.agent import prepare_training
from space_env.simulation.snapshot import canonical_json
from space_env.tasks.geodata_mission import compile_geo_mission


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--output", type=Path, required=True)
    p.add_argument("--base-url", default="http://127.0.0.1:8900")
    p.add_argument("--browser-executable")
    p.add_argument("--revisit", action="store_true")
    p.add_argument("--fleet", action="store_true")
    p.add_argument("--calendar", action="store_true")
    a = p.parse_args()
    url = urlparse(a.base_url)
    if (
        url.scheme != "http"
        or url.hostname not in {"127.0.0.1", "localhost"}
        or url.path
        or url.username
        or url.query
        or url.fragment
    ):
        p.error("local HTTP origin required")
    a.output.mkdir(parents=True, exist_ok=False)
    rows = []
    with sync_playwright() as pw:
        browser = pw.chromium.launch(
            headless=True, executable_path=a.browser_executable, args=["--no-sandbox"]
        )
        page = browser.new_page(viewport={"width": 1440, "height": 1000})
        errors, external = [], []
        page.on("pageerror", lambda e: errors.append(str(e)))
        page.on(
            "request",
            lambda r: (
                external.append(r.url)
                if urlparse(r.url).hostname not in {url.hostname, None}
                else None
            ),
        )
        compiler, make_inputs = compile_geo_mission, inputs
        if a.revisit:
            from examples.modeling.revisit_study import inputs as revisit_inputs
            from space_env.tasks.geodata_adaptive import compile_geo_adaptive

            compiler, make_inputs = compile_geo_adaptive, revisit_inputs
        if a.fleet:
            from examples.modeling.fleet_monitoring_study import inputs as fleet_inputs
            from space_env.tasks.geodata_adaptive import compile_geo_adaptive

            a.revisit = True
            compiler, make_inputs = compile_geo_adaptive, fleet_inputs
        profiles = (
            ("fault-switch", "all-faulted")
            if a.fleet
            else ("monitoring", "stale")
            if a.revisit
            else ("clear", "cloud")
        )
        for profile in profiles:
            expected = profile in {"clear", "monitoring", "fault-switch"}
            completed_windows = 2 if expected else 0 if profile == "all-faulted" else 1
            no_ack = profile in {"stale", "all-faulted"}
            path = a.output / (profile + "-case.json")
            arguments = list(make_inputs(profile))
            if a.calendar:
                if not (a.fleet or a.revisit):
                    raise ValueError("calendar browser control requires adaptive revisit/fleet")
                arguments[3]["access_calendar"] = {}
            path.write_text(canonical_json(compiler(*arguments)))
            page.goto(a.base_url + "/mission-workflows")
            page.locator("#compact-transport").check()
            page.locator("#geographic-file").set_input_files(path)
            page.locator("#import-geographic").click()
            page.wait_for_function("!document.querySelector('#map-usable').disabled")
            if a.calendar:
                assert page.locator("#calendar-panel").is_visible()
                assert page.locator("#calendar-windows li").count() > 0
                assert "не гарантирует" in page.locator("#calendar-panel").text_content()
            page.locator("#run").click()
            page.locator("#result").wait_for(state="visible", timeout=240000)
            assert page.locator("#error").text_content() == ""
            assert page.locator("[data-layer=delivered]").count() == (
                0 if no_ack else 1
            )
            if a.revisit:
                assert page.locator("#revisit-panel").is_visible()
                assert (
                    f"{completed_windows} / 2"
                    in page.locator("#revisit-progress").text_content()
                )
            page.locator("#geography-panel").scroll_into_view_if_needed()
            page.screenshot(
                path=str(a.output / (profile + "-geometric.png")), full_page=True
            )
            page.locator("#map-usable").check()
            page.locator("#map-remaining").check()
            assert page.locator("[data-layer=delivered]").count() == (
                1 if expected else 0
            )
            assert (
                "Пригодное покрытие" in page.locator("#coverage-status").text_content()
            )
            assert page.locator("#map-summary div").filter(
                has_text="Доставлено (ACK)"
            ).locator("strong").text_content() == ("Нет ACK" if no_ack else "100.00%")
            assert page.locator("#map-summary div").filter(
                has_text="Пригодно ACK"
            ).locator("strong").text_content() == ("100.00%" if expected else "0.00%")
            page.screenshot(
                path=str(a.output / (profile + "-usable.png")), full_page=True
            )
            if not expected:
                assert page.locator("[data-layer=remaining]").count() == 1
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
            if a.revisit:
                assert (
                    sum(v["success"] for v in record["metrics"]["revisit"]["settled"])
                    == completed_windows
                )
            if a.fleet:
                assert page.locator("#fleet-panel").is_visible()
                assert set(record["metrics"]["fleet"]["actors"]) == {"a", "b"}
                assert record["metrics"]["fleet"]["actors"]["a"]["faults"]
            with page.expect_download(timeout=240000) as downloaded:
                page.locator("#training").click()
            training = a.output / (profile + "-training.json")
            downloaded.value.save_as(training)
            data = json.loads(training.read_text())
            assert data["verified"]["valid"]
            assert set(data["rows"]) == ({"rl", "sft"} if expected else {"rl"})
            prepared = prepare_training(record)
            assert canonical_json(prepared["rows"]) == canonical_json(data["rows"])
            rows.append(
                {
                    "profile": profile,
                    "success": record["metrics"]["success"],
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
        "revisit": a.revisit,
        "fleet": a.fleet,
        "rows": rows,
        "page_errors": errors,
        "external_requests": external,
        "mobile_no_overflow": True,
        "scope": "Local UI and native replay on explicitly synthetic optical evidence. No inference/training, tiles or weather data.",
    }
    (a.output / "browser-result.json").write_text(canonical_json(result))
    print(canonical_json(result), flush=True)


if __name__ == "__main__":
    main()
