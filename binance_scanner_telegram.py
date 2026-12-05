"""Binance USDT Spot scanner with Telegram reports. Public market data only; no trading."""
import json, time, urllib.request, urllib.error, urllib.parse
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timezone

BASE = "https://data-api.binance.vision"
TG = "https://api.telegram.org/bot{}"
TIMEFRAME = "5m"
TOP_PAIRS = 80
SCAN_EVERY_SECONDS = 300
MIN_QUOTE_VOLUME_USDT = 5_000_000
MAX_WORKERS = 8


def http_json(url, data=None, timeout=20):
    req = urllib.request.Request(url, data=data, headers={"User-Agent": "Mozilla/5.0 BinanceScanner/1.0"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read().decode("utf-8"))


def api_get(path, params=None):
    url = BASE + path
    if params:
        url += "?" + urllib.parse.urlencode(params)
    return http_json(url)


def rsi(closes, period=14):
    if len(closes) <= period: return None
    changes = [closes[i] - closes[i-1] for i in range(1, len(closes))]
    gains = [max(x, 0) for x in changes[-period:]]
    losses = [max(-x, 0) for x in changes[-period:]]
    ag, al = sum(gains)/period, sum(losses)/period
    if al == 0: return 100.0
    return 100 - 100/(1 + ag/al)


def analyze(symbol):
    try:
        rows = api_get('/api/v3/klines', {'symbol': symbol, 'interval': TIMEFRAME, 'limit': 60})
        candles = rows[:-1]  # closed candles only
        if len(candles) < 30: return None
        highs = [float(x[2]) for x in candles]
        lows = [float(x[3]) for x in candles]
        closes = [float(x[4]) for x in candles]
        qvol = [float(x[7]) for x in candles]
        buyq = [float(x[10]) for x in candles]
        rv = rsi(closes[-30:])
        avgvol = sum(qvol[-21:-1])/20
        volratio = qvol[-1]/avgvol if avgvol else 0
        buyshare = sum(buyq[-3:])/sum(qvol[-3:])*100 if sum(qvol[-3:]) else 0
        last = closes[-1]
        prevhigh = max(highs[-21:-1])
        breakout = last > prevhigh
        hhhl = highs[-1] > highs[-2] >= highs[-3] and lows[-1] > lows[-2] >= lows[-3]
        score = (1 if 50 <= rv <= 70 else 0) + (1 if buyshare >= 55 else 0) + (1 if volratio >= 1.5 else 0) + (2 if breakout else 0) + (1 if hhhl else 0)
        if breakout and score >= 4 and rv <= 70: signal = 'STRONG BULLISH'
        elif rv >= 70: signal = 'HIGH RSI / OVERBOUGHT'
        elif buyshare <= 40 and volratio >= 1.2: signal = 'SELL PRESSURE'
        elif volratio >= 1.5: signal = 'VOLUME SPIKE'
        elif rv >= 50 and buyshare >= 50: signal = 'BULLISH WATCH'
        else: signal = 'NEUTRAL'
        return {'symbol':symbol,'price':last,'rsi':rv,'vol':qvol[-1],'volratio':volratio,'buy':buyshare,'signal':signal,'score':score}
    except Exception:
        return None


def fmt(v):
    if v >= 1000: return f'{v:.2f}'
    if v >= 1: return f'{v:.5f}'
    return f'{v:.8f}'.rstrip('0').rstrip('.')


def tg_send(token, chat_id, text):
    url = TG.format(token) + '/sendMessage'
    data = urllib.parse.urlencode({'chat_id':chat_id,'text':text}).encode()
    http_json(url, data=data)


def get_chat_id(token):
    print('\nTelegram me apne bot ko kholkar /start bhejo. Main chat ID check kar rahi hoon...')
    data = http_json(TG.format(token) + '/getUpdates')
    chats = []
    for upd in data.get('result', []):
        msg = upd.get('message') or upd.get('edited_message')
        if msg and msg.get('chat', {}).get('type') == 'private':
            cid = str(msg['chat']['id'])
            if cid not in chats: chats.append(cid)
    if not chats:
        raise RuntimeError('Chat ID nahi mila. Telegram bot par /start bhejo, phir program dobara chalao.')
    if len(chats) > 1:
        print('Multiple chats mile. Pehla private chat use hoga.')
    return chats[0]


def scan(token, chat_id):
    stamp = datetime.now(timezone.utc).strftime('%Y-%m-%d %H:%M UTC')
    ex = api_get('/api/v3/exchangeInfo')
    allowed = {x['symbol'] for x in ex['symbols'] if x.get('status')=='TRADING' and x.get('quoteAsset')=='USDT' and x.get('isSpotTradingAllowed',False)}
    tickers = api_get('/api/v3/ticker/24hr')
    liquid=[]
    for t in tickers:
        if t.get('symbol') in allowed:
            try:
                q=float(t.get('quoteVolume',0))
                if q >= MIN_QUOTE_VOLUME_USDT: liquid.append((t['symbol'],q))
            except (ValueError,TypeError): pass
    liquid.sort(key=lambda x:x[1], reverse=True)
    symbols=[s for s,_ in liquid[:TOP_PAIRS]]
    results=[]
    with ThreadPoolExecutor(max_workers=MAX_WORKERS) as pool:
        futures=[pool.submit(analyze,s) for s in symbols]
        for f in as_completed(futures):
            item=f.result()
            if item: results.append(item)
    results.sort(key=lambda x:(x['score'],x['volratio']),reverse=True)
    # Send every scanned pair with RSI, volume, volume multiple, buy/sell pressure and signal.
    lines=[f'BINANCE USDT SPOT SCAN | {stamp}',f'Timeframe: closed 5m candles | Pairs: {len(results)}',
           'Buy pressure = taker-buy share over last 3 closed candles.']
    for x in results:
        lines.append(f"{x['symbol']} | RSI {x['rsi']:.1f} | Vol {x['vol']:.0f} USDT ({x['volratio']:.2f}x avg) | Buy {x['buy']:.1f}% / Sell {100-x['buy']:.1f}% | {x['signal']} | Price {fmt(x['price'])}")
    lines.append('Indicators are informational, not predictions or buy/sell instructions. Scanner does not place trades.')
    # Telegram message limit is 4096 chars; send in safe chunks.
    chunks=[]; current=''
    for line in lines:
        if len(current)+len(line)+1 > 3800:
            chunks.append(current); current=''
        current += line+'\n'
    if current: chunks.append(current)
    for i,chunk in enumerate(chunks,1):
        tg_send(token,chat_id, f'Part {i}/{len(chunks)}\n'+chunk)
    print(f'{stamp}: {len(results)} pairs scanned; Telegram report sent ({len(chunks)} message(s)).')


def main():
    print('BINANCE TELEGRAM SPOT SCANNER')
    token=input('Apne Telegram bot ka TOKEN yahan PC par paste karein (chat me nahi): ').strip()
    if not token or ':' not in token:
        print('Token format sahi nahi lag raha.'); return
    try:
        me=http_json(TG.format(token)+'/getMe')
        if not me.get('ok'): raise RuntimeError('Telegram token invalid.')
        chat_id=get_chat_id(token)
        tg_send(token,chat_id,'KK Trading AI scanner connected. Reports will arrive every 5 minutes.')
        print('Telegram connected. Scanner starting...')
        while True:
            try: scan(token,chat_id)
            except urllib.error.HTTPError as e: print('HTTP error:',e)
            except urllib.error.URLError as e: print('Network error:',e)
            except Exception as e: print('Scan error:',e)
            print('Next scan in 5 minutes. Stop with CTRL+C.')
            time.sleep(SCAN_EVERY_SECONDS)
    except KeyboardInterrupt:
        print('\nScanner stopped.')
    except Exception as e:
        print('Setup error:',e)
        print('Telegram bot me /start bheja hai, phir se try karein.')

if __name__=='__main__': main()
