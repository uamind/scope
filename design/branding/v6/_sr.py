
from PIL import Image, ImageDraw
from pathlib import Path
d=Path("/Users/crymang/Works/KunKun/design/branding/v6")
ids=["V1-elec","V2-elec","V3-elec","V1-ink"]
big=200; mini=[56,32,20,16]; gap=14
W=big+sum(mini)+gap*(1+len(mini))+120; H=(big+22)*len(ids)+16
sh=Image.new("RGBA",(W,H),(19,21,27,255)); dr=ImageDraw.Draw(sh)
dark=(11,14,20,255)
y=14
for i in ids:
    im=Image.open(d/f"m-{i}.png").convert("RGBA")
    x=16
    sh.alpha_composite(im.resize((big,big),Image.LANCZOS),(x,y)); x+=big+gap
    for s in mini:
        c=Image.new("RGBA",(s,s),dark); c.alpha_composite(im.resize((s,s),Image.LANCZOS)); sh.alpha_composite(c,(x,y+big-s)); x+=s+gap
    dr.text((W-108,y+big//2),i,fill=(238,242,250,255))
    y+=big+22
sh.convert("RGB").save(d/"sheet-refine.png")
print(sh.size)
