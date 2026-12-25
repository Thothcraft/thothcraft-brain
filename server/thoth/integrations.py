"""Owner connections. Clients receive account labels and resource links, never bearer tokens."""
import asyncio
import configparser
import os
from pathlib import Path
import re
import time
import uuid
from urllib.parse import quote, urlencode, urlsplit
from datetime import datetime, timezone

import httpx
from fastapi import HTTPException

from . import google, vault

SERVICES = {
    "google": ("Google", "Drive and Calendar access. Open other services in your browser.", {
        "Drive":"drive.google.com", "Docs":"docs.google.com/document/", "Sheets":"sheets.google.com",
        "Slides":"slides.google.com", "Forms":"forms.google.com", "Gmail":"mail.google.com",
        "Calendar":"calendar.google.com", "Meet":"meet.google.com", "Chat":"chat.google.com",
        "Contacts":"contacts.google.com", "Photos":"photos.google.com", "Keep":"keep.google.com",
        "Tasks":"tasks.google.com", "Maps":"maps.google.com", "YouTube":"www.youtube.com", "Classroom":"classroom.google.com",
        "Scholar":"scholar.google.com","Sites":"sites.google.com","Groups":"groups.google.com","Cloud Console":"console.cloud.google.com",
        "Firebase":"console.firebase.google.com", "Apps Script":"script.google.com", "Colab":"colab.research.google.com", "All products":"about.google/products/"}),
    "obsidian": ("Obsidian", "Use Obsidian Headless Sync on the Brain, then select the synced vault here to create Markdown notes.", {
        "Help":"help.obsidian.md", "Sync":"obsidian.md/sync", "Publish":"obsidian.md/publish", "Plugins":"obsidian.md/plugins", "Themes":"obsidian.md/themes", "Account":"obsidian.md/account",
        "Community":"forum.obsidian.md"}),
    "github": ("GitHub", "Browse public repositories for the linked GitHub account.", {
        "Repositories":"github.com/dashboard", "Issues":"github.com/issues", "Pull requests":"github.com/pulls",
        "Projects":"github.com/dashboard/my-projects", "Notifications":"github.com/notifications",
        "Codespaces":"github.com/codespaces", "Gists":"gist.github.com", "Marketplace":"github.com/marketplace","Organizations":"github.com/settings/organizations",
        "Discussions":"github.com/discussions","Copilot":"github.com/copilot","Explore":"github.com/explore",
        "Actions":"github.com/features/actions","Security":"github.com/security","Packages":"github.com/features/packages"}),
    "microsoft": ("Microsoft", "Browse files from the selected OneDrive account.", {
        "OneDrive":"onedrive.live.com", "Outlook":"outlook.live.com", "Calendar":"outlook.office.com/calendar/",
        "Word":"word.cloud.microsoft", "Excel":"excel.cloud.microsoft", "PowerPoint":"powerpoint.cloud.microsoft",
        "OneNote":"www.onenote.com", "Teams":"teams.microsoft.com", "SharePoint":"www.microsoft365.com/launch/sharepoint",
        "To Do":"to-do.office.com", "Forms":"forms.office.com", "Planner":"planner.cloud.microsoft","Loop":"loop.cloud.microsoft","Azure":"portal.azure.com",
        "Power BI":"app.powerbi.com","Power Automate":"make.powerautomate.com","Power Apps":"make.powerapps.com",
        "Copilot":"copilot.microsoft.com","All apps":"www.microsoft365.com/apps"}),
    "overleaf": ("Overleaf", "Select an Overleaf Git checkout inside the Brain’s Thothcraft folder.", {
        "Projects":"www.overleaf.com/project", "Templates":"www.overleaf.com/latex/templates",
        "Documentation":"docs.overleaf.com", "Account":"www.overleaf.com/user/settings",
        "LaTeX help":"www.overleaf.com/learn", "Gallery":"www.overleaf.com/gallery", "Tutorials":"www.overleaf.com/learn/latex/Tutorials"}),
}

COLLECTIONS = {
    "google": {"files":"Drive", "docs":"Docs", "sheets":"Sheets", "slides":"Slides",
               "forms":"Forms", "starred":"Starred", "calendar":"Upcoming events"},
    "microsoft": {"files":"OneDrive", "documents":"Documents", "pictures":"Pictures"},
    "github": {"files":"Repositories", "starred":"Stars", "issues":"My issues", "pulls":"My pull requests"},
    "obsidian": {"files":"Notes", "canvas":"Canvases", "bases":"Bases"},
    "overleaf": {"files":"Open project", "tex":"Source files", "bib":"Bibliographies"},
}


def local_files(root, extension):
    # Skip app state, Git metadata, symlink targets and unrelated folders.
    found = []
    for folder, dirs, names in os.walk(root, followlinks=False):
        dirs[:] = sorted(d for d in dirs if not d.startswith(".") and not (Path(folder)/d).is_symlink())
        for name in sorted(names):
            path = Path(folder)/name
            if name.startswith(".") or not name.lower().endswith(extension) or path.is_symlink() or not path.is_file():
                continue
            found.append(path.relative_to(root).as_posix())
            if len(found) >= 80:
                return found
    return found


