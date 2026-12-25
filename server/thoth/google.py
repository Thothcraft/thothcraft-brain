"""Google Drive for Thoth tasks: OAuth (loopback code flow) + Drive v3 REST.

Docs and Sheets go through Drive conversion/export so a single ``drive`` scope
covers every template. Use a project-owned desktop OAuth client configured on the Brain.
"""
import base64
import secrets
import hashlib
import json
import os
import time
from urllib.parse import urlencode
import httpx

CLIENT_ID = os.getenv("THOTH_GOOGLE_CLIENT_ID", "").strip()
CLIENT_SECRET = os.getenv("THOTH_GOOGLE_CLIENT_SECRET", "").strip()
REDIRECT = "http://127.0.0.1:53682/"
SCOPE = "https://www.googleapis.com/auth/drive https://www.googleapis.com/auth/calendar"
API = "https://www.googleapis.com/drive/v3/files"
UPLOAD = "https://www.googleapis.com/upload/drive/v3/files"
DOC = "application/vnd.google-apps.document"
SHEET = "application/vnd.google-apps.spreadsheet"
FOLDER = "application/vnd.google-apps.folder"


class NeedsGoogle(Exception):
    pass


def new_verifier():
    return secrets.token_urlsafe(64)


def auth_url(state, redirect, verifier):
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode("ascii")).digest()).rstrip(b"=").decode()
    return "https://accounts.google.com/o/oauth2/v2/auth?" + urlencode({
        "code_challenge": challenge, "code_challenge_method": "S256",
        "client_id": CLIENT_ID, "redirect_uri": redirect, "response_type": "code",
        "scope": SCOPE, "access_type": "offline", "prompt": "select_account consent", "state": state})


def exchange(code, redirect, verifier):
    with httpx.Client(timeout=30) as client:
        r = client.post("https://oauth2.googleapis.com/token", data={
            "code": code, "client_id": CLIENT_ID, "code_verifier": verifier,
            **({"client_secret": CLIENT_SECRET} if CLIENT_SECRET else {}),
            "redirect_uri": redirect, "grant_type": "authorization_code"})
        r.raise_for_status()
        token = r.json()
        about = client.get("https://www.googleapis.com/drive/v3/about?fields=user",
                           headers={"Authorization": "Bearer " + token["access_token"]}).json()
    token["expires_at"] = time.time() + token.get("expires_in", 3600) - 60
    token["email"] = about.get("user", {}).get("emailAddress", "")
    if not token["email"] or not token.get("refresh_token"):
        raise ValueError("Missing Google account")
    return token


def account(store):
    token = store.get("google_token")
    return token.get("email") if token and token.get("refresh_token") else None


class Drive:
    def __init__(self, store):
        self.store = store
        token = store.get("google_token")
        if not token or not token.get("refresh_token"):
            raise NeedsGoogle()
        self.token = token
        self.http = httpx.Client(timeout=120)

    def _auth(self):
        if time.time() >= self.token.get("expires_at", 0):
            r = self.http.post("https://oauth2.googleapis.com/token", data={
                "refresh_token": self.token["refresh_token"], "client_id": CLIENT_ID,
                **({"client_secret": CLIENT_SECRET} if CLIENT_SECRET else {}), "grant_type": "refresh_token"})
            if r.status_code in (400, 401):
                if account(self.store) == self.token.get("email"):
                    self.store.put("google_token", {})
                raise NeedsGoogle()
            r.raise_for_status()
            self.token.update(r.json(), expires_at=time.time() + r.json().get("expires_in", 3600) - 60)
            if account(self.store) == self.token.get("email"):
                self.store.put("google_token", self.token)
        return {"Authorization": "Bearer " + self.token["access_token"]}

    def _call(self, method, url, **kw):
        r = self.http.request(method, url, headers={**self._auth(), **kw.pop("headers", {})}, **kw)
        r.raise_for_status()
        return r

    def folder(self, name):
        if not name:
            return None
        q = f"name = '{name.replace(chr(39), chr(92) + chr(39))}' and mimeType = '{FOLDER}' and trashed = false"
        found = self._call("GET", API, params={"q": q, "fields": "files(id)"}).json()["files"]
        if found:
            return found[0]["id"]
        return self._call("POST", API, json={"name": name, "mimeType": FOLDER}).json()["id"]

    def find(self, query):
        q = query if any(op in query for op in ("=", " contains ", " in ")) else \
            f"name contains '{query.replace(chr(39), chr(92) + chr(39))}' and trashed = false"
        return self._call("GET", API, params={"q": q, "pageSize": 10, "orderBy": "modifiedTime desc",
                          "fields": "files(id,name,mimeType,size,md5Checksum,modifiedTime,webViewLink)"}).json()["files"]

    def meta(self, file_id):
        return self._call("GET", f"{API}/{file_id}", params={
            "fields": "id,name,mimeType,size,md5Checksum,modifiedTime,webViewLink"}).json()

    def upload(self, name, data, mime="application/octet-stream", parent=None, convert_to=None, file_id=None):
        metadata = {} if file_id else {"name": name}
        if convert_to and not file_id:
            metadata["mimeType"] = convert_to
        if parent and not file_id:
            metadata["parents"] = [parent]
        boundary = "thoth" + hashlib.sha1(os.urandom(8)).hexdigest()
        body = (f"--{boundary}\r\nContent-Type: application/json; charset=UTF-8\r\n\r\n{json.dumps(metadata)}\r\n"
                f"--{boundary}\r\nContent-Type: {mime}\r\n\r\n").encode() + data + f"\r\n--{boundary}--".encode()
        url = f"{UPLOAD}/{file_id}" if file_id else UPLOAD
        return self._call("PATCH" if file_id else "POST", url, content=body,
                          params={"uploadType": "multipart",
                                  "fields": "id,name,mimeType,size,md5Checksum,webViewLink"},
                          headers={"Content-Type": f"multipart/related; boundary={boundary}"}).json()

    def download(self, file_id, export=None):
        if export:
            return self._call("GET", f"{API}/{file_id}/export", params={"mimeType": export}).content
        return self._call("GET", f"{API}/{file_id}", params={"alt": "media"}).content
