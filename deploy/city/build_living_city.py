import numpy as np, math, random, json, uuid, os, zipfile, itertools, collections
from pathlib import Path
from PIL import Image,ImageDraw,ImageFont
rng=random.Random(20261223)
OUT=Path(os.environ.get('THOTH_OUTPUT_DIR','.')); OUT.mkdir(parents=True,exist_ok=True)
P=Path('living_city_pack'); (P/'functions/city/build').mkdir(parents=True,exist_ok=True)
X0,X1=-240,239; Z0,Z1=-416,255; Y0,Y1=-60,44
G=-55
blocks=['air','sand','sandstone','smooth_sandstone','cut_sandstone','chiseled_sandstone','red_sandstone','smooth_red_sandstone','polished_blackstone','polished_blackstone_bricks','gold_block','lapis_block','water','stone','stone_bricks','sea_lantern','lantern','oak_planks','dark_oak_planks','bookshelf','chest','crafting_table','furnace','hay_block','farmland','wheat','cactus','oak_leaves','oak_log','white_wool','orange_wool','blue_wool','terracotta','iron_bars','redstone_lamp','quartz_block','blue_terracotta','green_terracotta','red_terracotta','gravel','glass','copper_block','emerald_block','obsidian']
B={b:i for i,b in enumerate(blocks)}
A=np.zeros((Y1-Y0+1,Z1-Z0+1,X1-X0+1),np.uint8)
def put(xa,ya,za,xb,yb,zb,b):
    xa,xb=sorted((xa,xb)); ya,yb=sorted((ya,yb)); za,zb=sorted((za,zb))
    xa=max(X0,xa); xb=min(X1,xb); za=max(Z0,za); zb=min(Z1,zb); ya=max(Y0,ya); yb=min(Y1,yb)
    if xa<=xb and ya<=yb and za<=zb: A[ya-Y0:yb-Y0+1,za-Z0:zb-Z0+1,xa-X0:xb-X0+1]=B[b]
def f(xa,za,xb,zb,y,b): put(xa,y,za,xb,y,zb,b)
def p(x,y,z,b): put(x,y,z,x,y,z,b)
def hollow(xa,za,xb,zb,y,h,mat,roof=True):
    put(xa,y,za,xb,y+h-1,zb,mat)
    put(xa+1,y+1,za+1,xb-1,y+h-2,zb-1,'air')
    if not roof: put(xa+1,y+h-1,za+1,xb-1,y+h-1,zb-1,'air')
def circle(cx,cz,r0,r1,y0,y1,b,half=None,gap=0):
    xs=np.arange(X0,X1+1)[None,:]; zs=np.arange(Z0,Z1+1)[:,None]
    d=(xs-cx)**2+(zs-cz)**2
    m=(d>=r0*r0)&(d<=r1*r1)
    if half=='south': m &= zs>=cz
    if half=='north': m &= zs<=cz
    if gap: m &= (abs(xs-cx)>gap)
    for y in range(max(y0,Y0),min(y1,Y1)+1): A[y-Y0][m]=B[b]
def paved(xa,za,xb,zb,mat='smooth_sandstone'):
    f(xa,za,xb,zb,G,mat)
def col(x,z,y=G+1,h=8,mat='cut_sandstone'):
    put(x-1,y,z-1,x+1,y,z+1,'smooth_sandstone')
    put(x,y+1,z,x,y+h-2,z,mat)
    put(x-1,y+h-1,z-1,x+1,y+h-1,z+1,'chiseled_sandstone')
def obelisk(x,z,h=24):
    put(x-3,G+1,z-3,x+3,G+2,z+3,'smooth_sandstone')
    put(x-2,G+3,z-2,x+2,G+4,z+2,'cut_sandstone')
    put(x-1,G+5,z-1,x+1,G+h-3,z+1,'chiseled_sandstone')
    put(x-1,G+h-2,z-1,x+1,G+h-2,z+1,'gold_block')
    p(x,G+h-1,z,'gold_block')
def tower(x,z,r=5,h=15):
    hollow(x-r,z-r,x+r,z+r,G+1,h,'sandstone')
    put(x-r,G+1,z-r,x+r,G+2,z+r,'cut_sandstone')
    put(x-r-1,G+h-2,z-r-1,x+r+1,G+h-2,z+r+1,'smooth_sandstone')
    for dx in range(-r-1,r+2,3):
      for dz in [-r-1,r+1]: put(x+dx,G+h-1,z+dz,x+dx,G+h+1,z+dz,'cut_sandstone')
    for dz in range(-r+2,r-1,3):
      for dx in [-r-1,r+1]: put(x+dx,G+h-1,z+dz,x+dx,G+h+1,z+dz,'cut_sandstone')
    # entrance and arrow slits
    put(x-1,G+1,z+r,x+1,G+3,z+r,'air')
    for dx,dz in [(r,0),(-r,0),(0,-r),(0,r)]: put(x+dx,G+6,z+dz,x+dx,G+8,z+dz,'air')
    p(x,G+h-1,z,'sea_lantern')
