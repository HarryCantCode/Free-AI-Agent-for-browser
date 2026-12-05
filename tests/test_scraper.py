"""Unit and Playwright integration tests for scraper.py."""

import csv
import json

from playwright.sync_api import sync_playwright

from scraper import DataScraper, export_records, sanitize_export_filename


SCRAPE_HTML = """
<!doctype html>
<html>
<head><title>Catalog Page</title></head>
<body>
  <main>
    <table>
      <thead>
        <tr><th>Product</th><th>Price</th><th>Stock</th></tr>
      </thead>
      <tbody>
        <tr><td>Mechanical Keyboard</td><td>$89.00</td><td>In Stock</td></tr>
        <tr style="display:none"><td>Hidden Item</td><td>$0</td><td>None</td></tr>
        <tr><td>USB-C Hub</td><td>$29.50</td><td>Low</td></tr>
      </tbody>
    </table>

    <section class="products">
      <div class="product-card">
        <h3>Noise Canceling Headphones</h3>
        <span class="price">$199</span>
        <a href="https://shop.example.com/headphones">View</a>
      </div>
      <div class="product-card">
        <h3>Ergonomic Mouse</h3>
        <span class="price">$49</span>
        <a href="https://shop.example.com/mouse">View</a>
      </div>
    </section>

    <a href="javascript:alert(1)">Bad JS Link</a>
    <a href="https://shop.example.com/about">About Shop</a>
  </main>
</body>
</html>
"""


def test_scraper_tables_selector_links_and_invalid_selector():
    scraper = DataScraper()
    with sync_playwright() as p:
        browser = p.chromium.launch(channel="msedge", headless=True)
        page = browser.new_page(viewport={"width": 1280, "height": 800})
        page.set_content(SCRAPE_HTML)

        # 1. Tables mode (ignores hidden row)
        tbl_res = scraper.scrape_page(page, mode="tables")
        assert tbl_res["error"] == ""
        assert len(tbl_res["items"]) == 2
        assert tbl_res["items"][0] == {
            "Product": "Mechanical Keyboard",
            "Price": "$89.00",
            "Stock": "In Stock",
        }

        # 2. Custom selector + field extractors (@attr)
        sel_res = scraper.scrape_page(
            page,
            mode="selector",
            selector=".product-card",
            fields=["title=h3", "price=.price", "link=a@href"],
        )
        assert sel_res["error"] == ""
        assert sel_res["items"] == [
            {
                "title": "Noise Canceling Headphones",
                "price": "$199",
                "link": "https://shop.example.com/headphones",
            },
            {
                "title": "Ergonomic Mouse",
                "price": "$49",
                "link": "https://shop.example.com/mouse",
            },
        ]

        # 3. Links mode strips javascript: URLs
        link_res = scraper.scrape_page(page, mode="links")
        urls = [item["url"] for item in link_res["items"]]
        assert "https://shop.example.com/about" in urls
        assert not any("javascript:" in u for u in urls)

        # 4. Invalid CSS selector returns clean error instead of raising
        bad_res = scraper.scrape_page(page, mode="selector", selector="div[invalid==selector")
        assert bad_res["items"] == []
        assert "Invalid CSS selector" in bad_res["error"]

        browser.close()


def test_export_records_csv_formula_guard_json_md_and_path_confinement(tmp_path):
    items = [
        {"name": "Item A", "formula": "=SUM(A1:A5)", "price": "$10"},
        {"name": "Item B", "formula": "+cmd|' /C calc'!A0", "price": "$20"},
    ]

    # Path traversal attempt must stay confined inside exports_dir
    csv_path = export_records(
        items,
        exports_dir=tmp_path / "exports",
        filename="../../etc/evil_report.csv",
        fmt="csv",
    )
    assert csv_path.parent == (tmp_path / "exports").resolve()
    assert csv_path.name == "evil_report.csv"

    with csv_path.open("r", encoding="utf-8-sig", newline="") as fh:
        rows = list(csv.reader(fh))
    assert rows[0] == ["name", "formula", "price"]
    assert rows[1][1] == "'=SUM(A1:A5)"
    assert rows[2][1] == "'+cmd|' /C calc'!A0"

    json_path = export_records(items, exports_dir=tmp_path / "exports", filename="items", fmt="json")
    assert json.loads(json_path.read_text(encoding="utf-8")) == items

    md_path = export_records(items, exports_dir=tmp_path / "exports", filename="items", fmt="md")
    md_text = md_path.read_text(encoding="utf-8")
    assert "| name | formula | price |" in md_text
    assert "| Item A | =SUM(A1:A5) | $10 |" in md_text


def test_sanitize_export_filename():
    assert sanitize_export_filename("../../secret/../my report! 2026.csv") == "my_report_2026"
    assert sanitize_export_filename("   ") == "scraped_data"
