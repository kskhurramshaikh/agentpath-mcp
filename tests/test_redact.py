"""Recorder: every recorded action is either replayable or reported, and no typed secret survives."""
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from redact import parse_and_redact, redact_file_in_place  # noqa: E402

RAW = '''import re
from playwright.sync_api import Playwright, sync_playwright, expect


def run(playwright: Playwright) -> None:
    browser = playwright.chromium.launch(headless=False)
    context = browser.new_context()
    page = context.new_page()
    page.goto("https://bank.example/login")
    page.get_by_role("textbox", name="Email").fill("me@secret.example")
    page.get_by_role("textbox", name="Password (\\"min 8\\")").fill("S3cret)value")
    page.locator("#x9").fill("also-secret")
    page.get_by_role("textbox", name="Password").press("Enter")
    page.get_by_role("button", name="Log in", exact=True).click()
    page.get_by_text("Lite", exact=True).click()
    page.get_by_role("cell", name=re.compile(r"^Statement", re.IGNORECASE)).first.click()
    page.get_by_role("row", name="June").get_by_role("button").nth(1).click()
    page.locator("iframe").content_frame.get_by_label("Year").select_option("2026")
    page.get_by_label("Search").fill("june")
    with page.expect_popup() as page1_info:
        page.get_by_role("link", name="Statement").click()
    page1 = page1_info.value
    with page1.expect_download() as download_info:
        page1.get_by_role("button", name="Download receipt").nth(1).click()
    download = download_info.value
    expect(page.get_by_role("heading", name="Done")).to_be_visible()
    page1.close()

    # ---------------------
    context.close()
    browser.close()


with sync_playwright() as playwright:
    run(playwright)
'''


def test_everything_is_kept():
    flow, vault, warnings = parse_and_redact(RAW, "f", "https://bank.example/login")
    assert not warnings and "unsupported" not in flow
    acts = [s["action"] for s in flow["steps"]]
    assert acts == ["goto", "fill", "fill", "fill", "press", "click", "click", "click", "click",
                    "select_option", "fill", "click", "download", "assert"]
    assert flow["steps"][5]["selector"] == {"kind": "role", "role": "button", "name": "Log in", "exact": True}
    assert flow["steps"][11]["opens"] == "page1" and flow["steps"][12]["page"] == "page1"
    assert flow["steps"][12]["selector"] == {"kind": "role", "role": "button", "name": "Download receipt", "nth": 1}


def test_no_secret_survives():
    flow, vault, _ = parse_and_redact(RAW, "f", "u")
    blob = json.dumps(flow) + json.dumps(vault)
    for s in ("me@secret.example", "S3cret", "also-secret"):
        assert s not in blob
    assert len(vault) == 3
    assert flow["steps"][10]["value"] == {"type": "literal", "value": "june"}


def test_unknown_action_is_reported_not_dropped():
    raw = RAW.replace('    page.get_by_text("Lite", exact=True).click()\n',
                      '    page.get_by_label("Password").set_input_files("S3cret.txt")\n')
    flow, _, warnings = parse_and_redact(raw, "f", "u")
    assert flow["unsupported"] == [{"after_step": 6, "what": "the action 'set_input_files'"}]
    assert warnings and "S3cret" not in json.dumps(flow) + "".join(warnings)


def test_cut_off_recording_is_reported_and_shredded(tmp_path):
    raw = tmp_path / "f_raw.py"
    raw.write_text(RAW[:700], encoding="utf-8")
    flow, _, warnings = redact_file_in_place(raw, "f", "u", tmp_path / "f.json", "now")
    assert flow["unsupported"] and warnings and not raw.exists()
