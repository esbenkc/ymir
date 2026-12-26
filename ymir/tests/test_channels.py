"""Multi-agent channels: one agent in several channels, several agents in one channel, watch turns.

Run: python -m unittest ymir.tests.test_channels
"""
from __future__ import annotations

import time

from ymir import agents, store, worker
from ymir.tests.test_worker import WorkerCase


class ChannelsTest(WorkerCase):
    def mk(self, handle, home, schedule="daily:06:20"):
        return store.create_agent(self.c, handle=handle, name=handle.title(), title=handle, home_msg_id=home,
                                  charter=f"## Goal\n{handle}.", schedule=schedule)

    def setUp(self):
        super().setUp()
        self.sup = self.you("#support", route=False)
        self.mk("sol", self.sup["id"])
        store.promote(self.c, self.sup["id"], "support", "sol")
        self.mech = self.you("#engineers", route=False)
        self.mk("forge", self.mech["id"], "every:150")
        store.promote(self.c, self.mech["id"], "engineers", "forge")

    def test_existing_agent_owns_a_second_channel_and_keeps_its_home(self):
        j = self.you("Austin support backlog", route=False)
        store.promote(self.c, j["id"], "support-austin", "sol", schedule="daily:06:50")
        a = store.get_agent(self.c, "sol")
        self.assertEqual((a["home_msg_id"], a["schedule"]), (self.sup["id"], "daily:06:20"))
        self.assertEqual({r["name"] for r in store.agent_channels(self.c, "sol")}, {"support", "support-austin"})
        self.assertEqual(store.channel_of(self.c, self.sup["id"])["status"], "active")
        # its run in the second channel posts there, not at home
        self.c.execute("UPDATE channel_members SET next_run=1 WHERE msg_id=?", (j["id"],))
        self.c.execute("UPDATE agents SET next_run=1 WHERE handle='sol'")
        worker.schedule(self.c, self.budget)
        runs = self.jobs(kind="scheduled", agent="sol")
        self.assertEqual(len(runs), 2)  # home run and channel run are not deduped into one
        self.answer("sol", reply="Eleven Austin tickets wait on a reply.")
        self.drain()
        self.assertEqual(len(self.kids(j["id"])), 1)
        self.assertEqual(len(self.kids(self.sup["id"])), 1)
        m = self.c.execute("SELECT next_run FROM channel_members WHERE msg_id=? AND agent='sol'",
                           (j["id"],)).fetchone()[0]
        self.assertGreater(m, time.time())
        self.assertIn("YOUR CHANNELS", agents.channels_text(self.c, store.get_agent(self.c, "sol")))

    def test_second_channel_without_any_schedule_is_refused(self):
        self.mk("echo", None, schedule="")
        j = self.you("Payout batch", route=False)
        with self.assertRaises(ValueError):
            store.promote(self.c, j["id"], "payout-batch", "echo")

    def test_members_watch_and_drop_in_but_tagged_and_drop_ins_do_not_chain(self):
        store.add_members(self.c, self.mech["id"], ["sol"])
        self.assertEqual([m["agent"] for m in store.members(self.c, self.mech["id"])], ["forge", "sol"])
        self.you("Is anyone seeing engineers skip the cracked-screen checklist?", parent=self.mech["id"])  # routed to forge (owner)
        self.answer("forge", reply="Checking the job photos.")
        self.answer("sol", reply="Yes: three tickets mention a missed valve check.")
        self.drain()
        worker.schedule(self.c, self.budget)
        w = self.jobs(kind="watch")
        self.assertEqual([x["agent"] for x in w], ["sol"])  # forge was routed, so no watch for it
        self.drain()
        drop = [m for m in store.tree(self.c, self.mech["id"]) if m["author"] == "sol"]
        self.assertEqual(len(drop), 1)
        self.assertTrue(drop[0]["meta"].get("watch"))
        # forge gets no watch for sol's drop-in, and sol no second look within the gap
        worker.schedule(self.c, self.budget)
        self.assertEqual(len(self.jobs(kind="watch")), 1)

    def test_watch_with_nothing_to_add_posts_nothing_and_a_tag_always_answers(self):
        store.add_members(self.c, self.mech["id"], ["sol"])
        self.you("queue update?", parent=self.mech["id"])
        self.answer("forge", reply="Engineers are covering every booking.")
        self.answer("sol", reply="", useful=False)
        self.drain()
        worker.schedule(self.c, self.budget)
        self.drain()
        self.assertFalse([m for m in store.tree(self.c, self.mech["id"]) if m["author"] == "sol"])
        self.you("@Sol any tickets?", parent=self.mech["id"])
        self.answer("sol", reply="Two open.")
        self.drain()
        self.assertTrue([m for m in store.tree(self.c, self.mech["id"])
                         if m["author"] == "sol" and m["text"] == "Two open."])

    def test_odin_promote_with_agent_and_members_and_invite(self):
        t = self.you("Audit engineer job quality twice a day")
        self.answer("odin", reply="Forge leads, Sol joins.",
                    promote={"name": "job-quality", "agent": "forge", "schedule": "every:150", "members": ["sol"]})
        self.drain()
        self.assertEqual([m["agent"] for m in store.members(self.c, t["id"])], ["forge", "sol"])
        self.assertEqual(store.get_agent(self.c, "forge")["home_msg_id"], self.mech["id"])
        self.mk("echo", None, "")
        self.you("Bring Echo in for reviews", parent=t["id"])
        self.c.execute("UPDATE agents SET status='active'")
        # the channel's owner answers untagged; Odin's invite works via a tag
        self.you("@Odin add echo", parent=t["id"])
        self.answer("forge", reply="noted")
        self.answer("odin", reply="Echo added.", invite=["echo"])
        self.drain()
        self.assertIn("echo", [m["agent"] for m in store.members(self.c, t["id"])])
        info = store.channel_info(self.c, t["id"])
        self.assertEqual(len(info["members"]), 3)

    def test_migration_makes_existing_channel_agents_owners(self):
        self.c.execute("DELETE FROM channel_members")
        store._migrate_members(self.c)
        self.assertEqual(store.members(self.c, self.sup["id"])[0]["role"], "owner")


if __name__ == "__main__":
    import unittest
    unittest.main()
