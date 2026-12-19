#!/usr/bin/env python3
"""Собирает игрушки Jucarenia, ведёт историю цен и строит docs/index.html.

  python3 scrape.py            обойти сайт и обновить страницу
  python3 scrape.py --build    только пересобрать страницу из сохранённых данных

Код выхода 2: страница обновлена, но часть данных собрать не удалось.
"""
import datetime as dt
import json
import pathlib
import re
import sys
import time
import urllib.request

ROOT = pathlib.Path(__file__).resolve().parent
STATE = ROOT / "data" / "state.json"
SITE = "https://jucarenia.md"
HISTORY_DAYS = 30

CARD = re.compile(r"listing__no-spinner-card\">\s*<product-card :product='(?=\{)")
AGE_FILTER = re.compile(
    r""":title="'Возраст'"\s*:items='(\[.*?\])'\s*:name="'(p\[\d+\])'""", re.S)
TOTAL = re.compile(r"(\d+)\s+товар")
PAGE = re.compile(r"[?&;]page=(\d+)")


def parse_age(label):
    """'3+' -> (3, None), '2 - 5 лет' -> (2, 5), '18 м+' -> (1.5, None)."""
    nums = [float(n.replace(",", ".")) for n in re.findall(r"\d+(?:[.,]\d+)?", label)]
    if not nums:
        return None
    if re.search(r"\d\s*м", label):
        nums = [n / 12 for n in nums]
    return nums[0], (nums[1] if len(nums) > 1 else None)


def age_ok(label, lo, hi):
    age = parse_age(label)
    if not age:
        return False
    start, end = age
    if end is None:
        return lo <= start <= hi
    return start <= hi and end > lo


def parse_listing(page):
    """Товары основного списка (без промоблока), число товаров и страниц."""
    items = []
    for m in CARD.finditer(page):
        items.append(json.JSONDecoder().raw_decode(page[m.end():])[0])
    total = TOTAL.search(page)
    pages = max([int(n) for n in PAGE.findall(page)] or [1])
    return items, int(total.group(1)) if total else None, pages


def parse_age_filters(page):
    out = []
    for m in AGE_FILTER.finditer(page):
        for item in json.loads(m.group(1)):
            out.append((item["name"], m.group(2), item["value"]))
    return out


class Client:
    def __init__(self, delay):
        self.delay, self.last, self.count = delay, 0.0, 0

    def get(self, url):
        error = None
        for attempt in range(3):
            time.sleep(max(0, self.last + self.delay * (1 + 2 * attempt) - time.time()))
            self.last = time.time()
            self.count += 1
            try:
                req = urllib.request.Request(url, headers={
                    "User-Agent": "Mozilla/5.0 (compatible; ToyWatch/1.0)",
                    "Accept-Language": "ru"})
                with urllib.request.urlopen(req, timeout=40) as r:
                    return r.read().decode("utf-8", "replace")
            except OSError as e:
                error = e
                if getattr(e, "code", None) in (401, 403, 404):
                    break
        raise RuntimeError("%s: %s" % (url, error))


