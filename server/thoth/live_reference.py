"""Bounded private evidence for the two owner chat endpoints. No executable fields."""
import asyncio
import re
from sqlalchemy.exc import SQLAlchemyError

TIMELINE = re.compile(r"\b(timeline|watch|room1?|occupancy|occupied|necklace|transcript\w*|activity|sensor\w*|what (?:am|was) I doing|where (?:am|was) I)\b",re.I)
TASKS = re.compile(r"\b(tasks?|pending|approvals?|to.?do|inbox|queue|waiting for me)\b",re.I)
QUESTION = re.compile(r"^(?:what|which|when|where|who|why|is|are|was|were|do I have|how many|list|summari[sz]e|show me|tell me)\b",re.I)


def allows(user, scope):
    scopes = getattr(user, 'scopes', None)
    if scopes is None:
        scopes = getattr(user, 'auth_scopes', None)
    return scopes is None or scope in scopes


def recent(owner, text):
    from server.v1.edge_timeline import SessionLocal, observations, bucket, clock, MINUTE
    end = bucket(clock()) + MINUTE
    with SessionLocal() as db:
        events = observations(db, owner, end - 60 * MINUTE, end, 1200, live=True)
    kinds = set()
    if re.search(r'\b(watch|activity)\b',text,re.I):
        kinds.add('activity')
    if re.search(r'\b(room1?|occupied|occupancy)\b',text,re.I):
        kinds.update(('occupancy','location'))
    if re.search(r'necklace|transcript',text,re.I):
        kinds.add('audio')
    latest = {}
    for row in events:
        kind = row['kind']
        if (kinds and kind not in kinds) or kind in latest:
            continue
        if kind == 'location' and latest.get('occupancy',{}).get('label','').lower().endswith('empty'):
            continue
        latest[kind] = {'time':row['ts'], 'device':row['device'][:40], 'label':row['label'][:180]}
        if len(latest) == 7:
            break
    if latest.get('occupancy', {}).get('label','').lower().endswith('empty'):
        latest.pop('location',None)
    return {'window_end_utc':end.isoformat(), 'latest_in_last_hour':latest}


async def reference(rt, text, user):
    if not rt.store.persona().memory_read:
        return {}
    ref = {}
    if TASKS.search(text) and allows(user,'thoth:read'):
        group = 'city' if re.search('minecraft|city proposal',text,re.I) else 'mine'
        items = [x for x in rt.tasks.inbox() if x['inbox']==group]
        if re.search(r'pending|approval|waiting',text,re.I):
            items = [x for x in items if x['status'] in ('pending_approval','waiting')]
        ref['recent_tasks'] = [{'title':x['title'][:120], 'status':x['status']} for x in items[:5]]
    if TIMELINE.search(text) and allows(user,'timeline:read'):
        try:
            ref['timeline'] = await asyncio.to_thread(recent,rt.owner,text)
        except SQLAlchemyError:
            ref['timeline'] = 'temporarily unavailable'
    return ref

def status_reply(question, evidence):
    """Answer direct status requests without letting the model omit the observed value."""
    if set(evidence) != {'timeline'} or not isinstance(evidence['timeline'],dict):
        return None
    if not re.search(r"\b(latest|most recent|now|currently|current)\b",question,re.I):
        return None
    question = re.sub(r"\b(?:empty or occupied|occupied or empty)\b", "occupied", question, flags=re.I)
    if re.search(r"\b(why|where|zone|location|compare|history|since|before|yesterday|explain|how|and|or)\b",question,re.I):
        return None
    room = re.search(r"\b(room1?|occupancy|occupied)\b",question,re.I)
    watch = re.search(r"\b(watch|activity)\b",question,re.I)
    if bool(room) == bool(watch):
        return None
    kind = 'occupancy' if room else 'activity'
    label = 'Room1 occupancy' if room else 'Watch activity'
    row = evidence['timeline'].get('latest_in_last_hour',{}).get(kind)
    if not row:
        return f'No {label.lower()} reading in the past hour.'
    return f"{label} was reported as “{row['label']}” at {row['time']}."
