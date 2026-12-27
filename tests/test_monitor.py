import json

from fastapi.testclient import TestClient
from playwright.sync_api import expect, sync_playwright

from papers_studio.monitor import create_monitor_app
from papers_studio.storage.store import StudioStore


def test_monitor_viewer(tmp_path):
    db = tmp_path / "history.db"
    client = TestClient(create_monitor_app(db), base_url="http://127.0.0.1")
    assert client.get("/records").status_code == 404
    assert not db.exists()
    store = StudioStore(db)
    first = store.append_message(role="user", content="最早的问题")
    store.save_context_summary("ui", 3, first.id, "摘要", tokens=123)
    for i in range(20):
        store.append_message(role="user", content=str(i))
    trace = [{"kind": "tool", "name": "search", "inputs": {"text": "长" * 5000}}]
    reply = store.append_message(role="assistant", content='<img src="x">\n回答',
                                 metadata={"execution_trace": trace, "source": "futurework"})
    before = db.read_bytes()
    assert client.post("/records").status_code == 405
    assert client.get("/records", headers={"host": "example.org"}).status_code == 400
    assert client.get("/records?view=messages&q=" + first.id).json()["total"] == 1

    def serve(route):
        response = client.get(route.request.url)
        route.fulfill(status=response.status_code, headers=dict(response.headers), body=response.content)

    with sync_playwright() as playwright:
        browser = playwright.chromium.launch()
        page = browser.new_page()
        page.route("**/*", serve)
        page.goto("http://127.0.0.1/")
        panel = page.locator("pre")
        expect(panel).to_have_text("暂无记录")
        assert db.read_bytes() == before
        store.log_process("live", "ui", "trace", trace[0])
        expect(panel).to_contain_text("live")
        page.get_by_text("暂停刷新").click()
        page.locator("select").select_option("messages")
        expect(panel).to_contain_text(reply.id)
        assert json.loads(panel.text_content())["content"] == reply.content
        assert panel.locator("img").count() == 0
        page.get_by_text("下一页").click()
        expect(page.locator("#list")).to_contain_text("最早的问题")
        page.locator("select").select_option("context_summaries")
        expect(panel).to_contain_text(first.id)
        assert json.loads(panel.text_content())["stats"]["tokens"] == 123
        page.locator("select").select_option("messages")
        expect(panel).to_contain_text("execution_trace")
        assert json.loads(panel.text_content())["metadata_json"]["execution_trace"] == trace
        page.get_by_text("原表", exact=True).click()
        expect(page.locator("th")).to_have_count(6)
        expect(page.locator("tbody tr").first).to_contain_text("execution_trace")
        page.locator("select").select_option("table_changes")
        expect(page.locator("tbody tr").first).to_contain_text("INSERT")
        page.locator("select").select_option("process_logs")
        expect(page.locator("tbody tr").first).to_contain_text("live")
        page.get_by_text("JSON", exact=True).first.click()
        expect(panel).to_contain_text("live")
        page.locator("input").fill("missing")
        page.locator("input").press("Enter")
        expect(panel).to_have_text("没有匹配记录")
        browser.close()


def test_change_history_and_cleanup(tmp_path):
    db = tmp_path / "history.db"
    store = StudioStore(db)
    store.save_digest_job("2026-01-01", {"status": "running"})
    store.save_digest_job("2026-01-01", {"status": "ok"})
    msg = store.append_message(role="user", content="private")
    store.clear_messages()
    client = TestClient(create_monitor_app(db), base_url="http://127.0.0.1")
    assert client.get("/records?view=process_logs").json()["total"] == 0
    assert client.get("/records?view=messages%20WHERE%201").status_code == 404
    changes = client.get("/records?view=table_changes").json()
    assert [(r["operation"], r["record_id"]) for r in changes["items"]] == [
        ("DELETE", msg.id), ("INSERT", msg.id), ("UPDATE", "2026-01-01"), ("INSERT", "2026-01-01")
    ]
    assert "private" not in str(changes)
    for name in changes["tables"]:
        assert client.get("/records", params={"view": name}).json()["schema"]