def crawl_category(client, url, cfg, show_no_age=False):
    """-> ({uid: (товар, возрасты)}, всего в категории, примерно скрыто без возраста).

    show_no_age: добавить и товары без возраста, у них список возрастов пуст.
    """
    first = client.get(url)
    everything, total, all_pages = parse_listing(first)
    filters = parse_age_filters(first)
    if not total or not filters:
        raise RuntimeError("не найден список товаров или фильтр возраста")
    found, with_age, aged = {}, 0, set()
    for label, name, value in filters:
        query = "%s?%s=%s" % (url, name, value)
        items, count, pages = parse_listing(client.get(query))
        if count is None:
            raise RuntimeError("нет числа товаров для возраста " + label)
        with_age += count
        suitable = age_ok(label, cfg["age_from"], cfg["age_to"])
        if not suitable and not show_no_age:
            continue
        for n in range(2, pages + 1):
            items += parse_listing(client.get("%s&page=%d" % (query, n)))[0]
        got = len({p["uid"] for p in items})
        print("  %-12s %d из %d" % (label, got, count), flush=True)
        if got < count * 0.9:
            raise RuntimeError("возраст %s: собрано %d из %d" % (label, got, count))
        aged.update(p["uid"] for p in items)
        if suitable:
            for p in items:
                found.setdefault(p["uid"], (p, []))[1].append(label)
    if not show_no_age:
        return found, total, max(0, total - with_age)
    for n in range(2, all_pages + 1):
        everything += parse_listing(client.get("%s?page=%d" % (url, n)))[0]
    got = len({p["uid"] for p in everything})
    if got < total * 0.9:
        raise RuntimeError("вся категория: собрано %d из %d" % (got, total))
    extra = {p["uid"]: (p, []) for p in everything if p["uid"] not in aged}
    print("  без возраста %d" % len(extra), flush=True)
    found.update(extra)
    return found, total, 0


def pieces(name):
    """Число деталей из названия: 'Пазл, 1000 элементов' -> 1000."""
    nums = re.findall(r"(\d+)\s*(?:элем|эл\b|дет|шт|pcs|piese)", name.lower())
    nums += re.findall(r"\d+\s*[xх]\s*(\d+)", name.lower())  # "2x200"
    return max(map(int, nums), default=0)


def image_url(path):
    m = re.fullmatch(r"(/images/x/)([^/]+)\.(\w+)", path or "")
    return SITE + "%s%s/%s_medium.%s" % (m[1], m[2], m[2], m[3]) if m else ""


def merge(state, category, found, today):
    """Обновить базу результатами одной категории."""
    cats, products = state["categories"], state["products"]
    baseline = category not in cats
    cats.setdefault(category, {"baseline": today})["last_ok"] = today
    cats[category]["count"] = len(found)
    # товары без возраста, показанные впервые, давно лежат в магазине: не новинки
    no_age_baseline = "no_age_since" not in cats[category]
    if any(not ages for _, ages in found.values()):
        cats[category].setdefault("no_age_since", today)
    for uid, (p, ages) in found.items():
        old = products.get(uid, {})
        price = round(float(p["price"]), 2)
        history = old.get("history", [])
        if not history or history[-1][1] != price:
            history = history + [[today, price]]
        memberships = dict(old.get("seen", {}))
        memberships[category] = today
        products[uid] = {
            "name": " ".join((p.get("full_name") or p["name"]).split()),
            "brand": (p.get("brand") or {}).get("name", ""),
            "url": p["url"], "image": image_url(p.get("image")),
            "ages": sorted(set(ages)) or old.get("ages", []), "price": price,
            "old_price": round(float(p.get("old_price") or 0), 2),
            "sale_until": (p.get("discount_term") or "")[:10],
            "first_seen": old.get("first_seen", today),
            "baseline": old.get("baseline", baseline or (not ages and no_age_baseline)),
            "seen": memberships, "history": history,
        }


def recent_max(history, today):
    """Наибольшая цена, действовавшая за последние HISTORY_DAYS дней."""
    start = (dt.date.fromisoformat(today) - dt.timedelta(HISTORY_DAYS)).isoformat()
    prices = [price for i, (_, price) in enumerate(history)
              if i + 1 == len(history) or history[i + 1][0] > start]
    return max(prices)


def price_ok(price, category, cfg):
    """Цена категории важнее общей; price_max: null снимает верхнюю границу."""
    low = category.get("price_min", cfg.get("price_min", 0))
    high = category.get("price_max", cfg["price_max"])
    return price > 0 and price >= low and (high is None or price <= high)


