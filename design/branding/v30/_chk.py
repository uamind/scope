
from PIL import Image, ImageDraw
from pathlib import Path
d=Path("/Users/crymang/Works/KunKun/img")
W=1000; H=420
sh=Image.new("RGBA",(W,H),(18,20,26,255)); dr=ImageDraw.Draw(sh)
y=24
for stem in ("logo","logo2"):
    x=24
    for s in (256,64,32,16):
        im=Image.open(d/f"{stem}-{s}.png").convert("RGBA")
        sh.alpha_composite(im,(x,y)); x+=s+26
    y+=300
sh.convert("RGB").save("/Users/crymang/Works/KunKun/design/branding/v30/gen-check.png")
print("ok")
