"""Project a thread's replies into the host's orders view."""
from datetime import datetime

from ymir import store

VIEW = dict(view="orders", author=store.ODIN, flag="checklist", resource="list_id", action="reply")
PARTS = ("card", "messages")


def start(c, parent_id):
    with store.tx(c):
        if store.get(c, parent_id)["depth"] != 0:
            raise ValueError("choose a top-level post")
        msg = store.post(c, parent_id=parent_id, author=VIEW["author"], author_kind="agent",
                         text="Checklist. Reply with an item. Reply done #ID to check it off.", route_jobs=False)
        return store.edit(c, msg["id"], meta={"checklist": True, "list_id": str(msg["id"])})


def read(c, resource, part, after):
    rows = []
    orders = {}
    for m in c.execute("SELECT * FROM messages WHERE parent_id=? ORDER BY id", (int(resource),)):
        if m["deleted"]:
            continue
        text = m["text"].strip()
        human = m["author_kind"] == "human"
        row = dict(id=m["id"], text=text, who=m["author_name"], human=human, to=[], kind="",
                   t=datetime.fromtimestamp(m["created"]).strftime("%H:%M"))
        rows.append(row)
        if not human or not text:
            continue
        key = text.lower()
        if key in orders:
            orders[key].update(st="done", proof=row)
            row["kind"] = "done"
        else:
            orders[f"done #{m['id']}"] = dict(key=str(m["id"]), src=m["id"], said=text,
                                              q=text[:100], st="sent", tasks=[])
    if part == "messages":
        return {"messages": [r for r in rows if r["id"] > after]}
    return dict(room="Checklist", status="open", count=len(rows), orders=list(orders.values()),
                done=sum(o["st"] == "done" for o in orders.values()))
