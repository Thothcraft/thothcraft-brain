import test from 'node:test';
import assert from 'node:assert/strict';
import {syncCompanions,meet} from '../behavior_pack/scripts/companions.js';
function obj(id) {
  const data=new Map();
  return {id,name:id,dimension:{id:'minecraft:overworld'},location:{x:147,y:-54,z:203},messages:[],sounds:[],
    setDynamicProperty:(k,v)=>data.set(k,v),getDynamicProperty:k=>data.get(k),hasTag:()=>true,addTag(){},
    sendMessage(t){this.messages.push(t)},playSound(s){this.sounds.push(s)},remove(){this.removed=true}};
}
test('two players, separate avatars, personal narrative, reminders, logout',()=>{
  const a=obj('A'),b=obj('B'),avatars=[];
  const dim={getEntities:()=>avatars.filter(e=>!e.removed),spawnEntity:(_,pos)=>{let e=obj('guide');e.location=pos;avatars.push(e);return e}};
  const run=(p,t)=>syncCompanions(dim,p,()=>true,t);
  run([a,b],0);run([a,b],100);
  assert.deepEqual(avatars.map(e=>e.nameTag),['A’s Thoth','B’s Thoth']);
  meet(a,avatars[0]);meet(b,avatars[0]);
  assert.equal(b.getDynamicProperty('tc.dream.place'),undefined);
  a.location={x:-47,y:-54,z:-151};meet(a,avatars[0]);
  assert.match(a.messages.at(-1),/guest palace.*Grand Library/);
  b.setDynamicProperty('tc.dream.muted',true);
  run([a,b],5400000);run([a,b],5400001);
  assert.equal(a.sounds.length,1);assert.equal(b.sounds.length,0);
  run([a],5400100);assert.equal(dim.getEntities().length,1);
});
