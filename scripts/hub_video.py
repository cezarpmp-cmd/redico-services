"""Generate captioned 720p base clips. Requires Pillow, PyMuPDF, Golos Text and FFmpeg."""
from pathlib import Path
from tempfile import TemporaryDirectory
from subprocess import run, check_output
from io import BytesIO
import sys
import fitz
from PIL import Image, ImageDraw, ImageFont
from render import read, ROOT, dump

MEDIA = ROOT/'media/hubs'
INK = '#21252b'
WHITE = '#f7f8fa'
RED = '#a93428'


def font(size, style='Bold'):
    face = ImageFont.truetype(str(ROOT/'media/fonts/GolosText.ttf'), size)
    face.set_variation_by_axes([{'Bold': 700, 'Regular': 450, 'Medium': 550, 'Brand': 850}[style]])
    return face


def fit(text, width, height, size):
    for n in range(size, 15, -1):
        f=font(n)
        lines=['']
        for word in text.split():
            test=(lines[-1]+' '+word).strip()
            if f.getlength(test)>width:
                lines.append(word)
            else:
                lines[-1]=test
        if len(lines)*n*1.35<=height and max(map(f.getlength,lines))<=width:
            return f,lines
    raise ValueError(text)

def frame(i,h,scene):
    dark = scene == 0
    fg = WHITE if dark else INK
    im = Image.new('RGB',(1280,720),WHITE)
    d = ImageDraw.Draw(im)
    if dark:
        stops = [(0.08,(20,23,28)),(0.66,(27,31,38)),(1,(39,27,28))]
        for x in range(1280):
            t=max(0.08,x/1279)
            (lo,a),(hi,b)=stops[:2] if t<=0.66 else stops[1:]
            color=tuple(round(u+(v-u)*(t-lo)/(hi-lo)) for u,v in zip(a,b))
            d.line((x,100,x,719),fill=color)
    grid = '#34363d' if dark else '#e4e6eb'
    for x in range(810,1280,70):
        d.line((x,100,x,719),fill=grid)
    for y in range(100,720,70):
        d.line((810,y,1279,y),fill=grid)
    d.rectangle((0,0,1279,99),fill='white')
    d.line((0,99,1279,99),fill='#dee4ec')
    logo = font(41,'Brand')
    d.text((62,49),'REDICO',font=logo,fill=INK,anchor='lm')
    d.text((63+logo.getlength('REDICO'),49),'.',font=logo,fill=RED,anchor='lm')
    d.text((1215,50),f'Каталог продукции   /   {i:02d}',font=font(24,'Medium'),anchor='rm',fill=INK)
    d.rounded_rectangle((866,230,1176,540),radius=42,fill=RED)
    svg=(ROOT/'media/icons'/f'{h["icon"]}.svg').read_text().replace('stroke-width="2"','stroke-width="1.45"')
    with fitz.open(stream=svg.encode(),filetype='svg') as doc:
        page=doc[0]
        pix=page.get_pixmap(matrix=fitz.Matrix(420/page.rect.width,420/page.rect.width),alpha=True)
        icon=Image.open(BytesIO(pix.tobytes('png'))).resize((210,210),Image.Resampling.LANCZOS)
    im.paste(icon,(916,280),icon)
    labels=['Видеопамятка','Что подготовить','Примеры продукции']
    d.rounded_rectangle((65,164,76,194),radius=5,fill='#da291c' if dark else RED)
    d.text((93,178),labels[scene],font=font(28,'Medium'),fill=fg,anchor='lm')
    text=[h['name'],h['summary'],'  /  '.join(h['product_labels'])][scene]
    f,lines=fit(text,710,360,[76,44,52][scene])
    line_height=round(f.size*1.22)
    for j,line in enumerate(lines):
        d.text((62,389+round((j-(len(lines)-1)/2)*line_height)),line,font=f,fill=fg,anchor='lm')
    d.text((65,635),'Как подготовить заявку' if dark else 'redico.ru',font=font(25,'Regular'),anchor='lm',fill=fg)
    for j in range(3):
        d.rounded_rectangle((912+78*j,630,974+78*j,639),radius=4,fill='#da291c' if scene==j else '#989da7')
    return im

def render_clip(task):
    i,h=task
    target=MEDIA/h['id']
    with TemporaryDirectory(dir=MEDIA) as tmp:
        folder=Path(tmp)
        for j in range(3):
            im=frame(i,h,j)
            if j==0:
                im.resize((896,504),Image.Resampling.LANCZOS).save(target.with_suffix('.png'),optimize=True)
            im.save(folder/f'{j}.png')
        (folder/'input').write_text('file 0.png\nduration 5\nfile 1.png\nduration 19\nfile 2.png\nduration 11\nfile 2.png\n')
        run(['ffmpeg','-loglevel','error','-y','-f','concat','-i',str(folder/'input'),'-filter_complex_threads','1','-filter_complex',
             '[0:v]fps=12[base];color=c=0xa93428:s=1280x8:r=12:d=35[bar];[base][bar]overlay=x=-1280+1280*t/35:y=712:shortest=1,fade=t=out:st=34.6:d=0.35,format=yuv420p',
             '-c:v','libx264','-threads','2','-preset','veryfast','-crf','20','-movflags','+faststart',str(folder/'base.mp4')],check=True)
        video=target.with_suffix('.mp4')
        if video.exists() and check_output(['ffprobe','-v','error','-select_streams','a:0',
                '-show_entries','stream=index','-of','csv=p=0',str(video)]).strip():
            run(['ffmpeg','-v','error','-i',str(folder/'base.mp4'),'-i',str(video),
                 '-map','0:v','-map','1:a','-c','copy','-movflags','+faststart',str(folder/'dub.mp4')],check=True)
            (folder/'dub.mp4').replace(video)
        else:
            (folder/'base.mp4').replace(video)
    print(i,h['id'],flush=True)

if __name__=='__main__':
    hubs=[h for h in read('hubs') if h.get('format') != 'text']
    MEDIA.mkdir(parents=True,exist_ok=True)
    dump('hub-narration',{h['id']:[h['name']+'.',h['summary'],'Примеры. '+'. '.join(h['product_labels'])+'.'] for h in hubs})
    # PyMuPDF requires isolated processes.
    from concurrent.futures import ProcessPoolExecutor
    with ProcessPoolExecutor(2) as pool:
        list(pool.map(render_clip,[(i,h) for i,h in enumerate(hubs,1) if not sys.argv[1:] or h['id'] in sys.argv[1:]]))
