#!/usr/bin/env python3
"""Standalone read-only Selenium checker for the 7–8 Dec 2026 tracker.

Install Selenium 4 on a host with Chrome/Chromium and Paytm access.
Run hourly using a normal OS cron or task scheduler. No AI calls are made.
The output is the verified batch payload for an authorized dashboard updater.
This script deliberately does not attempt an anonymous dashboard write.
"""
import argparse
import json
import re
import sys
from datetime import datetime, timezone
from pathlib import Path
from tempfile import NamedTemporaryFile
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo

IST = ZoneInfo("Asia/Kolkata")
LABEL = re.compile(r"^Seat (\w+), available, ₹([\d,]+)")
PATTERNS = {"FlixBus": re.compile(r"^\d[EF]$"),
            "IntrCity SmartBus": re.compile(r"^\d[UL][BC]$")}

def asset_path(s):
    """Normalize a CSS url(...) or img src without depending on host."""
    m = re.search(r'url\(["\']?([^"\')]+)', s or "")
    return urlsplit(m.group(1) if m else (s or "")).path

def parse_map(operator, entries, allowed_assets):
    allowed = {asset_path(s) for s in allowed_assets if s}
    if not allowed or not entries:
        raise ValueError("Seat map or sleeper legend missing")
    eligible = {}
    for label, asset in entries:
        m = LABEL.match(label or "")
        if m and PATTERNS[operator].fullmatch(m[1]) and asset_path(asset) in allowed:
            eligible[m[1]] = int(m[2].replace(",", ""))
    cheapest = min(eligible.values(), default=None)
    return dict(price=cheapest, count=len(eligible),
                seats=[s for s, p in eligible.items() if p == cheapest])

def utc_now():
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")

def atomic_save(path, obj):
    path = Path(path).resolve()
    path.parent.mkdir(parents=True, exist_ok=True)
    with NamedTemporaryFile("w", encoding="utf-8", dir=path.parent, delete=False) as out:
        json.dump(obj, out, indent=2, ensure_ascii=False)
        name = out.name
    Path(name).replace(path)

def active_services(catalog, now=None):
    """Use the current catalog, never a separately maintained list."""
    now = now or datetime.now(IST)
    aliases = {"IntrCity": "IntrCity SmartBus"}
    services = []
    for row in catalog["rows"]:
        departure = datetime.fromisoformat(row["day"] + "T" + row["departure"]).replace(tzinfo=IST)
        if departure <= now or row.get("status") == "departed":
            continue
        op = aliases.get(row["operator"], row["operator"])
        services.append((row["id"], row["day"], row["route"], op, row["departure"]))
    return sorted(services, key=lambda x: (x[1], x[2], x[4]))

