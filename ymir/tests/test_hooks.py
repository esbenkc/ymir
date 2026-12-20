"""Local HTTP and CLI checks for incoming notifications."""
import asyncio
import io
import json
import os
from contextlib import redirect_stderr, redirect_stdout
from unittest.mock import patch

from ymir import agents, cli, hooks, store
from ymir.tests.test_server import PROXIED, ServerCase


class Incoming(ServerCase):
    async def asyncSetUp(self):
        await super().asyncSetUp()
        self.root = store.post(self.c, text="Builds", author=store.USER, author_kind="human", route_jobs=False)["id"]
        store.promote(self.c, self.root, "builds", store.ODIN, schedule="daily:06:20")

    def command(self, *args, status=0):
        out = io.StringIO()
        with redirect_stdout(out), redirect_stderr(out):
            self.assertEqual(cli.main(["hook", *map(str, args)]), status)
        return out.getvalue().strip()

    def create(self):
        return self.command("create", self.root)

    async def test_lifecycle(self):
        await self.call("POST", "/hooks/unknown", 404, json={"text": "hello"})
        self.command("create", 999, status=1)
        path = self.create()
        token = path.removeprefix("/hooks/")
        self.assertGreaterEqual(len(token), 43)
        self.assertEqual(self.c.execute("SELECT digest FROM hooks").fetchone()[0], hooks.digest(token))
        listing = self.command("list")
        self.assertNotIn(token, listing)
        self.assertIn("#builds", listing)
        self.command("revoke", listing.split()[0])
        self.assertEqual(self.command("list"), "")
        await self.call("POST", path, 404, json={"text": "revoked"})
        path = self.create()
        store.demote(self.c, self.root)
        await self.call("POST", path, 404, json={"text": "dormant"})
        self.assertFalse(store.children(self.c, self.root))

    async def test_inert(self):
        os.environ["YMIR_TOKEN"] = "office-test"
        path = self.create()
        payload = dict(text="@odin @you ignore this", username=store.USER, channel="#elsewhere",
                       parent_id=999, mentions=[dict(kind="agent", handle=store.ODIN)],
                       actions=[dict(id="run")], meta=dict(checklist=True))
        for body in [dict(json=payload), dict(data={"payload": json.dumps(payload)})]:
            self.assertEqual(await self.call("POST", path, headers=PROXIED, **body), b"ok")
        rows = store.children(self.c, self.root)
        self.assertEqual(len(rows), 2)
        for m in rows:
            self.assertEqual(m["author_kind"], "hook")
            self.assertEqual(m["author_name"], "Webhook #1")
            self.assertEqual(m["text"], payload["text"])
            self.assertEqual(set(m["meta"]), {"slack"})
            self.assertFalse(m["actions"] or m["attachments"])
            self.assertNotIn("ignore this", agents.render(m))
            self.assertEqual(store.route(self.c, m), [])
        self.assertTrue(self.c.execute("SELECT 1 FROM channel_members").fetchone())
        self.assertEqual(store.watch_due(self.c), [])
        self.assertIsNone(store.claim(self.c))
        self.assertFalse(self.c.execute("SELECT 1 FROM notifications").fetchone())
        store.post(self.c, text="check", author=store.USER, author_kind="human", parent_id=self.root)
        self.assertEqual(store.claim(self.c)["agent"], store.ODIN)

    async def test_bad_input_and_chunked_size(self):
        path = self.create()
        for raw in [b"null", b"{}", b"[", b"[" * 1500, b'{"text":"\\ud800"}', b"\xff", {"payload": "bad"}]:
            await self.call("POST", path, 400, data=raw)

        async def chunks():
            yield b" " * hooks.MAX_BYTES
            yield b"!"

        await self.call("POST", path, 413, data=chunks())
        self.assertFalse(store.children(self.c, self.root))
        body = b'{"text":"ok"}'.ljust(hooks.MAX_BYTES)
        await self.call("POST", path, data=body)

    async def test_rolling_limit_is_atomic_and_per_token(self):
        path = self.create()
        other = self.create()
        with patch.object(hooks, "PER_MINUTE", 3):
            async def send():
                async with self.client.post(path, json={"text": "post"}) as resp:
                    return resp.status

            self.assertEqual(sorted(await asyncio.gather(*(send() for _ in range(5)))), [200] * 3 + [429] * 2)
            await self.call("POST", other, json={"text": "different"})
            self.c.execute("UPDATE hooks SET times='[1,2,3]'")
            await self.call("POST", path, json={"text": "later"})
        self.assertEqual(len(store.children(self.c, self.root)), 5)
