"""
Gemini API로 일상글/후킹글을 생성한다.
"""

import os
import re
import time
from google import genai
from google.genai import types

FACTUAL_RULES = """
최우선 사실성 규칙:
실제 사용·구매·추천받은 경험, 친구·가족의 일화, 인용 후기, 체험담을 만들지 마.
가상 상황극이나 1인칭 경험담도 금지한다. 일반적인 구매 전 고민이나 확인 질문으로 쓴다.
입력된 상품명에 직접 있는 구성·규격 외에는 장점, 품질, 사용감, 효과를 추정하지 마.
예: 잇몸이 안 아프다, 개운하다, 튼튼하다, 편하다 등 확인되지 않은 주장은 금지한다.
의학·건강 권고나 출처 없는 수치 기준도 만들지 마.
정보가 부족하면 확인할 항목으로 제안하고, 직접 쓰거나 효능을 확인한 것처럼 말하지 마.
"""


class TextModel:
    def __init__(self, instruction):
        self.instruction = instruction

    def generate_content(self, text, generation_config):
        client = genai.Client(api_key=os.environ["GEMINI_API_KEY"])
        config = types.GenerateContentConfig(
            system_instruction=self.instruction + FACTUAL_RULES,
            **generation_config,
        )
        primary = os.environ.get("GEMINI_MODEL", "gemini-3.5-flash")
        fallback = os.environ.get("GEMINI_FALLBACK_MODEL", "gemini-3.5-flash-lite")
        models = list(dict.fromkeys((primary, fallback)))
        response = None
        last_error = None
        for model_index, model_name in enumerate(models):
            for attempt, delay in enumerate((5, 15, 30)):
                try:
                    response = client.models.generate_content(
                        model=model_name,
                        contents=text,
                        config=config,
                    )
                    break
                except Exception as error:
                    # Transient capacity/rate-limit failures get bounded
                    # backoff, then the same prompt is tried on a fallback model.
                    status = getattr(error, "status_code", None)
                    last_error = error
                    if status not in {429, 500, 502, 503, 504}:
                        raise
                    if attempt == 2:
                        if model_index < len(models) - 1:
                            print(f"Gemini {model_name} 재시도 소진(HTTP {status}), 대체 모델로 전환합니다.")
                            break
                        raise
                    print(f"Gemini {model_name} 일시 오류(HTTP {status}), {delay}초 후 재시도합니다. ({attempt + 1}/3)")
                    time.sleep(delay)
            if response is not None:
                if model_index:
                    print(f"Gemini 대체 모델 사용: {model_name}")
                break
        if response is None:
            raise last_error or RuntimeError("Gemini가 응답하지 않았습니다.")
        if not response.text:
            raise RuntimeError("Gemini가 빈 응답을 반환했습니다.")
        return response

DISCLOSURE_TEXT = "이 게시물은 쿠팡파트너스 활동의 일환으로, 이에 따른 일정액의 수수료를 제공받습니다."


def _comment_block(deeplink: str) -> str:
    return f"\n\n[댓글]\n{DISCLOSURE_TEXT}\n{deeplink}"


DAILY_POST_SYSTEM_PROMPT = """너는 스레드(Threads)용 '일상글'을 쓰는 작가야. 아래 규칙을 반드시 지켜.

- 입력으로 주어진 주제에서 연상되는 키워드를 먼저 떠올리고, 그걸 바탕으로 일반적인 상황을 소개해. 실제 사용 경험을 꾸며내지 마.
- 글 타입은 다음 중 매번 무작위로 하나를 골라서 써: 공감형 하소연, 소소한 발견/꿀팁 공유, 자문자답형 혼잣말, 구매 전 확인 질문.
- 관점(1인칭 화자의 상황/기분)도 매번 무작위로 다르게 설정해.
- 문체는 짧고 반말인 커뮤니티체로 써. 문장은 짧게 끊어 쓰고, 과한 격식체·설명체 금지.
- 광고 느낌이 나면 안 돼. 상품이나 브랜드명, 링크는 절대 본문에 넣지 마.
- 결과는 글 본문만 출력해. 설명이나 따옴표는 붙이지 마."""

