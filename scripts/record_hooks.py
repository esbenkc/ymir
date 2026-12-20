"""Run python -m scripts.record_hooks with Playwright and Chromium installed."""
import asyncio
import io
import os
import tempfile
from contextlib import closing, redirect_stdout
from pathlib import Path

from aiohttp.test_utils import TestClient, TestServer
from playwright.async_api import async_playwright

from ymir import cli, server, store


async def record():
    source = Path("ymir/tests/slack")
    target = Path("assets/hooks")
    target.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory() as home:
        os.environ.update(YMIR_HOME=home, YMIR_DRIVER="mock", YMIR_NO_WARM="1")
        for key in ("YMIR_TOKEN", "YMIR_STATIC", "YMIR_USER", "YMIR_CEO_NAME", "YMIR_BRIDGES"):
            os.environ.pop(key, None)
        with closing(store.connect()) as db:
            root = store.post(db, text="Updates", author=store.USER, author_kind="human", route_jobs=False)["id"]
            store.promote(db, root, "updates", store.ODIN, schedule="daily:06:20")
        out = io.StringIO()
        with redirect_stdout(out):
            assert cli.main(["hook", "create", str(root)]) == 0
        async with TestClient(TestServer(server.make_app())) as client, async_playwright() as pw:
            for sample in sorted(source.glob("*.json")):
                if sample.stem == "grafana":
                    body = {"data": {"payload": sample.read_text()}}
                else:
                    body = {"data": sample.read_bytes(), "headers": {"Content-Type": "application/json"}}
                response = await client.post(out.getvalue().strip(), **body)
                assert response.status == 200 and await response.text() == "ok"
            browser = await pw.chromium.launch()
            page = await browser.new_page(viewport={"width": 1100, "height": 960}, device_scale_factor=2)
            page.set_default_timeout(5000)
            await page.goto(str(client.make_url("/")) + f"#c{root}")
            await page.wait_for_selector(".hook-body")
            with closing(store.connect()) as db:
                rows = sorted(store.children(db, root), key=lambda row: row["id"])
            assert len(rows) == 4
            for sample, row in zip(sorted(source.glob("*.json")), rows):
                msg = page.locator(f'.msg[data-id="{row["id"]}"]').first
                assert row["author_kind"] == "hook" and "Webhook" in await msg.inner_text()
                assert not await msg.locator(".hook-body img, .hook-body script").count()
                await msg.screenshot(path=target / (sample.stem + ".png"))
                print(sample.stem, "ok", await msg.locator(".hook-body a").count(), "links")
            await page.set_viewport_size({"width": 390, "height": 844})
            assert await page.locator(".hook-body").evaluate_all(
                "nodes => nodes.length === 4 && nodes.every(n => n.scrollWidth <= n.clientWidth + 1)")
            await browser.close()


if __name__ == "__main__":
    asyncio.run(record())
