import asyncio
import logging
from unittest.mock import Mock
import pytest
from fastapi import HTTPException
from server import edge_uplink as uplink
from server.thoth import gateway, tasks
from server.thoth.runtime import Runtime


def test_private_setup(tmp_path, monkeypatch, caplog):
    monkeypatch.setattr(uplink, 'CODE_FILE', tmp_path / 'claim')
    with caplog.at_level(logging.INFO):
        uplink._publish_code('TESTCODE', 'brain', 30)
    assert 'TESTCODE' not in caplog.text
    assert uplink.CODE_FILE.stat().st_mode & 0o777 == 0o600
    adv = uplink._MdnsAdvertiser()
    adv._zc = Mock()
    adv._host = 'test'
    adv._ServiceInfo = Mock()
    async def publish(*args, **kwargs): pass
    adv._zc.async_register_service = publish
    asyncio.run(adv._publish(device_id='brain'))
    assert 'code' not in adv._ServiceInfo.call_args.kwargs['properties']


def test_shared_thread(tmp_path, monkeypatch):
    rt = Runtime(9, tmp_path)
    plans = iter([{'mode':'reply','reply':'Hello'}, {'mode':'task','title':'Review notes',
                  'blocks':[{'template':'agent.task','params':{'prompt':'Check notes'}}]}])
    monkeypatch.setattr(tasks, 'plan_blocks', lambda q, prior: next(plans))
    def send(key, text):
        return asyncio.run(gateway.chat(gateway.ChatRequest(turn_id=key, text=text), rt))
    assert send('a','Hi')['reply'] == 'Hello'
    task = send('b','Review notes')['task']
    assert task['status'] == 'pending_approval'
    assert send('b','Review notes')['task']['id'] == task['id']
    with pytest.raises(HTTPException):
        send('b','different')
    with pytest.raises(HTTPException):
        rt.tasks.control(task['id'], 'pause')
    assert len(rt.tasks.list()) == 1
    assert rt.store.turns()[-1]['task_id'] == task['id']
    assert asyncio.run(gateway.dashboard(rt))['measured_turns_24h'] == 2
    rt.store.db.close()
    reopened = Runtime(9,tmp_path)
    assert reopened.store.turns()[1]['task_id'] == task['id']
    reopened.store.db.close()


def test_modify_one_step_without_global_overrides(tmp_path):
    rt = Runtime(17, tmp_path)
    task = rt.tasks.create('agent.task', {'prompt': 'initial'}, autostart=False)
    edited = rt.tasks.control(task['id'], 'modify', '{"steps":{"work":{"prompt":"edited"}}}')
    assert edited['steps'][0]['spec']['prompt'] == 'edited'
    assert rt.tasks.control(task['id'], 'stop')['status'] == 'cancelled'
    rt.store.db.close()


def test_verified_cli_only_accepts_named_checks():
    from server.thoth import dispatch
    host = Mock()
    assert dispatch.quick_plan('Check free disk space on the Brain.')['blocks'][0]['params']['operation'] == 'storage'
    assert dispatch.quick_plan('Check uptime and delete my documents') is None
    host.run.return_value = (0, 'not an uptime response')
    assert dispatch.check({'operation':'uptime'}, host)['status'] == 'failed'
    host.run.return_value = (0, 'up 3 days')
    assert dispatch.check({'operation':'uptime'}, host)['status'] == 'done'
    with pytest.raises(ValueError):
        dispatch.check({'operation':'arbitrary command'},host)


def test_world_chat_cannot_delegate(tmp_path):
    rt = Runtime(10, tmp_path)
    with pytest.raises(HTTPException) as err:
        asyncio.run(gateway.chat(gateway.ChatRequest(text='read my notes',source='minecraft'),rt))
    assert err.value.status_code == 403
    assert not rt.store.turns()
    rt.store.db.close()