def run(args):
    from selenium import webdriver
    from selenium.webdriver.common.by import By
    from selenium.webdriver.support.ui import WebDriverWait
    from selenium.webdriver.chrome.service import Service
    from selenium.common.exceptions import StaleElementReferenceException, TimeoutException
    rows, errors = [], []
    payload = {"rows": rows, "errors": errors, "startedAt": utc_now()}
    catalog = json.loads(Path(args.catalog).read_text(encoding="utf-8"))
    pending = [(service, 1) for service in active_services(catalog)]
    if not pending:
        payload["finishedAt"] = utc_now()
        atomic_save(args.output, payload)
        print("No future services; nothing to check.")
        return 0
    options = webdriver.ChromeOptions()
    if not args.headed:
        options.add_argument("--headless=new")
    if args.chrome:
        options.binary_location = args.chrome
    driver = webdriver.Chrome(service=Service(args.driver) if args.driver else Service(), options=options)
    driver.set_page_load_timeout(35)
    wait = WebDriverWait(driver, 25, ignored_exceptions=(StaleElementReferenceException,))
    route = None
    try:
        while pending:
            service, attempt = pending.pop(0)
            sid, day, dest, op, dep = service
            departure = datetime.fromisoformat(day+"T"+dep).replace(tzinfo=IST)
            if departure <= datetime.now(IST):
                continue
            stage = "load listing"
            try:
                if op not in PATTERNS:
                    raise ValueError("No validated shared-berth parser for this operator")
                key = (day, dest)
                if route != key:
                    driver.get(f"https://tickets.paytm.com/bus/search/Lucknow/{dest}/{day}/1")
                    route = key
                display = departure.strftime("%I:%M %p")
                def find_card(d):
                    matches = []
                    for card in d.find_elements(By.CSS_SELECTOR, "div.ngaSw"):
                        lines = [line.strip() for line in card.text.splitlines()]
                        if op in lines and display in lines:
                            matches.append(card)
                    return matches[0] if len(matches) == 1 else False
                stage = "locate exact service card"
                card = wait.until(find_card)
                stage = "open seat map"
                card.find_element(By.XPATH, ".//*[normalize-space(.)='Select Seat' and not(*)]").click()
                seat_tabs = driver.find_elements(By.CSS_SELECTOR, '[role="tab"]')
                for tab in seat_tabs:
                    if tab.text.strip().lower() == "select seat" and tab.get_attribute("aria-selected") != "true":
                        tab.click()
                        break
                stage = "read sleeper legend"
                legend = wait.until(lambda d: d.find_elements(By.CSS_SELECTOR, 'img[alt="Normal available sleeper"]'))
                assets = [x.get_attribute("src") for x in legend]
                assets += [x.get_attribute("src") for x in driver.find_elements(By.CSS_SELECTOR, 'img[alt="Men Passenger available sleeper"]')]
                # Require a complete real seat map, including unavailable seats.
                # No matching eligible berths is a legitimate zero only when the
                # expected shared positions are actually present in the map.
                stage = "read actual seat positions"
                elements = wait.until(lambda d: d.find_elements(By.CSS_SELECTOR, '[role="checkbox"][aria-label^="Seat "], input[type="checkbox"][aria-label^="Seat "]'))
                entries = []
                for e in elements:
                    label = e.get_attribute("aria-label")
                    child = e.find_elements(By.CSS_SELECTOR, '[style*="background-image"]')
                    asset = child[0].value_of_css_property("background-image") if child else ""
                    entries.append((label, asset))
                all_ids = [re.match(r"Seat (\w+)", label or "") for label, _ in entries]
                if not any(m and PATTERNS[op].fullmatch(m[1]) for m in all_ids):
                    raise ValueError("Expected shared-sleeper layout not found; refusing to write")
                result = parse_map(op, entries, assets)
                if departure <= datetime.now(IST):
                    route = None
                    continue
                rows.append(dict(id=sid, checkedAt=utc_now(), **result))
                atomic_save(args.output, payload)
                print(json.dumps(rows[-1], ensure_ascii=False), flush=True)
                # Start the next service from a clean listing; closing the drawer is unnecessary.
                route = None
            except Exception as exc:
                route = None  # next service starts a new normal page navigation
                if departure <= datetime.now(IST):
                    print(f"{sid}: departed during check; skipped", flush=True)
                    continue
                diagnostic = {"id": sid, "attempt": attempt, "stage": stage,
                              "error": type(exc).__name__ + ": " + str(exc).splitlines()[0][:250]}
                print(json.dumps(diagnostic, ensure_ascii=False), flush=True)
                if isinstance(exc, TimeoutException) and attempt == 1:
                    # One retry at the end, without blocking other services.
                    pending.append((service, 2))
                    continue
                errors.append(diagnostic)
                atomic_save(args.output, payload)
    finally:
        driver.quit()
        payload["finishedAt"] = utc_now()
        atomic_save(args.output, payload)
    print(json.dumps(payload, ensure_ascii=False))
    return 1 if errors else 0

def self_test():
    rows = [
        ("Seat 1E, available, ₹1,550", 'url("https://example.org/normal.svg")'),
        ("Seat 2F, available, ₹1,484", 'url("https://example.org/men.svg")'),
        ("Seat 3E, available, ₹900", 'url("https://example.org/women.svg")'),
        ("Seat 3A, available, ₹800", 'url("https://example.org/normal.svg")'),
        ("Seat 4E, unavailable", 'url("https://example.org/occupied.svg")'),
    ]
    a = parse_map("FlixBus", rows, ["/normal.svg", "/men.svg"])
    assert a == {"price":1484, "count":2, "seats":["2F"]}, a
    assert parse_map("FlixBus", rows[-1:], ["/normal.svg"]) == {"price":None,"count":0,"seats":[]}
    assert parse_map("IntrCity SmartBus", [("Seat 4UB, available, ₹2,069", 'url("/normal.svg")')], ["/normal.svg"])["price"] == 2069
    sample = {"rows": [
        {"id":"past","day":"2026-12-07","departure":"22:00","route":"Delhi","operator":"FlixBus"},
        {"id":"future","day":"2026-12-08","departure":"22:00","route":"Noida","operator":"IntrCity","status":"sold_out"},
    ]}
    assert active_services(sample, datetime(2026,12,8,1,tzinfo=IST)) == [
        ("future","2026-12-08","Noida","IntrCity SmartBus","22:00")
    ]
    print("Parser and catalog tests passed (synthetic fixtures, not live seat maps).")

if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--output", default="bus_snapshot.json")
    p.add_argument("--catalog", default="snapshot.json", help="Current service catalog")
    p.add_argument("--chrome", help="Chrome/Chromium executable path")
    p.add_argument("--driver", help="Matching ChromeDriver executable path")
    p.add_argument("--headed", action="store_true")
    p.add_argument("--self-test", action="store_true")
    a = p.parse_args()
    if a.self_test:
        self_test()
    else:
        sys.exit(run(a))
