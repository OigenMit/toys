#!/usr/bin/env python3
"""Собирает игрушки Jucarenia, Toys Toys и Toyland, ведёт историю цен и строит docs/index.html.

  python3 scrape.py            обойти сайт и обновить страницу
  python3 scrape.py --build    только пересобрать страницу из сохранённых данных

Код выхода 2: страница обновлена, но часть данных собрать не удалось.
"""
import collections
import datetime as dt
import html
import json
import pathlib
import re
import sys
import time
import urllib.request

ROOT = pathlib.Path(__file__).resolve().parent
STATE = ROOT / "data" / "state.json"
SITE = "https://jucarenia.md"
MAIN_SHOP = "Jucarenia"
TOYS_SHOP = "Toys Toys"
TOYS_SITE = "https://toystoys.md"
TOYS_API = TOYS_SITE + "/ru/wp-json/wc/store/v1/products"
LAND_SHOP = "Toyland"
LAND_SITE = "https://www.toyland.md"
SHOP_DELAY = 2
RETRY_PAUSE = 60  # секунд перед повтором категорий с ошибкой
SHOPS = {"tt": TOYS_SHOP, "tl": LAND_SHOP}  # начало номера товара -> магазин
HISTORY_DAYS = 30
PUZZLES = "Пазлы"
PUZZLE_WORD = re.compile(r"пазл|puzzle", re.I)  # такие игрушки всегда в категории «Пазлы»

CARD = re.compile(r"listing__no-spinner-card\">\s*<product-card :product='(?=\{)")
AGE_FILTER = re.compile(
    r""":title="'Возраст'"\s*:items='(\[.*?\])'\s*:name="'(p\[\d+\])'""", re.S)
TOTAL = re.compile(r"(\d+)\s+товар")
PAGE = re.compile(r"[?&;]page=(\d+)")
UNIT = r"(?:[mм](?![a-zа-я])|мес[а-я]*\.?|лет|года?)"
NAME_AGE = re.compile(
    r"(?<![\d.,xх×])\d{1,2}\s*[-–]\s*\d{1,2}\s*" + UNIT +     # 3-5 лет, 0-12 мес
    r"|(?<![\d.,xх×])\d{1,2}(?:\s*" + UNIT + r"\s*)?\+(?![\da-zа-я])"  # 8+, 10m+, 6 мес+
    r"|(?<![а-яa-z])(?:от|с)\s+\d{1,2}\s*" + UNIT, re.I)          # от 8 лет

LAND_CARD = '<div class="product-card">'
LAND_FIELDS = {  # что и где искать в карточке Toyland
    "id": r'data-item-id="(\d+)"',
    "url": r'product-card__img-link" href="([^"]+)"',
    "name": r"product-card__title.*?<span>(.*?)</span>",
    "price": r'product-card__price-current">([^<]+)<',
    "old": r'product-card__price-current">[^<]+</span>\s*<span class="product-card__price-old">([^<]+)<',
    "image": r'<img src="([^"]+/upfiles/gallery/[^"]+)"',
    "brand": r"onProductClick\('[^']*',\s*'[^']*',\s*'[^']*',\s*'([^']*)'"}
YEARS, MONTHS = r"(?:лет|год[а-я]*)", r"(?:мес[а-я]*\.?)"
AGE_UNIT = "(?:%s|%s)" % (YEARS, MONTHS)
PAGE_AGE = re.compile(
    r"(?<![\d.,])(?:(?P<a>\d{1,2})\s*(?P<au>U)?\s*(?:[-–—]|до)\s*(?P<b>\d{1,2})\s*(?P<bu>U)"  # от 1 года до 3 лет
    r"|(?P<c>\d{1,2})\s*(?P<cu>U)\s*\+"                                    # 3 года+
    r"|\+?(?P<d>\d{1,2})\s*\+\s*(?P<du>U)"                                # 3+ лет
    r"|(?<=\+)(?P<e>\d{1,2})\s*(?P<eu>U)"                                  # +3 года
    r"|(?:(?<=от )|(?<=с )|(?<=возраст: ))(?P<f>\d{1,2})\s*(?P<fu>U))".replace("U", AGE_UNIT), re.I)


