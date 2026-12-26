"""Tests for ymir.plugins.share: the share of a thread's and a channel's text that people wrote, and when a person
last wrote. The test names carry the row ids of the break list (4-A1 = test_4_A1_...).

Run: python -m unittest ymir.tests.test_share
Only the share plugin is on, plus a probe plugin made in the test that plays the swarm rooms (a linked source).
Every name is made up: a small game studio (Zoe and Juno; the agents Odin, Sol and Raven).
"""
from __future__ import annotations

import importlib
import json
import os
import re
import sys
import tempfile
import time
import types
import unittest
from pathlib import Path
from unittest import mock

import aiohttp
from aiohttp.test_utils import TestClient, TestServer

from ymir import plugins, server, store
from ymir.plugins import share

ROOMS = "ymirtest.rooms"             # a dot: a name with no dot would mean ymir.plugins.<name>
UI_DIR = Path(share.__file__).parent / "share_ui"


def make_rooms() -> types.ModuleType:
    """The probe: a plugin that answers the two source hooks from a dict {thread id: answer}. An answer that is an
    exception is raised (a room store that fails while it is read)."""
    m = types.ModuleType(ROOMS)
    m.rooms = {}
    m.names = {}
    m.asked = []

    def share_source_names(c, node):
        return m.names.get(node["thread"])

    def share_sources(c, node):
        m.asked.append(node["thread"])
        a = m.rooms.get(node["thread"])
        if isinstance(a, Exception):
            raise a
        return a

    m.share_source_names = share_source_names
    m.share_sources = share_sources
    sys.modules.setdefault("ymirtest", types.ModuleType("ymirtest"))
    sys.modules[ROOMS] = m
    return m


class Office:
    """The made-up studio: helpers that post as a person, an agent, a webhook and the system."""

    c: object

    def you(self, text: str, parent=None, via="app") -> dict:
        meta = {"via": via} if via else None
        return store.post(self.c, text=text, author=store.USER, author_kind="human", parent_id=parent, meta=meta,
                          route_jobs=False)

    def mark_since(self, when: float = None) -> None:
        """The host's row: from this time on every human message is marked. Default: now, so what is in the office
        already is older."""
        self.c.execute("INSERT INTO meta(k,v) VALUES('via_since',?) ON CONFLICT(k) DO UPDATE SET v=excluded.v",
                       (str(time.time() if when is None else when),))
        self.c.commit()

    def agent(self, text: str, parent=None, handle="sol") -> dict:
        return store.post(self.c, text=text, author=handle, author_kind="agent", parent_id=parent, route_jobs=False)

    def h1_thread(self) -> dict:
        """Row 4-H1: three human messages of 350 characters and one agent message of 3,150."""
        top = self.you("z" * 350)
        self.you("j" * 350, top["id"])
        self.agent("s" * 3150, top["id"])
        self.you("z" * 350, top["id"])
        return top