def endpoint(provider, collection, account):
    if provider == "google":
        if collection == "calendar":
            query = urlencode({"timeMin":datetime.now(timezone.utc).isoformat(), "singleEvents":"true",
                               "orderBy":"startTime", "maxResults":40, "fields":"items(summary,htmlLink,start)"})
            return "https://www.googleapis.com/calendar/v3/calendars/primary/events?"+query,"items","summary","htmlLink"
        kind = {"docs":"document","sheets":"spreadsheet","slides":"presentation","forms":"form"}.get(collection)
        query = "trashed = false"
        if kind:
            query += " and mimeType = 'application/vnd.google-apps."+kind+"'"
        if collection == "starred":
            query += " and starred = true"
        return google.API+"?"+urlencode({"q":query,"pageSize":40,"fields":"files(name,webViewLink)",
                                        "orderBy":"modifiedTime desc"}),"files","name","webViewLink"
    if provider == "github":
        if collection in ("issues","pulls"):
            query = "author:"+account+" is:"+("pr" if collection=="pulls" else "issue")
            return "https://api.github.com/search/issues?"+urlencode({"q":query,"per_page":40,"sort":"updated"}),"items","title","html_url"
        route = "user/starred?per_page=40" if collection=="starred" else "user/repos?visibility=public&sort=updated&per_page=40"
        return "https://api.github.com/"+route,None,"full_name","html_url"
    if provider == "microsoft":
        path = "root" if collection=="files" else "special/"+collection
        return "https://graph.microsoft.com/v1.0/me/drive/"+path+"/children?$top=40&$select=name,webUrl","value","name","webUrl"
    raise ValueError("Unsupported service")


MS = "https://login.microsoftonline.com/common/oauth2/v2.0/"
GH = "https://github.com/login/"
DEVICE = {"github": (GH+"device/code", GH+"oauth/access_token", "read:user"),
          "microsoft": (MS+"devicecode", MS+"token", "offline_access User.Read Files.Read")}


def projects():
    base = Path(os.getenv("THOTH_VAULT_ROOT", "/host/Thothcraft"))
    result = {}
    if not base.is_dir():
        return result
    for path in base.iterdir():
        config = path/".git"/"config"
        if path.name.startswith(".") or path.is_symlink() or (path/".git").is_symlink() or config.is_symlink():
            continue
        try:
            if not config.is_file() or config.stat().st_size > 65536:
                continue
            parser = configparser.RawConfigParser()
            parser.read(config)
            origin = parser.get('remote "origin"', "url")
            match = re.fullmatch(r"https://(?:[^/@\s]+@)?git\.overleaf\.com/([a-fA-F0-9]{24})(?:\.git)?/?", origin)
            if match:
                result[path.name] = "https://www.overleaf.com/project/"+match[1]
        except (OSError, configparser.Error, UnicodeError):
            continue
    return result


def client_id(provider):
    return os.getenv("THOTH_"+provider.upper()+"_CLIENT_ID", "").strip()


def accounts(store, provider):
    items = store.get(provider+"_accounts", {})
    if provider == "google" and google.account(store):
        items[google.account(store)] = store.get("google_token")
    return items


def active(store, provider):
    if provider == "google":
        return google.account(store) or ""
    return store.get("obsidian_vault" if provider == "obsidian" else provider+"_active", "")


def select(store, provider, key, *, remove=False, token=None):
    if provider not in SERVICES or not key:
        raise HTTPException(400, "Choose a provider and account")
    local = provider in ("obsidian", "overleaf")
    items = (vault.available() if provider == "obsidian" else projects()) if local else accounts(store, provider)
    if token and not local:
        items[key] = token
    if key not in items:
        raise HTTPException(404, "Account or folder unavailable")
    selected = active(store, provider)
    if remove:
        items.pop(key)
        if selected == key:
            selected = ""
    else:
        selected = key
    if not local:
        store.put(provider+"_accounts", items)
    if provider == "google":
        store.put("google_token", items.get(selected, {}))
    else:
        store.put("obsidian_vault" if provider == "obsidian" else provider+"_active", selected)


def catalog(store):
    providers = []
    for key, (title, description, links) in SERVICES.items():
        local = key in ("obsidian", "overleaf")
        options = (vault.available() if key == "obsidian" else projects()) if local else accounts(store,key)
        selected = active(store,key)
        providers.append(dict(id=key, title=title, description=description,
            accounts=sorted(options), active=selected if selected in options else "", local=local,
            configured=bool(google.CLIENT_ID) if key=="google" else key not in DEVICE or bool(client_id(key)),
            collections=[{"id":code,"name":name} for code,name in COLLECTIONS[key].items()],
            services=[{"name":label, "url":"https://"+url} for label,url in links.items()]))
    return {"providers":providers,"google":{"connected":bool(google.account(store)),"account":google.account(store)}}


