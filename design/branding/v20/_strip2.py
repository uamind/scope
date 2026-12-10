
from PIL import Image, ImageDraw, ImageFont
from pathlib import Path
d=Path("/Users/crymang/Works/KunKun/design/branding/v20")
nums=[f"{i:02d}" for i in range(1,21)]
FB="/System/Library/Fonts/Hiragino Sans GB.ttc"
fnum=ImageFont.truetype(FB,12); fcap=ImageFont.truetype(FB,13); fbig=ImageFont.truetype(FB,15)
slot=54
W=slot*20+40
H=196
sh=Image.new("RGBA",(W,H),(15,19,27,255)); dr=ImageDraw.Draw(sh)
dr.text((20,10),"应用内真实尺寸对照",fill=(200,210,225,255),font=fbig)
dr.text((20,32),"上排 20px（顶栏 logo 位） · 下排 32px（任务栏 / Dock）",fill=(110,122,142,255),font=fcap)
for row,(s,label) in enumerate([(20,"20"),(32,"32")]):
    y = 62 if row==0 else 120
    for i,n in enumerate(nums):
        im=Image.open(d/f"m-{n}.png").convert("RGBA")
        tile=Image.new("RGBA",(s,s),(15,19,27,255)); tile.alpha_composite(im.resize((s,s),Image.LANCZOS))
        x=20+i*slot + (54-s)//2
        sh.alpha_composite(tile,(x,y))
        if row==1:
            dr.text((20+i*slot+20, 172), n, fill=(140,150,170,255), font=fnum)
sh.convert("RGB").save(d/"strip-sizes.png")
print("ok")