def test_device_scope_and_compound_checks(monkeypatch):
    from server.thoth import dispatch
    monkeypatch.delenv('THOTH_SSH_WINDOWS', raising=False)
    assert dispatch.quick_plan('Check free space on Windows')['mode'] == 'reply'
    assert dispatch.quick_plan('Check uptime on my phone')['mode'] == 'reply'
    monkeypatch.setenv('THOTH_SSH_MAC', 'mac')
    plan = dispatch.quick_plan('Check uptime and free disk space on my Mac.')
    assert [b['params'] for b in plan['blocks']] == [
        {'operation':'uptime','target':'mac'}, {'operation':'storage','target':'mac'}]
    host = Mock()
    host.run.return_value = (0, 'Linux 6.8.0 x86_64')
    assert dispatch.check({'operation':'platform','target':'mac'},host)['status'] == 'failed'
    assert 'StrictHostKeyChecking=yes' in host.run.call_args.args[0]
    monkeypatch.setenv('THOTH_SSH_MAC', '-bad')
    assert dispatch.quick_plan('Check uptime on my Mac')['mode'] == 'reply'
    with pytest.raises(ValueError):
        dispatch.check({'operation':'storage','target':'unexpected'},host)
    assert host.run.call_count == 1


def test_restart_preserves_waiting_owner_gate(tmp_path):
    rt = Runtime(45,tmp_path)
    t = rt.tasks.create('desktop.task',{'goal':'test'},autostart=False)
    rt.tasks._set_task(t['id'],status='waiting')
    rt.tasks._set_step(t['id'],'permission',status='waiting')
    rt.tasks.recover()
    assert rt.tasks.task(t['id'])['status']=='waiting'
    rt.store.db.close()


def test_task_route_rejects_autostart_and_invalid_blocks(tmp_path):
    from pydantic import ValidationError
    with pytest.raises(ValidationError):
        gateway.TaskCreate(template='agent.task', autostart=True)
    rt = Runtime(6,tmp_path)
    for blocks in [[{'template':'unregistered'}],[{'template':'agent.task','params':[]}]]:
        with pytest.raises(HTTPException) as error:
            asyncio.run(gateway.create_task(gateway.TaskCreate(blocks=blocks),rt))
        assert error.value.status_code == 422
    assert not rt.tasks.list()
    rt.store.db.close()


def test_desktop_shortcut_preserves_explicit_scope():
    goal = 'Open the calendar on the Ubuntu desktop'
    assert tasks.plan_blocks(goal)['blocks']==[{'template':'desktop.task','params':{'goal':goal}}]


def test_ssh_registration_requires_live_identity(tmp_path,monkeypatch):
    from server import edge
    monkeypatch.setenv('THOTH_STATE_DIR',str(tmp_path))
    monkeypatch.setenv('THOTH_SSH_SOURCE_IPS','100.72.2.3,127.0.0.1,8.8.8.8')
    key = edge.edge_ssh_public_key(None)
    assert key['source_addresses']==['100.72.2.3']
    assert edge._host_key(key['public_key'])
    assert not edge._host_key(key['public_key']+'\n'+key['public_key'])
    body = edge.SshTargetBody(ssh_user='owner',addresses=['8.8.8.8','10.0.0.4'],device_name='laptop',
                              platform='windows',host_public_keys=[key['public_key']])
    probe = Mock(return_value=(1,''))
    monkeypatch.setattr(edge,'_run_registered',probe)
    with pytest.raises(HTTPException) as denied:
        edge.register_ssh_target(body,None)
    assert denied.value.status_code == 409 and not edge._targets()
    assert probe.call_count == 1 and probe.call_args.args[0]['address']=='10.0.0.4'
    probe.return_value = (0,'pc\\another')
    with pytest.raises(HTTPException):
        edge.register_ssh_target(body,None)
    probe.return_value = (0,'pc\\OWNER')
    assert edge.register_ssh_target(body,None)['verified']
    assert edge._targets()['laptop']['address']=='10.0.0.4'
    body.ssh_user = '-invalid'
    with pytest.raises(HTTPException):
        edge.register_ssh_target(body,None)


