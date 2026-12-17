"""Record three Russian narration segments per hub and verify decoded AAC."""
from array import array
import json
import math
import os
from pathlib import Path
import re
import subprocess
import tempfile
import time
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import Request, urlopen

ROOT = Path(__file__).resolve().parents[1]
ENDPOINT = 'https://tts.api.cloud.yandex.net/speech/v1/tts:synthesize'
RATE = 48000
SCENES = (5, 19, 11)
PCM = ['-f', 's16le', '-ar', str(RATE), '-ac', '1']


def ffmpeg(args, data=None):
    return subprocess.run(['ffmpeg', '-nostdin', '-v', 'error', '-xerror', *args],
                          input=data, stdout=subprocess.PIPE, check=True).stdout


def speak(text, key):
    params = urlencode(dict(text=text, lang='ru-RU', voice='alena', format='lpcm',
                            sampleRateHertz=RATE, speed='1.0')).encode()
    request = Request(ENDPOINT, data=params, headers={'Authorization': 'Api-Key ' + key})
    for attempt in range(4):
        try:
            with urlopen(request, timeout=45) as response:
                if response.status != 200 or 'json' in response.headers.get_content_type():
                    raise ValueError('SpeechKit did not return audio')
                audio = response.read()
            if len(audio) < RATE or len(audio) % 2:
                raise ValueError('Invalid SpeechKit audio')
            return audio
        except (URLError, TimeoutError) as exc:
            if isinstance(exc, HTTPError) and exc.code not in (429, 500, 502, 503, 504):
                raise
            if attempt == 3:
                raise
            time.sleep(2 ** (attempt + 1))


def segment(audio, seconds):
    # Remove only leading and trailing silence. Keep natural pauses between words.
    samples = array('h', audio)
    nonquiet = (i for i, x in enumerate(samples) if abs(x) > 160)
    first = next(nonquiet, None)
    if first is None:
        raise ValueError('Empty speech segment')
    last = len(samples) - next(i for i, x in enumerate(reversed(samples)) if abs(x) > 160)
    audio = samples[max(0, first - RATE//10):last + RATE//8].tobytes()
    length = len(audio) / (2 * RATE)
    if length < 0.6:
        raise ValueError('Speech segment is too short')
    speed = min(1.10, max(0.94, length / (seconds - 0.65)))
    filters = (f'highpass=f=65,atempo={speed:.5f},'
               'loudnorm=I=-18:LRA=8:TP=-2.0,aresample=48000')
    audio = ffmpeg([*PCM, '-i', '-', '-af', filters, *PCM, '-'], audio)
    room = seconds * RATE - len(audio)//2
    if room < RATE//4:
        raise ValueError(f'Shorten {length:.1f}s voice line for {seconds}s scene')
    start = min(int(room * 0.36), int(RATE * 1.4))
    return (bytes(2 * start) + audio).ljust(seconds * RATE * 2, b'\0')


def verify(path):
    audio = ffmpeg(['-i', str(path), '-map', '0:a:0', *PCM, '-'])
    if abs(len(audio) / (2 * RATE) - sum(SCENES)) > 0.1:
        raise ValueError(f'Wrong track length in {path.name}')
    offset = 0
    levels = []
    for seconds in SCENES:
        end = offset + seconds * RATE * 2
        samples = array('h', audio[offset:end])
        peak = max(map(abs, samples))
        rms = math.sqrt(sum(x*x for x in samples) / len(samples))
        if not 200 < rms < 12000 or peak >= 32767:
            raise ValueError(f'Silent, quiet or clipped scene in {path.name}')
        levels.append(round(20 * math.log10(rms / 32768), 1))
        offset = end
    return levels


def mux(source, output, segments):
    if len(segments) != len(SCENES):
        raise ValueError('Missing narration')
    track = b''.join(segment(audio, duration) for audio, duration in zip(segments, SCENES))
    ffmpeg(['-i', str(source), *PCM, '-i', '-', '-map', '0:v:0', '-map', '1:a:0',
            '-c:v', 'copy', '-c:a', 'aac', '-b:a', '128k', '-metadata:s:a:0',
            'language=rus', '-movflags', '+faststart', str(output)], track)
    return verify(output)


def main():
    key = os.environ.pop('SPEECHKIT_KEY')
    scripts = json.loads((ROOT/'data/hub-voice-text.json').read_text())
    folder = ROOT/'media/hubs'
    if set(scripts) != {p.stem for p in folder.glob('*.mp4')}:
        raise ValueError('Narration must cover every video')
    with tempfile.TemporaryDirectory(dir=folder) as temp:
        for slug, texts in scripts.items():
            if not re.fullmatch('[a-z0-9-]+', slug) or len(texts) != 3:
                raise ValueError('Bad narration entry')
            output = Path(temp)/(slug+'.mp4')
            parts = []
            for n, text in enumerate(texts, 1):
                print(f'{slug} {n}/3', flush=True)
                parts.append(speak(text, key))
                time.sleep(0.35)
            levels = mux(folder/output.name, output, parts)
            print(f'{slug} verified, RMS dBFS {levels}', flush=True)
        for output in Path(temp).glob('*.mp4'):
            output.replace(folder/output.name)


if __name__ == '__main__':
    main()