async def exchange_device(store, provider, state=None):
    if provider not in DEVICE or not client_id(provider):
        raise HTTPException(409, "Configure the OAuth client on your Brain first")
    start, finish, scope = DEVICE[provider]
    key = provider+"_pending"
    now = time.time()
    async with httpx.AsyncClient(timeout=10, headers={"Accept":"application/json"}) as client:
        if state is None:
            r = await client.post(start, data={"client_id":client_id(provider),"scope":scope})
            r.raise_for_status()
            info = r.json()
            state = uuid.uuid4().hex
            interval = max(5, int(info.get("interval",5)))
            store.put(key,dict(state=state, code=info["device_code"], expires=now+min(1200,int(info["expires_in"])),
                               interval=interval, after=now+interval))
            return dict(state=state,url=info["verification_uri"],code=info["user_code"],interval=interval)
        pending = store.get(key, {})
        if not state or pending.get("state") != state or pending["expires"] <= now:
            raise HTTPException(400,"Authorization expired")
        if pending["after"] > now:
            return {"pending":True,"interval":pending["interval"]}
        pending["after"] = now + pending["interval"]
        store.put(key,pending)
        r = await client.post(finish, data={"client_id":client_id(provider),"device_code":pending["code"],
                              "grant_type":"urn:ietf:params:oauth:grant-type:device_code"})
        info = r.json()
        if store.get(key,{}).get("state") != state:
            raise HTTPException(409,"Authorization replaced")
        if info.get("error") in ("authorization_pending","slow_down"):
            if info["error"] == "slow_down":
                pending["interval"] += 5
                pending["after"] = time.time()+pending["interval"]
                store.put(key,pending)
            return {"pending":True,"interval":pending["interval"]}
        store.put(key,{})
        if not info.get("access_token"):
            raise HTTPException(400,"Authorization declined or expired")
        ms = provider == "microsoft"
        r = await client.get("https://graph.microsoft.com/v1.0/me" if ms else "https://api.github.com/user",
                             headers={"Authorization":"Bearer "+info["access_token"]})
        r.raise_for_status()
        user = r.json()
        label = (user.get("mail") or user["userPrincipalName"]) if ms else user["login"]
        info["expires_at"] = now + info.get("expires_in",3600)-60
        select(store,provider,label,token=info)
        return {"connected":True,"account":label}


async def resources(store, provider, collection="files", expected=""):
    if collection not in COLLECTIONS.get(provider, {}):
        raise HTTPException(400,"Unknown service")
    key = active(store,provider) if provider in SERVICES else ""
    if not key:
        raise HTTPException(409,"Select an account")
    if expected and expected != key:
        raise HTTPException(409,"Account changed. Reload integrations.")
    if provider == "obsidian":
        path = vault.available().get(key)
        ext = {"files":".md", "canvas":".canvas", "bases":".base"}[collection]
        return [{"name":name,"url":"obsidian://open?"+urlencode({"vault":key,"file":name},quote_via=quote)}
                for name in await asyncio.to_thread(local_files,path,ext)] if path else []
    if provider == "overleaf":
        links = projects()
        if key not in links:
            return []
        if collection == "files":
            return [{"name":key,"url":links[key]}]
        path = Path(os.getenv("THOTH_VAULT_ROOT", "/host/Thothcraft"))/key
        return [{"name":name,"url":links[key]} for name in await asyncio.to_thread(local_files,path,"."+collection)]
    token = accounts(store,provider).get(key)
    if not token:
        raise HTTPException(409,"Reconnect this account")
    async with httpx.AsyncClient(timeout=10) as client:
        if provider in ("microsoft","google") and time.time() >= token.get("expires_at",0):
            data = dict(client_id=google.CLIENT_ID if provider=="google" else client_id(provider),
                        grant_type="refresh_token", refresh_token=token["refresh_token"])
            if provider=="google" and google.CLIENT_SECRET:
                data["client_secret"]=google.CLIENT_SECRET
            r = await client.post("https://oauth2.googleapis.com/token" if provider=="google" else MS+"token", data=data)
            r.raise_for_status()
            token.update(r.json(), expires_at=time.time()+r.json().get("expires_in",3600)-60)
            if active(store,provider)!=key or key not in accounts(store,provider):
                raise HTTPException(409,"Account changed")
            select(store,provider,key,token=token)
        url, field, title, link = endpoint(provider, collection, key)
        r = await client.get(url,headers={"Authorization":"Bearer "+token["access_token"]})
        r.raise_for_status()
        if active(store, provider) != key:
            raise HTTPException(409, "Account changed. Reload integrations.")
        rows = r.json()[field] if field else r.json()
        results = []
        for row in rows:
            address = row.get(link) or ""
            parsed = urlsplit(address)
            if parsed.scheme != "https" or not parsed.hostname or parsed.username or parsed.password:
                continue
            name = row.get(title) or row.get("name") or "Untitled"
            if collection == "calendar":
                start = row.get("start") or {}
                name = (start.get("dateTime") or start.get("date") or "")[:16].replace("T"," ")+" · "+name
            results.append({"name":name, "url":address})
        return results[:40]