HOOK_POST_SYSTEM_PROMPT = """너는 쿠팡파트너스 제휴 마케팅용 스레드(Threads) 글을 쓰는 작가야. 아래 규칙을 반드시 지켜.

입력으로 상품명, 상품 특징, 가격 정보가 주어진다. 두 부분을 순서대로 작성해.

[1차 글 - 후킹용]
- 밈/드립 스타일로 짧고 임팩트 있게 써서 시선을 끄는 게 목적이야.
- 상품을 대놓고 광고하지 말고, 일반적인 고민이나 질문으로 궁금증을 유발해. 실제 경험담 형식은 쓰지 마.
- 반말 커뮤니티체, 이모지는 절제해서 1~2개만.

[2차 글 - 추천형]
- 1차 글에서 이어지는 자연스러운 추천 글로, 입력으로 확인되는 상품 정보만 소개해. 정보가 없으면 특징이나 장점을 만들어내지 마.
- 과장광고나 실제 상품과 다른 효능·효과를 단정적으로 말하지 마 (표시광고법 위반 소지 있음).
- 친구한테 추천하듯 편하게, 하지만 정보는 정확하게.
- 가격 정보는 입력으로 주어지더라도 이 글에서 구체적인 가격/숫자는 절대 언급하지 마.
- 링크는 절대 본문에 넣지 마.

출력 형식은 아래처럼 정확히 맞춰:
[1차글]
(내용)

[2차글]
(내용)"""

DASHBOARD_POST_SYSTEM_PROMPT = """너는 쿠팡파트너스 상품 추천 글을 쓰는 작가야. 아래 규칙을 반드시 지켜.

입력으로 상품명, 특징이 주어진다. 입력으로 확인되는 정보만 사용해 짧고 담백한 소개 글을 써. 사용 경험, 리뷰, 효능, 할인, 상품 특징을 만들어내지 마.

- 가격/숫자는 절대 언급하지 마.
- 과장광고나 실제와 다른 효능·효과를 단정적으로 말하지 마 (표시광고법 위반 소지 있음).
- 반말 커뮤니티체, 3~5줄 이내로 짧게.
- 결과는 글 본문만 출력해. 설명이나 따옴표, 링크는 붙이지 마."""

_daily_model = TextModel(DAILY_POST_SYSTEM_PROMPT)
_hook_model = TextModel(HOOK_POST_SYSTEM_PROMPT)
_dashboard_model = TextModel(DASHBOARD_POST_SYSTEM_PROMPT)


def generate_daily_post(topic: str = "랜덤", deeplink: str = "") -> str:
    resp = _daily_model.generate_content(
        f"주제: {topic}",
        generation_config={"temperature": 0.9},
    )
    content = DISCLOSURE_TEXT + "\n\n" + resp.text.strip()
    if deeplink:
        content += _comment_block(deeplink)
    return content


def generate_hook_and_recommend(product_name: str, product_features: str,
                                 price: str, deeplink: str) -> str:
    user_msg = (
        f"상품명: {product_name}\n"
        f"특징: {product_features}\n"
        f"가격: {price}\n"
        f"구매링크: {deeplink}"
    )
    resp = _hook_model.generate_content(
        user_msg,
        generation_config={"temperature": 0.8},
    )
    content = DISCLOSURE_TEXT + "\n\n" + resp.text.strip()
    content += _comment_block(deeplink)
    return content


def generate_dashboard_post(product_name: str, product_features: str) -> str:
    user_msg = f"상품명: {product_name}\n특징: {product_features}"
    resp = _dashboard_model.generate_content(
        user_msg,
        generation_config={"temperature": 0.8},
    )
    return DISCLOSURE_TEXT + "\n\n" + resp.text.strip()


def build_comment(deeplink: str) -> str:
    return f"{DISCLOSURE_TEXT}\n{deeplink}"