def parse_age(label):
    """'3+' -> (3, None), '2 - 5 лет' -> (2, 5), '18 м+' -> (1.5, None)."""
    nums = [float(n.replace(",", ".")) for n in re.findall(r"\d+(?:[.,]\d+)?", label)]
    if not nums:
        return None
    if re.search(r"\d\s*[mм]", label, re.I):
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
    def __init__(self, delay, timeout=40):
        self.delay, self.timeout, self.last, self.count = delay, timeout, 0.0, 0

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
                with urllib.request.urlopen(req, timeout=self.timeout) as r:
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


def category_key(c):
    """Ключ категории в базе; у Jucarenia это просто название."""
    return "%s: %s" % (c["shop"], c["name"]) if c.get("shop") else c["name"]


def toys_product(p):
    """Товар Toys Toys в том же виде, что и у Jucarenia, и возраст из названия."""
    prices = p["prices"]
    unit = 10 ** prices["currency_minor_unit"]
    name = html.unescape(p["name"])
    return {
        "uid": "tt-%d" % p["id"], "name": name, "url": p["permalink"],
        "price": float(prices["price"]) / unit,
        "old_price": float(prices["regular_price"] or 0) / unit,
        "image": (p["images"] or [{}])[0].get("thumbnail", ""),
        "brand": {"name": html.unescape((p.get("brands") or [{}])[0].get("name", ""))},
        "product_number": p.get("sku", "")}, NAME_AGE.findall(name)


def crawl_toys(client, c):
    """Все товары категорий Toys Toys в наличии, по 100 за запрос."""
    found = {}
    for number in c["ids"]:
        page = 1
        while True:
            batch = json.loads(client.get("%s?category=%d&stock_status=instock&per_page=100&page=%d"
                                          % (TOYS_API, number, page)))
            for raw in batch:
                p, ages = toys_product(raw)
                if c.get("name_has", "") in p["name"].lower():
                    found[p["uid"]] = (p, ages)
            if len(batch) < 100:
                break
            page += 1
    print("  в наличии %d" % len(found), flush=True)
    return found, len(found), 0


def page_age(text):
    """Возраст из описания Toyland: 'детей от 1 года до 3 лет' -> ['1-3 лет']."""
    m = PAGE_AGE.search(" ".join(text.split()))
    if not m:
        return []
    g = {k: v for k, v in m.groupdict().items() if v}
    months = lambda unit: unit.lower().startswith("мес")
    if "b" in g:
        low, high = float(g["a"]), float(g["b"])
        if months(g["bu"]):
            return ["%g-%g мес" % (low, high)]
        return ["%g-%g лет" % (round(low / 12, 1) if months(g.get("au", "")) else low, high)]
    key = next(k for k in "cdef" if k in g)
    return [g[key] + (" мес+" if months(g[key + "u"]) else "+")]


def land_cards(page):
    """Карточки Toyland в наличии и число всех карточек на странице."""
    items, cards = [], page.split(LAND_CARD)[1:]
    for card in cards:
        # карточка заканчивается кнопкой корзины или отметкой «распродано»
        if card.find("product-card-status") >= 0 and (
                "add-to-basket" not in card
                or card.find("product-card-status") < card.find("add-to-basket")):
            continue
        f = {k: re.search(rx, card, re.S) for k, rx in LAND_FIELDS.items()}
        f = {k: html.unescape(m[1]).strip() if m else "" for k, m in f.items()}
        if not (f["id"] and f["url"] and f["name"] and f["price"]):
            raise RuntimeError("не разобрана карточка Toyland")
        price = lambda text: float(re.sub(r"[^\d.]", "", text) or 0)
        items.append({
            "uid": "tl-" + f["id"], "name": f["name"], "url": f["url"], "price": price(f["price"]),
            "old_price": price(f["old"]), "image": f["image"],
            "brand": {"name": f["brand"].strip("-")}})
    return items, len(cards)


