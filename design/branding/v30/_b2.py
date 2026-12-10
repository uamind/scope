
from PIL import Image, ImageDraw, ImageFont
from pathlib import Path
d=Path("/Users/crymang/Works/KunKun/design/branding/v30")
nums=[f"{i:02d}" for i in range(1,21)]
zh={"01":"极光","02":"纯黑","03":"纸白","04":"琥珀","05":"青墨","06":"网格","07":"满幅","08":"丝带","09":"轨道","10":"切角",
"11":"点阵","12":"光圈","13":"指针","14":"折光","15":"分割","16":"光束","17":"镂空","18":"交叠","19":"钥匙","20":"等高线"}
en={"01":"Aurora S","02":"Mono S","03":"Paper frame","04":"Amber","05":"Teal ink","06":"Mesh ring","07":"Bleed","08":"Ribbon",
"09":"Orbit","10":"Cut","11":"Dot S","12":"Iris","13":"Needle","14":"Prism","15":"Split","16":"Beam","17":"Negative","18":"Overlap","19":"Key","20":"Contour"}
FB="/System/Library/Fonts/Hiragino Sans GB.ttc"
fT=ImageFont.truetype(FB,17); fN=ImageFont.truetype(FB,16); fS=ImageFont.truetype(FB,12)
fE=ImageFont.truetype("/System/Library/Fonts/Supplemental/Arial Unicode.ttf",11)
cols=4; rows=5; cw=262; chh=300; pad=20; head=66
W=cols*cw+pad*2; H=rows*chh+pad*2+head
sh=Image.new("RGBA",(W,H),(14,15,20,255)); dr=ImageDraw.Draw(sh)
dr.text((pad,20),"SCOPE · 巡界 — 第二批 20 个方向",fill=(244,247,252,255),font=fT)
dr.text((pad,44),"换过设计语言：不同底色体系 / 满幅构图 / 立体与负空间；右侧小图为 64 / 32 / 16 px 实际大小",fill=(128,138,158,255),font=fS)
card=(24,26,33,255); edge=(41,45,56,255)
for idx,n in enumerate(nums):
    r=idx//cols; c=idx%cols
    x=pad+c*cw+4; y=pad+head+r*chh+4
    dr.rounded_rectangle([x,y,x+cw-14,y+chh-14],radius=12,fill=card,outline=edge)
    im=Image.open(d/f"m-{n}.png").convert("RGBA")
    big=150
    sh.alpha_composite(im.resize((big,big),Image.LANCZOS),(x+14,y+12))
    sx=x+14+big+12; yy=y+16
    for s in (64,32,16):
        tile=Image.new("RGBA",(s,s),(14,15,20,255)); tile.alpha_composite(im.resize((s,s),Image.LANCZOS))
        sh.alpha_composite(tile,(sx,yy)); yy+=s+10
    dr.text((x+16,y+chh-74), f"{n}  {zh[n]}", fill=(234,239,248,255), font=fN)
    dr.text((x+16,y+chh-50), en[n], fill=(118,128,148,255), font=fE)
sh.convert("RGB").save(d/"batch2.png")
print(sh.size)
