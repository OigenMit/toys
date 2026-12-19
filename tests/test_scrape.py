import json
import pathlib
import sys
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

    def test_too_many_puzzle_pieces(self):
        st = empty()
        big, ok = product("1"), product("2")
        big["name"], ok["name"] = "Пазл, 1000 элементов", "Пазл 2021, 104 элемента"
        s.merge(st, "A", {"1": (big, ["2-5"]), "2": (ok, ["2-5"])}, "2026-12-01")
        cfg = dict(CFG, categories=[{"name": "A", "max_pieces": 120}])
        self.assertEqual([p["url"][-1] for p in s.select(st, cfg, "2026-12-01")], ["2"])
        self.assertEqual(len(s.select(st, CFG, "2026-12-01")), 2)
        self.assertEqual(s.pieces('Пазлы "2x200"'), 200)

    def test_partial_listing_is_rejected(self):
        ages = (":title=\"'Возраст'\" :items='[{\"name\":\"3+\",\"value\":\"9\"}]'"
                " :name=\"'p[1]'\"")
        client = mock.Mock()
        client.get.side_effect = ["50 товаров " + ages, "20 товаров"]
        with self.assertRaises(RuntimeError):
            s.crawl_category(client, "u", CFG)


if __name__ == "__main__":
    unittest.main()