def crawl_toyland(client, c, cfg, known):
    """Товары Toyland в наличии. Возраст читается со страницы товара один раз."""
    found = {}
    for path in c["paths"]:
        number = 1
        while True:
            page = client.get("%s/ru/catalog/%s?page=%d" % (LAND_SITE, path, number))
            items, cards = land_cards(page)
            if not cards:
                raise RuntimeError("не найдены товары: " + path)
            for p in items:
                found[p["uid"]] = (p, NAME_AGE.findall(p["name"]) or page_age(p["name"]))
            number += 1
            # распроданные стоят в конце списка, дальше листать незачем
            if not items or not re.search(r"[?&;]page=%d\b" % number, page):
                break
    read = 0
    for uid, (p, ages) in list(found.items()):
        if (ages or known.get(uid, {}).get("age_read") or not price_ok(p["price"], c, cfg)
                or pieces(p["name"]) > (c.get("max_pieces") or float("inf"))
                or excluded(p["name"], p["brand"]["name"], cfg)
                or excluded(p["name"], p["brand"]["name"], c)):  # свои исключения категории
            continue
        try:
            page = client.get(p["url"])
        except RuntimeError as e:  # прочитаем в следующий раз
            print("  возраст не прочитан:", e, flush=True)
            continue
        text = page[page.find("<h1"):].split("Похожие продукты")[0]
        p["age_read"] = True
        found[uid] = (p, page_age(html.unescape(re.sub(r"<[^>]+>", " ", text))))
        read += 1
    print("  в наличии %d, прочитано страниц %d" % (len(found), read), flush=True)
    return found, len(found), 0


def excluded(name, brand, cfg):
    low = (name + " " + brand).lower()
    return any(w in low for w in cfg.get("exclude_words", []))


def pieces(name):
    """Число деталей из названия: 'Пазл, 1000 элементов' -> 1000."""
    nums = re.findall(r"(\d+)\s*(?:элем|эл\b|дет|шт|pcs|(?:de )?piese|elem|el\b|buc)", name.lower())
    nums += re.findall(r"\d+\s*[xх×]\s*(\d+)", name.lower())  # "2x200"
    return max(map(int, nums), default=0)


def image_url(path):
    if (path or "").startswith((TOYS_SITE + "/", LAND_SITE + "/")):
        return path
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
            "code": str(p.get("product_number") or ""),
        }
        if p.get("age_read") or old.get("age_read"):
            products[uid]["age_read"] = True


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


def shop_of(uid):
    return SHOPS.get(uid.split("-")[0], MAIN_SHOP)


def codes(uid, p):
    """Артикулы, по которым узнаём ту же игрушку в другом магазине."""
    if shop_of(uid) == TOYS_SHOP:  # артикул стоит в конце штрихкода перед контрольной цифрой
        code = p.get("code", "")
        return {code[-n - 1:-1] for n in (4, 5, 6)} if re.fullmatch(r"\d{12,13}", code) else set()
    text = p["name"] if shop_of(uid) == LAND_SHOP else p.get("code", "")
    return {t for t in re.findall(r"[a-zа-я0-9]+", text.lower())
            if re.fullmatch(r"[a-zа-я]{0,4}\d{4,8}[a-zа-я]{0,2}", t)}


def same_toys(products):
    """Одинаковые игрушки магазинов: {uid: [uid в других магазинах]}.

    Должны совпасть артикул и бренд. Неоднозначные пары пропускаем.
    """
    norm = lambda text: re.sub(r"[^a-zа-я0-9]", "", text.lower())
    has_brand = lambda p, q: len(norm(p["brand"])) > 2 and norm(p["brand"]) in norm(q["brand"] + q["name"])
    by_code = collections.defaultdict(list)
    for uid, p in products.items():
        for code in codes(uid, p):
            by_code[code].append(uid)
    pairs = {(a, b) for uids in by_code.values() for a in uids for b in uids
             if a < b and shop_of(a) != shop_of(b)
             and (has_brand(products[a], products[b]) or has_brand(products[b], products[a]))}
    uses = collections.Counter()
    for a, b in pairs:
        uses.update([(a, shop_of(b)), (b, shop_of(a))])
    same = collections.defaultdict(list)
    for a, b in sorted(pairs):
        if uses[a, shop_of(b)] == uses[b, shop_of(a)] == 1:
            same[a].append(b)
            same[b].append(a)
    return same


