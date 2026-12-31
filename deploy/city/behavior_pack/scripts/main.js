import {world,system,ScriptEventSource} from "@minecraft/server";
import {CONFIG,createState,advance,stage,living,counts,report,applyDecision,recordVisit,recordInteraction,removeCitizen,citizenDialogue,applyExternal,routine} from "./civilization.js";
const PROP="thoth.city.v1", TAG="tc_avatar", DAY=CONFIG.dayTicks;
const anchors={
 infant:[-153,52],student:[147,13],apprentice:[147,40],elder:[-147,102],
 farmer:[-54,33],artisan:[30,71],builder:[-30,71],guard:[0,224],teacher:[147,13],researcher:[147,32],official:[0,-107],caregiver:[-126,61],governor:[0,-117],
};
const guest=[147,203],homes=[[-147,1],[-147,24],[-147,71],[-147,94],[-147,124],[-137,12],[-157,12],[-137,39],[-157,39],[-137,79],[-157,79],[-137,102],[-157,102],[-137,130],[-157,130],[-147,112],[-147,87],[-147,29],[-147,65],[-147,10]];const offsets=[[0,0],[1,0],[-1,0],[0,1],[0,-1],[2,0],[-2,0],[0,2],[0,-2],[1,1],[-1,-1],[2,2],[-2,-2]];
let state=null,bank="A",tick=0,online=new Set(),lastTalk=new Map(),lastReady=false;
const warn=m=>console.warn("[TC_LOG] "+m);
function objective(name){return world.scoreboard.getObjective(name)}
function ready(){try{return objective("tc_city")?.getScore("Ready")===1}catch{return false}}
function load(){try{let b=world.getDynamicProperty(PROP+".active");if(typeof b!=="string")return null;let n=world.getDynamicProperty(PROP+"."+b+".n");if(typeof n!=="number"||n<1||n>50)throw new Error("invalid save page count");let json="";for(let i=0;i<n;i++){let p=world.getDynamicProperty(PROP+"."+b+"."+i);if(typeof p!=="string")throw new Error("missing save page");json+=p}let parsed=JSON.parse(json);if(parsed.schema!==1||!Array.isArray(parsed.citizens))throw new Error("unsupported state schema");bank=b;return parsed}catch(e){warn("restore failed; refusing to overwrite save: "+e);throw e}}
function save(){if(!state)return;let data=JSON.stringify(state),b=bank==="A"?"B":"A",n=Math.ceil(data.length/12000);if(n>50)throw new Error("state exceeded page budget");for(let i=0;i<n;i++)world.setDynamicProperty(PROP+"."+b+"."+i,data.slice(i*12000,(i+1)*12000));world.setDynamicProperty(PROP+"."+b+".n",n);world.setDynamicProperty(PROP+".active",b);bank=b}
function thothEntity(){try{return [...world.getDimension("overworld").getEntities({tags:["tc_governor"]})][0]??null}catch{return null}}
function cityReport(){if(state){let r=report(state);r.rehearsal=state.rehearsal??null;r.status="ready";r.revision=state.day;r.avatars=living(state).filter(c=>c.avatar).length;
 let thoth=state.citizens.find(c=>c.id==="THOTH");r.thoth={task:state.thothTask??null,routine:thoth?routine(thoth,tick):null};
 let e=thothEntity();if(e)r.thoth.pos=[Math.round(e.location.x*10)/10,Math.round(e.location.y*10)/10,Math.round(e.location.z*10)/10];
 console.warn("[TC_REPORT]"+JSON.stringify(r));return r}console.warn("[TC_REPORT]"+JSON.stringify({status:"not-ready"}));return null}
function stocksSync(){let obj=objective("tc_city");if(!obj||!state)return;let keys={food:"Food",treasury:"Treasury",security:"Security"};
  if(state.lastExternal){let diff={};for(const [k,n] of Object.entries(keys)){let v=obj.getScore(n);if(Number.isFinite(v))diff[k]=v-state.lastExternal[k]}applyExternal(state,diff)}
  let current={};for(const [k,n] of Object.entries(keys)){current[k]=Math.floor(state[k]);obj.setScore(n,current[k])}state.lastExternal=current;
  obj.setScore("Day",state.day);let pop=living(state).length;obj.setScore("Price",state.food<pop*2?3:state.food<pop*4?2:1);obj.setScore("Event",{"calm":0,"drought":1,"festival":2,"border threat":3}[state.event]??0);
  try{world.getDimension("overworld").runCommand("function city/beacons")}catch{}
}
function init(){if(!ready())return false;if(state)return true;state=load()??createState();tick=state.elapsedTicks??0;
 try{world.getDimension("overworld").runCommand("tickingarea add 8 -58 -125 56 -50 -57 tc_governor")}catch{}
 stocksSync();save();cityReport();warn("Living City engine initialized. "+living(state).length+" residents.");return true}
