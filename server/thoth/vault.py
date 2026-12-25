"""Owner-selected local Obsidian vaults. Only create new Markdown notes at the vault root."""
import os
import re
from pathlib import Path


def available():
    base = Path(os.getenv('THOTH_VAULT_ROOT', '/host/Thothcraft'))
    if not base.is_dir():
        return {}
    return {p.name:p for p in base.iterdir() if not p.name.startswith('.') and not p.is_symlink()
            and p.is_dir() and (p/'.obsidian').is_dir() and not (p/'.obsidian').is_symlink()}


def plan(text):
    if not re.search(r'\bobsidian\b', text, re.I):
        return None
    if not re.search(r'\b(create|make|add|write|save)\b', text, re.I):
        return None
    names = re.findall(r'(?<![\w./\\-])([\w-]{1,120}\.md)\b', text, re.I)
    if len(names)!=1 or re.search(r'\b(delete|replace|overwrite|upload|share|email|publish|send)\b',text,re.I):
        return {'mode':'reply','reply':'Which single new Markdown file should I create in your Obsidian vault?'}
    name = names[0]
    explicit = re.search(r'(?:containing|with (?:the )?(?:text|content)|write)\s+["“](.+?)["”]',text,re.I|re.S)
    body = explicit.group(1) if explicit else ''
    if not body and re.search(r'\b(something|sample|test content)\b',text,re.I):
        body = '# '+name[:-3].replace('-', ' ').title()+'\n\nThis is a test note created with Thothcraft.\n'
    if not body and re.search(r'\b(containing|content|write|about|include)\b',text,re.I):
        return {'mode':'reply','reply':'What text should I put in '+name+'? You can put it in quotation marks.'}
    return {'mode':'task','title':'Create '+name+' in Obsidian',
            'blocks':[{'template':'obsidian.create','params':{'filename':name,'body':body}}]}


def create(store,spec):
    name, body = spec.get('filename',''),spec.get('body','')
    if not re.fullmatch(r'[\w-]{1,120}\.md',name,re.I) or not isinstance(body,str) or len(body)>32000:
        raise ValueError('Use a simple Markdown filename and a short note.')
    vault = store.get('obsidian_vault','')
    path = available().get(vault)
    if not path:
        raise ValueError('Select a vault in Settings → Integrations → Obsidian, then retry.')
    data = body.encode()
    directory = os.open(path,os.O_DIRECTORY|os.O_NOFOLLOW|os.O_RDONLY)
    try:
        try:
            file = os.open(name,os.O_CREAT|os.O_EXCL|os.O_NOFOLLOW|os.O_RDWR,0o640,dir_fd=directory)
        except FileExistsError:
            raise ValueError('That note already exists. No file was overwritten.') from None
        with os.fdopen(file,'w+b') as f:
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
            f.seek(0)
            if f.read()!=data:
                raise IOError('Note readback failed')
        os.fsync(directory)
    finally:
        os.close(directory)
    return {'status':'done','output':name,'verified':f'Checked {len(data)} bytes in {vault}/{name}'}