@pytest.mark.asyncio
async def test_android_actions_need_owner_confirmation(tmp_path,monkeypatch):
    rt = Runtime(6,tmp_path)
    monkeypatch.setattr(rt.tasks,'start',lambda *_:None)
    for prompt,operation in [('Show recent apps on my phone','recents'),('Lock my phone','lock'),('Show Home on Android','home')]:
        plan=tasks.plan_blocks(prompt)
        t=rt.tasks.create('composed',{},blocks=plan['blocks'],autostart=False)
        assert t['status']=='pending_approval'
        s=t['steps'][0]
        assert s['spec']['operation']==operation
        with pytest.raises(HTTPException):
            rt.tasks.control(t['id'],'confirm_android',operation,s['id'])
        pending=await rt.tasks._run(t,s)
        assert pending['status']=='waiting'
        rt.tasks._set_step(t['id'],s['id'],**pending)
        rt.tasks._set_task(t['id'],status='waiting')
        with pytest.raises(HTTPException):
            rt.tasks.control(t['id'],'confirm_android','other',s['id'])
        result=rt.tasks.control(t['id'],'confirm_android',operation,s['id'])
        assert result['steps'][0]['verified']=='Owner confirmed on Android'
    rt.store.db.close()


def test_routine_context_uses_bounded_sensor_evidence(monkeypatch):
    from server.thoth import cognition, inference
    monkeypatch.setenv('THOTH_CONTEXT_TRANSPORT', 'ollama')
    data = dict(pending_question='', reasons=['periodic'], matches=[],
                previous={'active_goals':['keep'], 'proposed_actions':[{'plugin':'old'}],
                          'proactive_messages':['stale']},
                events=[dict(id='obs:'+str(i), source='room', kind='motion', content='x'*500)
                        for i in range(70)] + [
                    dict(id='note:private', source='brain', kind='note', content='private'),
                    dict(id='obs:mac', source='mac', kind='digital', content='editor')])
    def model(prompt, rows, schema, **options):
        assert options == {'fast':True, 'routine':True}
        assert [r['device'] for r in rows] == ['room','mac']
        assert len(rows[0]['observation']) == 300
        return dict(summary='Motion detected', sources=[0,0], proposed_actions=['ignored'])
    monkeypatch.setattr(inference, 'structured', model)
    result = cognition.synthesize(data)
    assert result['active_goals'] == ['keep']
    assert result['proposed_actions'] == result['proactive_messages'] == []
    assert result['evidence_references'] == ['obs:0']
    for invalid in ([], [True], [-1], [2], ['0']):
        monkeypatch.setattr(inference, 'structured', lambda *a, **kw: dict(summary='x', sources=invalid))
        with pytest.raises(ValueError):
            cognition.synthesize(data)


@pytest.mark.asyncio
async def test_routine_publishes_before_slow_map_and_coalesces(tmp_path, monkeypatch):
    from server.thoth import cognition, inference
    monkeypatch.setenv('THOTH_CONTEXT_TRANSPORT', 'ollama')
    monkeypatch.setattr(cognition, 'collect', lambda *args: [
        dict(id='obs:1', source='room', kind='motion', content='movement')])
    monkeypatch.setattr(inference, 'structured', lambda *args, **kw: dict(summary='Movement', sources=[0]))
    calls = []
    async def refresh(rt, window):
        calls.append(rt.store.context().revision)
        await asyncio.Event().wait()
    monkeypatch.setattr(cognition, 'refresh_map', refresh)
    monkeypatch.setattr(cognition, 'update_map', lambda *args: pytest.fail('Blocking map update'))
    rt = Runtime(1, tmp_path)
    try:
        assert (await cognition.cycle(rt, {'startup'})).revision == 1
        assert rt.map_job is None
        assert (await cognition.cycle(rt, {'periodic'})).revision == 2
        await asyncio.sleep(0)
        await cognition.cycle(rt, {'periodic'})
        assert calls == [2]
    finally:
        await rt.close()


