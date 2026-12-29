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
    context = {"history": ["1", "2"], "summaries": [], "tokens": 2090, "window": 1000, "threshold": 80}

    def serve(route):
        path = urlsplit(route.request.url).path
        if path == "/":
            route.fulfill(path=static / "index.html")
        elif path.startswith("/static/"):
            route.fulfill(path=static / path.removeprefix("/static/"))
        elif path.endswith("/compact"):
            context.update(tokens=120, active=1, history=[], summaries=[{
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
        expect(page.locator(".workspace-bar")).to_have_css("display", "flex")
        view = page.locator("#chatView")
        expect(page.get_by_text("旧问题")).to_be_visible()
        expect(page.locator("details.execution-details:not([open])")).to_have_count(1)
        page.get_by_text("处理过程").click()
        expect(page.get_by_text("读取证据")).to_be_visible()
        expect(page.locator("#contextUsage")).to_contain_text("209%")
        view.select_option("current")
        expect(page.locator(".context-notice")).to_contain_text("没有可用摘要")
        view.select_option("history")
        expect(page.locator(".context-notice")).to_contain_text("尚无成功保存")
        messages.insert(0, {"role": "assistant", "kind": "digest", "id": "old", "content": "旧日报"})
        messages.append({"role": "assistant", "kind": "digest", "id": "new", "content": "新日报",
                         "metadata": {"digest_date": "2026-12-24", "source": "ui_button"}})
        page.locator("#btnCompact").click()
        expect(view).to_have_value("current")
        expect(page.locator("#contextUsage")).to_contain_text("12%")
        expect(page.get_by_text("累计事实")).to_be_visible()
        expect(page.get_by_text("旧问题")).to_have_count(0)
        expect(page.locator(".daily-report")).to_have_count(1)
        page.get_by_text("2026-12-24 · 每日论文推荐").click()
        expect(page.get_by_text("新日报")).to_be_visible()
        report = page.locator(".daily-report")
        title = report.locator(":scope > summary")
        scroll = report.locator(".msg-scroll")
        assert scroll.evaluate("el => el.scrollHeight === el.clientHeight")
        report.locator(".msg-body").evaluate("body => body.style.minHeight = '300vh'")
        for fraction in (0.5, 1):
            scroll.evaluate("(el, f) => el.scrollTop = (el.scrollHeight - el.clientHeight) * f", fraction)
            assert scroll.evaluate("el => el.scrollTop > 0")
            expect(title).to_be_in_viewport()
            title.click()
            expect(scroll).to_be_hidden()
            title.click()
            expect(scroll).to_be_visible()
        messages[:] = [m for m in messages if m.get("kind") != "digest"]
        messages.append({"role": "user", "id": "3", "content": "补充材料" * 2000})
        messages.append({"role": "assistant", "id": "4", "content": "新答案", "metadata": {"execution_trace": [
            {"kind": "context", "history_summary": "历史摘要正文", "messages": [{"role": "user", "content": "上个问题"}]},
            {"kind": "model", "model": "Demo", "summary": "第 1 步", "input": {"messages": [{"content": "系统指令"}]},
             "output": {"content": "中间文本", "reasoning_content": "接口思考文本", "calls": [{"name": "lookup"}]},
             "response": {"usage": {"total_tokens": 987}}},
            {"kind": "tool", "name": "lookup", "inputs": {"query": "长参数" * 120}},
            {"kind": "result", "name": "lookup", "result": {"content": "值" * 500, "truncated": True}},
            {"kind": "decision", "summary": "模型生成回复", "output": {"content": "新答案"}},
        ]}})
        context["history"] = ["3", "4"]
        view.select_option("history")
        expect(page.locator(".msg-summary")).to_have_count(1)
        expect(page.locator("details.execution-details:not([open])")).to_have_count(2)
        expect(page.get_by_text("累计事实")).to_be_visible()
        expect(page.get_by_text("旧问题")).to_be_visible()
        expect(page.locator(".msg-summary")).to_be_in_viewport()
        view.select_option("current")
        expect(page.get_by_text("旧问题")).to_have_count(0)
        expect(page.locator(".msg-summary")).to_be_in_viewport()
        expect(page.locator(".msg-user")).to_have_count(1)
        assert page.locator(".msg-user .msg-scroll").evaluate("el => el.scrollHeight > el.clientHeight")
        expect(page.locator("details.execution-details:not([open])")).to_have_count(1)
        view.select_option("trace")
        steps = page.locator("details.full-trace")
        expect(steps).to_have_count(2)
        expect(page.locator(".full-trace[open]")).to_have_count(0)
        expect(page.locator("p").filter(has_text="新答案")).to_be_visible()
        expect(page.get_by_text("中间文本")).to_be_hidden()
        steps.last.locator(":scope > summary").click()
        expect(page.get_by_text("读取证据")).to_be_hidden()
        expect(page.locator(".msg-summary")).to_have_count(1)
        expect(page.get_by_text("中间文本")).to_be_visible()
        expect(page.get_by_text("长参数" * 120)).to_be_visible()
        expect(page.get_by_text("值" * 500)).to_be_visible()
        expect(page.get_by_text("新答案", exact=True)).to_have_count(2)
        expect(steps.last).to_contain_text("历史摘要正文")
        expect(steps.last).to_contain_text("上个问题")
        expect(steps.last).to_contain_text("接口思考文本")
        steps.last.get_by_text("模型输入 · 完整请求 JSON").click()
        expect(steps.last).to_contain_text("系统指令")
        steps.last.get_by_text("模型输出 · 完整响应 JSON").click()
        expect(steps.last).to_contain_text("987")
        steps.last.locator(":scope > summary").click()
        expect(page.get_by_text("中间文本")).to_be_hidden()
        steps.first.locator("summary").click()
        expect(page.get_by_text("读取证据")).to_be_visible()
        view.select_option("all")
        expect(page.get_by_text("读取证据")).to_be_hidden()
        expect(page.locator(".msg-summary")).to_have_count(0)
        page.evaluate("""() => {
            const reply = appendMessageElement({role: "assistant", content: ""});
            window.updateReply = reply.updateContent;
            window.updateReply("长回答 ".repeat(4000));
        }""")
        reply = page.locator(".msg-assistant .msg-scroll").last
        assert reply.evaluate("el => el.scrollTop > 0 && el.scrollHeight - el.clientHeight - el.scrollTop < 2")
        reply.evaluate("el => el.scrollTop = 100")
        page.evaluate('window.updateReply("长回答 ".repeat(5000))')
        assert reply.evaluate("el => el.scrollTop") == 100
        browser.close()
