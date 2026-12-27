"""Tests for ymir.server: auth, posting, uploads/media, long-poll, threads, clicks, profiles.

Everything runs against temp dirs (YMIR_HOME, static) on an ephemeral port. Nothing is sent, no network.
"""
from __future__ import annotations

import asyncio
import json
import os
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

from aiohttp.test_utils import TestClient, TestServer

from ymir import server, store

TOKEN = "test-token"
PNG = b"\x89PNG\r\n\x1a\n" + b"\x00" * 56
PROXIED = {"X-Forwarded-For": "203.0.113.9"}   # what a request through a reverse proxy looks like


class ServerCase(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.t = Path(self.tmp.name)
        self.env = mock.patch.dict(os.environ, {
            "YMIR_HOME": str(self.t / "home"), "YMIR_STATIC": str(self.t / "static"),
            "YMIR_DRIVER": "mock", "YMIR_NO_WARM": "1"})
        self.env.start()
        for k in ("YMIR_TOKEN", "YMIR_USER", "YMIR_CEO_NAME", "YMIR_WHISPER_URL"):
            os.environ.pop(k, None)
        self.c = store.connect()
        self.client = TestClient(TestServer(server.make_app()))
        await self.client.start_server()

    async def asyncTearDown(self) -> None:
        await self.client.close()
        self.c.close()
        self.env.stop()
        self.tmp.cleanup()

    def auth(self, **extra: str) -> dict:
        return dict(extra)    # the test client connects over loopback: no token needed unless YMIR_TOKEN is set

    async def call(self, method: str, path, status: int = 200, headers=None, **kw):
        r = await self.client.request(method, path, headers=self.auth() if headers is None else headers, **kw)
        body = await r.read()
        self.assertEqual(r.status, status, body[:300])
        try:
            return json.loads(body)
        except ValueError:
            return body

    async def raw_get(self, target: str, headers: dict) -> tuple:
        """GET with the request target sent byte-for-byte (the client library would normalize ../ and %2e)."""
        reader, writer = await asyncio.open_connection(self.client.host, self.client.port)
        hdrs = "".join(f"{k}: {v}\r\n" for k, v in headers.items())
        writer.write(f"GET {target} HTTP/1.1\r\nHost: 127.0.0.1\r\n{hdrs}Connection: close\r\n\r\n".encode())
        data = await reader.read()
        writer.close()
        return int(data.split(b" ", 2)[1]), data

    def agent_post(self, text: str, author: str = "odin", parent_id=None, **kw) -> dict:
        return store.post(self.c, text=text, author=author, author_kind="agent", parent_id=parent_id,
                          route_jobs=False, **kw)

    def jobs(self, **where) -> list:
        q = "SELECT * FROM jobs" + (" WHERE " + " AND ".join(f"{k}=?" for k in where) if where else "")
        return [store.row(r) for r in self.c.execute(q, tuple(where.values()))]


class AuthTests(ServerCase):
    async def test_loopback_only_without_a_token(self):
        st = await self.call("GET", "/api/state")
        self.assertEqual((st["me"], st["user_name"], st["ceo"], st["ceo_name"]), ("you", "You", "odin", "Odin"))
        self.assertEqual([a["handle"] for a in st["agents"]], ["odin"])
        self.assertFalse(st["agents"][0]["working"])
        await self.call("GET", "/api/state", 401, headers=PROXIED)                  # proxied: not loopback
        await self.call("GET", "/media/0123456789abcdef.png", 401, headers=PROXIED)
        await self.call("GET", "/login?token=x", 403)                               # no token configured

    async def test_a_page_of_another_site_gets_nothing(self):
        port = self.client.port
        post = {"data": json.dumps({"text": "from a web page"}), "status": 401}
        # a cross-site form post (no preflight), a rebound DNS name, and both at once
        await self.call("POST", "/api/messages", headers={"Origin": "https://evil.example",
                                                         "Content-Type": "text/plain"}, **post)
        await self.call("POST", "/api/messages", headers={"Host": f"evil.example:{port}",
                                                         "Content-Type": "text/plain"}, **post)
        await self.call("GET", "/api/state", 401, headers={"Host": f"evil.example:{port}"})
        await self.call("GET", "/api/state", 401, headers={"Origin": "null"})
        self.assertEqual((await self.call("GET", "/api/children"))["messages"], [])
        # the app's own page, by each loopback name
        for host in (f"127.0.0.1:{port}", f"localhost:{port}", f"[::1]:{port}"):
            await self.call("GET", "/api/state", headers={"Host": host, "Origin": f"http://{host}"})
        m = await self.call("POST", "/api/messages", headers={"Origin": f"http://127.0.0.1:{port}"},
                            json={"text": "from the app"})
        self.assertEqual(m["text"], "from the app")

    async def test_names_in_state_follow_the_environment(self):
        with mock.patch.dict(os.environ, {"YMIR_USER": "Juno", "YMIR_CEO_NAME": "Raven"}):
            st = await self.call("GET", "/api/state")
        self.assertEqual((st["user_name"], st["ceo_name"]), ("Juno", "Raven"))

    async def test_token_by_bearer_or_login_cookie(self):
        with mock.patch.dict(os.environ, {"YMIR_TOKEN": TOKEN}):
            await self.call("GET", "/api/state", 401, headers={})                   # loopback alone is not enough
            await self.call("GET", "/api/state", 401, headers={"Authorization": "Bearer nope", **PROXIED})
            await self.call("GET", "/api/state", headers={"Authorization": f"Bearer {TOKEN}", **PROXIED})
            await self.call("GET", "/api/state", 401, headers={"Cookie": f"{server.COOKIE}={TOKEN}"})  # raw token
            await self.call("GET", "/login?token=wrong", 403)
            r = await self.client.get(f"/login?token={TOKEN}", allow_redirects=False, headers=PROXIED)
            self.assertEqual((r.status, r.headers["Location"]), (302, "./"))
            ck = r.cookies[server.COOKIE]
            self.assertEqual(ck.value, server.cookie_value(TOKEN))
            self.assertTrue(ck["httponly"])
            self.assertEqual(ck["samesite"], "Lax")
            await self.call("GET", "/api/state", headers={"Cookie": f"{server.COOKIE}={ck.value}", **PROXIED})

    async def test_funnel_gets_nothing(self):
        await self.call("GET", "/", 404, headers={"Tailscale-Funnel-Request": "1"})
        await self.call("GET", "/api/state", 404, headers={"Tailscale-Funnel-Request": "1"})

    async def test_page_always_loads(self):
        page = await self.call("GET", "/", headers=PROXIED)
        self.assertIn(b"static/index.html", page)                                  # the placeholder, in English


class StaticTests(ServerCase):
    async def test_static_files_and_traversal(self):
        st = self.t / "static"
        st.mkdir()
        (st / "index.html").write_text("<p>ui</p>")
        (st / "app.js").write_text("console.log(1)")
        (st / "sw.js").write_text("self")
        (st / ".hidden").write_text("x")
        (self.t / "secret.txt").write_text("SECRET")
        r = await self.client.get("/")
        self.assertEqual((await r.text(), r.headers["Cache-Control"]), ("<p>ui</p>", "no-cache"))
        r = await self.client.get("/static/app.js")
        self.assertEqual((r.status, r.headers["Cache-Control"]), (200, "no-cache"))
        r = await self.client.get("/static/sw.js")
        self.assertEqual(r.headers["Service-Worker-Allowed"], "../")
        for bad in ("/static/../secret.txt", "/static/%2e%2e/secret.txt",
                    "/static/..%2Fsecret.txt", "/static/.hidden", "/static/%2Ehidden"):
            status, data = await self.raw_get(bad, {})
            self.assertIn(status, (400, 404), bad)
            self.assertNotIn(b"SECRET", data)


class MessageTests(ServerCase):
    async def test_author_is_always_the_user(self):
        m = await self.call("POST", "/api/messages",
                            json={"text": "Morning", "author": "odin", "author_kind": "agent", "author_name": "Odin"})
        self.assertEqual((m["author"], m["author_kind"], m["author_name"], m["depth"]), ("you", "human", "You", 0))
        self.assertEqual([(j["agent"], j["kind"]) for j in self.jobs(msg_id=m["id"])], [("odin", "reply")])

    async def test_too_deep_and_missing_parent(self):
        root = await self.call("POST", "/api/messages", json={"text": "a"})
        d1 = await self.call("POST", "/api/messages", json={"text": "b", "parent_id": root["id"]})
        d2 = await self.call("POST", "/api/messages", json={"text": "c", "parent_id": str(d1["id"])})
        self.assertEqual((d1["depth"], d2["depth"]), (1, 2))
        n = self.c.execute("SELECT COUNT(*) FROM messages").fetchone()[0]
        err = await self.call("POST", "/api/messages", 400, json={"text": "d", "parent_id": d2["id"]})
        self.assertIn("error", err)
        await self.call("POST", "/api/messages", 404, json={"text": "d", "parent_id": 99999})
        self.assertEqual(self.c.execute("SELECT COUNT(*) FROM messages").fetchone()[0], n)

    async def test_post_validation_and_mentions(self):
        await self.call("POST", "/api/messages", 400, json={"text": "  "})
        await self.call("POST", "/api/messages", 400, data=b"not json")
        await self.call("POST", "/api/messages", 400,
                        json={"text": "x", "attachments": [{"type": "image", "url": "media/../ymir.db"}]})
        await self.call("POST", "/api/messages", 400,
                        json={"text": "x", "attachments": [{"type": "file", "url": "media/0123456789abcdef.pdf"}]})
        await self.call("POST", "/api/messages", 400,
                        json={"text": "x", "attachments": [{"type": "queue", "todo_id": "t1"}]})       # cut type
        store.create_agent(self.c, handle="pixel", name="Pixel", title="t", charter="", home_msg_id=None)
        m = await self.call("POST", "/api/messages", json={
            "text": "check builds?", "mentions": [{"kind": "agent", "handle": "Pixel"}, {"kind": "person", "name": "X"}],
            "attachments": [{"type": "link", "url": "https://example.com/signup-funnel"}]})
        self.assertEqual(m["meta"]["mentions"], [{"kind": "agent", "handle": "pixel"}])
        self.assertEqual([a["type"] for a in m["attachments"]], ["link"])
        self.assertEqual([j["agent"] for j in self.jobs(msg_id=m["id"])], ["pixel"])

    async def test_edit_and_delete_only_own(self):
        a = self.agent_post("payout batch sent")
        await self.call("PATCH", f"/api/messages/{a['id']}", 403, json={"text": "reroute it"})
        await self.call("DELETE", f"/api/messages/{a['id']}", 403)
        self.assertEqual(store.get(self.c, a["id"])["text"], "payout batch sent")
        own = await self.call("POST", "/api/messages", json={"text": "bokking"})
        e = await self.call("PATCH", f"/api/messages/{own['id']}", json={"text": "booking"})
        self.assertEqual(e["text"], "booking")
        self.assertIsNotNone(e["edited"])
        await self.call("DELETE", f"/api/messages/{own['id']}")
        self.assertEqual(store.get(self.c, own["id"])["deleted"], 1)
        await self.call("PATCH", f"/api/messages/{own['id']}", 409, json={"text": "again"})
        await self.call("PATCH", "/api/messages/424242", 404, json={"text": "x"})

    async def test_click(self):
        a = self.agent_post("Refund the tester?", actions=[{"label": "Refund", "payload": {"op": "x"}}, {"label": "Skip"}])
        p = await self.call("POST", f"/api/messages/{a['id']}/click", json={"action_id": "a0", "note": "full amount"})
        self.assertEqual((p["text"], p["author"], p["parent_id"]), ("▸ Refund\nfull amount", "you", a["id"]))
        self.assertEqual(store.get(self.c, a["id"])["meta"]["chosen"]["action_id"], "a0")
        self.assertEqual([(j["agent"], j["kind"]) for j in self.jobs(msg_id=p["id"])], [("odin", "action")])
        await self.call("POST", f"/api/messages/{a['id']}/click", 400, json={"action_id": "a1"})
        b = self.agent_post("Close the ticket?", actions=[{"label": "Close"}])
        await self.call("POST", f"/api/messages/{b['id']}/click", 404, json={"action_id": "zz"})
        await self.call("POST", "/api/messages/99999/click", 404, json={"action_id": "a0"})
        await self.call("POST", f"/api/messages/{b['id']}/click", 400, json={})

    async def test_react(self):
        a = self.agent_post("Review digest is up.")
        m = await self.call("POST", f"/api/messages/{a['id']}/react", json={"emoji": "👎"})
        self.assertIn("👎", m["meta"]["reactions"])
        m = await self.call("POST", f"/api/messages/{a['id']}/react", json={"emoji": "👎", "note": "needs counts"})
        self.assertEqual(m["meta"]["reactions"]["👎"]["note"], "needs counts")
        m = await self.call("POST", f"/api/messages/{a['id']}/react", json={"emoji": "👎"})
        self.assertEqual(m["meta"]["reactions"], {})
        self.assertEqual(self.jobs(msg_id=a["id"]), [])
        await self.call("POST", f"/api/messages/{a['id']}/react", 400, json={"emoji": "🔥"})
        await self.call("POST", "/api/messages/99999/react", 404, json={"emoji": "👍"})

    async def test_search(self):
        await self.call("POST", "/api/messages", json={"text": "cracked screen in Austin"})
        await self.call("POST", "/api/messages", json={"text": "battery drain"})
        r = await self.call("GET", "/api/search?q=screen")
        self.assertEqual([m["text"] for m in r["messages"]], ["cracked screen in Austin"])


class StopTests(ServerCase):
    async def test_stop_running_sandbox_command(self):
        m = self.agent_post("")
        await self.call("POST", f"/api/messages/{m['id']}/stop", 409, json={})
        store.edit(self.c, m["id"], status="working", meta={"live": {"steps": [{"label": "Rscript · 1/12 · 0:15"}], "stop": True}})
        self.assertFalse(store.flag_path(f"stop-{m['id']}").exists())
        await self.call("POST", f"/api/messages/{m['id']}/stop", json={})
        self.assertTrue(store.flag_path(f"stop-{m['id']}").exists())
        store.edit(self.c, m["id"], meta={"live": None})
        await self.call("POST", f"/api/messages/{m['id']}/stop", 409, json={})


class ThreadTests(ServerCase):
    async def test_children_repliers_path_and_paging(self):
        for h, n in (("forge", "Forge"), ("sol", "Sol"), ("echo", "Echo")):
            store.create_agent(self.c, handle=h, name=n, title="t", charter="", home_msg_id=None)
        root = store.post(self.c, text="Austin pilot", author="you", author_kind="human", route_jobs=False)
        kids = []
        for who in ("odin", "forge", "you", "sol", "echo", "odin"):
            kind = "human" if who == "you" else "agent"
            kids.append(store.post(self.c, text=who, author=who, author_kind=kind, parent_id=root["id"],
                                   route_jobs=False))
        sub = store.post(self.c, text="engineer list", author="forge", author_kind="agent", parent_id=kids[0]["id"],
                         route_jobs=False)

        g = await self.call("GET", "/api/children?parent=general")
        self.assertIsNone(g["node"])
        top = g["messages"][-1]
        self.assertEqual((top["id"], top["reply_count"]), (root["id"], 6))
        self.assertEqual(top["repliers"], ["Odin", "Echo", "Sol", "You"])  # distinct, newest first, max 4

        t = await self.call("GET", f"/api/children?parent={root['id']}")
        self.assertEqual((t["node"]["id"], t["path"]), (root["id"], []))
        self.assertEqual([m["id"] for m in t["messages"]], [k["id"] for k in kids])
        self.assertEqual(t["messages"][0]["repliers"], ["Forge"])

        s = await self.call("GET", f"/api/children?parent={kids[0]['id']}")
        self.assertEqual([p["id"] for p in s["path"]], [root["id"]])
        self.assertEqual([m["id"] for m in s["messages"]], [sub["id"]])
        self.assertEqual(s["node"]["repliers"], ["Forge"])

        last2 = await self.call("GET", f"/api/children?parent={root['id']}&limit=2")
        self.assertEqual([m["id"] for m in last2["messages"]], [k["id"] for k in kids[-2:]])
        older = await self.call("GET", f"/api/children?parent={root['id']}&before={kids[2]['id']}")
        self.assertEqual([m["id"] for m in older["messages"]], [k["id"] for k in kids[:2]])
        await self.call("GET", "/api/children?parent=abc", 400)
        await self.call("GET", "/api/children?parent=99999", 404)

    async def test_read_marks_unread(self):
        self.agent_post("promo code live")
        st = await self.call("GET", "/api/state")
        self.assertEqual(st["unread"]["general"], 1)
        r = await self.call("POST", "/api/read", json={"node": "general"})
        self.assertEqual(r["unread"]["general"], 0)
        await self.call("POST", "/api/read", 400, json={"node": "m:x"})

    async def test_agents_and_channels(self):
        await self.call("POST", "/api/agents/odin/retire", 400)
        await self.call("POST", "/api/agents/ghost/retire", 404)
        await self.call("POST", "/api/agents/ghost/keep_alive", 404)
        root = store.post(self.c, text="Spring promo", author="you", author_kind="human", route_jobs=False)
        store.create_agent(self.c, handle="hugo", name="Hugo", title="promo", charter="", home_msg_id=root["id"],
                           schedule="daily:10:00")
        store.promote(self.c, root["id"], "carrier", "hugo", schedule="daily:09:45")
        st = await self.call("GET", "/api/state")
        self.assertEqual([ch["name"] for ch in st["channels"]], ["carrier"])
        r = await self.call("POST", f"/api/channels/{root['id']}/demote")
        self.assertEqual(r["channel"]["status"], "dormant")
        self.assertEqual((await self.call("GET", "/api/state"))["channels"], [])
        await self.call("POST", "/api/channels/99999/demote", 404)
        ka = await self.call("POST", "/api/agents/hugo/keep_alive")
        self.assertEqual(ka["agent"]["status"], "active")
        await self.call("POST", "/api/agents/Hugo/retire")
        self.assertEqual([a["handle"] for a in (await self.call("GET", "/api/state"))["agents"]], ["odin"])

    async def test_working_flag(self):
        store.enqueue(self.c, "odin", None, "scheduled")
        store.claim(self.c)
        st = await self.call("GET", "/api/state")
        self.assertTrue(st["agents"][0]["working"])


class WaitTests(ServerCase):
    async def test_returns_early_on_change(self):
        rev0 = (await self.call("GET", "/api/state"))["rev"]
        t0 = time.monotonic()
        task = asyncio.ensure_future(self.call("GET", f"/api/wait?rev={rev0}"))
        await asyncio.sleep(0.5)
        self.assertFalse(task.done())
        m = await asyncio.to_thread(lambda: self.agent_post("noted"))
        r = await asyncio.wait_for(task, 5)
        self.assertLess(time.monotonic() - t0, 3)
        self.assertGreater(r["rev"], rev0)
        self.assertEqual([x["id"] for x in r["messages"]], [m["id"]])
        self.assertIn("repliers", r["messages"][0])
        self.assertEqual(r["unread"]["general"], 1)

    async def test_timeout_reset_and_bad_rev(self):
        rev0 = (await self.call("GET", "/api/state"))["rev"]
        with mock.patch.object(server, "WAIT_S", 0.3):
            t0 = time.monotonic()
            r = await self.call("GET", f"/api/wait?rev={rev0}")
            self.assertLess(time.monotonic() - t0, 2)
        self.assertEqual((r["rev"], r["messages"]), (rev0, []))
        r = await self.call("GET", f"/api/wait?rev={rev0 + 1000}")
        self.assertTrue(r["reset"])
        await self.call("GET", "/api/wait", 400)
        await self.call("GET", "/api/wait?rev=x", 400)

    async def test_changes_page_does_not_skip(self):
        for i in range(5):
            self.agent_post(f"m{i}")
        with mock.patch.object(server, "CHANGES_LIMIT", 3):
            r = await self.call("GET", "/api/wait?rev=0")
            self.assertTrue(r["more"])
            seen = [m["text"] for m in r["messages"]]
            r2 = await self.call("GET", f"/api/wait?rev={r['rev']}")
            seen += [m["text"] for m in r2["messages"]]
        self.assertEqual(sorted(set(seen)), [f"m{i}" for i in range(5)])


class UploadTests(ServerCase):
    async def upload(self, data: bytes, name: str, status: int = 200):
        return await self.call("POST", "/api/upload", status, data=data, headers=self.auth(**{"X-Filename": name}))

    async def test_sniffed_types_and_media_headers(self):
        img = await self.upload(PNG, "screen.txt")
        self.assertEqual((img["type"], img["mime"], img["size"], img["name"]), ("image", "image/png", len(PNG), "screen.txt"))
        self.assertTrue(img["url"].startswith("media/") and img["url"].endswith(".png"))     # relative: works under a prefix
        self.assertEqual((await self.upload(PNG, "copy.png"))["url"], img["url"])  # content-addressed
        fake = await self.upload(b"<html><script>alert(1)</script></html>", "x.png")
        self.assertEqual(fake["type"], "file")
        name = await self.upload(b"echo ok", "%2E%2E%2F%2E%2E%2Frun%20me.sh")
        self.assertEqual((name["type"], name["name"]), ("file", "run me.sh"))
        self.assertTrue(name["url"].endswith(".sh"))
        media = store.media_dir()
        self.assertEqual(sorted(p.suffix for p in media.iterdir()), [".png", ".png", ".sh"])
        self.assertFalse((self.t / "run me.sh").exists())

        r = await self.client.get("/" + img["url"], headers=self.auth())
        self.assertEqual((r.status, r.headers["Content-Type"], r.headers["Content-Disposition"]),
                         (200, "image/png", "inline"))
        self.assertEqual(await r.read(), PNG)
        r = await self.client.get("/" + fake["url"] + "?n=x.png", headers=self.auth())
        self.assertEqual(r.headers["Content-Type"], "application/octet-stream")
        self.assertTrue(r.headers["Content-Disposition"].startswith("attachment;"))
        self.assertEqual(r.headers["X-Content-Type-Options"], "nosniff")
        self.assertIn("sandbox", r.headers["Content-Security-Policy"])
        await self.call("GET", "/" + img["url"], 401, headers=PROXIED)
        m = await self.call("POST", "/api/messages", json={"text": "", "attachments": [img]})
        self.assertEqual(m["attachments"][0]["url"], img["url"])

    async def test_view_inline_pdf_and_html_stays_download(self):
        pdf = await self.upload(b"%PDF-1.4 x", "invoice.pdf")
        r = await self.client.get("/" + pdf["url"] + "?v=1", headers=self.auth())
        self.assertEqual((r.status, r.headers["Content-Type"], r.headers["Content-Disposition"]),
                         (200, "application/pdf", "inline"))
        r = await self.client.get("/" + pdf["url"], headers=self.auth())
        self.assertTrue(r.headers["Content-Disposition"].startswith("attachment;"))
        html = await self.upload(b"<html><script>alert(1)</script></html>", "x.html")
        r = await self.client.get("/" + html["url"] + "?v=1", headers=self.auth())
        self.assertEqual(r.headers["Content-Type"], "application/octet-stream")
        self.assertIn("sandbox", r.headers["Content-Security-Policy"])
        msg = await self.call("POST", "/api/messages", 200, headers=self.auth(),
                              json={"text": "x", "attachments": [{"type": "embed", "url": "https://example.com/a/x/"}]})
        self.assertEqual(msg["attachments"][0]["type"], "embed")

    async def test_size_cap_and_empty(self):
        with mock.patch.object(server, "MAX_UPLOAD", 1000):
            await self.upload(b"a" * 1000, "ok.txt", 200)
            err = await self.upload(b"a" * 1001, "big.txt", 413)
            self.assertIn("25 MB", err["error"])
        await self.upload(b"", "empty.txt", 400)

    async def test_media_traversal_blocked(self):
        store.connect().close()
        self.assertTrue(store.db_path().is_file())
        for bad in ("/media/../ymir.db", "/media/..%2Fymir.db", "/media/%2e%2e%2Fymir.db",
                    "/media/ymir.db", "/media/0123456789ABCDEF.png", "/media/0123456789abcdef.png"):
            status, data = await self.raw_get(bad, self.auth())
            self.assertIn(status, (400, 404), bad)
            self.assertNotIn(b"SQLite format", data)

    def test_sniff_image(self):
        s = server.sniff_image
        self.assertEqual(s(PNG), ("png", "image/png"))
        self.assertEqual(s(b"\xff\xd8\xff\xe0" + b"\0" * 20), ("jpg", "image/jpeg"))
        self.assertEqual(s(b"GIF87a" + b"\0" * 10)[0], "gif")
        self.assertEqual(s(b"GIF89a" + b"\0" * 10)[0], "gif")
        self.assertEqual(s(b"RIFF\0\0\0\0WEBPVP8 ")[0], "webp")
        self.assertIsNone(s(b"RIFF\0\0\0\0WAVEfmt "))
        self.assertEqual(s(b"\0\0\0\x18ftypheic\0\0\0\0mif1heic")[0], "heic")
        self.assertEqual(s(b"\0\0\0\x18ftypmif1\0\0\0\0mif1heic")[0], "heic")
        self.assertIsNone(s(b"\0\0\0\x18ftypmif1\0\0\0\0mif1avif"))
        self.assertIsNone(s(b"\0\0\0\x18ftypisom\0\0\0\0isomiso2"))
        self.assertIsNone(s(b"%PDF-1.7"))

    def test_no_thumbnail_without_sips(self):
        src = store.media_dir() / "0123456789abcdef.png"
        src.write_bytes(PNG * 1000)
        with mock.patch.object(server.shutil, "which", return_value=None):
            self.assertFalse(server._make_thumb(src, self.t / "out.jpg", 256))


class VoiceTests(ServerCase):
    async def test_voice_is_off_without_a_whisper_url(self):
        self.assertEqual(await self.call("GET", "/api/voice"), {"enabled": False})
        r = await self.call("POST", "/api/voice", 404, data=b"x" * 2000)
        self.assertFalse(r["enabled"])
        await self.call("POST", "/api/voice/clean", 404, json={"text": "uh screens"})
        with mock.patch.dict(os.environ, {"YMIR_WHISPER_URL": "http://127.0.0.1:9/inference"}):
            self.assertEqual(await self.call("GET", "/api/voice"), {"enabled": True})
            await self.call("POST", "/api/voice", 400, data=b"x" * 10)            # too short to be a recording


class AvatarTests(ServerCase):
    PNG = b"\x89PNG\r\n\x1a\n" + b"\x00" * 64

    async def test_avatar_roundtrip(self):
        st = await self.call("GET", "/api/state")
        self.assertEqual(st["me_avatar"], 0)
        self.assertTrue(all(a["avatar"] == 0 for a in st["agents"]))
        await self.call("GET", "/avatar/odin", 404)
        store.set_avatar("odin", self.PNG)
        r = await self.client.get("/avatar/odin?v=1", headers=self.auth())
        self.assertEqual(r.status, 200)
        self.assertEqual(r.headers["Content-Type"], "image/png")
        self.assertEqual(await r.read(), self.PNG)
        st = await self.call("GET", "/api/state")
        self.assertTrue([a for a in st["agents"] if a["handle"] == "odin"][0]["avatar"] > 0)

    async def test_the_user_sets_their_own(self):
        r = await self.client.post("/api/avatar", data=self.PNG, headers=self.auth())
        self.assertEqual(r.status, 200)
        self.assertTrue((await r.json())["me_avatar"] > 0)
        self.assertEqual((await self.client.get("/avatar/you", headers=self.auth())).status, 200)

    async def test_refuses_svg_big_and_paths(self):
        self.assertEqual((await self.client.post("/api/avatar", data=b"<svg onload=alert(1)>", headers=self.auth())).status, 400)
        self.assertEqual((await self.client.post("/api/avatar", data=self.PNG + b"0" * (2 * 1024 * 1024), headers=self.auth())).status, 413)
        self.assertEqual((await self.client.get("/avatar/..%2Fymir.db", headers=self.auth())).status, 404)
        with self.assertRaises(ValueError):
            store.set_avatar("../x", b"")


class ProfileTests(ServerCase):
    async def test_agent_profile_card(self) -> None:
        store.create_agent(self.c, handle="wren", name="Wren", title="newsletter", home_msg_id=None, charter="## Goal\nIssue ships Fridays.\n\n## Recurring\n- Draft issue\n- Open-rate check\n")
        root = store.post(self.c, text="When does the newsletter go out?", author="you", author_kind="human")
        rep = store.post(self.c, text="**3 drafts** ready to send.", author="wren", author_kind="agent", parent_id=root["id"], author_name="Wren")
        store.react(self.c, rep["id"], "👍")
        (store.avatar_dir() / "wren.txt").write_text("A feather that writes.")
        r = await self.client.get("/api/agents/wren/profile", headers=self.auth())
        self.assertEqual(r.status, 200)
        d = await r.json()
        self.assertEqual(d["agent"]["title"], "newsletter")
        self.assertEqual(d["why"], "A feather that writes.")
        self.assertEqual(d["recurring"], ["Draft issue", "Open-rate check"])
        self.assertEqual(d["week"]["messages"], 1)
        self.assertEqual(d["reactions"], {"👍": 1})
        self.assertEqual(d["recent"][0]["id"], root["id"])           # the thread to open is the user's post
        self.assertEqual(d["recent"][0]["text"], "3 drafts ready to send.")
        self.assertEqual(d["access"]["level"], "read")
        self.assertNotIn("charter", d["agent"])
        self.assertEqual(d["access"]["tool_list"], [])
        self.assertEqual(d["tooluse"]["calls"], 0)                    # no traces yet

    async def test_profile_tool_use_from_traces(self) -> None:
        import gzip

        from ymir import tooluse
        store.create_agent(self.c, handle="atlas", name="Atlas", title="search", home_msg_id=None, charter="## Goal\nx\n")
        d = tooluse.home() / "traces" / "2026-12"
        d.mkdir(parents=True, exist_ok=True)
        def use(name, inp):
            return {"type": "assistant", "message": {"content": [{"type": "tool_use", "name": name, "input": inp}]}}
        lines = [{"type": "ymir_trace", "ts": time.time(), "meta": {"agent": "atlas", "kind": "reply"}},
                 use("Read", {"file_path": "/x"}), use("mcp__notes__search", {"query": "battery"}),
                 use("Bash", {"command": "ls /tmp"}),
                 {"type": "user", "message": {"content": [{"type": "tool_result", "is_error": True, "content": "Exit code 1"}]}},
                 {"type": "result", "usage": {"output_tokens": 500}, "total_cost_usd": 0.5, "duration_ms": 2000, "permission_denials": [{"tool_name": "Write"}]},
                 {"type": "ymir_trace_end", "ts": time.time(), "rc": 0}]
        with gzip.open(d / "2026-12-09-141500-atlas-1.jsonl.gz", "wt") as f:
            f.write("\n".join(json.dumps(x) for x in lines))
        with gzip.open(d / "2026-12-09-141501-pixel-2.jsonl.gz", "wt") as f:
            f.write("\n".join(json.dumps(x) for x in [{"type": "ymir_trace", "ts": time.time(), "meta": {"agent": "pixel"}}, use("Read", {})]))
        t = (await (await self.client.get("/api/agents/atlas/profile", headers=self.auth())).json())["tooluse"]
        self.assertEqual((t["turns"], t["calls"], t["errors"], t["denied"], t["out"]), (1, 3, 1, 1, 500))
        self.assertEqual({x["name"]: x["n"] for x in t["tools"]}, {"Read file": 1, "notes (MCP)": 1, "Shell": 1})
        self.assertNotIn("ls /tmp", (tooluse.home() / "traces" / "tooluse.json").read_text())   # counts only, no commands

    async def test_channel_info_has_takeaway_and_tool_use(self) -> None:
        store.create_agent(self.c, handle="ledger", name="Ledger", title="payouts", home_msg_id=None, charter="## Recurring\n- Batch check\n")
        root = store.post(self.c, text="Payouts", author="you", author_kind="human")
        store.promote(self.c, root["id"], "payouts", "ledger", schedule="daily:06:45")
        od = store.agent_dir(store.ODIN)
        (od / "overview.md").write_text("## 2026-12-12 17:20 sweep\n- #payouts (Ledger): stale.\n\n## 2026-12-13 07:05 sweep\n"
                                        "- #payouts (Ledger) 06:45, #support: Batch 9 clears today. Ledger owns it.\n- #payoutsbot: other.\n")
        r = await self.client.get(f"/api/channels/{root['id']}/info", headers=self.auth())
        self.assertEqual(r.status, 200)
        d = await r.json()
        self.assertEqual(d["takeaway"], {"text": "Batch 9 clears today. Ledger owns it.", "at": "2026-12-13 07:05"})
        self.assertEqual(d["tooluse"]["calls"], 0)
        self.assertEqual(d["recurring"]["items"], ["Batch check"])

    async def test_own_profile_and_unknown(self) -> None:
        store.post(self.c, text="Morning all", author="you", author_kind="human")
        d = await (await self.client.get("/api/agents/you/profile", headers=self.auth())).json()
        self.assertTrue(d["me"])
        self.assertEqual((d["name"], d["week"]["threads"]), ("You", 1))
        self.assertEqual((await self.client.get("/api/agents/nobody/profile", headers=self.auth())).status, 404)
        self.assertEqual((await self.client.get("/api/agents/sol/profile", headers=PROXIED)).status, 401)


class RemovedRoutes(ServerCase):
    async def test_cut_endpoints_are_gone(self):
        for path in ("/api/people?q=x", "/api/portal", "/api/rootpage/abcdefgh", "/queue/"):
            await self.call("GET", path, 404)


class PreviewFullTest(unittest.TestCase):
    """A short reply shows in full under the post; a long one stays one clipped line."""

    def _row(self, text):
        return {"author_name": "Odin", "text": text, "status": "done", "meta": "{}"}

    def test_short_reply_in_full(self):
        p = server.preview_of(self._row("**Done.** Forge has the job.\n\nPickup at noon."))
        self.assertTrue(p["full"])
        self.assertEqual(p["text"], "Done. Forge has the job.\nPickup at noon.")

    def test_long_reply_clipped(self):
        p = server.preview_of(self._row("word " * 120))
        self.assertFalse(p["full"])
        self.assertEqual(len(p["text"]), server.PREVIEW_CHARS)

    def test_secret_box_never_previews(self):
        p = server.preview_of(self._row('Key:\n```secret\n{"name": "a"}\n```'))
        self.assertEqual(p["text"], "Key:\n(key box)")

    def test_charts_and_widgets_preview_as_a_word_not_their_source(self):
        p = server.preview_of(self._row('Bookings:\n```chart\n{"type": "line", "x": [1]}\n```\n```widget\n<style>a{}</style>\n```'))
        self.assertEqual(p["text"], "Bookings:\n(chart)\n(widget)")

    def test_channel_names_and_snake_case_survive(self):
        p = server.preview_of(self._row("Set **YMIR_DRIVER** in #purple, _not_ here"))
        self.assertEqual(p["text"], "Set YMIR_DRIVER in #purple, not here")


if __name__ == "__main__":
    unittest.main()