@pytest.mark.asyncio
async def test_obsidian_misdirected_plan_never_runs(tmp_path,monkeypatch):
    from server.thoth import vault
    prompt = 'create a testing.md and write something there and add it to my obsidian vault'
    plan = tasks.plan_blocks(prompt)
    assert [b['template'] for b in plan['blocks']] == ['obsidian.create']
    rt = Runtime(1,tmp_path)
    try:
        bad = rt.tasks.create('composed',{},autostart=False,
             blocks=[{'template':'docs.create','params':{'title':'testing.md','text':'test'}},
                     {'template':'mark.submission','params':{'folder':'test'}}],
             chat_turn=('bad-turn',prompt,'digest'))
        assert bad['plan_issue']
        with pytest.raises(HTTPException):
            rt.tasks.control(bad['id'],'launch')
        fixed = rt.tasks.control(bad['id'],'replan')
        assert fixed['status']=='pending_approval' and fixed['request']==prompt
        assert [s['kind'] for s in fixed['steps']]==['obsidian']
        monkeypatch.setenv('THOTH_VAULT_ROOT',str(tmp_path))
        folder = tmp_path/'TestVault'
        (folder/'.obsidian').mkdir(parents=True)
        rt.store.put('obsidian_vault','TestVault')
        assert not (folder/'testing.md').exists()
        assert (await rt.tasks._run(fixed,fixed['steps'][0]))['status']=='done'
        assert 'test note' in (folder/'testing.md').read_text()
        with pytest.raises(ValueError):
            await rt.tasks._run(fixed,fixed['steps'][0])
        with pytest.raises(ValueError):
            vault.create(rt.store,dict(filename='../escape.md'))
    finally:
        await rt.close()


@pytest.mark.parametrize("provider",["google","microsoft"])
def test_private_accounts(tmp_path,monkeypatch,provider):
    from server.thoth import integrations as api
    monkeypatch.setenv("THOTH_VAULT_ROOT",str(tmp_path))
    store=Runtime(88,tmp_path).store
    for label in ("one","two"):
        api.select(store,provider,label,token={"email":label,"access_token":"private","refresh_token":"hidden"})
    def current():
        catalog=api.catalog(store)
        assert "hidden" not in str(catalog) and "private" not in str(catalog)
        assert [p["id"] for p in catalog["providers"]]==["google","obsidian","github","microsoft","overleaf"]
        return next(p for p in catalog["providers"] if p["id"]==provider)
    assert current()["active"]=="two"
    api.select(store,provider,"one")
    assert current()["active"]=="one"
    api.select(store,provider,"one",remove=True)
    assert current()["accounts"]==["two"] and not current()["active"]
    with pytest.raises(HTTPException): api.select(store,provider,"missing")


def test_owner_folders(tmp_path,monkeypatch):
    from server.thoth import integrations as api
    monkeypatch.setenv("THOTH_VAULT_ROOT",str(tmp_path))
    store=Runtime(88,tmp_path).store
    (tmp_path/"Personal"/".obsidian").mkdir(parents=True)
    (tmp_path/"Personal"/"hello.md").write_text("test")
    (tmp_path/"proxy").symlink_to(tmp_path/"Personal")
    folder=tmp_path/"Paper"/".git"
    folder.mkdir(parents=True)
    (folder/"config").write_text('[remote "origin"]\nurl = https://git:private@git.overleaf.com/'+'a'*24)
    for provider,label in [("obsidian","Personal"),("overleaf","Paper")]:
        api.select(store,provider,label)
        rows=asyncio.run(api.resources(store,provider))
        assert len(rows)==1 and "private" not in str(rows)
    assert "proxy" not in str(api.catalog(store))


def test_single_use_google_state(tmp_path,monkeypatch):
    from server.thoth import google
    rt=Runtime(88,tmp_path)
    monkeypatch.setattr(google,"CLIENT_ID","test-only")
    monkeypatch.setattr(google,"CLIENT_SECRET","test-only")
    monkeypatch.setattr(google,"exchange",lambda code,redirect,verifier: {"email":"test","refresh_token":"private"})
    start=asyncio.run(gateway.google_start(rt))
    for state,ok in [("a"*32,False),(start["state"],True),(start["state"],False)]:
        body=gateway.GoogleCode(state=state,code="example")
        if ok:
            assert asyncio.run(gateway.google_code(body,rt))["account"]=="test"
        else:
            with pytest.raises(HTTPException): asyncio.run(gateway.google_code(body,rt))


def test_reports_defer_during_interactive_work(monkeypatch):
    from server.thoth import inference
    from server.v1.edge_codex import complete, CodexBusy
    monkeypatch.setenv("THOTH_CHAT_TRANSPORT","ollama")
    monkeypatch.setattr(inference, "_last_turn", float("-inf"))
    assert not inference.owner_recent()
    inference.interactive()
    with pytest.raises(CodexBusy):
        asyncio.run(complete("Report",background=True))