function players(){return world.getAllPlayers()}
function near(p,x,z,r){try{return p.dimension.id==="minecraft:overworld"&&Math.abs(p.location.y+54)<50&&Math.hypot(p.location.x-x,p.location.z-z)<=r}catch{return false}}
function visitSync(){let ps=players(),newOnline=new Set();for(let p of ps){newOnline.add(p.id);if(online.has(p.id))continue;
 let v=recordVisit(state,p.name);try{p.addTag("tc_visitor");let rep=objective("tc_rep");if(rep&&(rep.getScore(p)??0)<3)rep.setScore(p,3)}catch(e){warn("visitor reputation: "+e)}
 p.sendMessage("§6Welcome, honored visitor "+p.name+". §rVisit #"+v.visits+". Thoth receives visitors in the royal citadel. Your residence is at X 147, Z 203.");
 p.sendMessage("§7Speak with Thoth in the citadel — in person or by chat. What he is working on is written above his head.");
}online=newOnline;}
function placeFor(c){let activity=routine(c,tick),family=Number(c.family.slice(1))||1,a;
 if(activity==="home")a=homes[(family-1)%homes.length];
 else if(activity==="residence")a=[48,-65];
 else if(activity==="council")a=anchors.governor;
 else if(activity==="nursery")a=anchors.infant;
 else if(activity==="school")a=anchors.student;
 else if(activity==="academy")a=anchors.apprentice;
 else if(activity==="library")a=[-47,-151];
 else if(activity==="court")a=[0,155];
 else a=anchors[activity]??anchors.official;
 let hash=c.id==="THOTH"?0:Number(c.id.slice(1))||0;let o=offsets[hash%offsets.length];return {x:a[0]+o[0]+.5,y:-54,z:a[1]+o[1]+.5}}
function safeBlock(dim,l){try{let b={x:Math.floor(l.x),y:Math.floor(l.y),z:Math.floor(l.z)},foot=dim.getBlock(b),head=dim.getBlock({...b,y:b.y+1}),floor=dim.getBlock({...b,y:b.y-1});return foot?.typeId==="minecraft:air"&&head?.typeId==="minecraft:air"&&floor&&floor.typeId!=="minecraft:air"&&floor.typeId!=="minecraft:water"}catch{return false}}
function label(c){return c.id==="THOTH"?"§6Thoth — "+(state&&state.thothTask?String(state.thothTask).slice(0,48):"Governor")+"§r":c.name+" · "+(stage(c)==="adult"?c.role:stage(c))}
function syncAvatars(){let dim=world.getDimension("overworld"),ps=players(),existing=new Set();
 for(const e of dim.getEntities({tags:[TAG]})){try{let id=e.getDynamicProperty("tc.id"),c=state.citizens.find(x=>x.id===id);if(!c||!c.alive||c.id!=="THOTH"||existing.has(id)){e.remove();continue}existing.add(id);c.avatar=true;c.avatarId=e.id;e.nameTag=label(c);
 let dest=placeFor(c);if(Math.hypot(e.location.x-dest.x,e.location.z-dest.z)>24&&!ps.some(p=>near(p,e.location.x,e.location.z,24)||near(p,dest.x,dest.z,24))&&safeBlock(dim,dest)){try{e.teleport(dest)}catch{}}
}catch{}}
 // Only the governor is embodied. Every other citizen is a logical record in the
 // simulation; Thoth is the single character visitors meet in-world.
 let thoth=state.citizens.find(c=>c.id==="THOTH"&&c.alive);
 if(thoth&&!thoth.avatar&&!existing.has("THOTH")){let l=placeFor(thoth);if(safeBlock(dim,l)){
  try{let e=dim.spawnEntity("minecraft:villager_v2",l);e.addTag(TAG);e.addTag("tc_governor");e.setDynamicProperty("tc.id","THOTH");e.nameTag=label(thoth);thoth.avatar=true;thoth.avatarId=e.id}catch(err){warn("governor materialization deferred: "+err)}
 }}
}
// Coordinates come from the same anchors used by visitors and the governor.
const routes = [["South gate", anchors.guard], ["Guest house", guest],
                ["Academy", anchors.researcher], ["Citadel", anchors.governor]];
