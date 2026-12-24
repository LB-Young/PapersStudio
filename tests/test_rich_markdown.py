"""Browser regression test for the shared discussion and note renderer."""

from pathlib import Path
from shutil import which
from urllib.parse import urlsplit

import pytest
from playwright.sync_api import sync_playwright

STATIC = Path(__file__).resolve().parents[1] / "src/papers_studio/desktop/static"


def test_paper_rendering_and_zoom():
    with sync_playwright() as pw:
        options = {}
        if not Path(pw.chromium.executable_path).exists():
            if not (which("google-chrome") or Path("/Applications/Google Chrome.app").exists()):
                pytest.skip("Install Playwright Chromium or Google Chrome for UI tests")
            options["channel"] = "chrome"
        browser = pw.chromium.launch(**options)
        page = browser.new_page()
        page.set_default_timeout(5000)

        def serve(route):
            path = urlsplit(route.request.url).path
            if path == "/":
                route.fulfill(path=STATIC / "index.html")
            elif path.startswith("/static/"):
                route.fulfill(path=STATIC / path.removeprefix("/static/"))
            else:
                route.fulfill(json=[])

        page.route("**/*", serve)
        page.goto("http://localhost/")
        page.evaluate(
            """source => {
                const sample = document.createElement('div');
                sample.id = 'sample';
                sample.className = 'msg-body';
                sample.style = 'position:fixed;inset:0;background:white;z-index:9999;overflow:auto';
                document.body.prepend(sample);
                renderPaperMarkdown(sample, source);
            }""",
            r"""$$\underbrace{(Q,\;T,\;S^{v_t},\;H_t)}_{\text{提交前}}
\xrightarrow{\text{submit}(\Delta_t)}\underbrace{S^{v_{t+1}}}_{\text{折叠之后}}$$

- **$H_t$** 和 $S^{v_t}$

\(a_b\) 和 \[c_d\]

`$Q$`

![图](/static/app-icon.png)

```mermaid
flowchart LR
A["审计轨迹"] --> B["异步 RL"] --> C["加权插值"]
```
""",
        )
        sample = page.locator("#sample")
        sample.locator(".paper-diagram").wait_for()
        assert sample.locator(".katex").count() == 5
        assert sample.locator(".katex-error").count() == 0
        assert sample.locator("code").inner_text() == "$Q$"
        assert sample.locator("img").count() == 2
        for image in sample.locator("img").all():
            image.click()
            page.locator("#imagePlus").click()
            assert page.locator("#imageFit").inner_text() == "150%"
            page.locator("#imageMinus").click()
            assert page.locator("#imageFit").inner_text() == "100%"
            page.keyboard.press("Escape")
            page.locator("#imageViewer").wait_for(state="hidden")
        browser.close()