def test_google_pkce_concurrent_devices(tmp_path,monkeypatch):
    import base64, hashlib
    from urllib.parse import urlsplit, parse_qs
    from server.thoth import google, integrations
    rt=Runtime(88,tmp_path)
    monkeypatch.setattr(google,"CLIENT_ID","thothcraft-desktop")
    monkeypatch.setattr(google,"CLIENT_SECRET","")
    sessions = [asyncio.run(gateway.google_start(rt, port)) for port in (53682,57823)]
    assert sessions[0]["state"] != sessions[1]["state"]
    seen = []
    def exchange(code,redirect,verifier):
        code = code[-1]
        session = sessions[int(code)]
        query = parse_qs(urlsplit(session["auth_url"]).query)
        assert verifier not in str(session)
        assert query["code_challenge_method"] == ["S256"]
        assert query["redirect_uri"] == [redirect] == [session["redirect_uri"]]
        digest = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).decode().rstrip("=")
        assert query["code_challenge"] == [digest]
        assert verifier not in seen
        seen.append(verifier)
        return {"email":"test"+code,"refresh_token":"fake"}
    monkeypatch.setattr(google,"exchange",exchange)
    for i in (1,0):
        body=gateway.GoogleCode(state=sessions[i]["state"],code="mock"+str(i))
        assert asyncio.run(gateway.google_code(body,rt))["account"]=="test"+str(i)
    assert set(integrations.accounts(rt.store,"google"))=={"test0","test1"}
    assert rt.store.get("google_pending")=={}


def test_service_collections_are_scoped(tmp_path,monkeypatch):
    from server.thoth import integrations as api
    from urllib.parse import parse_qs, urlsplit
    store=Runtime(88,tmp_path).store
    monkeypatch.setenv("THOTH_VAULT_ROOT",str(tmp_path))
    root=tmp_path/"My vault"
    (root/".obsidian").mkdir(parents=True)
    (root/"Deep").mkdir()
    (root/"Deep"/"A & B.md").touch()
    (root/"Deep"/"Board.canvas").touch()
    (root/"Deep"/"Book.base").touch()
    (root/".obsidian"/"ignore.md").touch()
    (root/"linked.md").symlink_to(root/"Deep"/"A & B.md")
    api.select(store,"obsidian",root.name)
    for group,filename in (("files","A & B.md"),("canvas","Board.canvas"),("bases","Book.base")):
        rows=asyncio.run(api.resources(store,"obsidian",group,root.name))
        assert [r["name"] for r in rows]==["Deep/"+filename]
        assert parse_qs(urlsplit(rows[0]["url"]).query)["file"]==["Deep/"+filename]
    for group,owner in (("calendar",""),("files","Other")):
        with pytest.raises(HTTPException):
            asyncio.run(api.resources(store,"obsidian",group,owner))
    for provider in ("google","microsoft","github"):
        for group in api.COLLECTIONS[provider]:
            url,*_=api.endpoint(provider,group,"test")
            assert urlsplit(url).hostname in ("www.googleapis.com","graph.microsoft.com","api.github.com")
    assert "singleEvents=true" in api.endpoint("google","calendar","test")[0]
    assert "spreadsheet" in api.endpoint("google","sheets","test")[0]
    assert "special/documents" in api.endpoint("microsoft","documents","test")[0]
    assert "is%3Apr" in api.endpoint("github","pulls","test")[0]