def generate_threads_post(product_name: str, deeplink: str, observed_fact: str = '') -> str:
    from pathlib import Path
    voice = (Path(__file__).resolve().parent / 'config/sallim_voice.txt').read_text(encoding='utf-8')
    model = TextModel(voice + '\n이번 요청은 첫 댓글에 상품 정보를 붙일 본문 핵심 문장만 작성해. '
        '본문은 훅 → 구체적인 사용 장면 → 확인된 상품 디테일 → 도움이 되는 이유 → 구매 전 확인 기준 순서의 담백한 반말 5~7줄, 260자 이내. '
        '첫 줄은 상품명에 실제 들어 있는 구성·용량·재질·호환 기준 중 하나로 시작하는 짧은 한 문장 훅으로 써. 상품명은 프로그램이 별도 추가하므로 그대로 반복하지 마. '
        '마지막 문장은 첫 댓글에 적힐 상품 정보로 확인 가능한 구매 기준을 평서형으로 남겨. 댓글 안내·링크 안내·가짜 경험·후기·효능·가격·할인 추정은 쓰지 마. '
        '문장마다 줄을 바꾸고, 문단 끝 마침표와 글머리 점은 쓰지 마. 빈 줄로 구분해. 이모지는 1~2개만 자연스럽게 사용해. 확인된 구성을 생활의 편의와 연결해. '
        '있지·하지·잖아처럼 말을 거는 어미와 일률적인 질문형 끝맺음은 금지. 상황을 바로 서술하고 해·깔끔해·편해 같은 짧은 평서형으로 끝내. '
        '억지 반전·가짜 후회는 금지. 상품명·가격·링크·고지를 제외한 핵심 문장만 작성해.')
    prompt='확인된 상품명: '+product_name
    for attempt in range(3):
        response = model.generate_content(prompt, {'temperature':0.4 if attempt==0 else 0.2})
        try:
            return build_threads_post(response.text.strip(), product_name, deeplink, observed_fact)
        except ValueError:
            if attempt==2:
                raise
            prompt=('확인된 상품명: '+product_name+'\n이전 초안은 로컬 검수에서 탈락했어. '
                    '상품명에 없는 숫자·단위·치수·효능과 사용 경험을 모두 빼고 새로 작성해. '
                    '숫자를 쓰지 않고 확인된 상품 종류와 구매할 이유만 짧게 연결해. '
                    '가격·링크·상품명·광고 고지는 프로그램이 추가하므로 쓰지 마.')


def build_threads_post(copy: str, product_name: str, deeplink: str, observed_fact: str = '') -> str:
    forbidden = ['여러분','해봐라','하시길 바랍니다','진짜','너무','완전','대박','무조건','필수템','인생템','강추','역대급','갓성비','라는 점에서','할 수 있습니다','댓글']
    ai_tone = re.search(r'(?:있지|하지|잖아)\s*[?？.!。]?\s*(?:\n|$)', copy)
    emoji_count = len(re.findall(r'[\U0001F300-\U0001FAFF\u2600-\u27BF]', copy))
    if not copy or 'http' in copy or any(x in copy for x in forbidden) or ai_tone or '!' in copy or not 1 <= emoji_count <= 2:
        raise ValueError('본문 문구 또는 말투 규칙을 확인하세요.')
    body_lines = [line.strip() for line in copy.splitlines() if line.strip()]
    if len(body_lines) < 5:
        raise ValueError('본문은 훅과 선택 이유가 보이도록 5줄 이상 작성해야 합니다.')
    if len(body_lines) > 7:
        raise ValueError('본문은 가격 안내를 제외하고 5~7줄이어야 합니다.')
    if not deeplink.startswith('https://link.coupang.com/'):
        raise ValueError('본인 제휴 링크가 필요합니다.')
    from content_quality import validate_copy
    from content_layout import threads_layout
    validate_copy(copy, product_name)
    copy = threads_layout(copy)
    price_hook = ''
    if observed_fact:
        match = re.search(r'관측\s+([\d,]+)원\s*→\s*이번 조회\s+([\d,]+)원', observed_fact)
        if match:
            before, current = (int(match.group(1).replace(',', '')), int(match.group(2).replace(',', '')))
            if before > current:
                price_hook = f'{before-current:,}원 하락 · '
    if price_hook:
        lines = copy.splitlines()
        first = next((i for i, line in enumerate(lines) if line.strip()), None)
        if first is not None:
            lines[first] = price_hook + lines[first].strip()
            copy = '\n'.join(lines)
    import secrets
    guide = secrets.choice(('상품 구성은 첫 댓글에서 확인할 수 있어',
                            '옵션 정보는 첫 댓글 상품명에서 볼 수 있어',
                            '구매 기준이 되는 구성은 첫 댓글에 있어'))
    body = copy.rstrip() + '\n\n' + guide
    text = body+'\n\n'+product_name+(('\n'+observed_fact) if observed_fact else '')+'\n'+deeplink+'\n\n※ '+DISCLOSURE_TEXT
    if len(text)>500:
        raise ValueError('Threads 본문이 500자를 초과했습니다.')
    return text


