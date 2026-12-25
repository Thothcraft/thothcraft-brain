"""Isolated local computer-use graph. One request at a time over anonymous pipes."""
import asyncio
import json
import sys
from urllib.parse import urlsplit
import ipaddress

# Framework output is never part of the protocol. No screenshots, prompts,
# device credentials or model replies are passed through the graph tracer.
protocol = sys.stdout
sys.stdout = sys.stderr
import httpx
from openjiuwen.core.workflow import Workflow, Start, End, WorkflowComponent
from openjiuwen.core.session.workflow import create_workflow_session


async def execute(request, client):
    state = {}
    class Observe(WorkflowComponent):
        async def invoke(self, inputs, session, context):
            url = urlsplit(request['url'])
            host = url.hostname
            if (url.scheme not in ('http','https') or url.username or url.query or url.fragment
                    or url.path != '/api/chat' or not host):
                raise ValueError('Invalid local endpoint')
            if host not in ('host.docker.internal', 'localhost'):
                addr = ipaddress.ip_address(host)
                if not addr.is_private or addr.is_multicast or addr.is_unspecified or addr.is_link_local:
                    raise ValueError('Only local inference is supported')
            if request['mode'] not in ('act','verify') or not request['image']:
                raise ValueError('Missing observation')
            return {'ready':True}

    class Infer(WorkflowComponent):
        async def invoke(self, inputs, session, context):
            if not inputs['ready']:
                raise ValueError('Invalid observation')
            body = {'model':request['model'], 'think':False, 'stream':False,
                    'keep_alive':'30m', 'format':request['schema'],
                    'options':{'temperature':0,'num_ctx':8192,'num_predict':200},
                    'messages':[{'role':'system','content':request['system']},
                                {'role':'user','content':request['prompt'],'images':[request['image']]}]}
            response = await client.post(request['url'], json=body)
            response.raise_for_status()
            data = response.json()
            if data.get('done_reason') == 'length':
                raise ValueError('Incomplete model response')
            state['answer'] = json.loads(data['message']['content'])
            return {'received':True}

    class Review(WorkflowComponent):
        async def invoke(self, inputs, session, context):
            answer = state['answer']
            if not inputs['received'] or not isinstance(answer, dict):
                raise ValueError('Expected structured output')
            if request['mode'] == 'verify':
                if set(answer) != {'passed','evidence'} or type(answer['passed']) is not bool or not isinstance(answer['evidence'],str):
                    raise ValueError('Invalid evidence')
            elif answer.get('action') not in ('click','key','type','scroll','wait','blocked','done'):
                raise ValueError('Unknown computer action')
            return {'checked':True}

    graph = Workflow()
    graph.set_start_comp('start',Start(),inputs_schema={'run':'${run}'})
    graph.add_workflow_comp('observe',Observe(),inputs_schema={'run':'${start.run}'})
    graph.add_workflow_comp('infer',Infer(),inputs_schema={'ready':'${observe.ready}'})
    graph.add_workflow_comp('review',Review(),inputs_schema={'received':'${infer.received}'})
    graph.set_end_comp('end',End(),inputs_schema={'checked':'${review.checked}'})
    for left,right in zip(('start','observe','infer','review'),('observe','infer','review','end')):
        graph.add_connection(left,right)
    result = await graph.invoke({'run':1},create_workflow_session())
    if result.result['output']['checked'] is not True:
        raise ValueError('Workflow did not complete')
    return state['answer']


async def main():
    async with httpx.AsyncClient(timeout=115,trust_env=False,follow_redirects=False) as client:
        for line in sys.stdin.buffer:
            try:
                data = await execute(json.loads(line),client)
                reply = {'data':data}
            except Exception as exc:
                reply = {'error':type(exc).__name__}
            print(json.dumps(reply),file=protocol,flush=True)


if __name__ == '__main__':
    asyncio.run(main())
