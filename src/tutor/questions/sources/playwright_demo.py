"""Scrapes the demo question page with a real browser, since its cards are drawn by script.

Playwright is imported inside `scrape`: it is only installed for the import job
(`uv sync --group importer`), never in the serverless function.
"""

from urllib.parse import urldefrag

from tutor.questions.sources.scraped import ImportedQuestion

PROVIDER = "hyperlearn-demo"
TIMEOUT_MS = 20_000

CARD = "article.question"
LICENSE = "#license"
PROMPT = ".prompt"
REFERENCE = "pre.reference"
HINT = "ol.hints li"


async def scrape(url: str, demo_key: str | None = None) -> list[ImportedQuestion]:
    """Every question card on the page. Malformed cards come back with empty fields.

    `demo_key` is sent as X-Demo-Key, which the page requires.
    """
    from playwright.async_api import async_playwright

    page_url = urldefrag(url).url
    async with async_playwright() as playwright:
        browser = await playwright.chromium.launch(headless=True)
        try:
            headers = {"X-Demo-Key": demo_key} if demo_key else {}
            page = await browser.new_page(extra_http_headers=headers)
            page.set_default_timeout(TIMEOUT_MS)
            await page.goto(page_url)
            await page.wait_for_selector(CARD)
            license_text = (await page.locator(LICENSE).text_content() or "").strip()
            cards = await page.locator(CARD).all()
            return [await read_card(card, page_url, license_text) for card in cards]
        finally:
            await browser.close()


async def read_card(card, source_url: str, license_text: str) -> ImportedQuestion:
    async def attribute(name: str) -> str:
        return (await card.get_attribute(name) or "").strip()

    async def text(selector: str) -> str:
        found = card.locator(selector)
        # count() does not wait, unlike text_content(), so a missing part is "" not a timeout
        return (await found.first.text_content() or "").strip() if await found.count() else ""

    hints = [(await item.text_content() or "").strip() for item in await card.locator(HINT).all()]
    datasets = [name for name in (await attribute("data-datasets")).split(",") if name]
    return ImportedQuestion(
        provider_id=await attribute("data-provider-id"),
        topic=await attribute("data-topic"),
        skill=await attribute("data-skill"),
        difficulty=await attribute("data-difficulty"),
        prompt=await text(PROMPT),
        ordered=await attribute("data-ordered") == "true",
        datasets=tuple(datasets),
        reference_sql=await text(REFERENCE),
        hints=tuple(hints),
        source_url=source_url,
        license=license_text,
    )
