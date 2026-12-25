"""Vision task loop cannot act on an unapproved or superseded desktop lease."""
import io
import time

import pytest
from fastapi import HTTPException
from PIL import Image

from server.remote_desktop import Broker, HostConfig, Description
from server.thoth import desktop
from server.thoth.tasks import expand


def jpeg(color='white'):
    buf = io.BytesIO()
    Image.new('RGB', (64,36), color).save(buf, format='JPEG')
    return buf.getvalue()


def test_gui_template_requires_approval():
    steps = expand('desktop.task', {'goal': 'open calculator'})
    assert steps[0]['kind'] == 'approve'
    assert 'open calculator' in steps[0]['summary']
    assert steps[1]['needs'] == [steps[0]['id']]


def test_actions_are_bounded_and_keys_balanced():
    action = desktop.Action(action='type', reason='type a short label', text='Hi!')
    commands = desktop.inputs(action)
    assert len(commands) == 10
    assert sum(i.down is True for i in commands) == sum(i.down is False for i in commands)
    with pytest.raises(ValueError):
        desktop.inputs(desktop.Action(action='click', reason='no coordinate'))
    with pytest.raises(ValueError):
        desktop.inputs(desktop.Action(action='type', reason='unsupported', text='é'))
    with pytest.raises(ValueError):
        desktop.Action(action='exec', reason='not allowed')
    assert desktop.changed(jpeg(), jpeg('black'))
    assert not desktop.changed(jpeg(), jpeg())


class FakeScreen:
    def __init__(self):
        self.events = []
        self.authority = ('test', 1)
        self.image = jpeg()
        self.cleared = False

    def agent_observation(self, owner):
        return self.image, time.monotonic(), self.authority

    def agent_batch(self, owner, inputs, authority):
        assert authority == self.authority
        self.events.extend(inputs)

    def clear_agent(self, owner, authority):
        self.cleared = True


@pytest.mark.asyncio
async def test_observe_act_observe_and_finish():
    screen = FakeScreen()
    decisions = iter([desktop.Action(action='click', reason='open calculator', x=.5, y=.5),
                      desktop.Action(action='done', reason='Calculator window visible')])
    seen = []

    async def model(goal, history, image):
        seen.append((goal, list(history), image))
        return next(decisions)

    async def verify(goal, image):
        return "Calculator title visible"
    result = await desktop.run(7, 'open calculator', lambda _: None, planner=model, verifier=verify,
                               source=screen, settle=0)
    assert result['status'] == 'done'
    assert len(seen) == 2 and seen[1][1]
    assert [i.kind for i in screen.events] == ['move', 'button', 'button']
    assert screen.cleared


@pytest.mark.asyncio
async def test_handoff_while_inference_prevents_action():
    screen = FakeScreen()

    async def model(*_):
        screen.authority = ('test', 2)
        return desktop.Action(action='click', reason='stale', x=.4, y=.4)

    with pytest.raises(RuntimeError, match='authority changed'):
        await desktop.run(7, 'open calculator', lambda _: None, planner=model, source=screen)
    assert not screen.events
    assert screen.cleared


def test_broker_rejects_stale_control_even_after_human_releases():
    broker = Broker()
    secret = broker.register(7, HostConfig(agent=True, control=True))['host_token']
    broker.frame(7, secret, jpeg())
    _, _, authority = broker.agent_observation(7)
    sid = broker.connect(7, Description(type='offer', sdp='v=0'))['id']
    broker.control_viewer(7, sid, True)
    broker.control_viewer(7, sid, False)
    with pytest.raises(HTTPException):
        broker.agent_batch(7, desktop.inputs(desktop.Action(action='click', reason='stale', x=.1, y=.1)), authority)
    assert broker.poll(7, secret)['commands'] == []


@pytest.mark.asyncio
async def test_local_model_only(monkeypatch):
    monkeypatch.setenv('THOTH_VISION_URL', 'https://example.com/v1')
    monkeypatch.setenv('THOTH_VISION_MODEL', 'test')
    with pytest.raises(ValueError, match='local'):
        await desktop.decide('test goal', [], jpeg())


@pytest.mark.asyncio
async def test_false_gui_success_needs_owner_review():
    async def claim(*args):
        return desktop.Action(action='done', reason='I think it worked')
    async def reject(*args):
        return ''
    result = await desktop.run(7, 'open calculator', lambda _: None, planner=claim,
                               verifier=reject, source=FakeScreen())
    assert result['status'] == 'waiting' and result['kind'] == 'approve'


def test_click_schema_requires_coordinates():
    click=next(item for item in desktop.action_schema()['anyOf']
               if item['properties']['action']['enum']==['click'])
    assert {'x','y'} <= set(click['required'])
    assert click['properties']['x']['maximum']==1
