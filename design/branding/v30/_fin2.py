
from PIL import Image, ImageDraw, ImageFont
from pathlib import Path
d=Path("/Users/crymang/Works/KunKun/design/branding/v30")
FB="/System/Library/Fonts/Hiragino Sans GB.ttc"
fT=ImageFont.truetype(FB,16); fN=ImageFont.truetype(FB,15); fS=ImageFont.truetype(FB,12)
fE=ImageFont.truetype("/System/Library/Fonts/Supplemental/Arial Unicode.ttf",11)
picks=[("01","极光  Aurora S","暗底极光渐变 + 粗 S"),("02","纯黑  Mono S","纯色底 + 极简粗 S"),
       ("03","纸白  Paper","浅底黑字，浅色模式更佳"),("09","轨道  Orbit","椭圆轨道 + 卫星点"),
       ("13","指针  Needle","无外环，双色指针")]
rowh=168
W=1088; H=86+rowh*len(picks)+16
sh=Image.new("RGBA",(W,H),(16,18,24,255)); dr=ImageDraw.Draw(sh)
dr.text((24,18),"决赛圈 · 5 个我敢直接上产品的方向",fill=(244,247,252,255),font=fT)
dr.text((24,42),"左：256 主图 ｜ 中：深 / 浅两套顶栏 22px 实际组合 ｜ 右：64 / 32 / 24 / 16 px",fill=(126,136,156,255),font=fS)
topbar=(15,19,27,255); lightbg=(246,247,250,255)
y=74
for n,label,note in picks:
    im=Image.open(d/f"m-{n}.png").convert("RGBA")
    sh.alpha_composite(im.resize((132,132),Image.LANCZOS),(24,y))
    bar=Image.new("RGBA",(400,42),topbar)
    bar.alpha_composite(im.resize((22,22),Image.LANCZOS),(12,10))
    bb=ImageDraw.Draw(bar)
    bb.text((42,11),"SCOPE",fill=(240,244,252,255),font=fN)
    bb.text((114,14),"巡界",fill=(132,144,164,255),font=fS)
    bb.text((300,14),"高级",fill=(90,100,120,255),font=fS)
    sh.alpha_composite(bar,(174,y+6))
    bar2=Image.new("RGBA",(400,42),lightbg)
    bar2.alpha_composite(im.resize((22,22),Image.LANCZOS),(12,10))
    bb2=ImageDraw.Draw(bar2)
    bb2.text((42,11),"SCOPE",fill=(20,24,34,255),font=fN)
    bb2.text((114,14),"巡界",fill=(108,118,136,255),font=fS)
    bb2.text((300,14),"高级",fill=(150,158,172,255),font=fS)
    sh.alpha_composite(bar2,(174,y+56))
    sx=600; yy=y+4
    for s in (64,32,24,16):
        tile=Image.new("RGBA",(s,s),topbar); tile.alpha_composite(im.resize((s,s),Image.LANCZOS))
        sh.alpha_composite(tile,(sx,yy)); yy+=s+6
    dr.text((700,y+18),label,fill=(228,234,246,255),font=fN)
    dr.text((700,y+44),note,fill=(120,132,152,255),font=fS)
    dr.text((700,y+66),f"#{n}",fill=(96,108,128,255),font=fE)
    dr.line([(24,y+rowh-12),(W-24,y+rowh-12)],fill=(36,40,50,255),width=1)
    y+=rowh
sh.convert("RGB").save(d/"finalists5.png")
print(sh.size)
