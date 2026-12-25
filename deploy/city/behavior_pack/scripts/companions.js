// Each avatar belongs to a Bedrock player, never to a shared Brain account.
const tag = 'tc_personal_thoth';
const key = 'tc.companion.owner';
const lastPlace = 'tc.dream.place';
const lastCheck = 'tc.dream.checked';
const places = [['the Grand Library',-47,-151],['the council',0,-117],['the pyramid',0,-332],['the guest palace',147,203],['the academy',147,40],['the family gardens',-147,74],['the south gate',0,216]];

export function landmark(location) {
  let best = Infinity, name = 'the city';
  for (const [label,x,z] of places) {
    const distance = Math.hypot(location.x-x,location.z-z);
    if (distance < best) { best=distance; name=label; }
  }
  return name;
}

export function meet(player, entity) {
  if (!entity.hasTag(tag)) return false;
  if (entity.getDynamicProperty(key) !== player.id) {
    player.sendMessage('§6'+entity.nameTag+'§r · Welcome, traveler. Your own Thoth remembers your journey.');
    return true;
  }
  const previous = player.getDynamicProperty(lastPlace);
  const here = landmark(player.location);
  player.setDynamicProperty(lastPlace,here);
  player.sendMessage('§6Thoth§r · '+(previous ? 'We last met near '+previous+'. ' : '')+'We are near '+here+'. How did you get here? Are you dreaming now?');
  return true;
}

export function syncCompanions(dim, players, safe, now = Date.now()) {
  const present = new Map(players.filter(p=>p.dimension.id==='minecraft:overworld').map(p=>[p.id,p]));
  const seen = new Set();
  for (const e of dim.getEntities({tags:[tag]})) {
    const id = e.getDynamicProperty(key);
    const player = present.get(id);
    if (!player || seen.has(id) || Math.hypot(e.location.x-player.location.x,e.location.z-player.location.z)>24) {
      e.remove();
      continue;
    }
    seen.add(id);
  }
  for (const p of present.values()) {
    if (!seen.has(p.id)) {
      for (const [x,z] of [[2,0],[-2,0],[0,2],[0,-2]]) {
        const pos={x:Math.floor(p.location.x)+x+.5, y:Math.floor(p.location.y),z:Math.floor(p.location.z)+z+.5};
        if (!safe(dim,pos)) continue;
        const e=dim.spawnEntity('minecraft:villager_v2',pos);
        e.addTag(tag);
        e.setDynamicProperty(key,p.id);
        e.nameTag=p.name+'’s Thoth';
        break;
      }
    }
    if (p.getDynamicProperty('tc.dream.muted')===true) continue;
    const last=p.getDynamicProperty(lastCheck);
    if (typeof last!=='number') {p.setDynamicProperty(lastCheck,now);continue;}
    if (now-last<90*60000) continue;
    p.setDynamicProperty(lastCheck,now);
    p.sendMessage('§6Thoth§r · We are near '+landmark(p.location)+'. Are you dreaming now?');
    p.playSound('block.bell.hit');
  }
}
