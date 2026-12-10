
from PIL import Image, ImageDraw
from pathlib import Path
d=Path("/Users/crymang/Works/KunKun/design/branding/v4")
ids=["ring-ink","ring-electric","ring-glow","brackets-ink","brackets-electric","brackets-glow","aperture-ink","aperture-electric","aperture-glow"]
big=210; mini=[56,32,16]; gap=18
cellw=big+sum(mini)+gap*(1+len(mini))
W=cellw+40; H=(big+26)*9+20
sh=Image.new("RGBA",(W,H),(19,21,27,255)); dr=ImageDraw.Draw(sh)
y=18
dark=(11,14,20,255)
for i in ids:
    im=Image.open(d/f"master-{i}.png").convert("RGBA")
    x=20
    sh.alpha_composite(im.resize((big,big),Image.LANCZOS),(x,y)); x+=big+gap
    for s in mini:
        c=Image.new("RGBA",(s,s),dark); c.alpha_composite(im.resize((s,s),Image.LANCZOS)); sh.alpha_composite(c,(x,y+big-s))
        x+=s+gap
    dr.text((W-140,y+big//2),i,fill=(235,240,250,255))
    y+=big+26
sh.convert("RGB").save(d/"sheet-9.png")
print(sh.size)
