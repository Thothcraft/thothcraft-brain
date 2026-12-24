"""Minimal stdlib tool adapter for Thoth; no server or model required to import."""
import json,os,urllib.request
class CityGovernor:
    def __init__(self,token=None,base="http://127.0.0.1:8769"):
        self.token=token or os.environ["THOTH_CITY_TOKEN"];self.base=base.rstrip("/")
    def _request(self,path,data=None):
        body=json.dumps(data).encode() if data is not None else None
        req=urllib.request.Request(self.base+path,data=body,headers={"Authorization":"Bearer "+self.token,"Content-Type":"application/json"},method="POST" if data is not None else "GET")
        with urllib.request.urlopen(req,timeout=5) as res:return json.load(res)
    def report(self):return self._request("/report")
    def refresh(self):return self._request("/refresh",{})
    def decide(self,proposal_id,decision):
        if decision not in ("approve","reject"):raise ValueError("Use approve or reject.")
        return self._request("/decision",{"id":proposal_id,"decision":decision})
    def address(self,text):return self._request("/address",{"text":text})
    def task(self,text):return self._request("/task",{"text":text})
    def announce(self,text):return self._request("/announce",{"text":text})
