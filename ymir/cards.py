"""Thread cards v1. Only reviewed local providers."""
from ymir import store
from ymir.plugins import checklist


def plugins():
    return {"checklist": checklist}


def hook(name, *args):
    """A plugin's optional host hook: the first answer that is not None. The card providers are asked first, then
    the modules of ymir.plugins (YMIR_PLUGINS)."""
    for plugin in plugins().values():
        f = getattr(plugin, name, None)
        if f:
            r = f(*args)
            if r is not None:
                return r
    from ymir import plugins as registry
    return registry.first(name, *args)


def binding(plugin, message, attachment=None):
    spec = plugin.VIEW
    if message["deleted"]:
        return None
    if "attachment" in spec:
        if (not isinstance(attachment, dict) or attachment.get("type") != spec["attachment"]
                or attachment not in (message.get("attachments") or [])):
            return None
        value = attachment.get(spec["resource"])
        return plugin.inline(value) if type(value) in (str, int) else None
    meta = message["meta"]
    if (message["depth"] != 1 or message["author_kind"] != "agent"
            or message["author"] != spec["author"] or meta.get(spec["flag"]) is not True):
        return None
    value = meta.get(spec["resource"])
    return value if isinstance(value, str) and value == str(message["id"]) else None


def attach_views(messages):
    """Annotate outgoing attachments only. Strip any stored hints first."""
    providers = plugins()
    for message in messages:
        for item in (message or {}).get("attachments") or []:
            if not isinstance(item, dict):
                continue
            item.pop("card_plugin", None)
            for name, plugin in providers.items():
                if "attachment" in plugin.VIEW and binding(plugin, message, item):
                    item["card_plugin"] = name
                    break


def read(c, name, mid, part, after):
    plugin = plugins().get(name)
    if not plugin or part not in plugin.PARTS:
        return None
    resource = binding(plugin, store.get(c, mid))
    if resource is None:
        return None
    return plugin.read(c, resource, part, after)
