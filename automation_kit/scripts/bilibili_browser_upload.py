#!/usr/bin/env python3
from __future__ import annotations

import argparse
import os
import re
from dataclasses import dataclass
from pathlib import Path


UPLOAD_URL = os.getenv("BILIBILI_UPLOAD_URL", "https://member.bilibili.com/platform/upload/video/frame")


@dataclass
class UploadInfo:
    title: str
    description: str
    tags: list[str]
    video: Path
    cover: Path
    home_cover: Path


def main() -> None:
    parser = argparse.ArgumentParser(description="Prepare or submit a Bilibili upload using a persistent Playwright browser profile.")
    parser.add_argument("--package", default="", help="Date package root or publish_package directory")
    parser.add_argument("--login", action="store_true", help="Open Bilibili upload page and wait for manual login")
    parser.add_argument("--submit", action="store_true", help="Click submit; also requires TRUMPPLUS_BILIBILI_AUTO_SUBMIT=true")
    parser.add_argument("--headless", action="store_true")
    args = parser.parse_args()

    try:
        from playwright.sync_api import TimeoutError as PlaywrightTimeoutError
        from playwright.sync_api import sync_playwright
    except ImportError as exc:
        raise SystemExit("Playwright is not installed. Run: python -m pip install playwright && python -m playwright install chromium") from exc

    profile = Path(os.getenv("BILIBILI_BROWSER_PROFILE", ".browser/bilibili"))
    profile.mkdir(parents=True, exist_ok=True)

    with sync_playwright() as p:
        browser = p.chromium.launch_persistent_context(
            str(profile),
            headless=args.headless,
            viewport={"width": 1440, "height": 1000},
            accept_downloads=True,
        )
        page = browser.pages[0] if browser.pages else browser.new_page()
        page.goto(UPLOAD_URL, wait_until="domcontentloaded")

        if args.login:
            print("Log in to Bilibili in the opened browser, then press Enter here.")
            input()
            browser.close()
            return

        if not args.package:
            raise SystemExit("--package is required unless --login is used")

        info = load_upload_info(Path(args.package))
        print(f"Preparing Bilibili upload: {info.title}")

        _set_file(page, os.getenv("BILI_VIDEO_INPUT_SELECTOR", "input[type=file]"), info.video)
        _fill_first(page, _selector_list("BILI_TITLE_SELECTOR", [
            "input[placeholder*='标题']",
            "textarea[placeholder*='标题']",
            "[contenteditable=true]",
        ]), info.title)
        _fill_first(page, _selector_list("BILI_DESC_SELECTOR", [
            "textarea[placeholder*='简介']",
            "textarea[placeholder*='描述']",
            "[contenteditable=true]",
        ]), info.description)

        tag_text = ",".join(info.tags[:10])
        _fill_optional(page, _selector_list("BILI_TAG_SELECTOR", [
            "input[placeholder*='标签']",
            "input[placeholder*='tag']",
        ]), tag_text)

        cover_selector = os.getenv("BILI_COVER_SELECTOR", "").strip()
        if cover_selector:
            _set_file(page, cover_selector, info.home_cover if info.home_cover.exists() else info.cover)

        if args.submit:
            if os.getenv("TRUMPPLUS_BILIBILI_AUTO_SUBMIT", "false").lower() != "true":
                raise SystemExit("Refusing to submit: set TRUMPPLUS_BILIBILI_AUTO_SUBMIT=true as an extra safety gate.")
            submit_selector = os.getenv("BILI_SUBMIT_SELECTOR", "text=/立即投稿|发布|提交/")
            page.locator(submit_selector).first.click(timeout=10000)
            print("Submit clicked. Check the browser for platform confirmation.")
        else:
            print("Upload page prepared. Review manually; submit was not clicked.")
            print("Press Enter to close the browser, or leave this process open while reviewing.")
            try:
                input()
            except EOFError:
                pass

        browser.close()


def load_upload_info(path: Path) -> UploadInfo:
    root = path.parent if path.name == "publish_package" else path
    publish = root / "publish_package"
    if not publish.is_dir():
        publish = root
    txt = publish / "bilibili_upload_info.txt"
    if not txt.is_file():
        raise SystemExit(f"Missing {txt}")
    content = txt.read_text(encoding="utf-8")
    title = _section(content, "标题").splitlines()[0].strip()
    description = _section(content, "简介").strip()
    tags = [item.strip() for item in re.split(r"[,，\s]+", _section(content, "标签")) if item.strip()]
    return UploadInfo(
        title=title,
        description=description,
        tags=tags,
        video=publish / "final_video.mp4",
        cover=publish / "cover.png",
        home_cover=publish / "cover_home_4x3.png",
    )


def _section(content: str, name: str) -> str:
    pattern = rf"【{re.escape(name)}】\s*(.*?)(?=\n【|\Z)"
    match = re.search(pattern, content, flags=re.S)
    return match.group(1).strip() if match else ""


def _selector_list(env_name: str, defaults: list[str]) -> list[str]:
    override = os.getenv(env_name, "").strip()
    return [override] + defaults if override else defaults


def _fill_first(page, selectors: list[str], value: str) -> None:
    for selector in selectors:
        try:
            locator = page.locator(selector).first
            locator.wait_for(state="visible", timeout=5000)
            locator.fill(value, timeout=5000)
            return
        except Exception:
            continue
    raise SystemExit(f"Could not find a fillable field for selectors: {selectors}")


def _fill_optional(page, selectors: list[str], value: str) -> None:
    for selector in selectors:
        try:
            locator = page.locator(selector).first
            locator.wait_for(state="visible", timeout=3000)
            locator.fill(value, timeout=5000)
            return
        except Exception:
            continue
    print(f"Optional field not found; skipped selectors={selectors}")


def _set_file(page, selector: str, path: Path) -> None:
    if not path.is_file():
        raise SystemExit(f"Missing file for upload: {path}")
    page.locator(selector).first.set_input_files(str(path.resolve()), timeout=15000)


if __name__ == "__main__":
    main()