@pytest.mark.parametrize("prompt,expected", [
    ('Create a Google Doc called "Upload my code to Drive"', ['docs.create']),
    ('Make a new Google Sheet titled “Edit my Google Doc”', ['sheets.create']),
    ("Update my Google Doc with 'create a new sheet'", ['docs.update']),
    ('Append a row to the existing spreadsheet', ['sheets.update']),
    ('Copy report.txt to Drive', ['drive.upload']),
    ('Grade this rubric and upload the results to Drive', ['mark.upload']),
])
def test_restrict_action_catalog(monkeypatch, prompt, expected):
    from server.thoth import inference, dispatch
    monkeypatch.setattr(dispatch, "route", lambda *_: {"mode": "task"})
    def compose(_prompt, inputs, schema):
        assert list(inputs["templates"]) == expected
        assert schema["properties"]["blocks"]["maxItems"] == 1
        op = expected[0]
        field = next(iter(tasks.TEMPLATES[op]["params"]))
        return {"title":"test","blocks":[{"template":op,"params":{field:"test"}}]}
    monkeypatch.setattr(inference, "structured", compose)
    assert tasks.plan_blocks(prompt)["blocks"][0]["template"] == expected[0]


@pytest.mark.parametrize("prompt", [
    "Don't create a file called testing.md in Obsidian.",
    "How do I create testing.md in Obsidian?",
    "Did you create testing.md in Obsidian?",
    "Show me how to create testing.md in Obsidian.",
])
def test_no_note_on_question_or_negation(monkeypatch,prompt):
    from server.thoth import dispatch
    monkeypatch.setattr(dispatch, "route", lambda *_: {"mode":"task"})
    assert tasks.plan_blocks(prompt)["mode"] == "reply"


@pytest.mark.asyncio
async def test_personal_task_inbox_survives_city_proposals(tmp_path):
    rt = Runtime(1, tmp_path)
    try:
        owner = rt.tasks.create('obsidian.create', {'filename':'hello.md','body':'test'},
                                source='android',autostart=False)
        for _ in range(4):
            rt.tasks.create('city.policy', {'title':'City proposal','proposal':'p','cost':'5','details':'test'},
                            source='city',autostart=False)
        rt.tasks.create('system.check', {'operation':'uptime'},source='verification',autostart=False)
        result = rt.tasks.inbox(per_group=2)
        assert [t['id'] for t in result if t['inbox']=='mine'] == [owner['id']]
        assert sum(t['inbox']=='city' for t in result)==2
        assert sum(t['inbox']=='history' for t in result)==1
    finally:
        await rt.close()


def test_owner_live_reference(tmp_path, monkeypatch):
    from server.thoth import live_reference as ref, dispatch
    from types import SimpleNamespace
    rt = Runtime(37, tmp_path)
    rt.tasks.create('agent.task', {'prompt':'private body'}, title='Review notebook', source='android', autostart=False)
    rt.tasks.create('agent.task', {'prompt':'other'}, title='Minecraft decision', source='city', autostart=False)
    owner = SimpleNamespace(scopes={'timeline:read','thoth:read'})
    monkeypatch.setattr(ref,'recent',lambda uid,q: {'owner':uid,'label':'Empty'})
    q='Which tasks are pending and what does my room timeline say?'
    result=asyncio.run(ref.reference(rt,q,owner))
    assert result=={'recent_tasks':[{'title':'Review notebook','status':'pending_approval'}], 'timeline':{'owner':37,'label':'Empty'}}
    assert asyncio.run(ref.reference(rt,q,SimpleNamespace(auth_scopes=['thoth:delegate'])))=={}
    assert asyncio.run(ref.reference(rt,'Hello',owner))=={}
    monkeypatch.setattr(dispatch,'route',lambda text,context:{'mode':'task','reply':''})
    assert asyncio.run(gateway.chat(gateway.ChatRequest(text=q),rt,owner))['mode']=='reply'
    assert len(rt.tasks.list())==2
    rt.store.put('persona',dict(memory_read=False))
    assert asyncio.run(ref.reference(rt,q,owner))=={}
    rt.store.db.close()


def test_direct_status_replies_do_not_drop_the_value():
    from server.thoth.live_reference import status_reply
    event = {'time':'2026-12-25T01:23:45Z', 'label':'Room empty'}
    data = {'timeline':{'latest_in_last_hour':{'occupancy':event}}}
    question = 'What is the most recent Room1 occupancy in my timeline?'
    report = status_reply(question, data)
    assert event['time'] in report and event['label'] in report
    assert status_reply(question, {}) is None
    assert status_reply(question, {'timeline':'temporarily unavailable'}) is None
    assert status_reply('Why was the room empty just now?', data) is None
    assert 'No watch' in status_reply('What is my latest watch activity?', data)


