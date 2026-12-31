#!/usr/bin/env python3
"""Collect EUR/CNY bank quotes for a static GitHub Pages dashboard.

Values in rates.json are CNY per 100 EUR. A stale/failed source retains its
previous timestamp so the UI can detect old prices. Python standard library only.
"""
from __future__ import annotations

import copy
import json
import re
import sys
import urllib.request
from datetime import datetime, timedelta, timezone
from html.parser import HTMLParser
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
OUTPUT = ROOT / "site" / "rates.json"
CST = timezone(timedelta(hours=8))
BOC_URL = "https://www.boc.cn/sourcedb/whpj/"
LISTEN_URL = "https://www.listenmarket.com/cn/quote/rmb/EUR"
BANKS = {
    "中国银行": "BOC",
    "工商银行": "ICBC",
    "建设银行": "CCB",
    "农业银行": "ABC",
    "招商银行": "CMB",
    "交通银行": "BOCOM",
    "光大银行": "CEB",
    "中信银行": "CITIC",
    "兴业银行": "CIB",
    "浦发银行": "SPDB",
}


class HtmlTables(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.rows = []
        self.in_row = False
        self.in_cell = False
        self.row = []
        self.cell = []
        self.skip = 0

    def handle_starttag(self, tag, attrs):
        if tag in ("script", "style", "noscript"):
            self.skip += 1
        if self.skip:
            return
        if tag == "tr":
            self.in_row = True
            self.row = []
        if self.in_row and tag in ("td", "th"):
            self.in_cell = True
            self.cell = []

    def handle_endtag(self, tag):
        if tag in ("script", "style", "noscript") and self.skip:
            self.skip -= 1
            return
        if self.skip:
            return
        if self.in_row and self.in_cell and tag in ("td", "th"):
            self.row.append(" ".join("".join(self.cell).split()))
            self.in_cell = False
        elif tag == "tr" and self.in_row:
            if self.row:
                self.rows.append(self.row)
            self.in_row = False
            self.in_cell = False

    def handle_data(self, text):
        if self.in_row and self.in_cell and not self.skip:
            self.cell.append(text)


def download(url):
    request = urllib.request.Request(url, headers={
        "User-Agent": "Mozilla/5.0 (compatible; FXLens/1.0; research)",
        "Accept": "text/html,application/xhtml+xml",
        "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.7",
    })
    with urllib.request.urlopen(request, timeout=25) as response:
        body = response.read(2_000_000)
        charset = response.headers.get_content_charset() or "utf-8"
    try:
        return body.decode(charset)
    except (UnicodeError, LookupError):
        return body.decode("utf-8", errors="replace")


def parse_number(v):
    try:
        text = str(v).strip().replace(",", "")
        n = float(text)
        return round(n, 4) if 400 <= n <= 1300 else None
    except (TypeError, ValueError):
        return None


def parse_time(text):
    match = re.search(
        r"20\d{2}[-/]\d{1,2}[-/]\d{1,2}[ T]\d{1,2}:\d{2}(?::\d{2})?",
        text or "",
    )
    if not match:
        return None
    s = match.group().replace("/", "-").replace("T", " ")
    try:
        d = datetime.strptime(
            s, "%Y-%m-%d %H:%M:%S" if s.count(":") == 2 else "%Y-%m-%d %H:%M"
        ).replace(tzinfo=CST)
    except ValueError:
        return None
    if d > datetime.now(CST) + timedelta(minutes=10):
        return None
    return d.strftime("%Y-%m-%d %H:%M:%S")


def usable(bank):
    return bool(
        bank.get("spot_buy")
        and bank.get("spot_sell")
        and bank["spot_buy"] < bank["spot_sell"]
        and bank.get("quoted_at")
    )


def parse_boc(html):
    parser = HtmlTables()
    parser.feed(html)
    for row in parser.rows:
        if len(row) < 7 or row[0] not in ("欧元", "欧元(EUR)"):
            continue
        item = {
            "id": "BOC", "name": "中国银行",
            "spot_buy": parse_number(row[1]),
            "cash_buy": parse_number(row[2]),
            "spot_sell": parse_number(row[3]),
            "cash_sell": parse_number(row[4]),
            "quoted_at": parse_time(" ".join(row[6:])),
            "source": "中国银行官网", "source_url": BOC_URL,
        }
        if usable(item):
            return [item]
    raise ValueError("BOC EUR quote row not parsed")


def parse_listen(html):
    parser = HtmlTables()
    parser.feed(html)
    found = {}
    for row in parser.rows:
        if len(row) < 8:
            continue
        name = row[0].strip()
        if name not in BANKS or "欧元" not in row[1]:
            continue
        item = {
            "id": BANKS[name], "name": name,
            "spot_buy": parse_number(row[2]),
            "cash_buy": parse_number(row[3]),
            "spot_sell": parse_number(row[4]),
            "cash_sell": parse_number(row[5]),
            "quoted_at": parse_time(" ".join(row[7:])),
            "source": "ListenMarket 汇总", "source_url": LISTEN_URL,
        }
        if usable(item):
            found[name] = item
    if len(found) < 4:
        raise ValueError("ListenMarket parser found fewer than 4 banks")
    return list(found.values())


def main():
    data = json.loads(OUTPUT.read_text(encoding="utf-8"))
    old = {item["id"]: item for item in data["banks"]}
    new = {}
    source_states = []

    # Use the bank's official price over aggregators for BOC.
    for label, url, extractor in (
        ("ListenMarket 汇总", LISTEN_URL, parse_listen),
        ("中国银行官网", BOC_URL, parse_boc),
    ):
        try:
            quotes = extractor(download(url))
            for item in quotes:
                prior = old.get(item["id"])
                if prior and prior.get("quoted_at") and item["quoted_at"] < prior["quoted_at"]:
                    continue
                new[item["id"]] = item
            source_states.append({"name": label, "ok": True})
            print(f"{label}: parsed {len(quotes)} rows", flush=True)
        except Exception as exc:
            source_states.append({"name": label, "ok": False})
            print(f"{label}: {type(exc).__name__}: {exc}", file=sys.stderr, flush=True)

    data["banks"] = [new.get(b["id"], b) for b in data["banks"]]
    data["sources"] = source_states
    data["generated_at"] = datetime.now(CST).isoformat(timespec="seconds")
    data["mode"] = "live" if new else "snapshot"

    if new:
        samples = data.get("history", [])
        samples.append({
            "sampled_at": datetime.now(CST).isoformat(timespec="seconds"),
            "banks": {
                b["id"]: {"spot_sell": b["spot_sell"]}
                for b in data["banks"] if b.get("spot_sell") is not None
            },
        })
        data["history"] = samples[-250:]

    OUTPUT.write_text(
        json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    print(f"Saved {len(new)} new bank quotes, total {len(data['banks'])}", flush=True)


if __name__ == "__main__":
    main()
