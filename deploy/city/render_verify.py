import numpy as np, ast, math, collections, json
from PIL import Image,ImageDraw,ImageFont
from pathlib import Path
ROOT=Path(__file__).resolve().parent
d=np.load(ROOT/'living_geometry.npz'); A=d['A']; names=list(d['blocks']); X0=int(d['x0']); Z0=int(d['z0']); Y0=int(d['y0'])
B={n:i for i,n in enumerate(names)}
tree=ast.parse((ROOT/'build_living_city.py').read_text()); palette=next(ast.literal_eval(node.value) for node in tree.body if isinstance(node,ast.Assign) and any(isinstance(t,ast.Name) and t.id=='palette' for t in node.targets))
# BFS over pedestrian routes with gates opened, vault conditional.
a=A.copy()
for z in [216,199,134,-27,-56,-234,-204]: a[-54-Y0:-48-Y0,z-Z0,-4-X0:5-X0]=0
for x in [-104,-74,74,104]: a[-54-Y0:-48-Y0,-134-Z0:-125-Z0,x-X0]=0
a[-54-Y0:-48-Y0,-312-Z0,-3-X0:4-X0]=0
passable=(a[-54-Y0]==0)&(a[-53-Y0]==0)&(a[-55-Y0]!=0)&(a[-55-Y0]!=B['water'])
def bfs(start):
 q=collections.deque([start]); seen={start}
 while q:
  x,z=q.popleft()
  for nx,nz in [(x+1,z),(x-1,z),(x,z+1),(x,z-1)]:
   if X0<=nx<X0+passable.shape[1] and Z0<=nz<Z0+passable.shape[0] and (nx,nz) not in seen and passable[nz-Z0,nx-X0]: seen.add((nx,nz));q.append((nx,nz))
 return seen
seen=bfs((0,244)); points={'front court':(0,190),'district':(0,100),'food':(-21,73),'quarry':(21,73),'guard':(-21,110),'archive':(21,110),'citadel':(0,-40),'inner city':(0,-80),'pyramid approach':(0,-250),'pyramid seal':(0,-311),'pyramid chamber':(0,-332),'north chamber':(0,-365),'family quarter':(-147,74),'nursery':(-153,52),'clinic':(-126,61),'school':(147,13),'academy':(147,40),'research':(147,32),'archive':(147,82),'visitor residence':(147,203),'grand library':(-47,-151),'thoth council':(0,-117)}
for label,pos in points.items():print(label,pos,pos in seen)
assert all(pos in seen for pos in points.values())
# closed gates physically present at correct coordinates
for z in [216,199,134,-27,-56,-234,-204]: assert np.all(A[-54-Y0:-48-Y0,z-Z0,-4-X0:5-X0]==B['iron_bars'])
for x in [-104,-74,74,104]: assert np.all(A[-54-Y0:-48-Y0,-134-Z0:-125-Z0,x-X0]==B['iron_bars'])
# camera-visible voxel faces, exact model. Polygon painter far-to-near.
faces=[]
solid=A!=0
for face,axis in enumerate([0,1,2]):
  nxt=np.zeros_like(solid)
  sl1=[slice(None)]*3; sl2=[slice(None)]*3
  sl1[axis]=slice(0,-1);sl2[axis]=slice(1,None)
  nxt[tuple(sl1)]=solid[tuple(sl2)]
  mask=solid & ~nxt
  y,z,x=np.nonzero(mask); b=A[y,z,x]
  # exclude submerged lower water side faces; draw top surface
  if face>0:
    keep=b!=B['water']; x=x[keep]; y=y[keep]; z=z[keep]; b=b[keep]
  f=np.column_stack((x+X0,y+Y0,z+Z0,b,np.full(len(b),face)))
  faces.append(f)
F=np.concatenate(faces)
# view from east-southeast, elevated
theta=math.radians(19); el=math.radians(43)
cx,cz=math.sin(theta),math.cos(theta); si,co=math.sin(el),math.cos(el)
x,y,z=F[:,0],F[:,1],F[:,2]
depth=(x*cx+z*cz)*co+y*si + .2
# painter order
order=np.argsort(depth,kind='stable');F=F[order]
def proj(x,y,z):return (x*cz-z*cx, (x*cx+z*cz)*si-y*co)
corners=[proj(xx,yy,zz) for xx in [X0,X0+A.shape[2]] for zz in [Z0,Z0+A.shape[1]] for yy in [Y0,Y0+A.shape[0]]]
u0=min(x for x,y in corners); u1=max(x for x,y in corners);v0=min(y for x,y in corners);v1=max(y for x,y in corners)
W,H=1600,1540;scale=min((W-90)/(u1-u0),(H-130)/(v1-v0)); ox=(W-scale*(u1-u0))/2-u0*scale;oy=55-v0*scale
def screen(x,y,z):u,v=proj(x,y,z);return (round(u*scale+ox),round(v*scale+oy))
# corners offsets, face polygons visible from +x,+z,+y
offsets=[[(0,1,0),(1,1,0),(1,1,1),(0,1,1)],[(0,0,1),(1,0,1),(1,1,1),(0,1,1)],[(1,0,0),(1,1,0),(1,1,1),(1,0,1)]]
colors=[]
for b in names:
 col=tuple(int(palette[b][j:j+2],16) for j in [1,3,5])
 colors.append([tuple(round(c*shade) for c in col) for shade in [1.0,.78,.65]])
im=Image.new('RGB',(W,H),'#19242a');draw=ImageDraw.Draw(im)
for xx,yy,zz,b,f in F:
 pts=[screen(xx+dx,yy+dy,zz+dz) for dx,dy,dz in offsets[f]]
 color=colors[b][f]
 draw.polygon(pts,fill=color)
font='/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf';bold='/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf'
draw.text((35,24),'CITY OF TWO HORIZONS • LIVING CIVILIZATION',font=ImageFont.truetype(bold,30),fill='#f4e3bc')
draw.text((35,65),'Generated block geometry • southeast view • 480 × 672 blocks',font=ImageFont.truetype(font,18),fill='#aebec2')
im.save(ROOT/'Living-City-3D.png')
print('Rendered',len(F),'visible candidate faces')
