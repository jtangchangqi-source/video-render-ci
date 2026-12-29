#!/usr/bin/env python3
"""YouTube Data API v3 resumable upload + thumbnail set.

Usage:
  upload_video.py --token token-<label>.json --video file.mp4 --thumb thumb.png \
      --meta meta.json [--privacy unlisted]

meta.json: {title, description, tags[], categoryId, madeForKids, synthetic}
Prints progress lines and a final JSON summary. Never prints token values.
"""
import argparse, json, os, sys, time, urllib.request, urllib.error

API = 'https://www.googleapis.com'

def http(req, timeout=120):
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return r.status, dict(r.headers), r.read()
    except urllib.error.HTTPError as e:
        return e.code, dict(e.headers), e.read()

def refresh(token_path):
    t = json.load(open(token_path))
    data = urllib.parse.urlencode({
        'client_id': t['client_id'], 'client_secret': t['client_secret'],
        'refresh_token': t['refresh_token'], 'grant_type': 'refresh_token',
    }).encode()
    req = urllib.request.Request('https://oauth2.googleapis.com/token', data=data)
    st, _, body = http(req, 30)
    if st != 200:
        raise SystemExit(f'refresh failed: {st} {body[:200]!r}')
    return json.loads(body)['access_token']

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--token', required=True)
    ap.add_argument('--video', required=True)
    ap.add_argument('--thumb')
    ap.add_argument('--meta', required=True)
    ap.add_argument('--privacy', default='unlisted')
    a = ap.parse_args()

    meta = json.load(open(a.meta))
    size = os.path.getsize(a.video)
    token = refresh(a.token)
    auth = {'Authorization': 'Bearer ' + token}

    body = {
        'snippet': {
            'title': meta['title'], 'description': meta['description'],
            'tags': meta.get('tags', []), 'categoryId': meta.get('categoryId', '27'),
            'defaultLanguage': 'ja',
        },
        'status': {
            'privacyStatus': a.privacy,
            'selfDeclaredMadeForKids': bool(meta.get('madeForKids', False)),
            'containsSyntheticMedia': bool(meta.get('synthetic', False)),
        },
    }
    req = urllib.request.Request(
        API + '/upload/youtube/v3/videos?uploadType=resumable&part=snippet,status',
        data=json.dumps(body).encode('utf-8'), method='POST',
        headers={**auth, 'Content-Type': 'application/json; charset=UTF-8',
                 'X-Upload-Content-Length': str(size),
                 'X-Upload-Content-Type': 'video/mp4'})
    st, hdrs, resp = http(req, 60)
    if st not in (200, 201) or 'Location' not in hdrs:
        raise SystemExit(f'initiate failed: {st} {resp[:300]!r}')
    session = hdrs['Location']
    print(f'initiated: {size} bytes', flush=True)

    CHUNK = 8 * 1024 * 1024
    sent = 0
    t0 = time.time()
    with open(a.video, 'rb') as f:
        while sent < size:
            chunk = f.read(CHUNK)
            end = sent + len(chunk) - 1
            req = urllib.request.Request(
                session, data=chunk, method='PUT',
                headers={'Content-Length': str(len(chunk)),
                         'Content-Range': f'bytes {sent}-{end}/{size}'})
            st, hdrs, resp = http(req, 300)
            if st in (200, 201):
                sent = size
                vid = json.loads(resp)
                break
            if st == 308:
                sent = end + 1
                el = time.time() - t0
                print(f'progress: {sent}/{size} ({sent/size*100:.1f}%) '
                      f'{el:.1f}s {sent/1e6/max(el,0.1):.2f} MB/s', flush=True)
                continue
            raise SystemExit(f'upload failed at {sent}: {st} {resp[:300]!r}')
    elapsed = time.time() - t0
    video_id = vid['id']
    print(f'uploaded: video_id={video_id} elapsed={elapsed:.1f}s '
          f'avg={size/1e6/elapsed:.2f} MB/s', flush=True)

    if a.thumb:
        with open(a.thumb, 'rb') as f:
            tdata = f.read()
        req = urllib.request.Request(
            API + f'/upload/youtube/v3/thumbnails/set?videoId={video_id}',
            data=tdata, method='POST',
            headers={**auth, 'Content-Type': 'image/png',
                     'Content-Length': str(len(tdata))})
        st, _, resp = http(req, 120)
        print(f'thumbnail set: status={st}', flush=True)
        if st not in (200, 201):
            print('thumbnail response:', resp[:300], flush=True)

    print(json.dumps({'video_id': video_id, 'elapsed_sec': round(elapsed, 1),
                      'size_bytes': size,
                      'avg_MBps': round(size / 1e6 / elapsed, 2),
                      'privacy': a.privacy}), flush=True)

if __name__ == '__main__':
    main()