def gate(x,z,width=9,h=15):
    for dx in (-width//2-5,width//2+5): tower(x+dx,z,4,h)
    put(x-width//2-1,G+8,z-3,x+width//2+1,G+11,z+3,'cut_sandstone')
    put(x-width//2-2,G+12,z-4,x+width//2+2,G+12,z+4,'chiseled_sandstone')
    put(x-width//2-1,G+13,z-2,x+width//2+1,G+13,z+2,'gold_block')
    # clear entire pedestrian tunnel; gate bars added below
    put(x-width//2+1,G+1,z-5,x+width//2,G+7,z+5,'air')
    put(x-width//2+1,G+1,z,x+width//2,G+6,z,'iron_bars')
    for dx in [-width//2-2,width//2+2]: p(x+dx,G+6,z-4,'sea_lantern')
def ringwall(cx,cz,r,half=None,gap=6,h=10):
    circle(cx,cz,r-3,r,G+1,G+h,'sandstone',half,gap)
    circle(cx,cz,r-4,r+1,G+h-1,G+h,'cut_sandstone',half,gap)
    circle(cx,cz,r-3,r,G+1,G+2,'smooth_sandstone',half,gap)
    angles=np.arange(0,math.pi+0.04,math.pi/28) if half=='south' else np.arange(0,2*math.pi,math.pi/36)
    for i,theta in enumerate(angles):
        x=round(cx+r*math.cos(theta)); z=round(cz+r*math.sin(theta))
        if abs(x-cx)<=gap+4: continue
        if i%5==0: tower(x,z,4,h+6)
        else: put(x-1,G+h+1,z-1,x+1,G+h+2,z+1,'cut_sandstone')
def house(x,z,w,d,h=6,style=0):
    xa,xb=x-w//2,x+w//2; za,zb=z-d//2,z+d//2
    paved(xa-1,za-1,xb+1,zb+1,'cut_sandstone')
    hollow(xa,za,xb,zb,G+1,h,'sandstone')
    f(xa-1,za-1,xb+1,zb+1,G+h,'smooth_sandstone')
    # roof parapet, lintels, facade bands
    for a,c,b,e in [(xa,za,xb,za),(xa,zb,xb,zb),(xa,za,xa,zb),(xb,za,xb,zb)]:
      f(a,c,b,e,G+h+1,'cut_sandstone')
    for dx in range(xa+2,xb-1,4):
      for zz in (za,zb): put(dx,G+3,zz,dx,G+4,zz,'air')
    for dz in range(za+2,zb-1,4):
      for xx in (xa,xb): put(xx,G+3,dz,xx,G+4,dz,'air')
    put(x-1,G+1,zb,x+1,G+3,zb,'air')
    f(x-2,zb,x+2,zb,G+4,'chiseled_sandstone')
    p(xa+1,G+1,za+1,'chest'); p(xb-1,G+1,za+1,['crafting_table','furnace','bookshelf','hay_block'][style%4])
    p(xb-1,G+1,zb-1,'sea_lantern')
    if style%3==0: put(xa+2,G+h+1,za+2,xa+4,G+h+1,za+4,'blue_wool')
def temple(x,z,w,d,h=18,accent='lapis_block'):
    xa,xb=x-w//2,x+w//2; za,zb=z-d//2,z+d//2
    paved(xa-4,za-4,xb+4,zb+4,'smooth_sandstone')
    put(xa-2,G+1,za-2,xb+2,G+1,zb+2,'cut_sandstone')
    # outer colonnade, sanctuary
    hollow(xa+4,za+4,xb-4,zb-4,G+2,h-5,'sandstone')
    for xx in range(xa,xb+1,5):
      for zz in [za,zb]: col(xx,zz,G+2,h-2)
    for zz in range(za+5,zb-2,5):
      for xx in [xa,xb]: col(xx,zz,G+2,h-2)
    put(xa-1,G+h,za-1,xb+1,G+h+1,zb+1,'smooth_sandstone')
    put(xa-1,G+h+2,za-1,xb+1,G+h+2,zb+1,'chiseled_sandstone')
    for r in range(4):
      put(xa+2+r,G+h+3+r,za+2+r,xb-2-r,G+h+3+r,zb-2-r,'cut_sandstone')
    put(x-3,G+2,zb-4,x+3,G+7,zb-3,'air')
    put(x-3,G+2,za+3,x+3,G+7,za+4,'air')
    for xx in range(xa+6,xb-4,5):
      p(xx,G+2,za+6,'bookshelf'); p(xx,G+2,zb-6,'sea_lantern')
    put(x-2,G+2,z-2,x+2,G+3,z+2,accent); p(x,G+4,z,'gold_block')
def palm(x,z,h=8):
    put(x,G+1,z,x,G+h,z,'oak_log')
    for dx,dz in [(1,0),(-1,0),(0,1),(0,-1),(1,1),(-1,1),(1,-1),(-1,-1)]:
      for k in range(1,4): p(x+dx*k,G+h-(k//2),z+dz*k,'oak_leaves')
    p(x,G+h+1,z,'oak_leaves')
def stall(x,z,color='blue_wool'):
    put(x-3,G+1,z-2,x+3,G+1,z+2,'oak_planks')
    for dx,dz in itertools.product([-3,3],[-2,2]):put(x+dx,G+2,z+dz,x+dx,G+5,z+dz,'oak_log')
    for dx in range(-3,4):
      f(x+dx,z-3,x+dx,z+3,G+6,color if dx%2==0 else 'white_wool')
    p(x,G+2,z,'chest')
def fountain(x,z,r=5):
    circle(x,z,0,r+1,G,G,'cut_sandstone')
    circle(x,z,r,r+1,G+1,G+2,'smooth_sandstone')
    circle(x,z,0,r-1,G+1,G+1,'water')
    put(x,G+1,z,x,G+4,z,'chiseled_sandstone'); p(x,G+5,z,'sea_lantern')
def farm(x,z,w=17,d=21):
    xa,xb=x-w//2,x+w//2; za,zb=z-d//2,z+d//2
    paved(xa-1,za-1,xb+1,zb+1,'sandstone')
    for xx in range(xa,xb+1):
      if (xx-xa)%5==0: f(xx,za,xx,zb,G,'water')
      else:
        f(xx,za,xx,zb,G,'farmland'); f(xx,za,xx,zb,G+1,'wheat')
    for zz in range(za,zb+1,6):
      for xx in [xa-1,xb+1]: p(xx,G+1,zz,'sea_lantern')
    put(xa,G+1,za-2,xa+2,G+2,za-1,'hay_block')
def statue(x,z,flip=False):
    # 15x15 stone plinth, massive seated jackal facing south (+z)
    for y,rad in [(G+1,10),(G+2,9),(G+3,8)]:
      f(x-rad,z-rad,x+rad,z+rad,y,'polished_blackstone_bricks')
    put(x-7,G+4,z-7,x+7,G+15,z+7,'cut_sandstone')
    for y in [G+4,G+6,G+13,G+15]: f(x-8,z-8,x+8,z+8,y,'chiseled_sandstone')
    put(x-4,G+7,z+7,x+4,G+12,z+7,'polished_blackstone')
    for y,rad in [(G+16,9),(G+17,8),(G+18,7)]: f(x-rad,z-rad,x+rad,z+rad,y,'polished_blackstone_bricks')
    # hindquarters, body, neck, legs, muzzle, long upright ears
    put(x-4,G+19,z-5,x+4,G+23,z+3,'polished_blackstone')
    put(x-3,G+24,z-3,x+3,G+30,z+3,'polished_blackstone')
    put(x-2,G+31,z-1,x+2,G+36,z+3,'polished_blackstone')
    for dx in [-3,3]: put(x+dx-1,G+19,z+1,x+dx+1,G+26,z+5,'polished_blackstone')
    put(x-2,G+33,z+3,x+2,G+35,z+7,'polished_blackstone')
    put(x-1,G+34,z+8,x+1,G+35,z+8,'obsidian')
    for dx in [-2,2]:
      put(x+dx,G+36,z-1,x+dx,G+41,z+1,'polished_blackstone')
      put(x+dx,G+41,z,x+dx,G+43,z,'polished_blackstone')
      p(x+dx,G+35,z+4,'gold_block')
    put(x-3,G+30,z-2,x+3,G+30,z+4,'gold_block')
    put(x-1,G+20,z-8,x+1,G+22,z-5,'polished_blackstone')
def pyramid(x,z,r,mat='smooth_sandstone',main=False):
    for level in range(r+1):
      rr=r-level
      m='cut_sandstone' if level%8==0 else mat
      f(x-rr,z-rr,x+rr,z+rr,G+1+level,m)
    p(x,G+r+2,z,'gold_block')
    if main:
      # chamber from southern entrance and cross-chambers. Floors remain intact.
      put(x-3,G+1,z+2,x+3,G+6,z+r,'air')
      put(x-12,G+1,z-12,x+12,G+11,z+12,'air')
      f(x-12,z-12,x+12,z+12,G,'polished_blackstone_bricks')
      put(x-3,G+1,z-27,x+3,G+6,z-12,'air')
      put(x-9,G+1,z-38,x+9,G+9,z-27,'air')
      for zz in range(z+8,z+r,10): p(x-3,G+2,zz,'sea_lantern')
      for dx in [-10,10]:
        for dz in [-10,10]: col(x+dx,z+dz,G+1,8,'polished_blackstone')
      put(x-2,G+1,z-31,x+2,G+2,z-29,'gold_block')
      p(x,G+3,z-30,'chest')
      # blue/gold entrance portal
      for dx in [-4,4]: col(x+dx,z+r,G+1,8,'lapis_block')
      put(x-5,G+8,z+r-2,x+5,G+9,z+r+2,'chiseled_sandstone')
      # chamber seal
      put(x-3,G+1,z+20,x+3,G+6,z+20,'iron_bars')
# Base. Flat desert platform six layers, with patterned sand surface.
put(X0,Y0,Z0,X1,G-1,Z1,'sandstone'); f(X0,Z0,X1,Z1,G,'sand')
# terrain river meanders around the citadel's western side and across the south
for z in range(Z0,Z1+1):
    center=round(-213+9*math.sin((z+40)/53)+6*math.cos(z/31))
    width=8+round(3*(1+math.sin(z/48)))
    put(center-width,G-3,z,center+width,G,z,'air')
    put(center-width,G-3,z,center+width,G-1,z,'water')
# canal along both rectangular sides, linked with cross canal behind northern gate
for x in [-90,90]:
    put(x-5,G-3,-35,x+5,G,147,'air')
    put(x-5,G-3,-35,x+5,G-1,147,'water')
    for dx in [-6,6]: f(x+dx,-35,x+dx,147,G,'cut_sandstone')
# aquatic ring and circumferential promenade
circle(0,-130,112,121,G-3,G,'air')
circle(0,-130,112,121,G-3,G-1,'water')
circle(0,-130,122,124,G,G,'smooth_sandstone')
circle(0,-130,107,111,G,G,'smooth_sandstone')
# bridge axial and side bridges, walkways
paved(-7,-254,7,242,'smooth_sandstone')
paved(-10,-251,10,-237,'cut_sandstone')
paved(-10,-31,10,-5,'cut_sandstone')
for z in [-9,52,113]:
  for x in [-90,90]:
    paved(x-9,z-3,x+9,z+3,'smooth_sandstone')
    for zz in [z-4,z+4]: put(x-9,G+1,zz,x+9,G+1,zz,'cut_sandstone')
for x1,x2,z in [(-174,-106,-130),(106,156,-130)]:
  paved(x1,z-4,x2,z+4,'smooth_sandstone')
  for zz in [z-5,z+5]: put(x1,G+1,zz,x2,G+1,zz,'cut_sandstone')
# arc entry court, two successive rings
circle(0,132,0,82,G,G,'smooth_sandstone','south')
circle(0,132,73,78,G,G,'cut_sandstone','south')
ringwall(0,132,84,'south',gap=6,h=10)
ringwall(0,132,67,'south',gap=6,h=7)
# connect arc wings to stone rectangular district
for x in [-82,82]:
  put(x-2,G+1,-27,x+2,G+10,132,'sandstone')
  put(x-3,G+10,-27,x+3,G+11,132,'cut_sandstone')
  for z in range(-18,130,23): tower(x,z,4,15)
for x1,x2 in [(-82,-7),(7,82)]:
  put(x1,G+1,132,x2,G+10,136,'sandstone')
  put(x1,G+10,131,x2,G+11,137,'cut_sandstone')
  put(x1,G+1,-29,x2,G+10,-25,'sandstone')
gate(0,216,9,18); gate(0,199,9,13); gate(0,134,9,16); gate(0,-27,9,18)
# semicircular court: statue axes, formal gardens, kiosks, fountain
for x in [-40,-18,18,40]:
    z=156 if abs(x)==40 else 173
    fountain(x,z,5)
    for dx,dz in [(-7,-8),(7,-8),(-7,8),(7,8)]: palm(x+dx,z+dz,7)
for x in [-47,-24,24,47]: stall(x,143,'orange_wool')
for x in [-58,58]: obelisk(x,172,20)
# approach monuments
statue(-48,235); statue(48,235)
for x in [-13,13]:
  for z in range(227,254,9): obelisk(x,z,10)
# long rectangular avenue with promenade and districts
paved(-8,-22,8,130,'smooth_sandstone')
for zz in range(-14,126,12):
  for xx in [-10,10]: col(xx,zz,G+1,5); p(xx,G+6,zz,'sea_lantern')
for xx in [-78,-54,-30,30,54,78]: paved(xx-1,-22,xx+1,130,'smooth_sandstone')
for zz in [-5,33,71,109,128]: paved(-78,zz-2,78,zz+2,'smooth_sandstone')
# mixed districts, 6 neighborhood rows per side
for sign in [-1,1]:
  for i,z in enumerate([13,50,87,119]):
    for j,ax in enumerate([21,42,64]):
      x=sign*ax
      if i==0 and j==2: farm(x,z,17,23)
      elif i==2 and j==1:
        paved(x-10,z-13,x+10,z+13,'cut_sandstone')
        for zz in [z-7,z+5]:
          for xx in [x-5,x+5]: stall(xx,zz,'blue_wool' if sign<0 else 'orange_wool')
        fountain(x,z+10,3)
      elif i==1 and j==1: house(x,z,15,23,h=10,style=2)
      elif i==3 and j==2: house(x,z,16,16,h=7,style=1)
      else:
        for dz in [-7,7] if i!=3 else [0]: house(x,z+dz,17,11 if i!=3 else 15,h=rng.randint(5,8),style=(i+j)%4)
# mid avenue landmarks as flanking temples, keeping axial road clear
temple(-23,-11,21,19,12); temple(23,-11,21,19,12)
# service pads distinct marked 3x3: food, quarry, guards, archive
# all near public walkways (not building interior)
SERVICES={'food':(-21,73),'stone':(21,73),'guard':(-21,110),'archive':(21,110)}
for key,(x,z) in SERVICES.items():
  f(x-2,z-2,x+2,z+2,G,{'food':'green_terracotta','stone':'orange_wool','guard':'red_terracotta','archive':'blue_terracotta'}[key])
  f(x-1,z-1,x+1,z+1,G,{'food':'hay_block','stone':'cut_sandstone','guard':'iron_bars','archive':'lapis_block'}[key] if key!='guard' else 'red_terracotta')
  for dx in [-3,3]: p(x+dx,G+1,z,'sea_lantern')
# inner circular city, concentric ramparts, ceremonial ring roads
circle(0,-130,0,104,G,G,'smooth_sandstone')
ringwall(0,-130,104,gap=6,h=13)
ringwall(0,-130,74,gap=6,h=9)
for r in [91,62,37]:
  circle(0,-130,r-3,r+3,G,G,'cut_sandstone')
# cardinal avenue plus axial courtyards
paved(-8,-237,8,-25)
paved(-103,-135,103,-125)
# Four radial gates: south restricted, inner restricted, north exit open
gate(0,-56,9,15)
for z in [-234,-204]:
  # monumental northern pylons without bars
  gate(0,z,9,14); put(-4,G+1,z,4,G+6,z,'air')
# ring radial gates E/W: road tunnels through rings; walls on x sides
for x in [-104,-74,74,104]:
    put(x-6,G+1,-134,x+6,G+6,-126,'air')
    put(x-6,G+7,-135,x+6,G+9,-125,'cut_sandstone')
# large citadel temple and processional forecourt
temple(0,-147,37,35,27,'lapis_block')
pyramid(0,-179,17,'sandstone')
for x in [-23,23]:
  for z in [-105,-178]: obelisk(x,z,30)
for x in [-20,20]: fountain(x,-99,6)
# regional palaces, libraries, treasury
for x,z,w,d,h in [(-47,-174,27,31,19),(47,-174,27,31,19),(-48,-89,27,27,17),(48,-89,27,27,17)]:
  temple(x,z,w,d,h,'gold_block' if x>0 else 'lapis_block')
# outer residential belt, boutique houses with radial placement
for theta in [20,40,65,115,140,160,200,220,245,295,320,340]:
  t=math.radians(theta); x=round(86*math.cos(t)); z=round(-130+86*math.sin(t))
  house(x,z,13,13,8,style=int(theta)%4)
for theta in range(15,360,30):
  t=math.radians(theta); x=round(52*math.cos(t)); z=round(-130+52*math.sin(t))
  # avoid big temples/axis
  if abs(x)>35 and abs(z+130)<22: continue
  if abs(x)<15: continue
  palm(x,z,9); fountain(x,z,3)
# Secondary workshops and courtyard ensembles make the citadel feel inhabited.
for sx in [-1,1]:
  for x,z,w,d,h in [(31,-118,15,17,8),(51,-117,15,17,9),(29,-75,13,11,7),(64,-152,11,15,8),(64,-109,11,15,7),(28,-194,13,11,10),(62,-190,11,11,8)]:
    house(sx*x,z,w,d,h,style=(x+z)%4)
  for x,z in [(24,-82),(32,-83),(24,-114),(34,-113)]:
    palm(sx*x,z,8)
  for x,z in [(24,-94),(31,-94),(39,-94)]:
    stall(sx*x,z,'blue_wool' if sx<0 else 'orange_wool')
  for zz in [-45,-65,-85,-115,-195,-215]:
    col(sx*12,zz,G+1,6); p(sx*12,G+7,zz,'sea_lantern')
# three raised public status beacons over the district gate
for xx,mat in [(-3,'emerald_block'),(0,'gold_block'),(3,'lapis_block')]:
  put(xx-1,G+14,134,xx+1,G+15,134,'polished_blackstone')
  p(xx,G+16,134,mat)
# hinterland pyramid plaza, grand pyramid, minor pyramids
paved(-94,-271,94,-244,'cut_sandstone')
for x in [-36,-20,20,36]: obelisk(x,-258,22)
pyramid(0,-332,72,'smooth_sandstone',True)
pyramid(-119,-337,28,'sandstone'); pyramid(119,-337,28,'sandstone')
pyramid(-142,-390,15,'sandstone'); pyramid(142,-390,15,'sandstone')
# outer roads, desert details
for x,z in [(-117,157),(117,146),(-122,217),(125,223),(-110,-260),(127,-260),(-35,-235),(35,-235)]:
  palm(x,z,8)
for _ in range(160):
  x=rng.randint(X0+1,X1-1);z=rng.randint(Z0+1,Z1-1)
  if A[G-Y0,z-Z0,x-X0]==B['sand'] and A[G+1-Y0,z-Z0,x-X0]==0 and abs(x)>12:
    if rng.random()<0.16: put(x,G+1,z,x,G+rng.randint(1,3),z,'cactus')
    else: p(x,G+1,z,'sandstone')
# Guarantee main gate widths / gate locations match gameplay grid
GATES=[('front',216,0),('court',199,0),('district',134,0),('citadel',-27,3),('inner',-56,3),('north_outer',-234,3),('north_inner',-204,3)]
SIDE_GATES=[('west_outer',-104),('west_inner',-74),('east_inner',74),('east_outer',104)]
for name,z,rep in GATES:
  put(-4,G+1,z-2,4,G+6,z+2,'air')
  put(-4,G+1,z,4,G+6,z,'iron_bars')
for name,x in SIDE_GATES:
  put(x,G+1,-134,x,G+6,-126,'iron_bars')
# LIVING CITY EXPANSION -- orthogonal fortified wings, with bridge connections.
def wingwall(s):
    lo,hi=sorted((s*104,s*190))
    paved(lo,-16,hi,138,'smooth_sandstone')
    # wall and towers around the entire new ward
    for x in (lo,hi):
        put(x-1,G+1,-16,x+1,G+9,138,'sandstone')
        put(x-2,G+9,-16,x+2,G+10,138,'cut_sandstone')
        for z in (-12,25,64,101,134):tower(x,z,4,14)
    for z in (-16,138):
        put(lo,G+1,z-1,hi,G+9,z+1,'sandstone')
        put(lo,G+9,z-2,hi,G+10,z+2,'cut_sandstone')
        for x in range(lo+11,hi,21):tower(x,z,4,14)
    # bridges to original lower city's circulation paths. Open tunnel in each old / new wall.
    for z in (52,113):
        a,b=sorted((s*76,s*147))
        paved(a,z-3,b,z+3,'smooth_sandstone')
        for xx in (s*82,s*104):
            put(xx-5,G+1,z-3,xx+5,G+6,z+3,'air')
            put(xx-5,G+7,z-4,xx+5,G+9,z+4,'cut_sandstone')
    xx=s*147
    paved(xx-4,-12,xx+4,138,'cut_sandstone')
    for z in [-10,12,39,52,79,102,113,130]:
        paved(lo+4,z-2,hi-4,z+2,'smooth_sandstone')
        for x in (xx-7,xx+7):p(x,G+1,z,'sea_lantern')
    # outer southern portal (pedestrian route to guest precinct on east, river park on west)
    put(xx-4,G+1,134,xx+4,G+6,141,'air')
    put(xx-5,G+7,135,xx+5,G+10,141,'cut_sandstone')
    for x in (xx-8,xx+8):col(x,139,G+1,10,'lapis_block')
    paved(xx-4,138,xx+4,151,'smooth_sandstone')
for s in (-1,1):wingwall(s)
# Western family quarter: houses around gardens, nursery, clinic, open schoolyard.
for x in (-174,-121):
    for z in (1,24,71,94,124):
        house(x,z,17,15,7+(z%3),style=(z%4))
# nursery & care courtyard, with play blocks, books, benches, shaded trees
paved(-165,42,-154,64,'red_sandstone')
house(-162,51,13,17,7,2)
for x,z in [(-153,46),(-153,60),(-178,47),(-178,60)]:palm(x,z,8)
fountain(-174,52,4)
# family clinic opposite the nursery
house(-119,48,19,19,9,2)
for x in (-125,-122):p(x,G+1,46,'white_wool')
# courtyard training area
for x,z in [(-134,15),(-159,15),(-134,82),(-159,82),(-134,122),(-159,122)]:fountain(x,z,3)
# East institutional wing, central axis with multiple educational buildings.
# Main school, technical academy, research institute and observatory, archive annex
temple(122,2,27,25,15,'lapis_block')
temple(174,2,27,25,15,'lapis_block')
# School campus classroom furnishings and chalk boards at the sanctuary interior
for x in (122,174):
    for xx in (x-7,x-3,x+3,x+7):
      for zz in (-1,4,9):p(xx,G+2,zz,'oak_planks')
    put(x-6,G+3,-6,x+6,G+5,-6,'polished_blackstone')
temple(122,32,27,27,16,'lapis_block')
temple(174,32,27,27,18,'gold_block')
# Library archive annex and educational gardens
temple(122,82,27,27,20,'lapis_block')
for xx in (116,120,124,128):
    put(xx,G+2,76,xx,G+4,87,'bookshelf')
# Observatory (ring dome with gold peak and open observation plaza)
paved(160,68,188,96,'cut_sandstone')
circle(174,82,11,13,G+1,G+8,'sandstone',gap=2)
circle(174,82,10,13,G+9,G+9,'lapis_block')
for l in range(8):
    circle(174,82,max(0,11-l-1),11-l,G+10+l,G+10+l,'smooth_sandstone')
p(174,G+18,82,'gold_block'); put(172,G+1,94,176,G+5,96,'air')
for x,z in [(122,123),(174,123)]:farm(x,z,19,17)
for x,z in [(138,21),(156,21),(138,101),(156,101)]:palm(x,z,9)
# Protected visitor precinct outside the eastern wing but linked to the entry court.
paved(105,151,189,214,'smooth_sandstone')
for x in (104,190):
    put(x-1,G+1,151,x+1,G+8,214,'sandstone')
    for z in (152,182,213):tower(x,z,4,12)
for z in (151,214):
    put(105,G+1,z-1,189,G+8,z+1,'sandstone')
    put(104,G+8,z-2,190,G+9,z+2,'cut_sandstone')
    put(143,G+1,z-3,151,G+6,z+3,'air')
    put(142,G+7,z-2,152,G+10,z+2,'cut_sandstone')
paved(143,138,151,230,'smooth_sandstone')
paved(0,225,147,231,'smooth_sandstone')
temple(147,179,31,31,22,'lapis_block')
for x in (119,175):
    house(x,177,17,23,9,2)
    fountain(x,201,6)
    for z in (161,208):palm(x,z,9)
for x in (135,159):obelisk(x,208,17)
# Council chamber and governor's palace are the existing inner citadel; gilded identity markers.
for x,z,mat in [(0,-147,'gold_block'),(48,-89,'lapis_block'),(-47,-174,'lapis_block')]:
    for dx in (-3,3):p(x+dx,G+1,z+21,mat)
# Citizen anchors on verified open streets, not inside opaque monuments. Maps identify nearby institutions.
# render top map with shaded block elevation; exact built geometry
palette={
'air':'#000000','sand':'#d7b77d','sandstone':'#bfa16e','smooth_sandstone':'#ead3a4','cut_sandstone':'#cfb17f','chiseled_sandstone':'#ae8859','red_sandstone':'#ad7750','smooth_red_sandstone':'#bb8357','polished_blackstone':'#303238','polished_blackstone_bricks':'#424149','gold_block':'#e7bb40','lapis_block':'#345f96','water':'#468c9e','stone':'#777777','stone_bricks':'#888888','sea_lantern':'#e9ffff','lantern':'#f8b563','oak_planks':'#9b7844','dark_oak_planks':'#6a4a31','bookshelf':'#9f7a45','chest':'#8d552b','crafting_table':'#87592f','furnace':'#676564','hay_block':'#c3ab42','farmland':'#82624a','wheat':'#a7ad49','cactus':'#729954','oak_leaves':'#59854b','oak_log':'#8f7343','white_wool':'#f3ead8','orange_wool':'#dca451','blue_wool':'#386b9a','terracotta':'#ac785d','iron_bars':'#666c6c','redstone_lamp':'#c08749','quartz_block':'#f4e8d2','blue_terracotta':'#5a779e','green_terracotta':'#74914e','red_terracotta':'#bc6153','gravel':'#a69d90','glass':'#a0c4ca','copper_block':'#ad744b','emerald_block':'#4eab75','obsidian':'#25252d'}
height=(A.shape[0]-1)-np.argmax(A[::-1]>0,axis=0)
top=A[height,np.arange(A.shape[1])[:,None],np.arange(A.shape[2])[None,:]]
rgb=np.array([[int(palette[b][i:i+2],16) for i in (1,3,5)] for b in blocks],float)[top]
sh=1+np.clip((height-np.roll(height,1,axis=0))*0.036,-0.24,0.20)+np.clip((height-np.roll(height,1,axis=1))*0.02,-0.18,.15)
rgb=np.clip(rgb*sh[:,:,None],0,255).astype(np.uint8)
im=Image.fromarray(rgb).resize((960,1344),Image.Resampling.NEAREST)
# clean atlas layout with legend on side
atlas=Image.new('RGB',(1470,1460),'#171d22'); draw=ImageDraw.Draw(atlas)
font='/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf'; bold='/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf'
def ft(n,b=False):return ImageFont.truetype(bold if b else font,n)
atlas.paste(im,(28,85)); draw.text((28,18),'CITY OF TWO HORIZONS • LIVING CIVILIZATION',font=ft(30,True),fill='#f3e2c4')
draw.text((28,53),'480 × 672 blocks • NORTH ↑ • BEDROCK',font=ft(17),fill='#aab9bc')
labels=[(1,0,235,'Twin jackal monuments','Ceremonial entrance'),(2,0,184,'Ceremonial court','Double semicircular ramparts'),(3,0,76,'Lower city','Markets and government services'),(4,-147,74,'Family quarter','Homes, nursery and clinic'),(5,147,32,'Academy district','Schools, research and archives'),(6,147,179,'Visitor residence','Protected guest precinct'),(7,0,-147,'Royal council','Thoth’s government seat'),(8,-47,-174,'Grand Library','Civilization archives'),(9,0,-332,'Great pyramid','Secret chamber and monuments')]
for num,x,z,title,desc in labels:
    mx=28+(x-X0)*2; mz=85+(z-Z0)*2
    draw.ellipse((mx-16,mz-16,mx+16,mz+16),fill='#171d22',outline='#f9d79b',width=2)
    draw.text((mx,mz),str(num),font=ft(19,True),fill='#fff4dc',anchor='mm')
    yy=116+(num-1)*118
    draw.ellipse((1015,yy,1047,yy+32),fill='#d9b577')
    draw.text((1031,yy+16),str(num),font=ft(18,True),fill='#171d22',anchor='mm')
    draw.text((1065,yy),title,font=ft(18,True),fill='#f3e2c4')
    import textwrap
    for k,line in enumerate(textwrap.wrap(desc,width=31)):
      draw.text((1065,yy+34+k*23),line,font=ft(15),fill='#aab9bc')
draw.text((1015,1240),'Scale 100 blocks',font=ft(17),fill='#aab9bc')
draw.line((1015,1273,1215,1273),fill='#f3e2c4',width=4)
draw.line((1015,1265,1015,1281),fill='#f3e2c4',width=3);draw.line((1215,1265,1215,1281),fill='#f3e2c4',width=3)
atlas.save(OUT/'Living-City-Atlas.png')
# Save compact geometry for rendering / validation
np.savez_compressed('living_geometry.npz',A=A,blocks=blocks,x0=X0,z0=Z0,y0=Y0)
# Convert geometry to tile-local disjoint cuboids. merge contiguous rows and layers.
def cuboids(sub):
    active={}; result=[]
    for iy,layer in enumerate(sub):
      row_active={}; rects=[]
      for iz,row in enumerate(layer):
        changes=np.where(np.r_[True,row[1:]!=row[:-1],True])[0]
        runs={(int(a),int(b-1),int(row[a])) for a,b in zip(changes[:-1],changes[1:]) if row[a]}
        for k in list(row_active):
          if k not in runs:
            sz=row_active.pop(k);rects.append((k[0],k[1],sz,iz-1,k[2]))
        for k in runs:
          if k not in row_active:row_active[k]=iz
      for k,sz in row_active.items():rects.append((k[0],k[1],sz,layer.shape[0]-1,k[2]))
      rs=set(rects)
      for k in list(active):
        if k not in rs:
          sy=active.pop(k);result.append((*k,sy,iy-1))
      for k in rs:
        if k not in active:active[k]=iy
    for k,sy in active.items():result.append((*k,sy,sub.shape[0]-1))
    return result
def fn(name,lines):
    dest=P/'functions'/f'{name}.mcfunction';dest.parent.mkdir(parents=True,exist_ok=True)
    dest.write_text('\n'.join(lines)+'\n',encoding='utf8')
def raw(msg):return json.dumps({'rawtext':[{'text':msg}]},ensure_ascii=False,separators=(',',':'))
def tell(who,msg):return 'tellraw '+who+' '+raw(msg)
tiles=[]
# 64x64 tile chunks (max 16 chunks per tile)
for z in range(Z0,Z1+1,64):
  for x in range(X0,X1+1,64):
    xb=min(x+63,X1);zb=min(z+63,Z1)
    sub=A[:,z-Z0:zb-Z0+1,x-X0:xb-X0+1]
    boxes=cuboids(sub); commands=[]
    check=np.zeros_like(sub)
    for xa0,xb0,za0,zb0,bi,ya0,yb0 in boxes:
      # split large boxes vert: fill maximum 32768
      area=(xb0-xa0+1)*(zb0-za0+1)
      stride=max(1,32768//area)
      for ya in range(ya0,yb0+1,stride):
        yb=min(yb0,ya+stride-1)
        a=(x+xa0,Y0+ya,z+za0); b=(x+xb0,Y0+yb,z+zb0)
        check[ya:yb+1,za0:zb0+1,xa0:xb0+1]=bi
        name='minecraft:'+blocks[bi]
        commands.append('setblock '+' '.join(map(str,a))+' '+name if a==b else 'fill '+' '.join(map(str,a+b))+' '+name)
    assert np.array_equal(check,sub), (x,z)
    tiles.append((x,z,xb,zb,commands))
print('tiles',len(tiles),'commands',sum(len(t[4]) for t in tiles),'max per tile',max(len(t[4]) for t in tiles),'blocks',np.count_nonzero(A))
for idx,(x,z,xb,zb,cmds) in enumerate(tiles):
  load=f'city/build/load_{idx:02d}'; build=f'city/build/tile_{idx:02d}'; area=f'tcb{idx:02d}'
  fn(load,[f'tickingarea add {x} {G} {z} {xb} {G} {zb} {area} true',f'schedule on_area_loaded add tickingarea {area} {build}'])
  # split any long tile to separate functions (max lines still bounded)
  chunks=[cmds[i:i+700] for i in range(0,len(cmds),700)]
  for j,part in enumerate(chunks):fn(f'city/build/part_{idx:02d}_{j:02d}',part)
  lines=[f'function city/build/part_{idx:02d}_{j:02d}' for j in range(len(chunks))]
  lines += [f'scoreboard players set BuildStep tc_city {idx+1}', f'tickingarea remove {area}']
  if idx+1<len(tiles):
    if (idx+1)%5==0: lines += [tell('@a',f'City construction: {idx+1}/{len(tiles)} sectors complete.')]
    lines += [f'function city/build/load_{idx+1:02d}']
  else: lines += ['function city/finish']
  fn(build,lines)
# pack manifests
manifest={'format_version':2,'header':{'name':'City of Two Horizons | Living Desert Capital','description':'Generates a detailed 480x672 desert capital with functioning gates and simulated economy. Fresh flat Bedrock world only.','uuid':str(uuid.uuid4()),'version':[1,0,0],'min_engine_version':[1,21,0]},'modules':[{'type':'data','uuid':str(uuid.uuid4()),'version':[1,0,0]}]}
(P/'manifest.json').write_text(json.dumps(manifest,indent=2))
# icon from actual map geometry
im.crop((0,0,768,768)).resize((256,256)).save(P/'pack_icon.png')
fn('city/build', ['scoreboard objectives add tc_city dummy','scoreboard objectives add tc_rep dummy "City Reputation"','scoreboard objectives add tc_cd dummy','execute unless score Ready tc_city matches 1 unless score BuildStep tc_city matches 0.. run function city/start','execute if score Ready tc_city matches 1 run '+tell('@s','The city is already built. Use /function city/status.'),'execute if score BuildStep tc_city matches 1.. if score Ready tc_city matches 0 run '+tell('@s','Construction already started. If interrupted use /function city/resume.')])
fn('city/start',['scoreboard players set Ready tc_city 0','scoreboard players set BuildStep tc_city 0',tell('@a','Constructing 66 sectors. Stay in the world; construction runs automatically.'), 'function city/build/load_00'])
fn('city/resume',['execute if score Ready tc_city matches 0 run function city/resume_dispatch'])
for i in range(len(tiles)):
  fn(f'city/build/recover_{i:02d}',[f'schedule on_area_loaded clear tickingarea tcb{i:02d}',f'tickingarea remove tcb{i:02d}',f'function city/build/load_{i:02d}'])
fn('city/resume_dispatch',[f'execute if score BuildStep tc_city matches {i} run function city/build/recover_{i:02d}' for i in range(len(tiles))]+[f'execute if score BuildStep tc_city matches {len(tiles)} run function city/finish'])
# Finish: permanent small gate ticking areas, zones loaded as players visit. Separate tick functions.
init=['scoreboard players set Ready tc_city 1','scoreboard players set Clock tc_city 0','scoreboard players set Cycle tc_city 0','scoreboard players set Day tc_city 1','scoreboard players set Food tc_city 48','scoreboard players set Treasury tc_city 30','scoreboard players set Security tc_city 8','scoreboard players set Price tc_city 1','scoreboard players set Event tc_city 0','scoreboard players set Vault tc_city 0','scoreboard players set ThreatSpawned tc_city 0']
for name,z,rep in GATES: init += [f'scoreboard players set Gate_{name} tc_city 0']
for name,x in SIDE_GATES: init += [f'scoreboard players set Gate_{name} tc_city 0']
# gate ticking rectangles 2 chunk wide, z area enough only actual x±4
init+=['tickingarea add -4 -54 198 4 -54 216 tc_front true','tickingarea add -4 -54 134 4 -54 134 tc_district true','tickingarea add -4 -54 -56 4 -54 -27 tc_citadel true','tickingarea add -4 -54 -312 4 -54 -312 tc_vault true','tickingarea add -4 -54 -234 4 -54 -204 tc_north true','tickingarea add -104 -54 -134 -74 -54 -126 tc_west true','tickingarea add 74 -54 -134 104 -54 -126 tc_east true','setworldspawn 0 -54 244','tp @a 0 -54 244',tell('@a','City complete. Follow the processional avenue. /function city/help for mechanics.')]
# population spawn by scheduled areas (optional spawn function will load limited areas and use player proximity to avoid lag)
fn('city/finish',init)
fn('city/help',[
tell('@s','CITY OF TWO HORIZONS | Visit colored service pads along Lower City streets.'),
tell('@s','GREEN farm pad (-21,73): deliver 16 wheat. ORANGE stone pad (21,73): deliver 16 sandstone.'),
tell('@s','RED guard pad (-21,110): bring 8 rotten flesh. BLUE archive pad (21,110): bring a book.'),
tell('@s','Deliveries pay emeralds and reputation. 3 rep unlocks citadel gates; 8 rep opens the Great Pyramid vault.'),
tell('@s','Economy cycles every 120 real-time seconds while the world ticks. /function city/status shows state.'),
tell('@s','/function city/populate creates villagers and golems near loaded neighborhoods, once per zone.')])
# status + HUD
def scoreobj(names):
  out=[]
  for i,(label,name) in enumerate(names):
    if i:out.append({'text':'  |  '})
    out.extend([{'text':label+': '},{'score':{'name':name,'objective':'tc_city'}}])
  return json.dumps({'rawtext':out},separators=(',',':'))
status=scoreobj([('Day','Day'),('Food','Food'),('Treasury','Treasury'),('Security','Security'),('Price','Price')])
fn('city/status',['tellraw @s '+status,'execute if score Event tc_city matches 0 run '+tell('@s','Event: Calm trade.'),'execute if score Event tc_city matches 1 run '+tell('@s','Event: Drought; food supply contracts.'),'execute if score Event tc_city matches 2 run '+tell('@s','Event: Festival; archive donations rewarded.'),'execute if score Event tc_city matches 3 run '+tell('@s','Event: Border threat; guards needed.')])
(P/'functions/tick.json').write_text(json.dumps({'values':['city/tick']}))
fn('city/tick',['execute if score Ready tc_city matches 1 run function city/clock'])
fn('city/clock',['scoreboard players add Clock tc_city 1','execute if score Clock tc_city matches 20.. run function city/second'])
second=['scoreboard players set Clock tc_city 0','scoreboard players add Cycle tc_city 1','scoreboard players add @a tc_cd 0','scoreboard players add @a tc_rep 0','scoreboard players remove @a[scores={tc_cd=1..}] tc_cd 1','function city/gates','function city/contracts','function city/people','execute if score Event tc_city matches 3 if score ThreatSpawned tc_city matches 0 if entity @a[x=0,y=-54,z=234,r=20] run function city/events/patrol','execute if score Cycle tc_city matches 120.. run function city/day']
fn('city/second',second)
# gates at proximity. Rep checks; near ANY player prevents closure to avoid squeezing someone.
g=[]
for name,z,rep in GATES:
  sel=f'@a[x=0,y=-54,z={z},r=10'+(f',scores={{tc_rep={rep}..}}' if rep else '')+']'
  near=f'@a[x=0,y=-54,z={z},r=12]'
  g += [f'execute if entity {sel} if score Gate_{name} tc_city matches 0 run function city/gates/{name}_open',f'execute unless entity {near} if score Gate_{name} tc_city matches 1 run function city/gates/{name}_close']
  fn(f'city/gates/{name}_open',[f'fill -4 -54 {z} 4 -49 {z} minecraft:air',f'scoreboard players set Gate_{name} tc_city 1'])
  fn(f'city/gates/{name}_close',[f'fill -4 -54 {z} 4 -49 {z} minecraft:iron_bars',f'scoreboard players set Gate_{name} tc_city 0'])
for name,x in SIDE_GATES:
  sel=f'@a[x={x},y=-54,z=-130,r=10,scores={{tc_rep=3..}}]'
  near=f'@a[x={x},y=-54,z=-130,r=12]'
  g += [f'execute if entity {sel} if score Gate_{name} tc_city matches 0 run function city/gates/{name}_open',f'execute unless entity {near} if score Gate_{name} tc_city matches 1 run function city/gates/{name}_close']
  fn(f'city/gates/{name}_open',[f'fill {x} -54 -134 {x} -49 -126 minecraft:air',f'scoreboard players set Gate_{name} tc_city 1'])
  fn(f'city/gates/{name}_close',[f'fill {x} -54 -134 {x} -49 -126 minecraft:iron_bars',f'scoreboard players set Gate_{name} tc_city 0'])
g += ['execute if entity @a[x=0,y=-54,z=-312,r=10,scores={tc_rep=8..}] if score Vault tc_city matches 0 run function city/vault_open']
fn('city/gates',g)
fn('city/vault_open',['fill -3 -54 -312 3 -49 -312 minecraft:air','scoreboard players set Vault tc_city 1',tell('@a[x=0,y=-54,z=-312,r=15]','The sealed chamber recognizes your reputation. The Vault of Two Horizons is open.')])
# Contract service no operator commands required; use location + item inventory.
contracts=[]
for key,(x,z),item,count,price in [('food',SERVICES['food'],'wheat',16,1),('stone',SERVICES['stone'],'sandstone',16,1),('guard',SERVICES['guard'],'rotten_flesh',8,2),('archive',SERVICES['archive'],'book',1,1)]:
  sel='@a[x=%d,y=-54,z=%d,r=2,scores={tc_cd=0},hasitem={item=minecraft:%s,quantity=%d..}]'%(x,z,item,count)
  contracts.append(f'execute as {sel} at @s run function city/contracts/{key}')
  lines=[f'clear @s minecraft:{item} 0 {count}','scoreboard players set @s tc_cd 30','scoreboard players add @s tc_rep 1']
  if key=='food':
    lines += ['scoreboard players add Food tc_city 12','execute if score Price tc_city matches 1 run give @s emerald 1','execute if score Price tc_city matches 2 run give @s emerald 2','execute if score Price tc_city matches 3 run give @s emerald 3',tell('@s','Granary stocked: +12 food, +1 reputation. Market-rate emeralds paid.')]
  elif key=='stone':
    lines += ['scoreboard players add Treasury tc_city 3','give @s emerald 1',tell('@s','Masons stocked: +3 treasury, +1 reputation, +1 emerald.')]
  elif key=='guard':
    lines += ['scoreboard players add Security tc_city 2','give @s emerald 2',tell('@s','Border protected: +2 security, +1 reputation, +2 emeralds.')]
  else:
    lines += ['scoreboard players add Treasury tc_city 1','give @s emerald 1','execute if score Event tc_city matches 2 run give @s emerald 1',tell('@s','Archive expanded: +1 treasury, +1 reputation, emerald reward.')]
  fn(f'city/contracts/{key}',lines)
fn('city/contracts',contracts)
# City cycle with persistent stats and event-driven supply.
fn('city/day',['scoreboard players set Cycle tc_city 0','scoreboard players add Day tc_city 1','scoreboard players add Food tc_city 4','scoreboard players remove Food tc_city 6','scoreboard players add Treasury tc_city 3','scoreboard players remove Treasury tc_city 2','scoreboard players random Roll tc_city 1 100','scoreboard players set Event tc_city 0','execute if score Roll tc_city matches 1..20 run function city/events/drought','execute if score Roll tc_city matches 21..35 if score Food tc_city matches 24.. if score Treasury tc_city matches 12.. run function city/events/festival','execute if score Roll tc_city matches 36..50 run function city/events/threat','execute if score Food tc_city matches ..0 run scoreboard players set Food tc_city 0','execute if score Treasury tc_city matches ..0 run scoreboard players set Treasury tc_city 0','execute if score Security tc_city matches ..0 run scoreboard players set Security tc_city 0','execute if score Food tc_city matches 129.. run scoreboard players set Food tc_city 128','execute if score Security tc_city matches 21.. run scoreboard players set Security tc_city 20','scoreboard players set Price tc_city 1','execute if score Food tc_city matches ..35 run scoreboard players set Price tc_city 2','execute if score Food tc_city matches ..15 run scoreboard players set Price tc_city 3','function city/beacons','tellraw @a '+status])
fn('city/events/drought',['scoreboard players set Event tc_city 1','scoreboard players remove Food tc_city 8',tell('@a','Drought: harvest reduced. The granary pays more when supplies are scarce.')])
fn('city/events/festival',['scoreboard players set Event tc_city 2','scoreboard players remove Food tc_city 6','scoreboard players remove Treasury tc_city 5',tell('@a','Festival: the Archive offers a bonus emerald for book deliveries.')])
fn('city/events/threat',['scoreboard players set Event tc_city 3','scoreboard players set ThreatSpawned tc_city 0','scoreboard players remove Security tc_city 2',tell('@a','Border threat: turn in rotten flesh at the Guard Quarter to restore city security.')])
fn('city/events/patrol',['summon minecraft:husk -17 -54 232','summon minecraft:husk 17 -54 232','summon minecraft:husk -17 -54 240','scoreboard players set ThreatSpawned tc_city 1',tell('@a[x=0,y=-54,z=234,r=25]','Hostile scouts have appeared outside the southern gate.')])
fn('city/beacons',['execute if score Food tc_city matches ..15 run setblock -3 -39 134 minecraft:redstone_block','execute if score Food tc_city matches 16..35 run setblock -3 -39 134 minecraft:gold_block','execute if score Food tc_city matches 36.. run setblock -3 -39 134 minecraft:emerald_block','execute if score Security tc_city matches ..3 run setblock 0 -39 134 minecraft:redstone_block','execute if score Security tc_city matches 4..7 run setblock 0 -39 134 minecraft:gold_block','execute if score Security tc_city matches 8.. run setblock 0 -39 134 minecraft:emerald_block','execute if score Event tc_city matches 0 run setblock 3 -39 134 minecraft:lapis_block','execute if score Event tc_city matches 1 run setblock 3 -39 134 minecraft:orange_wool','execute if score Event tc_city matches 2 run setblock 3 -39 134 minecraft:gold_block','execute if score Event tc_city matches 3 run setblock 3 -39 134 minecraft:redstone_block'])
# Gradual population: each zone spawns once when a player is close. No reliance on unloaded chunks.
zones=[(-43,35,4),(43,35,4),(-42,108,4),(42,108,4),(-42,-130,3),(42,-130,3),(-20,154,3),(20,154,3)]
people=[]
for i,(x,z,n) in enumerate(zones):
  initname=f'Pop{i}'
  people += [f'execute if entity @a[x={x},y=-54,z={z},r=18] unless score {initname} tc_city matches 1 run function city/people/zone_{i}']
  lines=[f'summon minecraft:villager_v2 {x+dx} -54 {z}' for dx in range(-n//2,n-n//2)]
  lines += [f'summon minecraft:iron_golem {x} -54 {z+2}',f'scoreboard players set {initname} tc_city 1']
  fn(f'city/people/zone_{i}',lines)
fn('city/people',people)
fn('city/populate',['function city/people',tell('@s','Visit each neighborhood to populate it. Each zone spawns only once.')])
# README and world build specs
readme=f'''# City of Two Horizons — Bedrock Edition
This is an original, generated desert capital inspired by the reference image, not an existing Minecraft map. It is a **behavior pack** for modern Minecraft Bedrock (Windows, Android, iOS), not a ready-to-import .mcworld.

## Install and construct
1. Open Living-City-Base.mcpack with Minecraft. Create a NEW Creative **Flat** world, enable cheats, activate the behavior pack under Behavior Packs, then enter the Overworld. Do not use an existing world: coordinates x {X0}..{X1}, z {Z0}..{Z1}, y {Y0}..{Y1} are overwritten.
2. Run `/function city/build`. Wait while the generator loads and builds {len(tiles)} sectors, then teleports players to the southern gate. Keep the world open. On slower phones this may take many minutes.
3. If the build stops, run `/function city/resume` only after progress has genuinely stopped. The last completed sector is recorded; completed sectors are not repeated.
4. Explore in Creative first. Then optionally switch to Survival. /function city/help, /function city/status.
5. This pack has been structurally validated offline, not launched in a Bedrock game. If your version rejects a command, report the content log; keep a backup.

## Site layout (world x,z)
- Twin jackal monuments (±48,235), ceremonial south gate (0,216).
- Semicircular forecourt (center 0,132; radii 84, 67).
- Rectangular lower city (x ±82, z -27..132); two canal flanks (x ±90).
- Citadel (center 0,-130; radii 104,74), ring canal (r 112..121).
- Grand temple (0,-147), processional pyramid (0,-179), obelisks, four sanctuary complexes.
- Great pyramid (0,-332; half-width 72, height 73 blocks) with interior chambers, secret gated chamber, two satellite and two minor pyramids.
- West meandering river and bridges, guard towers, fountains, palms, farm plots, decorated houses, stalls, roofs, colonnades.
- Foundation level y=-55; playable floor y=-54. City bounds 480 × 672 blocks.

## Actual playable logic
- Public gates open when any player approaches; close when all leave. All citadel gates open if a nearby player has at least 3 reputation, and remain open while anyone is close.
- Four marked delivery pads: green (-21,73) 16 wheat; orange (21,73) 16 sandstone; red (-21,110) 8 rotten flesh; blue (21,110) 1 book. Stand on the pad carrying the requested item to trade automatically. 30-second cooldown per player.
- Each delivery increases reputation. At 8 reputation, approach the Great Pyramid vault seal (0,-312) to open it permanently.
- Food/Treasury/Security stocks persist in scoreboards. Every 120 seconds of loaded gameplay, production and consumption update, and randomized drought/festival/border threat events alter stocks. Threats spawn husks near the southern gate when a player approaches; physical colored beacons on the district gate indicate food, security and current event. The wheat delivery payout scales from 1 to 3 emeralds with scarcity. Archive festival bonus.
- Neighborhoods spawn villagers and one iron golem each when explored for the first time. These are vanilla mobs, not fully simulated intelligent citizens. Villager housing and jobs are primarily decorative unless players place proper linked beds/workstations.
- The simulation runs only while the world/server is running. Offline progression requires an external server/agent integration (e.g. a dedicated server with Thothcraft Edge Brain).
- Required cheats; no experimental Script API, server mod, or internet connection during gameplay. The pack uses Bedrock functions, schedules, ticking areas and scoreboards.

## Expansion ideas
Real logistics via hoppers/minecarts, linked beds/workstations for vanilla village behavior, custom named NPCs and scripted dialogue, dynamic building construction, faction relationships, weather/water controls, quest chains, archaeological discoveries, elections, and an Edge Brain-controlled city director. These are not all implemented in this pack.
'''
(OUT/'Living-City-Base-Guide.md').write_text(readme)
# correct informational count
start=P/'functions/city/start.mcfunction';start.write_text(start.read_text().replace('66 sectors',f'{len(tiles)} sectors'))
# archive
with zipfile.ZipFile(OUT/'Living-City-Base.mcpack','w',zipfile.ZIP_DEFLATED,compresslevel=9) as zf:
    for path in P.rglob('*'):
      if path.is_file():zf.write(path,path.relative_to(P))
# Validate structure, function refs, fill bounds and counts
with zipfile.ZipFile(OUT/'Living-City-Base.mcpack') as zf:
  assert zf.testzip() is None
  files=set(zf.namelist()); funcs={s[len('functions/'):-len('.mcfunction')] for s in files if s.endswith('.mcfunction')}
  for path in files:
    if not path.endswith('.mcfunction'):continue
    for line in zf.read(path).decode().splitlines():
      import re
      m=re.search(r'(?:^function | run function )(city/[a-z0-9_/]+)$',line)
      if m: assert m.group(1) in funcs, (path,line)
      m=re.search(r'^schedule on_area_loaded add tickingarea \S+ (city/[a-z0-9_/]+)$',line)
      if m: assert m.group(1) in funcs, (path,line)
  print('functions',len(funcs),'pack bytes', (OUT/'Living-City-Base.mcpack').stat().st_size)
print('finished')
