import asyncio, json, re
from pathlib import Path
from playwright.async_api import async_playwright

URLS = [
    "https://persianagroup.com/schedule.html",
    "https://www.persianagroup.com/schedule.html",
]

def summarize(value, path="$", out=None):
    if out is None:
        out = []
    if isinstance(value, dict):
        keys = {str(k).lower() for k in value}
        interesting = keys & {"start", "starttime", "start_time", "begin", "end", "endtime", "end_time", "title", "name", "channel", "program", "date"}
        if len(interesting) >= 2:
            out.append({"path": path, "keys": sorted(map(str, value.keys()))[:60], "sample": str(value)[:700]})
        for k, v in list(value.items())[:100]:
            summarize(v, f"{path}.{k}", out)
    elif isinstance(value, list):
        for i, v in enumerate(value[:100]):
            summarize(v, f"{path}[{i}]", out)
    return out

async def main():
    report = {"checked": URLS, "responses": [], "errors": []}
    async with async_playwright() as p:
        browser = await p.chromium.launch()
        page = await browser.new_page(locale="fa-IR")
        async def on_response(response):
            try:
                ct = (await response.all_headers()).get("content-type", "")
                if "json" not in ct.lower():
                    return
                body = await response.text()
                if len(body) > 5_000_000:
                    body = body[:5_000_000]
                try:
                    data = json.loads(body)
                except Exception:
                    return
                report["responses"].append({
                    "url": response.url,
                    "status": response.status,
                    "content_type": ct,
                    "bytes": len(body),
                    "matches": summarize(data)[:30],
                    "top_level": list(data.keys())[:80] if isinstance(data, dict) else f"array[{len(data)}]" if isinstance(data, list) else type(data).__name__,
                    "sample": data if len(body) < 12000 else None,
                })
            except Exception as e:
                report["errors"].append(f"response {response.url}: {e}")
        page.on("response", on_response)
        for url in URLS:
            try:
                await page.goto(url, wait_until="domcontentloaded", timeout=60000)
                await page.wait_for_timeout(15000)
                report.setdefault("pages", []).append({
                    "url": url,
                    "title": await page.title(),
                    "text": (await page.locator("body").inner_text())[:16000],
                    "links": await page.locator("a").evaluate_all("(els) => els.slice(0,100).map(a => ({text:a.innerText, href:a.href}))"),
                })
            except Exception as e:
                report["errors"].append(f"page {url}: {e}")
        await browser.close()
    Path("diagnostics.json").write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print("JSON responses captured:", len(report["responses"]))
    for item in report["responses"]:
        print(item["status"], item["bytes"], item["url"], "matches:", len(item["matches"]))
    print("Errors:", report["errors"])

asyncio.run(main())
