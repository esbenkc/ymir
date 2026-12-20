"""Test the host boundary with real messages and the HTTP router."""
from types import SimpleNamespace

from ymir import cards, store
from ymir.plugins import checklist
from ymir.tests.test_server import PROXIED, ServerCase


class Cards(ServerCase):
    async def asyncSetUp(self):
        await super().asyncSetUp()
        self.root = store.post(self.c, text="Plan", author=store.USER, author_kind="human", route_jobs=False)["id"]
        self.mid = checklist.start(self.c, self.root)["id"]
        self.path = f"/api/cards/checklist/{self.mid}"

    async def test_read_and_update(self):
        state = await self.call("GET", "/api/state")
        self.assertEqual(state["cards"], {"checklist": checklist.VIEW})
        self.assertEqual((await self.call("GET", self.path))["orders"], [])
        for text in ["Check links", "Check images"]:
            item = await self.call("POST", "/api/messages", json=dict(parent_id=self.mid, text=text))
        proof = await self.call("POST", "/api/messages", json=dict(parent_id=self.mid, text=f"done #{item['id']}"))
        rev = store.rev(self.c)
        card = await self.call("GET", self.path)
        self.assertEqual([o["st"] for o in card["orders"]], ["sent", "done"])
        self.assertEqual(card["orders"][1]["proof"]["id"], proof["id"])
        rows = await self.call("GET", self.path + "/messages?after=" + str(item["id"]))
        self.assertEqual([m["id"] for m in rows["messages"]], [proof["id"]])
        self.assertEqual(rev, store.rev(self.c))

    async def test_completion_past_first_page(self):
        with store.tx(self.c):
            ids = [store.post(self.c, parent_id=self.mid, author_kind="human", author=store.USER,
                              text=str(i), route_jobs=False)["id"] for i in range(200)]
            store.post(self.c, parent_id=self.mid, author_kind="human", author=store.USER,
                       text=f"done #{ids[0]}", route_jobs=False)
        card = await self.call("GET", self.path)
        self.assertEqual(len(card["orders"]), 200)
        self.assertEqual(card["orders"][0]["st"], "done")

    async def test_denied(self):
        await self.call("GET", self.path, 401, headers=PROXIED)
        await self.call("POST", self.path, 405)
        await self.call("GET", self.path + "/write", 404)
        await self.call("GET", f"/api/cards/unknown/{self.mid}", 404)
        await self.call("GET", f"/api/cards/checklist/{self.root}", 404)
        m = store.get(self.c, self.mid)
        for patch in [dict(author="other"), dict(author_kind="human"), dict(depth=0), dict(depth=2)]:
            self.assertIsNone(cards.binding(checklist, {**m, **patch}))
        for value in [self.mid, True, {}, [], "", str(self.root)]:
            store.edit(self.c, self.mid, meta={"list_id": value})
            await self.call("GET", self.path, 404)
        store.edit(self.c, self.mid, meta=m["meta"])
        store.delete(self.c, self.mid)
        await self.call("GET", self.path, 404)

    async def test_attachment_binding(self):
        plugin = SimpleNamespace(VIEW=dict(attachment="link", resource="url"), inline=str)
        item = dict(type="link", url="https://example.org", card_plugin="fake")
        m = dict(deleted=False, attachments=[item])
        cards.attach_views([None, m])
        self.assertNotIn("card_plugin", item)
        self.assertEqual(cards.binding(plugin, m, item), item["url"])
        self.assertIsNone(cards.binding(plugin, m, dict(type="link", url="elsewhere")))
        item["url"] = True
        self.assertIsNone(cards.binding(plugin, m, item))
