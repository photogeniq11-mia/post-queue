from PIL import Image, ImageDraw, ImageFont, ImageFilter
import glob
D='/tmp/claude-tool-results/b350c238-740d-52ba-833d-5d6d1b6781fe/'
P={'spot':D+'mcp-Google_Drive_1dab2795-blob-1797589006363-vdjvj4-6baa301c.png',
   'leather':D+'mcp-Google_Drive_1dab2795-blob-1797589005594-ton1na-9c04a877.png',
   'knit':D+'mcp-Google_Drive_1dab2795-blob-1797589005617-7jhdze-d9a75d11.png',
   'slip':D+'mcp-Google_Drive_1dab2795-blob-1797589005819-bnix9a-096784aa.png'}
W,H=1800,2700
def F(w,s): 
    import subprocess
    path=subprocess.check_output(['fc-match','-f','%{file}',f'Inter Display:style={w}']).decode()
    return ImageFont.truetype(path,s)
def ph(k,size=(W,H)): return Image.open(P[k]).convert('RGB').resize(size,Image.LANCZOS)
def track(d,xy,t,font,fill,sp,anchor='l'):
    x,y=xy
    widths=[d.textlength(c,font=font) for c in t]; tot=sum(widths)+sp*(len(t)-1)
    if anchor=='r': x-=tot
    if anchor=='m': x-=tot/2
    for c,w in zip(t,widths): d.text((x,y),c,font=font,fill=fill); x+=w+sp
WHITE=(245,243,240)
# A: spotlight profile, big lei right-bottom on dark
a=ph('spot'); d=ImageDraw.Draw(a)
f=F('Thin',620); d.text((1740,2560),'lei',font=f,fill=WHITE,anchor='rs')
track(d,(1740,1720),'1ST PHOTO BOOK',F('Medium',44),WHITE,14,'r')
track(d,(1740,1790),'2026',F('Light',44),(200,198,195),14,'r')
a.save('A.jpg',quality=96)
# B: knit, eye contact; title top over dark, small credits bottom
b=ph('knit'); g=Image.new('L',(1,H)); 
for y in range(H): g.putpixel((0,y),int(max(0,160*(1-y/700))) if y<700 else 0)
b.paste(Image.new('RGB',(W,H),(0,0,0)),(0,0),g.resize((W,H)))
d=ImageDraw.Draw(b)
track(d,(W/2,60),'lei',F('ExtraLight',420),WHITE,40,'m')
track(d,(W/2,2560),'THE FIRST PHOTO BOOK  ·  2026',F('Regular',40),WHITE,10,'m')
b.save('B.jpg',quality=90)
# C: black cover, framed photo (leather), title below
c=Image.new('RGB',(W,H),(12,12,13)); m=170; pw=W-2*m; phh=int(pw*1.5)
c.paste(ph('leather',(pw,phh)),(m,m)); d=ImageDraw.Draw(c)
d.text((m,m+phh+70),'lei',font=F('Light',300),fill=WHITE,anchor='lt')
track(d,(W-m,m+phh+110),'PHOTO BOOK',F('Medium',42),WHITE,12,'r')
track(d,(W-m,m+phh+180),'VOL.1  2026',F('Light',42),(170,170,170),12,'r')
c.save('C.jpg',quality=90)
# D: slip, dark right side, vertical stack on right
e=ph('slip'); d=ImageDraw.Draw(e)
f=F('Thin',300)
for i,ch in enumerate('lei'): d.text((1600,360+i*330),ch,font=f,fill=WHITE,anchor='mm')
track(d,(1600,2480),'PHOTO BOOK',F('Medium',38),WHITE,10,'m')
track(d,(1600,2540),'2026',F('Light',38),(190,190,190),10,'m')
e.save('D.jpg',quality=90)
# contact sheet
sheet=Image.new('RGB',(4*600+5*40,900+120),(235,233,230)); d=ImageDraw.Draw(sheet)
for i,n in enumerate('ABCD'):
    im=Image.open(n+'.jpg').resize((600,900),Image.LANCZOS); x=40+i*640
    sheet.paste(im,(x,40)); d.text((x+300,975),n,font=F('Medium',48),fill=(20,20,20),anchor='mm')
sheet.save('sheet.jpg',quality=88)