def select(state, cfg, today):
    """Товары, которые попадут на страницу."""
    by_name = {c["name"]: c for c in cfg["categories"]}
    no_age_ok = {c["name"] for c in cfg["categories"] if c.get("show_no_age")}
    oldest_new = (dt.date.fromisoformat(today) - dt.timedelta(cfg["new_days"])).isoformat()
    out = []
    for p in state["products"].values():
        cats = [c for c, day in p["seen"].items()
                if c in by_name and day == state["categories"][c]["last_ok"]
                and price_ok(p["price"], by_name[c], cfg)
                and pieces(p["name"]) <= (by_name[c].get("max_pieces") or float("inf"))]
        low = (p["name"] + " " + p["brand"]).lower()
        if (not cats
                or not (any(age_ok(a, cfg["age_from"], cfg["age_to"]) for a in p["ages"])
                        or (not p["ages"] and no_age_ok.intersection(cats)))
                or any(w in low for w in cfg["exclude_words"])
                or not p["url"].startswith(SITE + "/")):
            continue
        before = max(p["old_price"], recent_max(p["history"], today))
        off = round((1 - p["price"] / before) * 100) if before > p["price"] else 0
        out.append({
            "name": p["name"], "brand": p["brand"], "url": p["url"], "image": p["image"],
            "ages": p["ages"], "price": p["price"], "before": before if off else 0,
            "off": off, "until": p["sale_until"] if off else "", "cats": cats,
            "first": p["first_seen"],
            "new": not p["baseline"] and p["first_seen"] >= oldest_new})
    out.sort(key=lambda p: (p["first"], p["off"]), reverse=True)
    return out


def build(state, cfg, today):
    items = select(state, cfg, today)
    data = {"updated": state["updated"], "warnings": state["warnings"],
            "no_age": sum(c.get("no_age", 0) for c in state["categories"].values()),
            "cats": [c["name"] for c in cfg["categories"]], "items": items}
    payload = json.dumps(data, ensure_ascii=False).replace("<", "\\u003c")
    template = (ROOT / "template.html").read_text(encoding="utf-8")
    (ROOT / "docs").mkdir(exist_ok=True)
    (ROOT / "docs" / "index.html").write_text(
        template.replace("__DATA__", payload), encoding="utf-8")
    print("На странице: %d, новинок: %d, со скидкой: %d" % (
        len(items), sum(p["new"] for p in items), sum(p["off"] > 0 for p in items)))


def main():
    cfg = json.loads((ROOT / "config.json").read_text(encoding="utf-8"))
    state = {"categories": {}, "products": {}, "updated": "", "warnings": []}
    if STATE.exists():
        state = json.loads(STATE.read_text(encoding="utf-8"))
    now = dt.datetime.now(dt.timezone.utc)
    today = now.date().isoformat()
    if "--build" not in sys.argv:
        client, warnings = Client(cfg["delay_seconds"]), []
        for c in cfg["categories"]:
            print(c["name"], flush=True)
            try:
                found, total, no_age = crawl_category(client, cfg["base_url"] + c["path"], cfg,
                                                        c.get("show_no_age", False))
                before = state["categories"].get(c["name"], {}).get("count", 0)
                if not found or len(found) < before * 0.5:
                    raise RuntimeError("товаров стало подозрительно мало: %d, было %d"
                                       % (len(found), before))
                merge(state, c["name"], found, today)
                state["categories"][c["name"]].update(total=total, no_age=no_age)
            except Exception as e:  # сбой одной категории не мешает остальным
                print("  ОШИБКА:", e, flush=True)
                warnings.append("%s: не обновилось, показаны прошлые данные" % c["name"])
        state["warnings"] = warnings
        if len(warnings) < len(cfg["categories"]):
            state["updated"] = now.isoformat(timespec="minutes")
        STATE.parent.mkdir(exist_ok=True)
        STATE.write_text(json.dumps(state, ensure_ascii=False, indent=1, sort_keys=True),
                         encoding="utf-8")
        print("Запросов:", client.count)
    build(state, cfg, today)
    return 2 if state["warnings"] else 0


if __name__ == "__main__":
    sys.exit(main())
