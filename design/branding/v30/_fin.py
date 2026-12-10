
from PIL import Image, ImageDraw, ImageFont
from pathlib import Path
d=Path("/Users/crymang/Works/KunKun/design/branding/v30")
FB="/System/Library/Fonts/Hiragino Sans GB.ttc"
fT=ImageFont.truetype(FB,16); fN=ImageFont.truetype(FB,15); fS=ImageFont.truetype(FB,12)
fE=ImageFont.truetype("/System/Library/Fonts/Supplemental/Arial Unicode.ttf",11)
picks=[("01","极光 Aurora S"),("02","纯黑 Mono S"),("03","纸白 Paper"),("09","轨道 Orbit"),("13","指针 Needle")]
W=1088; H=430
sh=Image.new("RGBA",(W,H),(16,18,24,255)); dr=ImageDraw.Draw(sh)
dr.text((24,18),"决赛圈 · 5 个我敢直接上产品的方向",fill=(244,247,252,255),font=fT)
dr.text((24,42),"左：256 主图 ｜ 中：深色顶栏 22px + 字号组合 ｜ 右：32 / 24 / 16 px 真实尺寸",fill=(126,136,156,255),font=fS)
topbar=(15,19,27,255); lightbg=(244,246,250,255)
y=78
for n,label in picks:
    im=Image.open(d/f"m-{n}.png").convert("RGBA")
    sh.alpha_composite(im.resize((132,132),Image.LANCZOS),(24,y))
    # topbar mock
    bar=Image.new("RGBA",(430,44),topbar)
    b=im.resize((22,22),Image.LANCZOS); bar.alpha_composite(b,(12,11))
    bb=ImageDraw.Draw(bar)
    bb.text((42,12),"SCOPE",fill=(240,244,252,255),font=fN)
    bb.text((112,15),"巡界",fill=(130,142,162,255),font=fS)
    sh.alpha_composite(bar,(176,y+14))
    # light topbar
    bar2=Image.new("RGBA",(430,44),lightbg)
    bar2.alpha_composite(im.resize((22,22),Image.LANCZOS),(12,11))
    bb2=ImageDraw.Draw(bar2)
    bb2.text((42,12),"SCOPE",fill=(20,24,34,255),font=fN)
    bb2.text((112,15),"巡界",fill=(110,120,138,255),font=fS)
    sh.alpha_composite(bar2,(176,y+70))
    # sizes
    sx=640; yy=y+6
    for s in (64,32,24,16):
        tile=Image.new("RGBA",(s,s),topbar); tile.alpha_composite(im.resize((s,s),Image.LANCZOS))
        sh.alpha_composite(tile,(sx,yy)); yy+=s+8
    dr.text((760,y+10),label,fill=(226,232,244,255),font=fN)
    dr.text((760,y+34),f"#{n}",fill=(110,122,142,255),font=fE)
    dr.line([(24,y+146),(W-24,y+146)],fill=(38,42,52,255),width=1)
    y+=160
sh.convert("RGB").save(d/"finalists5.png")
print("ok")
