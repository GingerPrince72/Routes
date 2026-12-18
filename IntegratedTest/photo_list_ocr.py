"""Local handwritten stop-list preparation and bounded TrOCR inference."""
from __future__ import annotations

import io
import json
import os
from pathlib import Path
import re
import sys
import warnings

import numpy as np
from PIL import Image, ImageFilter, ImageOps

MAX_LINES = 18
MAX_PIXELS = 24_000_000


def decode_photo(raw):
    with warnings.catch_warnings():
        warnings.simplefilter('error', Image.DecompressionBombWarning)
        with Image.open(io.BytesIO(raw)) as image:
            if image.width * image.height > MAX_PIXELS:
                raise ValueError('Photo is too large to scan.')
            photo = ImageOps.exif_transpose(image).convert('RGB')
    photo.thumbnail((1500, 1500), Image.Resampling.LANCZOS)
    return photo


def ink_lines(photo, *, with_geometry=False):
    """Return one contrast-normalised crop per visible horizontal line, in order."""
    grey = ImageOps.grayscale(photo).filter(ImageFilter.GaussianBlur(1))
    value = np.asarray(grey, dtype=np.int16)
    background = np.asarray(grey.filter(ImageFilter.GaussianBlur(max(9, photo.height / 75))), dtype=np.int16)
    delta = background - value
    dark = delta > 13
    edge = int(photo.width * .07)
    strength = dark[:, edge:photo.width-edge].sum(axis=1)
    smooth = np.convolve(strength, np.ones(9) / 9, mode='same')
    rows = np.flatnonzero(smooth > max(7, photo.width * .016))
    if not rows.size:
        return []
    groups = list(np.split(rows, np.flatnonzero(np.diff(rows) > max(10, photo.height // 60)) + 1))
    kept = [group for group in groups if len(group) >= max(6, photo.height // 95)]
    if not 0 < len(kept) <= MAX_LINES:
        return []
    cleaned = np.uint8(np.clip(255 - (delta - 2) * 9, 0, 255))
    canvas = Image.fromarray(cleaned)
    crops = []
    for group in kept:
        top = max(0, int(group[0])-12)
        bottom = min(photo.height, int(group[-1])+13)
        cols = np.flatnonzero(dark[top:bottom, :].sum(axis=0) > 2)
        if len(cols) < max(12, photo.width // 30):
            continue
        left = max(0, int(np.quantile(cols, .015))-10)
        right = min(photo.width, int(np.quantile(cols, .985))+13)
        crop = ImageOps.expand(canvas.crop((left, top, right, bottom)), border=15, fill=255)
        crops.append((crop, (left, top, right, bottom)) if with_geometry else crop)
    return crops


def load_model(directory):
    import site
    deps = directory.parent / 'deps'
    if deps.is_dir():
        site.addsitedir(str(deps))
    import onnxruntime as ort
    from tokenizers import Tokenizer
    opts = ort.SessionOptions()
    opts.intra_op_num_threads = 2
    opts.inter_op_num_threads = 1
    opts.enable_mem_pattern = False
    opts.enable_cpu_mem_arena = False
    providers = ['CPUExecutionProvider']
    encoder = ort.InferenceSession(str(directory/'onnx'/'encoder_model_quantized.onnx'), sess_options=opts, providers=providers)
    decoder = ort.InferenceSession(str(directory/'onnx'/'decoder_model_merged_quantized.onnx'), sess_options=opts, providers=providers)
    tokenizer = Tokenizer.from_file(str(directory/'tokenizer.json'))
    return encoder, decoder, tokenizer


def read_crop(crop, encoder, decoder, tokenizer, beam_size=3):
    pixels = np.asarray(crop.convert('RGB').resize((384, 384), Image.Resampling.BICUBIC),dtype=np.float32)
    pixels = np.ascontiguousarray((pixels / 127.5 - 1).transpose(2, 0, 1)[None])
    hidden = encoder.run(['last_hidden_state'], {'pixel_values': pixels})[0]
    past = {node.name: np.empty((1, int(node.shape[1]), 0, int(node.shape[-1])), dtype=np.float32)
            for node in decoder.get_inputs() if node.name.startswith('past_key_values.')}
    beams = [(0.0, [2], False)]
    for _ in range(24):
        pool = []
        for weight, tokens, done in beams:
            if done:
                pool.append((weight, tokens, done))
                continue
            inputs = dict(past, input_ids=np.array([tokens], dtype=np.int64),
                          encoder_hidden_states=hidden, use_cache_branch=np.array([False],dtype=bool))
            logits = decoder.run(['logits'], inputs)[0][0,-1]
            peak = float(logits.max())
            norm = peak + float(np.log(np.exp(logits-peak).sum()))
            top = np.argpartition(logits,-beam_size)[-beam_size:]
            for token in top:
                token = int(token)
                pool.append((weight+float(logits[token])-norm, tokens+[token], token==2))
        beams = sorted(pool,key=lambda x:x[0], reverse=True)[:beam_size]
        if all(done for _,_,done in beams):
            break
    choices = [item for item in beams if item[2]] or beams
    best = max(choices,key=lambda item:item[0]/max(1,len(item[1])-1))
    text = ' '.join(tokenizer.decode(best[1], skip_special_tokens=True).split()).strip(' .,;:([]!?|')
    if not 3 <= len(text) <= 120 or len(re.findall(r'\w',text)) < 3 or len(text.split()) > 10:
        return ''
    return text

def read_handwriting(photo, crops, model):
    """Bounded contrast retry for the street and country in address blocks."""
    lines = [read_crop(crop, *model) for crop, _ in crops]
    flat = next((i for i,line in enumerate(lines) if re.search(
        r'^\s*(?:flat|apt|apartment|unit|floor)\s+[0-9]', line, re.I)), None)
    if flat is None or flat + 1 >= len(crops):
        return lines
    grey = ImageOps.grayscale(photo)
    background = grey.filter(ImageFilter.GaussianBlur(24))
    delta = np.asarray(background, dtype=np.int16) - np.asarray(grey, dtype=np.int16)
    def retry(i):
        x1,y1,x2,y2 = crops[i][1]
        window = delta[y1:y2,x1:x2]
        clean = Image.fromarray(np.uint8(np.clip(255-window*10,0,255)))
        clean = ImageOps.expand(clean,border=12,fill=255)
        return read_crop(clean,*model)

    street_idx = flat+1
    alternate = retry(street_idx)
    # This is still a reading, not a verified number: grouped handwritten
    # numbers are excluded from the initial search box by the review UI.
    if re.match(r'^\s*\d[\d ]{0,7}\s*[, ]',alternate) and re.search(
            r'\b(?:triq|teiq|teig|tariq|street|road|avenue|vjal|sqaq)\b',alternate,re.I):
        lines[street_idx]=alternate
    # Only retry a probable final country marker, not every word on the page.
    for i in range(street_idx+2,min(len(lines),street_idx+4)):
        word = re.sub(r'[^a-z]','',lines[i].lower())
        if len(word) <= 6 and 'malt' in word and word != 'malta':
            candidate = retry(i)
            if candidate.lower().strip(' .') == 'malta':
                lines[i]=candidate
            break
    return lines

def main():
    directory = Path(os.environ['ROUTES_OCR_MODEL_DIR'])
    photo = decode_photo(sys.stdin.buffer.read(3_100_000))
    crops = ink_lines(photo, with_geometry=True)
    if not crops:
        print('[]')
        return
    model = load_model(directory)
    print(json.dumps(read_handwriting(photo, crops, model),ensure_ascii=True))


if __name__ == '__main__':
    main()
