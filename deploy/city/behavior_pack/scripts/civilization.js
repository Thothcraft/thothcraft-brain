// Pure deterministic civilization engine. No Minecraft dependency, no LLM.
export const CONFIG={maxPopulation:99,yearDays:180,dayTicks:2400,historyLimit:100,initialBudget:1800};
export const ROLES={farmer:8,artisan:7,builder:5,guard:4,teacher:4,researcher:6,official:4,caregiver:2};
const NAMES=["Amun","Merit","Khepri","Nefru","Iset","Seshat","Hori","Maya","Senet","Tia","Rami","Neri","Nim","Anu","Sati","Deka","Kemi","Bennu","Nabu","Aya","Menna","Tari","Nile","Teti","Akhet","Seti","Nara","Renen","Heba","Meri"];
const TECHS=[
 {id:"irrigation",label:"Improved irrigation",cost:65,threshold:40,effect:"farm output +25%"},
 {id:"literacy",label:"Expanded school curriculum",cost:60,threshold:75,effect:"teacher capacity +2"},
 {id:"masonry",label:"Standardized masonry",cost:90,threshold:120,effect:"materials output +25%"},
 {id:"medicine",label:"Public health handbook",cost:120,threshold:180,effect:"daily health recovery +1"},
];
const clone=x=>JSON.parse(JSON.stringify(x));
const sum=a=>a.reduce((s,x)=>s+x,0);
const clamp=(n,a,b)=>Math.max(a,Math.min(b,n));
export function stage(c){if(c.role==="governor")return "governor";const y=c.ageDays/CONFIG.yearDays;return y<5?"infant":y<16?"student":y<20?"apprentice":y<65?"adult":"elder"}
export function random(s){s.rng=(Math.imul(s.rng,1664525)+1013904223)>>>0;return s.rng/4294967296}
function note(s,type,text){s.history.push({day:s.day,type,text});if(s.history.length>CONFIG.historyLimit)s.history.shift()}
function createCitizen(s,age,role,family,parents=[]){let id="C"+String(++s.serial).padStart(3,"0");return{id,name:NAMES[(s.serial-1)%NAMES.length]+" "+id,ageDays:age*CONFIG.yearDays+Math.floor(random(s)*CONFIG.yearDays),role,family,parents,education:age>=20?60:Math.max(0,(age-5)*4),skill:age>=20?25:0,health:100,happiness:75,wealth:0,avatar:false,alive:true}}
export function createState(seed=20261223){let s={schema:1,rng:seed>>>0,serial:0,day:1,food:600,treasury:CONFIG.initialBudget,materials:350,security:80,knowledge:0,event:"calm",tech:{},citizens:[],visitors:{},history:[],proposals:[],proposalSerial:0,lastProposal:{},lastBirth:-30,schoolCapacity:24,governorAddress:"Welcome to the City of Two Horizons. The council and academy are open to you.",policy:{minimumReserveDays:3,governmentWage:2},construction:{maintenance:0},lastExternal:null};
  let parents=[];
  for(const [role,n] of Object.entries(ROLES))for(let i=0;i<n;i++){let index=parents.length;let c=createCitizen(s,25+(index%19),role,"F"+String(Math.floor(index/2)+1).padStart(2,"0"));parents.push(c);s.citizens.push(c)}
  for(let i=0;i<11;i++)s.citizens.push(createCitizen(s,65+i%9,"mentor","F"+String(i+1).padStart(2,"0")));
  for(let i=0;i<10;i++){let f=i;let p=parents.slice(f*2,f*2+2);s.citizens.push(createCitizen(s,i%5,"infant",p[0].family,p.map(x=>x.id)))}
  for(let i=0;i<18;i++){let f=i%20;let p=parents.slice(f*2,f*2+2);s.citizens.push(createCitizen(s,5+i%11,"student",p[0].family,p.map(x=>x.id)))}
  for(let i=0;i<12;i++){let f=(i+8)%20;let p=parents.slice(f*2,f*2+2);s.citizens.push(createCitizen(s,16+i%4,"apprentice",p[0].family,p.map(x=>x.id)))}
  s.citizens.push({id:"THOTH",name:"Thoth",ageDays:0,role:"governor",family:"GOVERNOR",parents:[],education:100,skill:100,health:100,happiness:100,wealth:0,avatar:false,alive:true});
  note(s,"foundation","City founded with 92 inhabitants and the governor Thoth.");return s;
}
export function living(s){return s.citizens.filter(c=>c.alive)}
export function counts(s){let result={infant:0,student:0,apprentice:0,adult:0,elder:0,governor:0};for(const c of living(s))result[stage(c)]++;return result}
function roleCount(s,role){return living(s).filter(c=>stage(c)==="adult"&&c.role===role).length}
function assignRole(s,c){let options=Object.entries(ROLES).map(([r,n])=>[r,n-roleCount(s,r)]).sort((a,b)=>b[1]-a[1]||a[0].localeCompare(b[0]));c.role=options[0][0];note(s,"graduation",c.name+" graduated and became "+c.role+".")}
function proposal(s,key,title,cost,details){if(s.proposals.some(p=>p.key===key&&p.status==="pending")||s.day-(s.lastProposal[key]??-999)<10)return;let id="P"+(++s.proposalSerial);s.proposals.push({id,key,title,cost,details,status:"pending",day:s.day});s.lastProposal[key]=s.day;note(s,"proposal",title+" submitted to the governor.");if(s.proposals.length>100)s.proposals=s.proposals.filter(p=>p.status==="pending").concat(s.proposals.filter(p=>p.status!=="pending").slice(-60))}
function techApplied(s,k){return s.tech[k]==="applied"}
export function applyDecision(s,id,action){let p=s.proposals.find(x=>x.id===id);if(!p)return{ok:false,reason:"unknown proposal"};if(p.status!=="pending")return{ok:false,reason:"already resolved"};if(!["approve","reject"].includes(action))return{ok:false,reason:"invalid decision"};if(action==="reject"){p.status="rejected";p.resolvedDay=s.day;note(s,"governor",p.title+" was rejected by Thoth.");return{ok:true}}
  if(s.treasury<p.cost)return{ok:false,reason:"insufficient treasury"};
  if(p.key.startsWith("tech:")&&s.tech[p.key.slice(5)]!=="discovered")return{ok:false,reason:"technology unavailable"};
  s.treasury-=p.cost;if(p.key==="food_import")s.food+=Math.max(100,living(s).length*3);else if(p.key==="school_capacity")s.schoolCapacity+=8;else if(p.key==="security_expansion")s.security=clamp(s.security+30,0,100);else if(p.key.startsWith("tech:"))s.tech[p.key.slice(5)]="applied";else{s.treasury+=p.cost;return{ok:false,reason:"unsupported proposal"}}
  p.status="approved";p.resolvedDay=s.day;note(s,"governor",p.title+" was approved and implemented by the city.");return{ok:true};
}
export function applyExternal(s,delta){for(let k of ["food","treasury","security"]){if(Number.isFinite(delta[k]))s[k]=clamp(s[k]+Math.trunc(delta[k]),0,k==="security"?100:100000)}}
export function recordVisit(s,name){name=String(name).slice(0,64);let key="$"+name;let v=s.visitors[key]??{name,visits:0,interactions:0,lastDay:0,firstDay:s.day};v.visits++;v.lastDay=s.day;s.visitors[key]=v;note(s,"visitor",name+" entered the city as an honored visitor.");return v}
export function recordInteraction(s,name,citizen){let key="$"+String(name).slice(0,64);if(!s.visitors[key])recordVisit(s,name);let v=s.visitors[key];v.interactions++;v.lastDay=s.day;v.contacts??={};if(citizen?.id)v.contacts[citizen.id]=(v.contacts[citizen.id]??0)+1;return v}
export function removeCitizen(s,id,reason){let c=s.citizens.find(x=>x.id===id&&x.alive);if(!c||c.role==="governor")return false;c.alive=false;c.avatar=false;note(s,"death",c.name+" died ("+reason+").");return true}
export function advance(s){s.day++;let people=living(s),population=people.length;
  // One game day: deterministic production, household consumption, ordinary administrative decisions.
  let farmers=roleCount(s,"farmer"),artisans=roleCount(s,"artisan"),teachers=roleCount(s,"teacher"),researchers=roleCount(s,"researcher"),guards=roleCount(s,"guard"),builders=roleCount(s,"builder");
  let roll=random(s);s.event=roll<.08?"drought":roll<.13?"border threat":roll<.19?"festival":"calm";if(s.event!=="calm")note(s,"event",s.event+" affected the city.");
  let yieldFood=Math.floor(farmers*16*(techApplied(s,"irrigation")?1.25:1)*(s.event==="drought"?.45:1));s.food=clamp(s.food+yieldFood-population-(s.event==="festival"?20:0),0,2000);
  s.materials=clamp(s.materials+Math.floor(artisans*5*(techApplied(s,"masonry")?1.25:1))-builders*2,0,1500);
  let workers=people.filter(c=>stage(c)==="adult");let revenue=artisans*11+farmers*3+guards*2;let wages=Math.min(s.treasury+revenue,workers.length*s.policy.governmentWage);s.treasury=clamp(s.treasury+revenue-wages-(s.event==="festival"?15:0),0,100000);
  s.security=clamp(s.security+Math.floor(guards/2)-(s.event==="border threat"?14:1),0,100);s.construction.maintenance+=Math.min(builders,s.materials);s.materials=Math.max(0,s.materials-Math.min(builders,s.materials));
  let educationCapacity=Math.min(s.schoolCapacity,teachers*(techApplied(s,"literacy")?8:6)),students=people.filter(c=>stage(c)==="student").sort((a,b)=>a.education-b.education),schoolSet=new Set(students.slice(0,educationCapacity).map(c=>c.id));
  let researchersActive=researchers+people.filter(c=>stage(c)==="elder").length*.2;s.knowledge+=researchersActive*.11;
  for(const t of TECHS)if(s.knowledge>=t.threshold&&!s.tech[t.id]){s.tech[t.id]="discovered";note(s,"research",t.label+" was discovered by the academy.")}
  for(const c of people){if(c.role==="governor")continue;let was=stage(c);c.ageDays++;let now=stage(c);
    c.health=clamp(c.health+(s.food>0?(techApplied(s,"medicine")?2:1):-3),0,100);c.happiness=clamp(c.happiness+(s.food>population?1:-2)+(s.event==="festival"?4:0),0,100);
    if(schoolSet.has(c.id))c.education=clamp(c.education+.25,0,100);
    if(now==="apprentice")c.skill=clamp(c.skill+.1,0,100);
    if(now==="adult"){if(was!=="adult")assignRole(s,c);c.wealth+=workers.length?Math.floor(wages/workers.length):0;c.skill=clamp(c.skill+.025,0,100);}
    if(now==="student"&&was==="infant"){c.role="student";note(s,"school",c.name+" entered school.");}
    if(now==="apprentice"&&was==="student"){c.role="apprentice";note(s,"school",c.name+" entered apprenticeship.");}
    if(now==="elder"&&was==="adult"){c.role="mentor";note(s,"retirement",c.name+" retired to mentorship.");}
    if(c.ageDays>=85*CONFIG.yearDays||c.health===0)removeCitizen(s,c.id,c.health===0?"health crisis":"old age");
  }
  // Routine staffing: shift at most one adult a day within the standing policy.
  if(s.food<population*3){let movable=workers.find(c=>c.alive&&c.role==="artisan"&&roleCount(s,"artisan")>3);if(movable&&roleCount(s,"farmer")<12){movable.role="farmer";note(s,"administration","One artisan was reassigned to farming under delegated policy.")}}
  if(students.length>teachers*(techApplied(s,"literacy")?8:6)){let candidate=workers.find(c=>c.alive&&c.role==="official"&&roleCount(s,"official")>2);if(candidate){candidate.role="teacher";note(s,"administration","An official was reassigned to teaching under delegated policy.");}}
  // Family formation / births only when capacity and reserves allow; no unbounded spawning.
  if(living(s).length<CONFIG.maxPopulation&&s.day-s.lastBirth>=40&&s.food>living(s).length*4){
    let adults=living(s).filter(c=>stage(c)==="adult"&&c.ageDays<45*CONFIG.yearDays);let pairs=adults.filter(a=>adults.some(b=>a.id!==b.id&&a.family===b.family)&&living(s).filter(k=>k.family===a.family&&["infant","student"].includes(stage(k))).length<3);
    if(pairs.length){let parent=pairs[Math.floor(random(s)*pairs.length)];let other=adults.find(a=>a.id!==parent.id&&a.family===parent.family);let baby=createCitizen(s,0,"infant",parent.family,[parent.id,other.id]);baby.ageDays=0;s.citizens.push(baby);s.lastBirth=s.day;note(s,"birth",baby.name+" was born into "+baby.family+".")}
  }
  // Submit only exceptional strategic changes; no automatic policy approvals.
  if(s.food<living(s).length*s.policy.minimumReserveDays)proposal(s,"food_import","Emergency grain imports",120,"Import three days of food supplies from outside the city.");
  if(students.length>s.schoolCapacity)proposal(s,"school_capacity","Expand classroom capacity",100,"Add eight student places under delegated staffing.");
  if(s.security<35)proposal(s,"security_expansion","Emergency security funding",130,"Increase city security by up to 30 points.");
  for(const t of TECHS)if(s.tech[t.id]==="discovered")proposal(s,"tech:"+t.id,"Deploy "+t.label,t.cost,t.effect);
  for(const p of s.proposals)if(p.status==="pending"&&s.day-p.day>90){p.status="expired";p.resolvedDay=s.day}
  // Keep historical roster bounded but never discard a living person or pending avatar.
  if(s.citizens.length>400)s.citizens=s.citizens.filter(c=>c.alive||c.avatar).concat(s.citizens.filter(c=>!c.alive&&!c.avatar).slice(-200));
  return s;
}
export function report(s){let pop=counts(s);return{schema:s.schema,day:s.day,population:sum(Object.values(pop)),populationByStage:pop,roles:Object.fromEntries(Object.keys(ROLES).map(r=>[r,roleCount(s,r)])),food:s.food,treasury:s.treasury,materials:s.materials,security:s.security,knowledge:Math.round(s.knowledge*10)/10,schoolCapacity:s.schoolCapacity,tech:clone(s.tech),event:s.event,maintenance:s.construction.maintenance,visitors:Object.values(s.visitors).map(v=>({name:v.name,visits:v.visits,interactions:v.interactions,lastDay:v.lastDay})),proposals:s.proposals.filter(p=>p.status==="pending").map(clone),recentDecisions:s.proposals.filter(p=>p.status!=="pending").slice(-10).map(clone),recentHistory:s.history.slice(-10).map(clone)}}
export function routine(c,tick){let phase=(tick??0)/CONFIG.dayTicks,st=stage(c);if(st==="governor")return phase<.18||phase>.87?"residence":"council";if(st==="infant")return phase>.2&&phase<.65?"nursery":"home";if(phase<.18||phase>.88)return "home";if(phase>.75)return "court";if(st==="student")return "school";if(st==="apprentice")return "academy";if(st==="elder")return "library";return c.role;}
export function citizenDialogue(s,c,visitor){let st=stage(c);if(c.role==="governor")return "Welcome, "+visitor+". Day "+s.day+". The city houses "+living(s).length+" inhabitants. "+s.proposals.filter(p=>p.status==="pending").length+" policy proposals await review. Visit the academy, Grand Library, or your residence.";
 if(st==="infant")return c.name+" is spending time with family "+c.family+".";if(st==="student")return "I study at the academy. Education: "+Math.floor(c.education)+"/100.";if(st==="apprentice")return "I am learning a profession. My skill is "+Math.floor(c.skill)+"/100.";if(st==="elder")return "I preserve our city's history and mentor the next generation.";
 return "I serve as a "+c.role+". Today is day "+s.day+". The city's current event is "+s.event+". Welcome, honored visitor.";
}
