
from PIL import Image, ImageDraw
from pathlib import Path
d=Path("/Users/crymang/Works/KunKun/design/branding/v5")
ids=["F1-elec","F1-ink","F2-elec","F3-elec","F3-ink","F4-ink"]
big=205; mini=[60,34,20,16]; gap=16
W=big+sum(mini)+gap*(1+len(mini))+150; H=(big+24)*len(ids)+18
sh=Image.new("RGBA",(W,H),(19,21,27,255)); dr=ImageDraw.Draw(sh)
dark=(11,14,20,255); light=(245,247,251,255)
y=16
for i in ids:
    im=Image.open(d/f"m-{i}.png").convert("RGBA")
    x=18
    sh.alpha_composite(im.resize((big,big),Image.LANCZOS),(x,y)); x+=big+gap
    for s in mini:
        bg = light if s==60 else dark
        c=Image.new("RGBA",(s,s),bg); c.alpha_composite(im.resize((s,s),Image.LANCZOS)); sh.alpha_composite(c,(x,y+big-s))
        x+=s+gap
    dr.text((W-138,y+big//2),i,fill=(238,242,250,255))
    y+=big+24
sh.convert("RGB").save(d/"sheet-final.png")
print(sh.size)
