
from PIL import Image, ImageDraw, ImageFont
from pathlib import Path
d=Path("/Users/crymang/Works/KunKun/design/branding/v20")
nums=[f"{i:02d}" for i in range(1,21)]
FB="/System/Library/Fonts/Hiragino Sans GB.ttc"
fnum=ImageFont.truetype(FB,13)
fcap=ImageFont.truetype(FB,13)
topbg=(15,19,27,255)
size=20
slot=54
W=slot*20+40; H=132
sh=Image.new("RGBA",(W,H),topbg); dr=ImageDraw.Draw(sh)
dr.text((20,12),"应用内真实尺寸（顶栏 20px / 侧栏 24px / 任务栏 32px）",fill=(120,132,152,255),font=fcap)
y=46
for i,n in enumerate(nums):
    im=Image.open(d/f"m-{n}.png").convert("RGBA")
    x=20+i*slot
    for j,s in enumerate((20,24,32)):
        tile=Image.new("RGBA",(s,s),(15,19,27,255)); tile.alpha_composite(im.resize((s,s),Image.LANCZOS))
        sh.alpha_composite(tile,(x+ (j*9), y + (0 if s==20 else 0)))
    dr.text((x+2,y+38),n,fill=(150,160,180,255),font=fnum)
sh.convert("RGB").save(d/"strip-sizes.png")
print(sh.size)
