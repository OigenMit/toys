import json
import pathlib
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent))
import scrape as s

CFG = {"price_max": 600, "age_from": 3, "age_to": 5, "new_days": 14,
       "categories": [{"name": "A"}], "exclude_words": ["пистолет"]}


def product(uid="1", price=100, old=100, **kw):
    return dict(uid=uid, name="Мозаика", price=price, old_price=old,
                url="https://jucarenia.md/ru/x-" + uid, image="/images/x/a_02.jpg", **kw)


def empty():
    return {"categories": {}, "products": {}, "updated": "", "warnings": []}


class Tests(unittest.TestCase):
    def test_ages(self):
        for label in ("3+", "4+", "5+", "3-5", "3-6", "2 - 4 года", "2 - 5 лет", "5-8"):
            self.assertTrue(s.age_ok(label, 3, 5), label)
        for label in ("0+", "2+", "6+", "18 м+", "3 м+", "0 - 2 года", "6 - 10 лет", "10+", ""):
            self.assertFalse(s.age_ok(label, 3, 5), label)

    def test_listing_skips_promo(self):
        main = json.dumps(product("1", name_ro="a'b>"))
        page = ("<b>2 товара</b><div class=\"col-6 listing__no-spinner-card\">\n"
                " <product-card :product='%s'>" % main +
                "<div><product-card :product='%s'>" % json.dumps(product("2")) +
                '<a href="?page=3">')
        items, total, pages = s.parse_listing(page)
        self.assertEqual(([p["uid"] for p in items], total, pages), (["1"], 2, 3))

    def test_new_only_after_baseline(self):
        st = empty()
        s.merge(st, "A", {"1": (product("1"), ["3+"])}, "2026-12-01")
        self.assertFalse(s.select(st, CFG, "2026-12-01")[0]["new"])
        both = {u: (product(u), ["3+"]) for u in "12"}
        s.merge(st, "A", both, "2026-12-02")
        self.assertEqual([p["new"] for p in s.select(st, CFG, "2026-12-02")], [True, False])
        s.merge(st, "A", both, "2026-12-30")
        self.assertFalse(any(p["new"] for p in s.select(st, CFG, "2026-12-30")))

    def test_own_history_discount_expires(self):
        st = empty()
        s.merge(st, "A", {"1": (product(price=200, old=200), ["3+"])}, "2026-10-01")
        s.merge(st, "A", {"1": (product(price=100, old=100), ["3+"])}, "2026-12-01")
        self.assertEqual(s.select(st, CFG, "2026-12-01")[0]["off"], 50)
        self.assertEqual(s.select(st, CFG, "2027-02-01")[0]["off"], 0)

    def test_price_exclusions_and_disappeared(self):
        st = empty()
        gun = product("3")
        gun["name"] = "Пистолет"
        s.merge(st, "A", {"1": (product("1"), ["3+"]), "2": (product("2", price=601), ["3+"]),
                          "3": (gun, ["3+"])}, "2026-12-01")
        self.assertEqual(len(s.select(st, CFG, "2026-12-01")), 1)
        s.merge(st, "A", {"2": (product("2", price=600), ["3+"])}, "2026-12-02")
        got = s.select(st, CFG, "2026-12-02")
        self.assertEqual([p["url"][-1] for p in got], ["2"])

    def test_price_min(self):
        st = empty()
        s.merge(st, "A", {"1": (product("1", price=149.99), ["3+"]),
                          "2": (product("2", price=150), ["3+"])}, "2026-12-01")
        got = s.select(st, dict(CFG, price_min=150), "2026-12-01")
        self.assertEqual([p["url"][-1] for p in got], ["2"])

    def test_category_price_overrides(self):
        st = empty()
        both = {"1": (product("1", price=50), ["3+"]), "2": (product("2", price=2000), ["3+"])}
        s.merge(st, "A", both, "2026-12-01")
        s.merge(st, "B", both, "2026-12-01")
        cfg = dict(CFG, price_min=100, categories=[
            {"name": "A"}, {"name": "B", "price_min": 0, "price_max": None}])
        self.assertEqual([p["cats"] for p in s.select(st, cfg, "2026-12-01")], [["B"], ["B"]])

    def test_excluded_brand(self):
        st = empty()
        s.merge(st, "A", {"1": (product(brand={"name": "Geomag"}), ["3+"])}, "2026-12-01")
        self.assertEqual(len(s.select(st, CFG, "2026-12-01")), 1)
        self.assertEqual(s.select(st, dict(CFG, exclude_words=["geomag"]), "2026-12-01"), [])

    def test_category_exclude_words(self):
        st = empty()
        s.merge(st, "A", {"1": (dict(product(), name="Мягкий щенок"), ["3+"])}, "2026-12-01")
        cfg = dict(CFG, categories=[{"name": "A", "exclude_words": ["мягк"]}])
        self.assertEqual(s.select(st, cfg, "2026-12-01"), [])
        self.assertEqual(len(s.select(st, CFG, "2026-12-01")), 1)

    def toys_raw(self, number=7, name="Пазл 60 деталей CLEMENTONI", price="164", sku="8005125264438"):
        return {"id": number, "name": name, "permalink": "https://toystoys.md/ru/p-%d/" % number,
                "prices": {"price": price, "regular_price": price, "currency_minor_unit": 0},
                "images": [], "brands": [], "sku": sku}

    def test_toys_ages_from_name(self):
        for name, ages in (("Робот 8+ X", ["8+"]), ("Башня, 10m+ X", ["10m+"]),
                           ("Игра 3-5 лет", ["3-5 лет"]), ("Набор 2+1", []), ("Пазл 60", []),
                           ("Пазл 2 в 1 + мемо", []), ("Набор раскопок 4M", []),
                           ("Бинокль X4+коробка", []), ("Юбилей 40 лет", []),
                           ("Игрушка 6 мес+", ["6 мес+"]), ("Набор 0-12 мес", ["0-12 мес"]),
                           ("Игра от 8 лет", ["от 8 лет"]), ("Лепка (1+) X", ["1+"])):
            self.assertEqual(s.toys_product(self.toys_raw(name=name))[1], ages)
        for label in ("10m+", "6 мес+", "0-12 мес", "от 8 лет", "1+", "18+"):
            self.assertFalse(s.age_ok(label, 3, 5), label)

    def test_toys_crawl_pages(self):
        client = mock.Mock()
        client.get.side_effect = [json.dumps([self.toys_raw(i) for i in range(100)]),
                                  json.dumps([self.toys_raw(100, "Магнит &#8212; X")])]
        self.assertEqual(len(s.crawl_toys(client, {"ids": [1]})[0]), 101)
        client.get.side_effect = [json.dumps([self.toys_raw(1), self.toys_raw(2, "Магнит")])]
        self.assertEqual(list(s.crawl_toys(client, {"ids": [1], "name_has": "магн"})[0]), ["tt-2"])

    def test_same_toy_in_two_shops(self):
        st, day = empty(), "2026-12-01"
        main = product("1", price=159, brand={"name": "Clementoni"}, product_number="26443")
        s.merge(st, "A", {"1": (main, ["3+"])}, day)
        toy, ages = s.toys_product(self.toys_raw())
        s.merge(st, "Toys Toys: A", {toy["uid"]: (toy, ages)}, day)
        cfg = dict(CFG, categories=[{"name": "A"}, {"name": "A", "shop": "Toys Toys"}])
        got = {p["shop"]: p for p in s.select(st, cfg, day)}
        self.assertEqual((got["Jucarenia"]["other"], got["Toys Toys"]["other"]),
                         ([["Toys Toys", 164]], [["Jucarenia", 159]]))
        self.assertEqual((got["Toys Toys"]["ages"], got["Toys Toys"]["cats"]), (["3+"], ["Пазлы"]))

    def land_card(self, number, name="Игра", price="150.00", old="", brand="Noriel", sold=False):
        return """<div class="product-card"><div><a
            class="product-card__img-link" href="https://www.toyland.md/ru/item/i-%s" onclick="onProductClick('1',
              '%s', 'Игры', '%s', '150.00')"><img src="https://www.toyland.md/upfiles/gallery/m/a.jpg"></a>
            <button data-item-id="%s"></button><h3 class="product-card__title"><a><span>%s</span></a></h3></div>
            <span class="product-card__price-current">%s лей</span>%s%s</div>""" % (
            number, name, brand, number, name, price,
            '<span class="product-card__price-old">%s лей</span>' % old if old else "",
            '<div class="product-card-status">РАСПРОДАНО</div>' if sold
            else '<button class="add-to-basket"></button>')

    def test_land_page_age(self):
        for text, ages in (("для детей от 1 года до 3 лет", ["1-3 лет"]), ("возраст: 3 года+", ["3+"]),
                           ("от 3+ лет", ["3+"]), ("18 месяцев+", ["18 мес+"]), ("+3 года", ["3+"]),
                           ("от 6 месяцев до 3 лет", ["0.5-3 лет"]), ("от 8 лет", ["8+"]),
                           ("Кредит 77.83 мдл/месяц", []), ("20 лет гарантии", [])):
            self.assertEqual(s.page_age(text), ages, text)

    def test_land_crawl(self):
        first = (self.land_card(1, "Пазл &quot;А&quot;", "1,150.00", "1,300.00") + self.land_card(2)
                 + self.land_card(3, "Игра, 8+") + '<a href="/x?page=2">2</a>')
        last = self.land_card(4) + self.land_card(5, sold=True) + '<a href="/x?page=3">3</a>'
        sold = self.land_card(6, sold=True) + '<a href="/x?page=4">4</a>'
        item = "<h1>Игра</h1> для детей от 3 до 6 лет Похожие продукты от 9 лет"
        client = mock.Mock()
        client.get.side_effect = [first, last, sold, item]
        cfg = dict(CFG, price_max=600)
        found = s.crawl_toyland(client, {"paths": ["x"]}, cfg, {"tl-4": {"age_read": True}})[0]
        self.assertEqual({u: a for u, (_, a) in found.items()},
                         {"tl-1": [], "tl-2": ["3-6 лет"], "tl-3": ["8+"], "tl-4": []})
        one = found["tl-1"][0]
        self.assertEqual((one["name"], one["price"], one["old_price"], one["brand"]["name"]),
                         ('Пазл "А"', 1150, 1300, "Noriel"))
        client.get.side_effect = ["страница изменилась"]
        with self.assertRaises(RuntimeError):
            s.crawl_toyland(client, {"paths": ["x"]}, cfg, {})

    def test_land_age_is_remembered(self):
        st, (items, _) = empty(), s.land_cards(self.land_card(1))
        s.merge(st, "A", {"tl-1": (dict(items[0], age_read=True), ["3+"])}, "2026-12-01")
        s.merge(st, "A", {"tl-1": (items[0], [])}, "2026-12-02")
        kept = st["products"]["tl-1"]
        self.assertEqual((kept["ages"], kept["age_read"]), (["3+"], True))

    def test_same_toy_in_three_shops(self):
        item = lambda name, code="", brand="": {"name": name, "code": code, "brand": brand}
        same = s.same_toys({
            "1": item("Пазл", "26443", "Clementoni"),
            "tt-1": item("Пазл CLEMENTONI", "8005125264438"),
            "tl-1": item("26443 Puzzle", brand="Clementoni"),
            "2": item("Ферма", "s01003222", "Noriel"),
            "tl-2": item("S01003222 Puzzle", brand="NORIEL"),
            "tl-3": item("26443 Puzzle", brand="Другой")})
        self.assertEqual({u: sorted(v) for u, v in same.items()}, {
            "1": ["tl-1", "tt-1"], "tt-1": ["1", "tl-1"], "tl-1": ["1", "tt-1"],
            "2": ["tl-2"], "tl-2": ["2"]})

    def test_puzzle_word_moves_toy_to_puzzles(self):
        st, day = empty(), "2026-12-01"
        toys = {"1": "Пазл деревянный Ферма", "2": "Puzzle din lemn, 9 elem.", "3": "Сортер",
                "4": "ПАЗЛ, 500 элементов"}
        s.merge(st, "A", {u: (dict(product(u), name=n), ["3+"]) for u, n in toys.items()}, day)
        cfg = dict(CFG, categories=[{"name": "A"}, {"name": "Пазлы", "max_pieces": 120}])
        got = {p["url"][-1]: p["cats"] for p in s.select(st, cfg, day)}
        self.assertEqual(got, {"1": ["Пазлы"], "2": ["Пазлы"], "3": ["A"]})

    def test_failed_category_is_retried(self):
        cfg = dict(CFG, categories=[{"name": "A", "path": "a"}], base_url="u/", delay_seconds=0)
        calls = []

        def crawl(client, url, cfg, show):
            calls.append(url)
            if len(calls) == 1:
                raise RuntimeError("timeout")
            return {"1": (product("1"), ["3+"])}, 1, 0
        with tempfile.TemporaryDirectory() as tmp, \
                mock.patch.object(s, "crawl_category", crawl), \
                mock.patch.object(s, "ROOT", pathlib.Path(tmp)), \
                mock.patch.object(s, "STATE", pathlib.Path(tmp) / "data" / "state.json"), \
                mock.patch.object(s, "RETRY_PAUSE", 0), mock.patch.object(s.sys, "argv", ["x"]), \
                mock.patch.object(s, "build"):
            (pathlib.Path(tmp) / "config.json").write_text(json.dumps(cfg))
            self.assertEqual(s.main(), 0)
        self.assertEqual(calls, ["u/a", "u/a"])

    def test_too_many_puzzle_pieces(self):
        st = empty()
        big, ok = product("1"), product("2")
        big["name"], ok["name"] = "Пазл, 1000 элементов", "Пазл 2021, 104 элемента"
        s.merge(st, "A", {"1": (big, ["2-5"]), "2": (ok, ["2-5"])}, "2026-12-01")
        cfg = dict(CFG, categories=[{"name": "A", "max_pieces": 120}])
        self.assertEqual([p["url"][-1] for p in s.select(st, cfg, "2026-12-01")], ["2"])
        self.assertEqual(len(s.select(st, CFG, "2026-12-01")), 2)
        self.assertEqual(s.pieces('Пазлы "2x200"'), 200)
        self.assertEqual(s.pieces('Пазл 2×200'), 200)
        self.assertEqual(s.pieces('Puzzle "Scoica", 280 de piese.'), 280)
        self.assertEqual(s.pieces('Puzzle, 216 elem.'), 216)

    def test_no_age_shown_only_where_enabled(self):
        st = empty()
        s.merge(st, "A", {"1": (product("1"), ["3+"])}, "2026-12-01")
        s.merge(st, "A", {"1": (product("1"), ["3+"]), "2": (product("2"), [])}, "2026-12-02")
        self.assertEqual(len(s.select(st, CFG, "2026-12-02")), 1)
        cfg = dict(CFG, categories=[{"name": "A", "show_no_age": True}])
        got = {p["url"][-1]: p for p in s.select(st, cfg, "2026-12-02")}
        self.assertEqual((got["2"]["ages"], got["2"]["new"]), ([], False))
        s.merge(st, "A", {"3": (product("3"), [])}, "2026-12-03")
        self.assertTrue(s.select(st, cfg, "2026-12-03")[0]["new"])

    def test_crawl_finds_no_age(self):
        def page(total, *uids):
            return "%d товаров" % total + "".join(
                "<div class=\"listing__no-spinner-card\"> <product-card :product='%s'>"
                % json.dumps(product(u)) for u in uids)
        ages = (":title=\"'Возраст'\" :items='[{\"name\":\"3+\",\"value\":\"9\"},"
                "{\"name\":\"8+\",\"value\":\"7\"}]' :name=\"'p[1]'\"")
        client = mock.Mock()
        client.get.side_effect = [page(3, "1", "2", "3") + ages, page(1, "1"), page(1, "2")]
        found, total, hidden = s.crawl_category(client, "u", CFG, True)
        self.assertEqual({u: a for u, (_, a) in found.items()}, {"1": ["3+"], "3": []})
        self.assertEqual((total, hidden), (3, 0))

    def test_partial_listing_is_rejected(self):
        ages = (":title=\"'Возраст'\" :items='[{\"name\":\"3+\",\"value\":\"9\"}]'"
                " :name=\"'p[1]'\"")
        client = mock.Mock()
        client.get.side_effect = ["50 товаров " + ages, "20 товаров"]
        with self.assertRaises(RuntimeError):
            s.crawl_category(client, "u", CFG)


if __name__ == "__main__":
    unittest.main()
