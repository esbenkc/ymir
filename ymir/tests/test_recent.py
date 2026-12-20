import os
import tempfile
import unittest

from ymir import recent, store


class Recent(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.TemporaryDirectory()
        os.environ["YMIR_HOME"] = self.d.name
        self.c = store.connect()

    def tearDown(self):
        self.c.close()
        self.d.cleanup()
        os.environ.pop("YMIR_HOME", None)

    def post(self, text, parent=None):
        return store.post(self.c, text=text, author=store.USER, author_kind="human", parent_id=parent)["id"]

    def test_newest_first_one_per_thread(self):
        a, b = self.post("Plan the Austin pilot"), self.post("How is the spring promo doing")
        a2 = self.post("add two engineers", parent=a)
        recent.mark(self.c, a, now=1)
        recent.mark(self.c, b, now=2)
        v = recent.mark(self.c, a2, now=3)
        self.assertEqual([x["root"] for x in v], [a, b])
        self.assertEqual(v[0]["id"], a2)
        self.assertTrue(v[0]["name"])

    def test_same_thread_again_does_not_bump(self):
        a = self.post("Payout batch")
        recent.mark(self.c, a)
        r = store.rev(self.c)
        recent.mark(self.c, a)
        self.assertEqual(store.rev(self.c), r)

    def test_unknown_and_cap(self):
        with self.assertRaises(store.NotFound):
            recent.mark(self.c, 999)
        ids = [self.post(f"Cracked-screen job {i}") for i in range(7)]
        for i in ids:
            recent.mark(self.c, i)
        v = recent.view(self.c)
        self.assertEqual(len(v), recent.SHOWN)
        self.assertEqual(v[0]["root"], ids[-1])


if __name__ == "__main__":
    unittest.main()