function rehearse() {
 const r = state.rehearsal;
 if (!r || r.status === "arrived") return;
 const player = players().find(p => p.name.toLowerCase() === r.player.toLowerCase());
 const [place, [x,z]] = routes[r.destination];
 const status = !player ? "waiting" : near(player,x,z,10) ? "arrived" : "walking";
 if (status !== r.status) {
  r.status = status;
  save();
  cityReport();
  if (status === "arrived") player.sendMessage("You reached the " + place + ". Look away, then read the time twice.");
 }
 if (status === "walking") player.onScreenDisplay.setActionBar(place + "   X " + x + "   Z " + z);
}
function heartbeat(){try{
 if(!init())return;
 visitSync();stocksSync();syncAvatars();rehearse();
 tick+=100;state.elapsedTicks=tick;
 if(tick>=DAY){tick-=DAY;state.elapsedTicks=tick;advance(state);stocksSync();save();cityReport()}
 else save();
}catch(e){warn("heartbeat: "+e)}}
system.runInterval(heartbeat,100);
if(world.afterEvents.playerInteractWithEntity)world.afterEvents.playerInteractWithEntity.subscribe(ev=>{
 try{if(!state||!ev.target.hasTag(TAG))return;let id=ev.target.getDynamicProperty("tc.id"),c=state.citizens.find(x=>x.id===id&&x.alive);if(!c)return;
 let key=ev.player.id+"|"+id,now=system.currentTick;if(now-(lastTalk.get(key)??-999)<40)return;lastTalk.set(key,now);
 let v=recordInteraction(state,ev.player.name,c);if((v.contacts?.[c.id]??0)>1)ev.player.sendMessage("§7"+c.name+" recognizes you from previous conversations.");ev.player.sendMessage("§6"+c.name+"§r: "+citizenDialogue(state,c,ev.player.name));if(c.id==="THOTH"){if(state.thothTask)ev.player.sendMessage("§7Thoth is currently: "+state.thothTask);if(state.governorAddress)ev.player.sendMessage("§6Thoth§r: "+state.governorAddress);ev.player.sendMessage("§7You are our honored visitor. Previous game visits: "+v.visits+". Guest residence: X 147, Z 203.");}save();
 }catch(e){warn("dialogue: "+e)}
});
// Player chat is forwarded to the bridge ([TC_CHAT]), which relays it to Thoth's
// unified conversation and tells the reply back in-world. Chat is never cancelled.
if(world.beforeEvents.chatSend)world.beforeEvents.chatSend.subscribe(ev=>{
 try{let t=(ev.message||"").trim();if(!t||t.length>400)return;console.warn("[TC_CHAT]"+JSON.stringify({player:ev.sender?.name??"unknown",text:t}))}catch{}
});
world.afterEvents.entityDie.subscribe(ev=>{try{if(!state)return;let c=state.citizens.find(x=>x.alive&&x.avatarId===ev.deadEntity.id);if(!c)return;if(c.id==="THOTH"){c.avatar=false;c.avatarId=null;warn("Governor avatar will be restored; logical governor remains.")}else removeCitizen(state,c.id,"in-game death");save()}catch(e){warn("death event: "+e)}});
system.afterEvents.scriptEventReceive.subscribe(ev=>{
 if(!ev.id.startsWith("thoth:"))return;
 if(ev.id==="thoth:status"){if(ev.sourceEntity?.typeId==="minecraft:player"&&state){let r=report(state);ev.sourceEntity.sendMessage("Day "+r.day+" | Population "+r.population+" | Food "+r.food+" | Treasury "+r.treasury+" | Knowledge "+r.knowledge)}else if(ev.sourceType===ScriptEventSource.Server)cityReport();return}
 if(ev.sourceType!==ScriptEventSource.Server){warn("Ignored unauthorized non-console policy event.");return}
 if(!state){cityReport();return}
 if (ev.id === "thoth:rehearse") {
  try {
   const {player, destination} = JSON.parse(ev.message);
   if (typeof player !== "string" || !/^[A-Za-z0-9_. #()-]{1,32}$/.test(player) ||
       !Number.isInteger(destination) || !routes[destination]) throw new Error("Invalid route");
   state.rehearsal = {player, destination, status:"queued"};
   rehearse();
  } catch (e) { warn("rehearsal: " + e) }
  return;
 }
 if(ev.id==="thoth:address"){try{let payload=JSON.parse(ev.message);if(typeof payload.text!=="string"||payload.text.length<1||payload.text.length>400||/[\x00-\x1f]/.test(payload.text))throw new Error("invalid address");state.governorAddress=payload.text;save();console.warn("[TC_ADDRESS]"+JSON.stringify({ok:true}));cityReport()}catch(e){warn("address: "+e)}return}
 if(ev.id==="thoth:task"){try{let p=JSON.parse(ev.message);if(typeof p.text!=="string"||p.text.length<1||p.text.length>120||/[\x00-\x1f]/.test(p.text))throw new Error("invalid task");state.thothTask=p.text;let e=thothEntity();if(e)e.nameTag=label(state.citizens.find(c=>c.id==="THOTH"));save();console.warn("[TC_TASK]"+JSON.stringify({ok:true}));cityReport()}catch(e){warn("task: "+e)}return}
 if(ev.id==="thoth:decision"){try{let p=JSON.parse(ev.message);if(!/^P[0-9]+$/.test(p.id)||!["approve","reject"].includes(p.decision))throw new Error("invalid policy decision");
 let result=applyDecision(state,p.id,p.decision);stocksSync();save();console.warn("[TC_DECISION]"+JSON.stringify({id:p.id,decision:p.decision,...result}));cityReport();
 }catch(e){warn("decision: "+e)}} 
});
// Construction driver. Each sector's load_NN adds a preload ticking area; this loop
// waits until every chunk of the sector is resident, runs tile_NN, then confirms the
// sector's base slab (the first fill of every sector) landed before moving on. It
// replaces `schedule on_area_loaded`, which fires before chunks are generated on a
// headless server and silently drops the fills.
function sectorBounds(step){let x0=-240+64*(step%8),z0=-416+64*Math.floor(step/8);return [x0,z0,Math.min(x0+63,239),Math.min(z0+63,255)]}
function sectorLoaded(dim,step){let [x0,z0,x1,z1]=sectorBounds(step);
 for(let x=x0;x<=x1;x+=16)for(let z=z0;z<=z1;z+=16){let ok=false;try{ok=!!dim.getBlock({x,y:-60,z})}catch{}if(!ok){if(system.currentTick%200<20)warn(`builder waiting: sector ${step} chunk ${x},${z}`);return false}}return true}
function slabPlaced(dim,step){let [x0,z0,x1,z1]=sectorBounds(step);
 return [[x0,z0],[x1,z0],[x0,z1],[x1,z1]].every(([x,z])=>{try{return dim.getBlock({x,y:-60,z})?.typeId==="minecraft:sandstone"}catch{return false}})}
let buildBusy=false,armed=-1;
// Removing and re-adding the same area name in one tick leaves no area, so alternate names.
function arm(dim,step){let [x0,z0,x1,z1]=sectorBounds(step),name="tcbuild"+(step%2),old="tcbuild"+((step+1)%2);
 for(const n of [old,name])try{dim.runCommand("tickingarea remove "+n)}catch{}
 system.runTimeout(()=>{try{dim.runCommand(`tickingarea add ${x0} -60 ${z0} ${x1+16} -60 ${z1+16} ${name} true`)}catch(e){warn("builder arm: "+e)}},2);armed=step}
system.runInterval(()=>{if(buildBusy)return;buildBusy=true;try{
 let obj=objective("tc_city");if(!obj||ready()){if(armed>=0){for(const n of ["tcbuild0","tcbuild1"])try{world.getDimension("overworld").runCommand("tickingarea remove "+n)}catch{}armed=-1}return}
 let step=obj.getScore("BuildStep");if(!Number.isFinite(step)||step<0||step>=88)return;
 let dim=world.getDimension("overworld"),n=String(step).padStart(2,"0");
 if(armed!==step){arm(dim,step);return}
 if(!sectorLoaded(dim,step))return;
 dim.runCommand(`function city/build/tile_${n}`);
 if(!slabPlaced(dim,step)){obj.setScore("BuildStep",step);armed=-1;warn("Sector "+n+" incomplete; retrying");return}
 warn("Construction: sector "+n+" verified ("+(step+1)+"/88)");
}catch(e){warn("builder: "+e)}finally{buildBusy=false}},20);
