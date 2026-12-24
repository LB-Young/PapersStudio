"""Desktop context controls, using local assets and simulated session responses."""
from pathlib import Path
from urllib.parse import urlsplit

from playwright.sync_api import sync_playwright, expect


def test_context_views():
    static = Path(__file__).resolve().parents[1] / "src/papers_studio/desktop/static"
    messages = [
        {"id": "1", "role": "user", "content": "旧问题"},
        {"id": "2", "role": "assistant", "content": "旧回答",
         "metadata": {"execution_trace": [{"kind": "decision", "summary": "读取证据"}]}},
    ]
    context = {"history": ["1", "2"], "summaries": [], "tokens": 200, "window": 1000, "threshold": 80}

    def serve(route):
        path = urlsplit(route.request.url).path
        if path == "/":
            route.fulfill(path=static / "index.html")
        elif path.startswith("/static/"):
            route.fulfill(path=static / path.removeprefix("/static/"))
        elif path.endswith("/compact"):
            context.update(active=1, history=[], summaries=[{
                "id": 1, "through_id": "2", "summary": "累计事实", "created_at": "2026-01-01 12:00:00",
            }])
            route.fulfill(json={"success": True, "message": "完成"})
        elif path.endswith("/messages"):
            route.fulfill(json={"messages": messages})
        elif path.endswith("/context"):
            route.fulfill(json=context)
        else:
            route.fulfill(json={})

    with sync_playwright() as pw:
        browser = pw.chromium.launch()
        page = browser.new_page()
        page.route("**/*", serve)
        page.goto("http://localhost/")
        view = page.locator("#chatView")
        expect(page.get_by_text("旧问题")).to_be_visible()
        page.locator("#btnCompact").click()
        expect(view).to_have_value("current")
        expect(page.get_by_text("累计事实")).to_be_visible()
        expect(page.get_by_text("旧问题")).to_have_count(0)
        view.select_option("history")
        page.get_by_text("查看累计摘要").click()
        expect(page.get_by_text("累计事实")).to_be_visible()
        expect(page.get_by_text("旧问题")).to_be_visible()
        view.select_option("trace")
        expect(page.get_by_text("读取证据")).to_be_visible()
        view.select_option("all")
        expect(page.get_by_text("读取证据")).to_be_hidden()
        expect(page.locator(".msg-summary")).to_have_count(0)
        browser.close()
