import hashlib
import time
import uuid


def route(runtime, context, important):
    persona = runtime.store.persona()
    if (persona.proactivity == "off" or persona.notify == "none" or not context.evidence_references
            or (persona.proactivity == "important" and not important)):
        return
    now = time.time()
    previous = runtime.store.get("last_notice", {})
    if previous.get("at", 0) + 600 > now or runtime.conversation.active:
        return
    for message in context.proactive_messages:
        message = message.strip()[:1200]
        digest = hashlib.sha256(message.encode()).hexdigest()
        if not message or digest == previous.get("digest"):
            continue
        key = "notice-" + uuid.uuid4().hex
        target = runtime.last_source if persona.notify == "active" else persona.notify
        runtime.store.db.execute("INSERT INTO turns VALUES(?,?,?,?,?,?,?)",
                                 (key, "brain", "", message, "done", now, digest))
        runtime.store.put("last_notice", {"digest": digest, "at": now})
        runtime.events.emit("proactive", key, text=message, target=target,
                            evidence=context.evidence_references[:5])
        break
