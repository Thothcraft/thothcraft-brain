import pytest
from fastapi import HTTPException

from server.remote_desktop import Broker, HostConfig, Description, Answer, Input


def test_session_is_owner_scoped_and_expires():
    now = [0.]
    b = Broker(lambda: now[0])
    secret = b.register(1, HostConfig(control=True, agent=True))["host_token"]
    assert not b.status(2)["online"]
    offer = Description(type="offer", sdp="v=0")
    sid = b.connect(1, offer)["id"]
    assert b.poll(1, secret)["session"]["id"] == sid
    with pytest.raises(HTTPException):
        b.poll(2, secret)
    with pytest.raises(HTTPException):
        b.connect(1, offer)
    b.agent_input(1, Input(kind="move", x=.5, y=.5))
    assert b.poll(1, secret)["commands"]
    b.control_viewer(1, sid, True)
    with pytest.raises(HTTPException):
        b.agent_input(1, Input(kind="move", x=.5, y=.5))
    b.control_viewer(1, sid, False)
    b.agent_input(1, Input(kind="move", x=.5, y=.5))
    assert b.poll(1, secret)["commands"]
    b.answer(1, secret, Answer(type="answer", sdp="v=0", session_id=sid))
    assert b.read(1, sid)["answer"]["type"] == "answer"
    with pytest.raises(HTTPException):
        b.read(2, sid)
    b.disconnect(1, sid)
    b.agent_input(1, Input(kind="move", x=.5, y=.5))
    assert len(b.poll(1, secret)["commands"]) == 1
    assert not b.poll(1, secret)["commands"]
    b.frame(1, secret, b"JPEG")
    assert b.snapshot(1) == b"JPEG"
    now[0] = 6
    with pytest.raises(HTTPException):
        b.snapshot(1)
    now[0] = 26
    assert not b.status(1)["online"]


def test_host_opt_in_and_viewer_lease():
    now = [0.]
    b = Broker(lambda: now[0])
    secret = b.register(1, HostConfig())["host_token"]
    with pytest.raises(HTTPException):
        b.frame(1, secret, b"JPEG")
    with pytest.raises(HTTPException):
        b.agent_input(1, Input(kind="key", code=30, down=True))
    sid = b.connect(1, Description(type="offer", sdp="v=0"))["id"]
    with pytest.raises(HTTPException):
        b.control_viewer(1, sid, True)
    now[0] = 20
    b.poll(1, secret)
    now[0] = 26
    assert b.status(1) == {"online": True, "busy": False, "control": False, "agent": False}
