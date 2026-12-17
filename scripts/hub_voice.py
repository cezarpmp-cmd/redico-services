"""Synchronize three SpeechKit v1 segments with each hub clip."""
import json
import os
import re
import subprocess
import tempfile
import time
from pathlib import Path
from urllib.parse import urlencode
from urllib.request import Request, urlopen

ROOT = Path(__file__).resolve().parents[1]
ENDPOINT = 'https://tts.api.cloud.yandex.net/speech/v1/tts:synthesize'
RATE = 48000


def speak(text, key):
    params = urlencode(dict(text=text, lang='ru-RU', voice='alena', format='lpcm',
                             sampleRateHertz=RATE, speed='1.03')).encode()
    request = Request(ENDPOINT, data=params, headers={'Authorization': 'Api-Key ' + key})
    with urlopen(request, timeout=60) as response:
        if response.status != 200 or 'json' in response.headers.get_content_type():
            raise ValueError('SpeechKit did not return audio')
        audio = response.read()
    if not audio or len(audio) % 2:
        raise ValueError('Invalid PCM')
    return audio


def segment(audio, seconds):
    limit = (seconds * RATE - RATE // 2) * 2
    if len(audio) > limit:
        speed = len(audio) / limit * 1.03
        if speed > 1.5:
            raise ValueError('Shorten narration before synthesis')
        audio = subprocess.run(['ffmpeg','-v','error','-f','s16le','-ar',str(RATE),
                                '-ac','1','-i','-','-af',f'atempo={speed}','-f','s16le','-'],
                               input=audio, capture_output=True, check=True).stdout
    if len(audio) > limit:
        raise ValueError('Audio exceeds scene')
    return (bytes(RATE // 2) + audio).ljust(seconds * RATE * 2, b'\0')


def main():
    key = os.environ.pop('SPEECHKIT_KEY')
    scripts = json.loads((ROOT/'data/hub-narration.json').read_text())
    folder = ROOT/'media/hubs'
    with tempfile.TemporaryDirectory(dir=folder) as temp:
        for slug, texts in scripts.items():
            if not re.fullmatch('[a-z0-9-]+', slug) or len(texts) != 3:
                raise ValueError('Bad narration entry')
            output = Path(temp)/(slug+'.mp4')
            track = bytearray()
            for text, seconds in zip(texts, [5,19,11]):
                track.extend(segment(speak(text, key), seconds))
                time.sleep(0.35)
            subprocess.run(['ffmpeg','-v','error','-i',str(folder/output.name),'-f','s16le',
                            '-ar',str(RATE),'-ac','1','-i','-','-map','0:v:0','-map','1:a:0',
                            '-c:v','copy','-c:a','aac','-b:a','96k','-movflags','+faststart',
                            str(output)], input=track, check=True)
            print(slug, flush=True)
        for output in Path(temp).glob('*.mp4'):
            output.replace(folder/output.name)


if __name__ == '__main__':
    main()