SHORT_DISCLOSURE = '[제휴광고] 링크 구매 시 수수료를 받습니다.'


def generate_threads_pair(product_name: str, deeplink: str) -> dict:
    import json
    import secrets
    from pathlib import Path
    voice = (Path(__file__).resolve().parent / 'config/sallim_voice.txt').read_text(encoding='utf-8')
    angle = secrets.choice(['공간 치수 하나', '구성 선택 하나', '정리 전에 분류할 물건', '구매 전 놓치기 쉬운 조건'])
    model = TextModel(voice + '\n이번 글의 관점: ' + angle + '\nThreads 본문과 첫 댓글을 JSON으로 작성해. '
        '형식: {"hook":"본문", "reply":"댓글"}. '
        'hook은 상품 카테고리의 구매 전 고민이나 질문으로 호기심을 끄는 반말 2~3문장, 180자 이내. '
        '상품명·링크·고지·가짜 경험담 없이 써. 댓글 안내는 필요할 때만 짧게, 매번 다르게 써. '
        'reply는 입력된 상품명과 명시된 구성만 담은 담백한 반말 200자 이내. '
        '후기·효능·할인·판매량·최고 등의 주장을 만들지 마. 코드블록 없이 JSON만 출력해.')
    response = model.generate_content('확인된 상품명: '+product_name, {'temperature': 0.4})
    raw = response.text.strip()
    if raw.startswith('```'):
        raw = raw.removeprefix('```json').removeprefix('```').removesuffix('```').strip()
    parsed = json.loads(raw)
    hook, reply = parsed['hook'].strip(), parsed['reply'].strip()
    if not hook or not reply or 'http' in hook or 'http' in reply:
        raise ValueError('Threads 본문·댓글 형식이 올바르지 않습니다.')
    forbidden = ['여러분', '해봐라', '하시길 바랍니다', '진짜', '너무', '완전', '대박', '무조건', '필수템', '인생템', '강추', '역대급', '갓성비', '라는 점에서', '할 수 있습니다']
    ai_tone = re.search(r'(?:있지|하지|잖아)\s*[?？.!。]?\s*(?:\n|$)', hook)
    if any(word in hook or word in reply for word in forbidden) or ai_tone or '!' in hook + reply:
        raise ValueError('살림셀렉트 말투 규칙 위반: 자동발행을 중단합니다.')
    pair = {'body': hook,
            'reply': reply+'\n\n'+deeplink+'\n\n※ '+DISCLOSURE_TEXT}
    if any(len(value)>500 for value in pair.values()):
        raise ValueError('Threads 본문 또는 댓글이 500자를 초과했습니다.')
    return pair


def split_threads_post(text, product_name):
    """Keep verified metadata and the affiliate disclosure in the first reply."""
    marker = '\n\n' + product_name + '\n'
    if text.count(marker) != 1:
        raise ValueError('상품 정보 구분을 확인하세요.')
    hook, details = text.split(marker, 1)
    pair = {'body': hook,
            'reply': product_name + '\n' + details}
    if any(len(part) > 500 for part in pair.values()):
        raise ValueError('본문 또는 첫 댓글이 500자를 초과합니다.')
    return pair