def select(state, cfg, today):
    """Товары, которые попадут на страницу."""
    by_name = {category_key(c): c for c in cfg["categories"]}
    no_age_ok = {category_key(c) for c in cfg["categories"] if c.get("show_no_age")}
    oldest_new = (dt.date.fromisoformat(today) - dt.timedelta(cfg["new_days"])).isoformat()
    current = {uid: p for uid, p in state["products"].items()
               if any(c in by_name and day == state["categories"][c]["last_ok"]
                      for c, day in p["seen"].items())}
    same = same_toys(current)
    puzzle_max = min([c["max_pieces"] for c in cfg["categories"]
                      if c["name"] == PUZZLES and c.get("max_pieces")] or [float("inf")])
    out = []
    for uid, p in current.items():
        twins = [(shop_of(u), current[u]) for u in same.get(uid, [])]
        ages = p["ages"] or next((t["ages"] for _, t in twins if t["ages"]), [])
        cats = [c for c, day in p["seen"].items()
                if c in by_name and day == state["categories"][c]["last_ok"]
                and price_ok(p["price"], by_name[c], cfg)
                and not excluded(p["name"], p["brand"], by_name[c])
                and pieces(p["name"]) <= (by_name[c].get("max_pieces") or float("inf"))
                and (pieces(p["name"]) or not by_name[c].get("need_pieces"))]
        names = {by_name[c]["name"] for c in cats}
        if cats and PUZZLE_WORD.search(p["name"]):
            names = {PUZZLES}
        if (not cats or (names == {PUZZLES} and pieces(p["name"]) > puzzle_max)
                or not (any(age_ok(a, cfg["age_from"], cfg["age_to"]) for a in ages)
                        or (not ages and no_age_ok.intersection(cats)))
                or excluded(p["name"], p["brand"], cfg)
                or not p["url"].startswith((SITE + "/", TOYS_SITE + "/", LAND_SITE + "/"))):
            continue
        before = max(p["old_price"], recent_max(p["history"], today))
        off = round((1 - p["price"] / before) * 100) if before > p["price"] else 0
        out.append({
            "id": uid, "name": p["name"], "brand": p["brand"], "url": p["url"], "image": p["image"],
            "ages": ages, "price": p["price"], "before": before if off else 0,
            "off": off, "until": p["sale_until"] if off else "",
            "cats": sorted(names),
            "shop": shop_of(uid), "other": [[shop, t["price"]] for shop, t in twins], "first": p["first_seen"],
            "new": not p["baseline"] and p["first_seen"] >= oldest_new})
    out.sort(key=lambda p: (p["new"], p["first"] if p["new"] else "", p["off"], bool(p["ages"])),
             reverse=True)
    return out


def build(state, cfg, today):
    items = select(state, cfg, today)
    data = {"updated": state["updated"], "warnings": state["warnings"],
            "no_age": sum(c.get("no_age", 0) for c in state["categories"].values()),
            "cats": list(dict.fromkeys(c["name"] for c in cfg["categories"])),
            "shops": [s for s in (MAIN_SHOP, TOYS_SHOP, LAND_SHOP) if any(p["shop"] == s for p in items)],
            "items": items}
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
        # сайт Toyland иногда долго отвечает на первые запросы
        toys, land = Client(SHOP_DELAY), Client(SHOP_DELAY, timeout=90)

        def update(c):
            key = category_key(c)
            print(key, flush=True)
            try:
                if c.get("shop") == TOYS_SHOP:
                    found, total, no_age = crawl_toys(toys, c)
                elif c.get("shop") == LAND_SHOP:
                    found, total, no_age = crawl_toyland(land, c, cfg, state["products"])
                else:
                    found, total, no_age = crawl_category(
                        client, cfg["base_url"] + c["path"], cfg, c.get("show_no_age", False))
                before = state["categories"].get(key, {}).get("count", 0)
                # в маленьких разделах Toyland наличие может честно упасть до нуля
                small = c.get("shop") == LAND_SHOP and before < 20
                if not small and (not found or len(found) < before * 0.5):
                    raise RuntimeError("товаров стало подозрительно мало: %d, было %d"
                                       % (len(found), before))
                merge(state, key, found, today)
                state["categories"][key].update(total=total, no_age=no_age)
                return True
            except Exception as e:  # сбой одной категории не мешает остальным
                print("  ОШИБКА:", e, flush=True)
                return False

        failed = [c for c in cfg["categories"] if not update(c)]
        if failed:
            print("Повтор категорий с ошибкой", flush=True)
            time.sleep(RETRY_PAUSE)
            failed = [c for c in failed if not update(c)]
        warnings = ["%s: не обновилось, показаны прошлые данные" % category_key(c) for c in failed]
        state["warnings"] = warnings
        if len(warnings) < len(cfg["categories"]):
            state["updated"] = now.isoformat(timespec="minutes")
        STATE.parent.mkdir(exist_ok=True)
        STATE.write_text(json.dumps(state, ensure_ascii=False, indent=1, sort_keys=True),
                         encoding="utf-8")
        print("Запросов:", client.count + toys.count + land.count)
    build(state, cfg, today)
    return 2 if state["warnings"] else 0


if __name__ == "__main__":
    sys.exit(main())
