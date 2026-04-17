"""
Drive the Obsidian Web Clipper extension from Python with Playwright.

Use this when the page requires a real logged-in browser (paywalls, JS-heavy
sites, bot-protected pages). For plain pages, the `obsidian-clipper` CLI in
this repo is simpler and doesn't need a browser.

Setup:
    pip install playwright
    playwright install chromium
    # Build the extension once:
    #   npm install && npm run build:chrome
    # Output lands in dist/ (manifest.json at dist/manifest.json).

Run:
    python clip_with_extension.py https://example.com/article

Notes:
  - Uses a persistent profile so Obsidian vault settings and site logins
    survive between runs. Sign in to paywalled sites on first run.
  - The clip button triggers an `obsidian://` URL. Chromium will prompt
    once per profile to allow the handler; we auto-accept it. Obsidian
    must be installed locally for the handoff to succeed.
  - Headless works with Playwright's bundled `chromium` channel.
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from playwright.sync_api import (
    sync_playwright,
    Error as PWError,
    TimeoutError as PWTimeout,
)

REPO_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_EXTENSION_PATH = REPO_ROOT / "dist"
DEFAULT_PROFILE_DIR = Path.home() / ".cache" / "obsidian-clipper-playwright"


def extension_id_from_worker(context) -> str:
    for worker in context.service_workers:
        if worker.url.startswith("chrome-extension://"):
            return worker.url.split("/")[2]
    worker = context.wait_for_event("serviceworker", timeout=10_000)
    return worker.url.split("/")[2]


def clip_url(url: str, extension_path: Path, profile_dir: Path, headless: bool) -> None:
    profile_dir.mkdir(parents=True, exist_ok=True)
    if not extension_path.exists():
        sys.exit(
            f"Extension build not found at {extension_path}. "
            "Run `npm run build:chrome` from the repo root first."
        )

    with sync_playwright() as p:
        context = p.chromium.launch_persistent_context(
            str(profile_dir),
            channel="chromium",
            headless=headless,
            args=[
                f"--disable-extensions-except={extension_path}",
                f"--load-extension={extension_path}",
            ],
        )

        extension_id = extension_id_from_worker(context)

        page = context.new_page()
        page.goto(url, wait_until="domcontentloaded")
        try:
            page.wait_for_load_state("networkidle", timeout=15_000)
        except PWTimeout:
            pass  # some sites keep polling forever; that's fine

        # Open the popup in a *separate* browser window via CDP. The popup
        # resolves the active tab via chrome.tabs.query; keeping it in its
        # own window means the article tab stays active in its window.
        cdp = context.new_cdp_session(page)
        with context.expect_page(timeout=10_000) as popup_info:
            cdp.send(
                "Target.createTarget",
                {
                    "url": f"chrome-extension://{extension_id}/popup.html",
                    "newWindow": True,
                },
            )
        popup = popup_info.value
        popup.wait_for_load_state("domcontentloaded")
        popup.wait_for_selector("#clip-btn:visible", timeout=15_000)
        # determineMainAction() fills the button text once settings load;
        # clicking before then races and falls back to a clipboard URL.
        popup.wait_for_function(
            "() => !!document.getElementById('clip-btn')?.textContent?.trim()",
            timeout=15_000,
        )

        popup.locator("#clip-btn").click()

        # The popup typically closes itself once the obsidian:// handoff
        # fires. Wait briefly, tolerating early closure.
        try:
            popup.wait_for_event("close", timeout=5_000)
        except (PWTimeout, PWError):
            pass
        context.close()


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("url", help="Article URL to clip")
    parser.add_argument(
        "--extension",
        type=Path,
        default=DEFAULT_EXTENSION_PATH,
        help=f"Path to built extension (default: {DEFAULT_EXTENSION_PATH})",
    )
    parser.add_argument(
        "--profile",
        type=Path,
        default=DEFAULT_PROFILE_DIR,
        help=f"Persistent profile dir (default: {DEFAULT_PROFILE_DIR})",
    )
    parser.add_argument("--headed", action="store_true", help="Show the browser window")
    args = parser.parse_args()

    clip_url(
        url=args.url,
        extension_path=args.extension.resolve(),
        profile_dir=args.profile.resolve(),
        headless=not args.headed,
    )


if __name__ == "__main__":
    main()
