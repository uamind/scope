
from PIL import Image, ImageDraw, ImageFont
from pathlib import Path
d=Path("/Users/crymang/Works/KunKun/design/branding/v20")
nums=[f"{i:02d}" for i in range(1,21)]
names={"01":"取景核","02":"取景点","03":"断环","04":"环光","05":"双环","06":"准星盘","07":"十字","08":"三叶","09":"六叶","10":"雷达",
"11":"罗盘","12":"靶扫","13":"字母S","14":"括号S","15":"镜头","16":"瞳孔","17":"指纹","18":"栅格","19":"读数","20":"棱镜"}
names_en={"01":"Core","02":"Lock-on","03":"Open ring","04":"Arc","05":"Twin ring","06":"Reticle disc","07":"Crosshair","08":"Tri-blade","09":"Hex blade","10":"Radar",
"11":"Compass","12":"Saturn","13":"S mark","14":"S frame","15":"Lens","16":"Iris","17":"Print","18":"Matrix","19":"Readout","20":"Prism"}
FP="/System/Library/Fonts/Hiragino Sans GB.ttc"
fname=ImageFont.truetype(FP,17)
fnum=ImageFont.truetype(FP,16)
fsm=ImageFont.truetype(FP,12)
enc=ImageFont.truetype("/System/Library/Fonts/Supplemental/Arial Unicode.ttf",11)
cols=4; rows=5
cw,chh=260,300; pad=20
head=64
W=cols*cw+pad*2; H=rows*chh+pad*2+head
sh=Image.new("RGBA",(W,H),(15,17,23,255)); dr=ImageDraw.Draw(sh)
dr.text((pad,20),"SCOPE · 巡界  20 个图标候选",fill=(242,246,252,255),font=fname)
dr.text((pad,44),"大图 + 64 / 32 / 16 px 实际大小；深色底为应用内真实观感",fill=(132,142,162,255),font=fsm)
card=(25,28,36,255); edge=(42,48,60,255); dark=(11,14,20,255)
for idx,n in enumerate(nums):
    r=idx//cols; c=idx%cols
    x=pad+c*cw+4; y=pad+head+r*chh+4
    dr.rounded_rectangle([x,y,x+cw-14,y+chh-14],radius=12,fill=card,outline=edge)
    im=Image.open(d/f"m-{n}.png").convert("RGBA")
    big=150
    sh.alpha_composite(im.resize((big,big),Image.LANCZOS),(x+14,y+12))
    sx=x+14+big+12; yy=y+12
    for s in (64,32,16):
        tile=Image.new("RGBA",(s,s),dark); tile.alpha_composite(im.resize((s,s),Image.LANCZOS))
        sh.alpha_composite(tile,(sx,yy)); yy+=s+10
    dr.text((x+16,y+chh-72), f"{n}  {names[n]}", fill=(232,238,248,255), font=fnum)
    dr.text((x+16,y+chh-48), names_en[n], fill=(120,130,150,255), font=enc)
sh.convert("RGB").save(d/"picks-20.png")
print(sh.size)
