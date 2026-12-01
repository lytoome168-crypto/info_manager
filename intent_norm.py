import hashlib, json, re, unicodedata

CJK = re.compile(r'[\u3000-\u303f\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff\uff00-\uffef]')
TRAIL = '。．.，,！!？?；;：:、…~～“”"\'’‘）)】]》> \t'

def normalize(text: str) -> str:
    s = unicodedata.normalize('NFKC', text)       # 全角->半角（含空格 U+3000）
    out = []
    for ch in s:
        if ch.isspace():
            prev = out[-1] if out else None
            nxt = None
            # 与 CJK 相邻的空白直接丢弃；非 CJK 之间压成一个空格
            out.append(' ')
        else:
            out.append(ch)
    s = ''.join(out)
    # 删除紧邻 CJK 的空格
    s = re.sub(r'(?<=[\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff])[ ]+', '', s)
    s = re.sub(r'[ ]+(?=[\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff])', '', s)
    s = re.sub(r'[ ]{2,}', ' ', s).strip()
    s = s.rstrip(TRAIL + ' ')
    return s

def intent_sha(text: str) -> str:
    return hashlib.sha256(normalize(text).encode('utf-8')).hexdigest()

def fingerprint(contract_version, prompt_sha, input_sha, derive_version):
    payload = json.dumps({"contract_version": contract_version, "prompt_sha": prompt_sha,
                          "input_sha": input_sha, "derive_version": derive_version},
                         sort_keys=True, separators=(',', ':'), ensure_ascii=False)
    return hashlib.sha256(payload.encode('utf-8')).hexdigest()

if __name__ == '__main__':
    cases = ['明天交表', '明天 交表！', '后天交表', '明天交表。', 'Ｍｉｎｇｌｅ 交表',
             '明天　　交表', 'table  due  tomorrow', '明天交表 ']
    for c in cases:
        n = normalize(c)
        print(f'{c!r:24} -> {n!r:16} {intent_sha(c)[:16]}')
    print('fp ab/c vs a/bc:', fingerprint('ab','c','x','1')[:12], fingerprint('a','bc','x','1')[:12])
