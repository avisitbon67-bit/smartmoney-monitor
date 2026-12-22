import sys,glob,base64,io
from PIL import Image
fs=sorted(glob.glob(sys.argv[1]));W=1560;x=y=20;rh=0;im=Image.new('RGB',(W,6000),(110,125,150))
for f in fs:
    a=Image.open(f).convert('RGBA');a=a.resize((int(a.width*.45),int(a.height*.45)),Image.LANCZOS)
    if x+a.width>W: x=20;y+=rh+20;rh=0
    im.paste(a,(x,y),a);x+=a.width+20;rh=max(rh,a.height)
b=io.BytesIO();im.crop((0,0,W,y+rh+20)).save(b,'WEBP',quality=72)
s=base64.b64encode(b.getvalue()).decode();print('\n'.join('SHEET:'+s[i:i+2000] for i in range(0,len(s),2000)));print('files',len(fs))
