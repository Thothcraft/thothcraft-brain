#!/usr/bin/env python3
"""Install to an unused BDS world from a user-supplied NEW Flat .mcworld/folder.
Does not download Minecraft, install system software, start the server or replace a world."""
import argparse,json,shutil,zipfile,re,sys
from pathlib import Path
def extract_safe(z,d):
    for i in z.infolist():
        target=(d/i.filename).resolve()
        if not target.is_relative_to(d.resolve()):raise ValueError("Unsafe archive entry: "+i.filename)
    z.extractall(d)
def properties(path,updates):
    lines=path.read_text().splitlines() if path.exists() else []
    found=set();result=[]
    for line in lines:
        k=line.split("=",1)[0].strip()
        if k in updates and "=" in line:
            if k not in found:result.append(k+"="+updates[k]);found.add(k)
        else:result.append(line)
    result.extend(k+"="+v for k,v in updates.items() if k not in found)
    path.write_text("\n".join(result)+"\n")
def main():
    ap=argparse.ArgumentParser();ap.add_argument("--bds-dir",required=True);ap.add_argument("--flat-world",required=True,help="Fresh empty Flat .mcworld export or world directory, NOT an existing played world");ap.add_argument("--pack",required=True);ap.add_argument("--level-name",default="TwoHorizonsLiving");ap.add_argument("--confirm-new-flat",action="store_true");a=ap.parse_args()
    if not a.confirm_new_flat:sys.exit("Run only on a new empty Flat world; add --confirm-new-flat.")
    if not re.fullmatch(r"[A-Za-z0-9_-]{1,50}",a.level_name):sys.exit("Invalid world name.")
    bds=Path(a.bds_dir).resolve();src=Path(a.flat_world).resolve();pack=Path(a.pack).resolve();dst=bds/"worlds"/a.level_name;pd=bds/"behavior_packs"/"thoth_living_city"
    if not (bds/"bedrock_server").exists():sys.exit("Official BDS binary not found.")
    if dst.exists() or pd.exists():sys.exit("Target world or pack already exists. Refusing to overwrite.")
    # Validate before writes, then stage both paths.
    with zipfile.ZipFile(pack) as z:
        m=json.loads(z.read("manifest.json"))
        assert m["header"]["name"].startswith("City of Two Horizons")
        pid=m["header"]["uuid"];version=m["header"]["version"]
    if src.is_dir():
        if not (src/"level.dat").is_file() or not (src/"db").is_dir():sys.exit("Not a Bedrock world folder.")
    else:
        with zipfile.ZipFile(src) as z:
            names=z.namelist()
            if "level.dat" not in names or not any(x.startswith("db/") for x in names):sys.exit("Expected a .mcworld with level.dat and db/ at root.")
    dst.parent.mkdir(parents=True,exist_ok=True); pd.parent.mkdir(parents=True,exist_ok=True)
    dst.mkdir();pd.mkdir()
    try:
        if src.is_dir():shutil.copytree(src,dst,dirs_exist_ok=True)
        else:
            with zipfile.ZipFile(src) as z:extract_safe(z,dst)
        with zipfile.ZipFile(pack) as z:extract_safe(z,pd)
        f=dst/"world_behavior_packs.json";old=json.loads(f.read_text()) if f.exists() else []
        if not isinstance(old,list):raise ValueError("Invalid existing world_behavior_packs.json")
        if old:raise ValueError("Use a fresh blank Flat world with no active behavior packs.")
        f.write_text(json.dumps([{"pack_id":pid,"version":version}],indent=2)+"\n")
        props=bds/"server.properties";backup=bds/"server.properties.before-thoth"
        if props.exists() and not backup.exists():shutil.copy2(props,backup)
        properties(props,{"level-name":a.level_name,"gamemode":"adventure","force-gamemode":"true","allow-cheats":"true","online-mode":"true","allow-list":"true","default-player-permission-level":"member","tick-distance":"4","view-distance":"10","max-players":"4","content-log-file-enabled":"true"})
    except Exception:
        # Only remove the brand-new staging directories created by this invocation.
        shutil.rmtree(dst);shutil.rmtree(pd);raise
    print("Installed:",dst,pd)
    print("Start edge_bridge.py, allowlist add <your XBox gamertag>, join the server, run 'function city/build' in server console.")
if __name__=="__main__":main()