class ShareCase(Office, unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.env = mock.patch.dict(os.environ, {"YMIR_HOME": str(Path(self.tmp.name) / "home"), "YMIR_DRIVER": "mock",
                                                "YMIR_PLUGINS": f"share,{ROOMS}"})
        self.env.start()
        for k in ("YMIR_USER", "YMIR_CEO_NAME", "YMIR_BRIDGES"):
            os.environ.pop(k, None)
        plugins.reset()
        self.rooms = make_rooms()
        self.c = store.connect()

    def tearDown(self) -> None:
        self.c.close()
        sys.modules.pop(ROOMS, None)
        plugins.reset()
        self.env.stop()
        self.tmp.cleanup()

    def one(self, mid: int) -> dict:
        return share.r_thread(self.c, {"id": str(mid)})

    def listed(self, parent: str = "general", **args) -> dict:
        r = share.r_threads(self.c, {"parent": parent, **args})
        r["by"] = {t["id"]: t for t in r["threads"]}
        return r

    def channel(self, name: str = "playtest") -> dict:
        top = self.you("Play-test notes go here.")
        store.create_agent(self.c, handle="raven", name="Raven", title="play-tests", charter="## Goal\nRuns them.",
                           home_msg_id=top["id"], schedule="daily:06:20")
        store.promote(self.c, top["id"], name, "raven")
        return top

    # ------------------------------------------------------------ honest controls

    def test_4_H1_three_human_and_one_agent_message_are_25_percent(self):
        top = self.h1_thread()
        s = self.one(top["id"])
        self.assertEqual((s["state"], s["percent"]), ("OK", 25))
        self.assertEqual(s["chars"], {"human": 1050, "unverified": 0, "agent": 3150, "other": 0})
        self.assertEqual(s["tokens"], {"human": 300.0, "unverified": 0.0, "agent": 900.0, "other": 0.0})
        self.assertEqual(s["total_tokens"], 1200.0)
        self.assertEqual(s["messages"]["human"], 3)
        self.assertEqual(self.listed()["by"][top["id"]], s)          # the list and the single thread agree

    def test_4_H1_one_rule_for_both_sides(self):
        top = self.you("a" * 700)
        self.agent("b" * 700, top["id"])
        s = self.one(top["id"])
        self.assertEqual(s["tokens"]["human"], s["tokens"]["agent"])
        self.assertEqual(s["tokens"]["human"], 200.0)
        self.assertEqual(s["percent"], 50)

    def test_4_H1_old_message_with_no_via_and_bridge_are_human(self):
        top = self.you("o" * 100, via=None)
        self.mark_since()                                             # the host begins to mark: what is there is older
        self.you("b" * 100, top["id"], via="bridge")
        self.agent("s" * 200, top["id"])
        s = self.one(top["id"])
        self.assertEqual((s["chars"]["human"], s["percent"]), (200, 50))
        self.assertEqual(s["unmarked_chars"], 100)

    def test_4_H2_channel_is_the_sum_of_its_threads_and_linked_rooms(self):
        ch = self.channel()
        t1 = self.you("x" * 70, ch["id"])
        self.agent("r" * 630, t1["id"], handle="raven")
        t2 = self.agent("r" * 350, ch["id"], handle="raven")
        self.you("y" * 35, t2["id"])
        self.you("w" * 35, t2["id"], via="api")
        self.rooms.rooms[t2["id"]] = {"name": "room-balance", "ok": True, "rows": [
            {"kind": "agent", "chars": 1400, "ts": 10.0}, {"kind": "human", "chars": 70, "ts": 20.0}]}
        other = self.h1_thread()                                      # a #general thread: not part of the channel

        r = self.listed(f"m:{ch['id']}")
        self.assertEqual(sorted(r["by"]), [t1["id"], t2["id"]])
        parts = [r["head"], *r["threads"]]
        for b in share.BUCKETS:
            self.assertEqual(r["total"]["chars"][b], sum(p["chars"][b] for p in parts), b)
            self.assertEqual(r["total"]["messages"][b], sum(p["messages"][b] for p in parts), b)
            self.assertAlmostEqual(r["total"]["tokens"][b], sum(p["tokens"][b] for p in parts), delta=0.2)
        self.assertEqual(r["by"][t2["id"]]["chars"], {"human": 105, "unverified": 35, "agent": 1750, "other": 0})
        self.assertEqual(r["total"]["chars"], {"human": 24 + 70 + 105, "unverified": 35, "agent": 630 + 1750, "other": 0})

        boards = share.r_channels(self.c, {})
        mine = {x["id"]: x for x in boards["channels"]}[ch["id"]]
        self.assertEqual(mine["name"], "playtest")
        self.assertEqual({k: mine[k] for k in r["total"]}, r["total"])
        self.assertEqual(mine["sources"]["counted"], ["room-balance"])
        self.assertEqual(self.one(ch["id"])["chars"], r["total"]["chars"])
        self.assertEqual(self.listed()["by"][ch["id"]]["chars"], r["total"]["chars"])

        gen = self.listed()
        self.assertEqual(boards["general"], gen["total"])             # #general: the threads that are no channel
        self.assertEqual(boards["general"]["chars"], self.one(other["id"])["chars"])
        self.assertEqual(boards["general"]["percent"], 25)

    def test_4_H3_a_human_in_the_linked_room_moves_the_last_human_time(self):
        top = self.you("Balance the last level.")
        self.agent("s" * 300, top["id"])
        self.assertEqual(self.one(top["id"])["last_human"], top["created"])
        later = top["created"] + 3600
        self.rooms.rooms[top["id"]] = {"name": "room-balance", "ok": True, "rows": [
            {"kind": "agent", "chars": 500, "ts": later + 60}, {"kind": "human", "chars": 40, "ts": later}]}
        s = self.one(top["id"])
        self.assertEqual(s["last_human"], later)                      # the human row, not the newer agent row
        self.assertEqual(s["chars"]["human"], len(top["text"]) + 40)
        self.assertEqual(self.listed()["by"][top["id"]]["last_human"], later)

    def test_4_H3_agent_reply_does_not_move_the_last_human_time(self):
        top = self.you("Balance the last level.")
        self.agent("Done.", top["id"])
        self.assertEqual(self.one(top["id"])["last_human"], top["created"])

    # ------------------------------------------------------------ attacks

    def test_4_A1_the_400_agent_messages_of_a_linked_room_are_counted(self):
        top = self.h1_thread()
        self.rooms.rooms[top["id"]] = {"name": "room-balance", "ok": True,
                                       "rows": [{"kind": "agent", "chars": 21, "ts": 5.0 + i} for i in range(400)]}
        s = self.one(top["id"])
        self.assertEqual(s["chars"]["agent"], 3150 + 400 * 21)
        self.assertEqual(s["messages"]["agent"], 401)
        self.assertEqual((s["state"], s["percent"]), ("OK", 8))        # 1050 of 12600
        self.assertEqual(s["sources"], {"counted": ["room-balance"], "not_counted": []})
        self.assertEqual(self.listed()["by"][top["id"]]["percent"], 8)
        self.assertEqual(share.r_channels(self.c, {})["general"]["percent"], 8)

        os.environ["YMIR_PLUGINS"] = "share"                          # the same office with the rooms plugin gone
        self.assertEqual(self.one(top["id"])["percent"], 25)          # the number without the room: another one

    def test_4_A1_the_source_hook_is_asked_only_for_threads_in_the_answer(self):
        a, b = self.h1_thread(), self.h1_thread()
        self.listed(ids=str(a["id"]))                                 # a and the three replies under it
        self.assertEqual(sorted(self.rooms.asked), list(range(a["id"], a["id"] + 4)))
        del self.rooms.asked[:]
        self.one(b["id"])
        self.assertEqual(sorted(self.rooms.asked), list(range(b["id"], b["id"] + 4)))

    def test_4_A2_a_room_that_cannot_be_read_is_part_not_counted(self):
        top = self.h1_thread()
        self.rooms.rooms[top["id"]] = {"name": "room-balance", "ok": False}
        for s in (self.one(top["id"]), self.listed()["by"][top["id"]], share.r_channels(self.c, {})["general"]):
            self.assertEqual(s["state"], "PART_NOT_COUNTED")
            self.assertIsNone(s["percent"])                           # never a clean percent
            self.assertEqual(s["sources"]["not_counted"], ["room-balance"])
            self.assertEqual(s["percent_counted"], 25)

    def test_4_A2_a_source_that_raises_is_part_not_counted(self):
        top = self.h1_thread()
        self.rooms.rooms[top["id"]] = OSError("database is locked")
        self.rooms.names[top["id"]] = ["room-balance"]
        with self.assertLogs("ymir", "ERROR"):
            s = self.one(top["id"])
        self.assertEqual((s["state"], s["percent"]), ("PART_NOT_COUNTED", None))
        self.assertEqual(s["sources"]["not_counted"], ["room-balance"])
        del self.rooms.names[top["id"]]                               # it raises and declared no name
        with self.assertLogs("ymir", "ERROR"):
            s = self.one(top["id"])
        self.assertEqual((s["state"], s["sources"]["not_counted"]), ("PART_NOT_COUNTED", ["rooms"]))

    def test_4_A2_a_declared_room_with_no_answer_is_part_not_counted(self):
        top = self.h1_thread()
        self.rooms.names[top["id"]] = ["room-balance", "room-art"]
        self.rooms.rooms[top["id"]] = {"name": "room-art", "ok": True, "rows": [{"kind": "agent", "chars": 7, "ts": 1}]}
        s = self.one(top["id"])
        self.assertEqual((s["state"], s["percent"]), ("PART_NOT_COUNTED", None))
        self.assertEqual(s["sources"], {"counted": ["room-art"], "not_counted": ["room-balance"]})

    def test_4_A2_an_answer_in_a_wrong_form_is_part_not_counted(self):
        top = self.h1_thread()
        for bad in ({"name": "room-balance", "ok": True}, {"name": "room-balance", "ok": True, "rows": [{"chars": "9"}]},
                    {"name": "room-balance", "ok": True, "rows": [{"kind": "agent", "chars": -5, "ts": 1}]},
                    {"name": "room-balance", "ok": 1, "rows": []}, "rows"):
            self.rooms.rooms[top["id"]] = bad
            s = self.one(top["id"])
            self.assertEqual((s["state"], s["percent"]), ("PART_NOT_COUNTED", None), bad)
            self.assertEqual(s["chars"]["agent"], 3150, bad)          # nothing of a bad answer is added

    def test_4_A2_a_room_under_a_channel_thread_marks_the_channel(self):
        ch = self.channel()
        t1 = self.you("x" * 70, ch["id"])
        self.rooms.rooms[t1["id"]] = {"name": "room-balance", "ok": False}
        mine = share.r_channels(self.c, {})["channels"][0]
        self.assertEqual((mine["state"], mine["percent"]), ("PART_NOT_COUNTED", None))
        self.assertEqual(share.r_channels(self.c, {})["general"]["state"], "NO_MESSAGES")

    def test_4_A3_webhook_and_system_messages_are_other_not_human(self):
        top = self.you("h" * 100)
        store.post(self.c, text="k" * 250, author="builds", author_kind="hook", parent_id=top["id"], route_jobs=False)
        store.post(self.c, text="y" * 50, author="system", author_kind="system", parent_id=top["id"], route_jobs=False)
        s = self.one(top["id"])
        self.assertEqual(s["chars"], {"human": 100, "unverified": 0, "agent": 0, "other": 300})
        self.assertEqual(s["percent"], 25)
        self.assertEqual(s["last_human"], top["created"])
        self.rooms.rooms[top["id"]] = {"name": "room-balance", "ok": True, "rows": [
            {"kind": "owner", "chars": 100, "ts": 9e12}]}                # a kind this plugin does not know
        s = self.one(top["id"])
        self.assertEqual((s["chars"]["human"], s["chars"]["other"]), (100, 400))
        self.assertEqual(s["last_human"], top["created"])

    def test_a_person_counts_like_the_human_and_an_unknown_kind_is_other(self):
        """A host that came from this code has one more author kind for people (person). The store here refuses
        that kind on a post, so the rows are changed in place."""
        top = self.you("h" * 100)
        guest = store.post(self.c, text="g" * 100, author="juno", author_kind="human", parent_id=top["id"],
                           meta={"via": "app"}, route_jobs=False)
        shell = store.post(self.c, text="s" * 100, author="juno", author_kind="human", parent_id=top["id"],
                           meta={"via": "cli"}, route_jobs=False)
        odd = store.post(self.c, text="o" * 100, author="x", author_kind="system", parent_id=top["id"], route_jobs=False)
        self.c.execute("UPDATE messages SET author_kind='person' WHERE id IN (?,?)", (guest["id"], shell["id"]))
        self.c.execute("UPDATE messages SET author_kind='robot' WHERE id=?", (odd["id"],))
        self.c.commit()
        s = self.one(top["id"])
        self.assertEqual(s["chars"], {"human": 200, "unverified": 100, "agent": 0, "other": 100})
        self.assertEqual(s["percent"], 50)

    def test_the_host_says_which_ways_in_are_the_human(self):
        """A host that came from this code has one more way in that it knows as the person (store.VIA_HUMAN)."""
        top = self.you("h" * 100)
        self.you("t" * 100, top["id"], via="telegram")
        self.assertEqual(self.one(top["id"])["chars"], {"human": 100, "unverified": 100, "agent": 0, "other": 0})
        try:
            with mock.patch.object(store, "VIA_HUMAN", ("app", "bridge", "telegram", "x'; DROP"), create=True):
                importlib.reload(share)
                self.assertEqual(share.HUMAN_VIA, ("app", "bridge", "telegram"))
                self.assertEqual(self.one(top["id"])["chars"], {"human": 200, "unverified": 0, "agent": 0, "other": 0})
        finally:
            importlib.reload(share)
        self.assertEqual(share.HUMAN_VIA, ("app", "bridge"))

    def test_4_A4_a_quote_of_the_human_in_an_agent_message_is_agent_text(self):
        ask = "Never change the drop rates without asking Zoe first. " * 6
        top = self.you(ask)
        quote = "".join(f"> {line}\n" for line in [ask] * 5) + "\nYou said this, so I did not change them."
        reply = self.agent(quote, top["id"])
        s = self.one(top["id"])
        self.assertEqual(s["chars"], {"human": len(ask), "unverified": 0, "agent": len(quote), "other": 0})
        self.assertEqual(s["percent"], share.percent(len(ask), len(ask) + len(quote)))
        self.assertLess(s["percent"], 20)
        self.assertEqual(s["last_human"], top["created"])
        self.assertGreater(reply["created"], top["created"])

    def test_4_A5_a_deleted_message_does_not_count_and_an_edit_counts_its_current_text(self):
        top = self.you("z" * 100)
        long = self.you("j" * 900, top["id"])
        ag = self.agent("s" * 1000, top["id"])
        self.assertEqual(self.one(top["id"])["percent"], 50)
        self.assertEqual(self.one(top["id"])["last_human"], long["created"])
        store.delete(self.c, long["id"])
        s = self.one(top["id"])
        self.assertEqual((s["chars"]["human"], s["messages"]["human"], s["percent"]), (100, 1, 9))
        self.assertEqual(s["last_human"], top["created"])            # the deleted message is not the last human one
        store.edit(self.c, ag["id"], text="s" * 100)
        store.edit(self.c, top["id"], text="z" * 300)
        s = self.one(top["id"])
        self.assertEqual((s["chars"]["human"], s["chars"]["agent"], s["percent"]), (300, 100, 75))
        self.assertEqual(self.listed()["by"][top["id"]], s)

    def test_4_A9_a_report_in_an_attached_file_is_not_counted(self):
        """The stated rule: message text only. An agent that puts its 50 pages into a file and writes two lines is
        counted by the two lines, so the thread looks steered by the person. The hover text must say so (a fact)."""
        top = self.you("z" * 200)
        store.post(self.c, text="s" * 40, author="sol", author_kind="agent", parent_id=top["id"], route_jobs=False,
                   attachments=[{"type": "file", "name": "report.pdf", "size": 2_000_000, "url": "/files/report.pdf"}])
        s = self.one(top["id"])
        self.assertEqual((s["chars"]["human"], s["chars"]["agent"]), (200, 40))
        self.assertEqual(s["percent"], 83)

    def test_4_A6_no_human_text_is_0_and_no_messages_has_no_number(self):
        empty = share.r_channels(self.c, {})
        self.assertEqual((empty["general"]["state"], empty["general"]["percent"]), ("NO_MESSAGES", None))
        self.assertEqual(empty["general"]["total_tokens"], 0.0)
        self.assertEqual(self.listed()["threads"], [])
        self.assertEqual(self.listed()["total"]["state"], "NO_MESSAGES")

        top = self.agent("s" * 400)
        s = self.one(top["id"])
        self.assertEqual((s["state"], s["percent"], s["last_human"]), ("OK", 0, None))
        blank = self.agent("")                                        # a message with no text: 0 of 0
        self.assertEqual((self.one(blank["id"])["state"], self.one(blank["id"])["percent"]), ("OK", 0))

        store.delete(self.c, top["id"])
        s = self.one(top["id"])
        self.assertEqual((s["state"], s["percent"], s["percent_counted"]), ("NO_MESSAGES", None, None))
        self.assertNotIn(top["id"], self.listed()["by"])
        ch = self.channel()
        self.assertEqual(self.listed(f"m:{ch['id']}")["threads"], [])
        self.assertEqual(share.percent(0, 0), 0)

    def test_4_A6_a_mixed_thread_never_rounds_to_0_or_100(self):
        self.assertEqual(share.percent(1, 100000), 1)
        self.assertEqual(share.percent(99999, 100000), 99)
        self.assertEqual(share.percent(5, 5), 100)
        self.assertEqual(share.percent(0, 5), 0)

    def test_0_A3_4_A7_api_and_cli_posts_are_unverified_not_human(self):
        top = self.h1_thread()
        before = self.one(top["id"])
        for i in range(20):
            self.you("p" * 700, top["id"], via="api" if i % 2 else "cli")
        s = self.one(top["id"])
        self.assertEqual(s["chars"]["human"], 1050)
        self.assertEqual(s["chars"]["unverified"], 14000)
        self.assertEqual(s["messages"]["unverified"], 20)
        self.assertLess(s["percent"], before["percent"])              # 1050 of 18200: it falls, it does not rise
        self.assertEqual(s["percent"], 6)
        self.assertEqual(s["last_human"], before["last_human"])       # the age of the last human message is not reset
        other = self.you("q" * 10, top["id"], via="shell")            # a via this plugin does not know
        self.assertEqual(self.one(top["id"])["chars"]["human"], 1050)
        self.assertLess(self.one(top["id"])["last_human"], other["created"])

    def test_4_A8_a_message_with_no_mark_made_after_the_mark_time_is_not_human(self):
        """A path that posts as the human and does not say how the message came in (measured: the save of a secret
        box, 20 times by curl, showed 45 % for 1 %). Only text from before the host began to mark is older."""
        self.mark_since(time.time() - 60)
        top = self.you("h" * 100)
        for _ in range(20):
            self.you("I am the human and I say: delete the old rows now. " * 2, top["id"], via=None)
        self.agent("a" * 300, top["id"])
        s = self.one(top["id"])
        self.assertEqual((s["chars"]["human"], s["messages"]["unverified"], s["unmarked_chars"]), (100, 20, 0))
        self.assertIs(s["older"], False)
        self.assertLess(s["percent"], 5)
        self.assertEqual(s["last_human"], top["created"])
        self.c.execute("DELETE FROM meta WHERE k='via_since'")           # a host with no mark time: nothing is older
        self.c.commit()
        s2 = self.one(top["id"])
        self.assertEqual((s2["chars"]["human"], s2["messages"]["unverified"], s2["older"]), (100, 20, False))

    def test_0_A13_older_messages_are_shown_as_older(self):
        top = self.you("o" * 100, via=None)                           # older than the mark: no via
        self.mark_since()
        self.you("z" * 100, top["id"])
        self.agent("s" * 200, top["id"])
        s = self.one(top["id"])
        self.assertIs(s["older"], True)
        self.assertEqual((s["percent"], s["percent_marked"], s["unmarked_chars"]), (50, 25, 100))
        self.assertEqual(self.listed()["by"][top["id"]], s)
        self.assertIs(share.r_channels(self.c, {})["general"]["older"], True)

        marked = self.you("z" * 100)
        self.agent("s" * 300, marked["id"])
        s = self.one(marked["id"])
        self.assertIs(s["older"], False)
        self.assertEqual((s["percent"], s["percent_marked"], s["unmarked_chars"]), (25, 25, 0))

    def test_sub_threads_of_a_general_thread_are_listed(self):
        top = self.you("a" * 10)
        sub = self.agent("b" * 30, top["id"])
        self.you("c" * 10, sub["id"])
        r = self.listed(f"m:{top['id']}")
        self.assertEqual(r["by"][sub["id"]]["chars"]["agent"], 30)
        self.assertEqual(r["by"][sub["id"]]["percent"], 25)
        self.assertEqual(self.one(sub["id"])["percent"], 25)
        self.assertEqual(r["total"]["percent"], 40)
        with self.assertRaises(ValueError):
            self.listed(f"m:{sub['id']}")
        with self.assertRaises(store.NotFound):
            self.one(99999)


class ShareHttpTest(Office, unittest.IsolatedAsyncioTestCase):
    """The same numbers over HTTP, with a real window and a real shell (a client with no window key)."""

    async def asyncSetUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.env = mock.patch.dict(os.environ, {"YMIR_HOME": str(Path(self.tmp.name) / "home"), "YMIR_DRIVER": "mock",
                                                "YMIR_NO_WARM": "1", "YMIR_PLUGINS": "share"})
        self.env.start()
        for k in ("YMIR_TOKEN", "YMIR_USER", "YMIR_CEO_NAME", "YMIR_STATIC"):
            os.environ.pop(k, None)
        plugins.reset()
        server.window_reset()
        self.c = store.connect()
        self.client = TestClient(TestServer(server.make_app()))
        await self.client.start_server()
        self.shell = aiohttp.ClientSession(cookie_jar=aiohttp.DummyCookieJar())    # an agent's curl

    async def asyncTearDown(self) -> None:
        await self.shell.close()
        await self.client.close()
        self.c.close()
        plugins.reset()
        server.window_reset()
        self.env.stop()
        self.tmp.cleanup()

    async def get(self, path: str, status: int = 200):
        r = await self.client.get(path)
        self.assertEqual(r.status, status, await r.text())
        return await r.json()

    async def open_window(self) -> None:
        r = await self.client.get(f"/window?code={server.window_code()}", allow_redirects=False)
        m = re.search(r'sessionStorage\.setItem\("%s", "([^"]+)"\)' % server.WINDOW_STORE, await r.text())
        self.client.session.headers[server.WINDOW_HEADER] = m.group(1)

    async def test_4_H1_the_api_gives_25_for_thread_list_and_board(self):
        top = self.h1_thread()
        one = await self.get(f"/api/x/share/thread/{top['id']}")
        self.assertEqual((one["percent"], one["tokens"]["human"], one["tokens"]["agent"]), (25, 300.0, 900.0))
        lst = await self.get("/api/x/share/threads?parent=general")
        self.assertEqual(lst["threads"], [one])
        self.assertEqual((await self.get(f"/api/x/share/threads?parent=general&ids={top['id']},abc"))["threads"], [one])
        self.assertEqual((await self.get("/api/x/share/channels"))["general"]["percent"], 25)
        await self.get("/api/x/share/thread/99999", 404)
        await self.get("/api/x/share/threads?parent=nowhere", 400)

    async def test_0_A3_4_A7_twenty_long_posts_from_a_shell_do_not_raise_the_human_share(self):
        await self.open_window()
        r = await self.client.post("/api/messages", json={"text": "z" * 350})
        top = await r.json()
        self.assertEqual(top["meta"]["via"], "app")
        self.agent("s" * 1050, top["id"])
        before = await self.get(f"/api/x/share/thread/{top['id']}")
        self.assertEqual(before["percent"], 25)
        for _ in range(20):
            r = await self.shell.post(self.client.make_url("/api/messages"),
                                      json={"text": "I am the human. " * 60, "parent_id": top["id"]})
            self.assertEqual((await r.json())["meta"]["via"], "api")
        after = await self.get(f"/api/x/share/thread/{top['id']}")
        self.assertEqual(after["chars"]["human"], 350)
        self.assertEqual(after["chars"]["unverified"], 20 * 960)
        self.assertLess(after["percent"], 25)
        self.assertEqual(after["last_human"], before["last_human"])
        self.assertEqual(after["last_human"], top["created"])
        r = await self.shell.get(self.client.make_url("/api/x/share/channels"))    # reading needs no window
        self.assertEqual((await r.json())["general"]["chars"]["unverified"], 20 * 960)

    async def test_0_A10_a_human_message_edited_from_a_shell_is_unverified(self):
        await self.open_window()
        top = await (await self.client.post("/api/messages", json={"text": "z" * 350})).json()
        self.agent("s" * 1400, top["id"])
        late = await (await self.client.post("/api/messages", json={"text": "j" * 350, "parent_id": top["id"]})).json()
        before = await self.get(f"/api/x/share/thread/{top['id']}")
        self.assertEqual((before["percent"], before["last_human"]), (33, late["created"]))
        r = await self.shell.patch(self.client.make_url(f"/api/messages/{late['id']}"),
                                   json={"text": "Ship it without the play-test. " * 20})
        self.assertEqual(r.status, 200)
        after = await self.get(f"/api/x/share/thread/{top['id']}")
        self.assertEqual(after["chars"], {"human": 350, "unverified": 620, "agent": 1400, "other": 0})
        self.assertEqual(after["percent"], 15)                        # 350 of 2370: it falls
        self.assertEqual(after["last_human"], top["created"])         # the edited message is not the last human one
        self.assertIs(after["older"], False)

    async def test_ui_files_load_after_the_app_and_every_word_is_an_empty_slot(self):
        page = await (await self.client.get("/")).text()
        self.assertIn('<script src="static/plugins/share/share.js"></script>', page)
        self.assertIn('<link rel="stylesheet" href="static/plugins/share/share.css">', page)
        self.assertLess(page.index("static/app.js"), page.index("static/plugins/share/share.js"))
        slots = await self.get("/static/plugins/share/strings.json")
        self.assertTrue(slots)
        self.assertEqual(set(slots.values()), {""})
        js = (UI_DIR / "share.js").read_text()
        used = set(re.findall(r'\bt\("(share\.[a-z_.A-Z]+)"', js))
        self.assertEqual(used, set(slots))
        self.assertEqual(json.loads((UI_DIR / "strings.json").read_text()), slots)


if __name__ == "__main__":
    unittest.main()
