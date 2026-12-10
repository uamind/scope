
from PIL import Image, ImageDraw, ImageFont
from pathlib import Path
d=Path("/Users/crymang/Works/KunKun/design/branding/v20")
nums=[f"{i:02d}" for i in range(1,21)]
names={"01":"取景核","02":"取景点","03":"断环","04":"环光","05":"双环","06":"准星盘","07":"十字","08":"三叶","09":"六叶","10":"雷达",
"11":"罗盘","12":"靶扫","13":"字母S","14":"括号S","15":"镜头","16":"瞳孔","17":"指纹","18":"栅格","19":"读数","20":"棱镜"}
cols=4; rows=5
cell_w=250; cell_h=286; pad=18
W=cols*cell_w+pad*2; H=rows*cell_h+pad*2+52
sheet=Image.new("RGBA",(W,H),(16,18,24,255)); dr=ImageDraw.Draw(sheet)
dark=(11,14,20,255)
font=None
try:
    font=ImageFont.truetype("/System/Library/Fonts/PingFang.ttc", 15)
    fps=ImageFont.truetype("/System/Library/Fonts/PingFang.ttc", 13)
    fbig=ImageFont.truetype("/System/Library/Fonts/PingFang.ttc", 17)
except Exception:
    font=ImageFont.load_default(); fps=font; fbig=font
dr.text((pad+6,18),"SCOPE · 巡界 —— 20 个图标候选",fill=(240,244,252,255),font=fbig)
dr.text((pad+6,40),"每格：主尺寸 + 64 / 32 / 16 px 实际大小",fill=(140,150,170,255),font=fps)
for idx,n in enumerate(nums):
    r=idx//cols; c=idx%cols
    x=pad+c*cell_w; y=pad+52+r*cell_h
    dr.rounded_rectangle([x+6,y+6,x+cell_w-10,y+cell_h-12],radius=10,fill=(24,27,34,255),outline=(40,46,58,255))
    im=Image.open(d/f"m-{n}.png").convert("RGBA")
    big=154
    t=im.resize((big,big),Image.LANCZOS)
    sheet.alpha_composite(t,(x+14,y+12))
    sx=x+14+big+10
    for i,s in enumerate((64,32,16)):
        tile=Image.new("RGBA",(s,s),dark); tile.alpha_composite(im.resize((s,s),Image.LANCZOS))
        sheet.alpha_composite(tile,(sx+ (0 if i==0 else 0), y+12+ (0 if i==0 else 0)))
        sx+=s+8
        if i==0:
            pass
    # 重新摆放小尺寸：竖排在右侧
    sheet.paste(Image.new("RGBA",(90,170),(24,27,34,255)),(x+14+big+4,y+8))
    yy=y+12
    for s in (64,32,16):
        tile=Image.new("RGBA",(s,s),dark); tile.alpha_composite(im.resize((s,s),Image.LANCZOS))
        sheet.alpha_composite(tile,(x+14+big+10, yy)); yy+=s+9
    dr.text((x+16,y+cell_h-52), f"{n}  {names[n]}", fill=(226,232,244,255), font=font)
sheet.convert("RGB").save(d/"picks-20.png")
print(sheet.size)
