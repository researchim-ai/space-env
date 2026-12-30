"""Exercise actual browser upload/download, source seals and native replay.

Run a local server first; requires Playwright and an installed Chromium.
No CI, external tiles, LLM inference or model training.
"""

import argparse
import json
from pathlib import Path
from urllib.parse import urlparse

from playwright.sync_api import sync_playwright

from examples.modeling.geodata_mission_study import inputs
from space_env.industrial.agent import prepare_training
from space_env.industrial.campaign import CampaignConfiguration
from space_env.simulation.snapshot import canonical_json
from space_env.tasks.geodata_mission import compile_geo_mission


def main():
    parser = argparse.ArgumentParser(
        description="Local geographic Workbench UI regression; synthetic input, optional Playwright dependency."
    )
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--base-url", default="http://127.0.0.1:8895")
    parser.add_argument("--browser-executable")
    parser.add_argument(
        "--compact",
        action="store_true",
        help="exercise bounded LLM transport while retaining the full operator map",
    )
    parser.add_argument(
        "--adaptive",
        action="store_true",
        help="exercise online gap request creation and parent ACK objective",
    )
    parser.add_argument(
        "--mosaic",
        action="store_true",
        help="exercise four native captures, shared output and residual layer",
    )
    args = parser.parse_args()
    base = args.base_url.rstrip("/")
    url = urlparse(base)
    if (
        url.scheme != "http"
        or url.hostname not in {"127.0.0.1", "localhost"}
        or url.path
        or url.username
        or url.query
        or url.fragment
    ):
        parser.error("use a local http server origin")
    root = args.output.resolve()
    root.mkdir(parents=True, exist_ok=False)
    if args.adaptive and args.mosaic:
        parser.error("choose adaptive or mosaic")
    if args.adaptive:
        from examples.modeling.geographic_adaptive_study import (
            inputs as adaptive_inputs,
        )
        from space_env.tasks.geodata_adaptive import compile_geo_adaptive

        case = compile_geo_adaptive(*adaptive_inputs())
    elif args.mosaic:
        from examples.modeling.geographic_mosaic_study import inputs as mosaic_inputs
        from space_env.tasks.geodata_mosaic import compile_geo_mosaic

        case = compile_geo_mosaic(*mosaic_inputs())
    else:
        case = compile_geo_mission(*inputs())
    (root / "reachable-case.json").write_text(canonical_json(case))
    i = case["inputs"]
    hole = json.loads(json.dumps(i))
    shell = hole["geojson"]["features"][0]["geometry"]["coordinates"][0]
    x = sum(p[0] for p in shell[:4]) / 4
    y = sum(p[1] for p in shell[:4]) / 4
    hole["geojson"]["features"][0]["geometry"]["coordinates"].append(
        [
            [x - 0.001, y - 0.001],
            [x + 0.001, y - 0.001],
            [x + 0.001, y + 0.001],
            [x - 0.001, y + 0.001],
            [x - 0.001, y - 0.001],
        ]
    )
    (root / "hole-inputs.json").write_text(json.dumps({"inputs": hole}))
    (root / "invalid.json").write_text("{broken")
    errors = []
    external = []
    with sync_playwright() as p:
        browser = p.chromium.launch(
            executable_path=args.browser_executable,
            headless=True,
            args=["--no-sandbox"],
        )
        page = browser.new_page(
            viewport={"width": 1440, "height": 1100}, device_scale_factor=1
        )
        page.on("pageerror", lambda e: errors.append(str(e)))
        page.on(
            "request",
            lambda r: (
                external.append(r.url)
                if urlparse(r.url).hostname not in (url.hostname, None)
                else None
            ),
        )
        page.goto(base + "/mission-workflows")
        if args.compact:
            page.locator("#compact-transport").check()
        page.locator("#geographic-file").set_input_files(root / "reachable-case.json")
        page.locator("#import-geographic").click()
        page.locator("#geography-panel").wait_for(state="visible")
        page.wait_for_function(
            "document.querySelector('#map-summary').textContent.includes('км²')"
        )
        assert page.locator("#preset-settings").is_hidden()
        assert page.locator("[data-layer=aoi]").count() == 1
        before = page.locator("[data-layer=aoi]").get_attribute("d")
        page.locator("#map-zoom-in").click()
        assert before != page.locator("[data-layer=aoi]").get_attribute("d")
        page.locator("#map-reset").click()
        assert before == page.locator("[data-layer=aoi]").get_attribute("d")
        page.locator("#geo-map").focus()
        page.keyboard.press("ArrowLeft")
        assert before != page.locator("[data-layer=aoi]").get_attribute("d")
        page.locator("#map-reset").click()
        page.locator("#geography-panel").scroll_into_view_if_needed()
        page.screenshot(path=str(root / "desktop-map.png"), full_page=True)
        # A completed capture must precede any destination ACK overlay.
        page.locator("#step").click()
        page.wait_for_function(
            "document.querySelector('#clock').textContent==='1.00 с'"
        )
        assert page.locator("[data-layer=acquired]").count() == 0
        page.wait_for_function("!document.querySelector('#step').disabled")
        page.locator("#step").click()
        if args.adaptive:
            page.wait_for_function(
                "document.querySelector('#clock').textContent==='2.00 с'"
            )
            page.wait_for_function("!document.querySelector('#step').disabled")
            page.locator("#step").click()
        page.wait_for_function("document.querySelector('[data-layer=acquired]')!==null")
        assert page.locator("[data-layer=delivered]").count() == 0
        page.locator("#map-acquired").uncheck()
        assert page.locator("[data-layer=acquired]").count() == 0
        page.locator("#map-acquired").check()
        if args.mosaic:
            assert page.locator("[data-layer=tile]").count() == 1
            assert page.locator("#map-region option").count() == 4
            page.locator("#map-remaining").check()
            assert page.locator("[data-layer=remaining]").count() == 1
        page.locator("#geography-panel").scroll_into_view_if_needed()
        page.screenshot(path=str(root / "desktop-acquired.png"), full_page=True)
        page.wait_for_function("!document.querySelector('#run').disabled")
        page.locator("#run").click()
        page.wait_for_function(
            "document.querySelector('#state').textContent==='Миссия выполнена'",
            timeout=120000,
        )
        if args.adaptive:
            assert page.locator("#completed").inner_text() == "1 / 1"
            assert "Области" in page.locator("#completed-label").inner_text()
        if args.mosaic:
            assert page.locator("#completed").inner_text() == "1 / 1"
            assert "Мозаики" in page.locator("#completed-label").inner_text()
        assert page.locator("[data-layer=delivered]").count() == 1
        page.locator("#map-delivered").uncheck()
        assert page.locator("[data-layer=delivered]").count() == 0
        page.locator("#map-delivered").check()
        with page.expect_download(timeout=120000) as episode_download:
            page.locator("#download").click()
        episode_download.value.save_as(root / "downloaded-episode.json")
        record = json.loads((root / "downloaded-episode.json").read_text())["record"]
        if args.compact:
            from space_env.industrial.compact import size

            assert record["transport"]["profile"] == "compact/1"
            assert page.locator("#agent-panel").is_visible()
            for e in record["events"]:
                assert size(e["response"]) <= record["transport"]["response_bytes"]
                if "observation" in e["response"]:
                    assert (
                        size(e["response"]["observation"])
                        <= record["transport"]["observation_bytes"]
                    )
        if args.adaptive:
            from space_env.industrial.adaptive_coverage import AdaptiveConfiguration

            expected = AdaptiveConfiguration.model_validate(
                case["configuration"]
            ).model_dump(mode="json")
            assert record["metrics"]["patches_created"] > 1
        else:
            expected = CampaignConfiguration.model_validate(
                {**case["configuration"], "publish_coverage": True}
            ).model_dump(mode="json", by_alias=True)
        assert record["initial"]["configuration"] == expected
        page.wait_for_function("!document.querySelector('#training').disabled")
        with page.expect_download(timeout=120000) as download:
            page.locator("#training").click()
        download.value.save_as(root / "downloaded-training.json")
        data = json.loads((root / "downloaded-training.json").read_text())
        assert data["verified"]["valid"] and data["verified"]["success"]
        assert data["rows"]["sft"]["source_record_sha256"] == record["sha256"]
        assert set(data["rows"]) == {"rl", "sft"}
        assert data["rows"]["sft"]["data_sources"] == case["data_sources"]
        page.wait_for_function("!document.querySelector('#close').disabled")
        page.screenshot(path=str(root / "desktop-complete.png"), full_page=True)
        page.set_viewport_size({"width": 390, "height": 844})
        page.locator("#geography-panel").scroll_into_view_if_needed()
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
        page.screenshot(path=str(root / "mobile-complete.png"), full_page=True)
        page.locator("#close").click()
        page.wait_for_function("!document.querySelector('#import-geographic').disabled")
        page.locator("#geographic-file").set_input_files(root / "invalid.json")
        page.locator("#import-geographic").click()
        page.wait_for_function(
            "document.querySelector('#error').textContent.includes('корректный JSON')"
        )
        page.locator("#geographic-file").set_input_files(root / "hole-inputs.json")
        page.locator("#import-geographic").click()
        page.locator("#geography-panel").wait_for(state="visible")
        page.wait_for_function(
            "document.querySelector('[data-layer=aoi]')?.getAttribute('d').split('M').length===3"
        )
        page.set_viewport_size({"width": 1440, "height": 1100})
        page.locator("#geography-panel").scroll_into_view_if_needed()
        page.screenshot(path=str(root / "desktop-hole.png"), full_page=True)
        page.locator("#close").click()
        assert not errors, errors
        assert not external, external
        browser.close()
    prepared = prepare_training(record)
    assert canonical_json(prepared["rows"]) == canonical_json(data["rows"])
    result = {
        "download_replayed_locally": True,
        "download_rows_exact": True,
        "causal_acquired_then_ack_overlay": True,
        "layer_toggles": True,
        "mosaic_mode": args.mosaic,
        "adaptive_mode": args.adaptive,
        "compact_mode": args.compact,
        "mosaic_residual_checked": args.mosaic,
        "valid": True,
        "page_errors": errors,
        "external_requests": external,
        "successful_ui_mission": True,
        "verified_training_formats": list(data["rows"]),
        "holes_rendered": True,
        "zoom_reset_keyboard_pan": True,
        "mobile_no_overflow": True,
        "scope": "Headless local UI, synthetic geometry; no external tiles or inference/training.",
    }
    (root / "browser-result.json").write_text(json.dumps(result, indent=2) + "\n")
    print(json.dumps(result))


if __name__ == "__main__":
    main()