def test_voice_evidence_is_limited_to_ticket_scopes(tmp_path):
    from server.thoth import voice, live_reference
    rt = Runtime(37, tmp_path)
    ticket = voice.issue(rt, 'mobile', ('thoth:read',))['ticket']
    session = voice.Session(None, rt, *rt.tickets[ticket][1:])
    assert live_reference.allows(session, 'thoth:read')
    assert not live_reference.allows(session, 'timeline:read')
    assert not live_reference.allows(voice.Session(None, rt, 'mobile'),'timeline:read')
    rt.store.db.close()


def test_synthesized_wave_size_is_actual_pcm(monkeypatch):
    from server import local_media
    import wave, io
    from types import SimpleNamespace
    raw = io.BytesIO()
    with wave.open(raw, 'wb') as w:
        w.setparams((1, 2, 22050, 0, 'NONE', ''))
        w.writeframes(b'\1\0'*320)
    data = bytearray(raw.getvalue())
    data[4:8] = data[40:44] = (0x7ffff000).to_bytes(4,'little')
    monkeypatch.setattr(local_media.subprocess, 'run', lambda *a,**k: SimpleNamespace(stdout=bytes(data)))
    fixed = local_media.synthesize('test')
    assert int.from_bytes(fixed[4:8],'little') == len(fixed)-8
    with wave.open(io.BytesIO(fixed)) as w:
        assert w.getnframes() == 320 and w.readframes(321) == b'\1\0'*320


@pytest.mark.asyncio
async def test_voice_status_is_answered_from_current_reading(tmp_path):
    from server.thoth.conversation import Turn
    rt = Runtime(37, tmp_path)
    turn = Turn(turn_id='voice-status',text='What is the latest room occupancy? Is the room empty or occupied?')
    live = {'timeline':{'latest_in_last_hour':{'occupancy':{'time':'2026-12-25T07:14:00Z','label':'Room empty'}}}}
    rt.conversation.submit(turn,evidence=live,spoken=True)
    reply = await asyncio.wait_for(rt.conversation.wait(turn.turn_id), 2)
    assert 'Room empty' in reply and '07:14:00' in reply
    await rt.close()


@pytest.mark.asyncio
async def test_recording_only_persists_text_on_owner_opt_in(monkeypatch):
    from contextlib import nullcontext
    from types import SimpleNamespace
    from server import edge
    from server.v1 import edge_timeline, app_compat
    from server.thoth import voice
    async def read(*args):
        return b'example-audio'
    monkeypatch.setattr(edge,'bounded_body', read)
    monkeypatch.setattr(app_compat,'_local_owner',lambda u:u.userId==37)
    monkeypatch.setattr(voice,'transcribe',lambda data:'Test words')
    saved=[]
    monkeypatch.setattr(edge_timeline,'SessionLocal',SimpleNamespace(begin=lambda:nullcontext(None)))
    monkeypatch.setattr(edge_timeline,'record',lambda db,owner,rows:saved.append((owner,rows[0])))
    user=SimpleNamespace(userId=37,auth_scopes=['timeline:write'])
    req=SimpleNamespace(headers={})
    assert await gateway.transcript(req,None,user)=={'text':'Test words'}
    assert not saved
    req.headers['X-Thoth-Timeline-Speech']='invalid'
    with pytest.raises(HTTPException) as err:
        await gateway.transcript(req,None,user)
    assert err.value.status_code == 422
    req.headers['X-Thoth-Timeline-Speech']='dafd48b6-32c5-405c-98d8-3f7dc4480fc9'
    for other in (SimpleNamespace(userId=37,scopes=[]),SimpleNamespace(userId=38)):
        with pytest.raises(HTTPException):
            await gateway.transcript(req,None,other)
    assert not saved
    await gateway.transcript(req,None,user)
    assert saved[0][0]==37 and saved[0][1].detail=='Test words'
    assert saved[0][1].kind=='audio' and saved[0][1].id.startswith('speech:')
    monkeypatch.setattr(voice,'transcribe',lambda data:' ')
    await gateway.transcript(req,None,user)
    assert len(saved)==1
