"""
전체 파이프라인 실행 스크립트
"""

import argparse
import json
from pathlib import Path
import os
from urllib.parse import urlparse, parse_qs
from dotenv import load_dotenv

load_dotenv()

from coupang_api import CoupangPartnersClient
from content_generator import generate_daily_post, generate_hook_and_recommend, generate_threads_post
from mailer import send_draft_kakao


def validate_sallim_threads_pair(pair, product_name):
    """Final gate for the first-line, closing-line, and casual-tone rules."""
    import re
    body = pair.get('body', '')
    lines = [line.strip() for line in body.splitlines() if line.strip()]
    if len(lines) != 4 or len(body) > 170:
        raise ValueError('Threads 본문은 핵심 3줄과 구매 기준 1줄, 170자 이내여야 합니다.')
    first = re.sub(r'^\d[\d,]*원 하락 ·\s*', '', lines[0])
    title_terms = re.findall(r'[가-힣A-Za-z0-9]+', product_name)
    if not any(term.lower() in first.lower() for term in title_terms if len(term) >= 2):
        raise ValueError('첫 줄에 상품명에서 확인되는 구체적 기준이 없습니다.')
    formal_endings = re.compile(r'(?:한다|된다|이다|있다|하였다|했습니다|합니다|입니다|됩니다|해요|하세요)[.!。]?$')
    if any(formal_endings.search(line) for line in lines):
        raise ValueError('격식체 설명문은 살림셀렉트 반말 규칙과 맞지 않습니다.')
    if not re.search(r'첫 댓글', lines[-1]) or not re.search(r'(?:확인할 수 있어|볼 수 있어|에 있어)$', lines[-1]):
        raise ValueError('마지막 줄에 구매 기준과 첫 댓글 안내가 필요합니다.')
    if any(mark in lines[0] for mark in ('.', '?', '!', '。', '？', '！')):
        raise ValueError('첫 줄은 짧은 한 문장 훅으로 작성해야 합니다.')



def run():
    parser = argparse.ArgumentParser()
    parser.add_argument("--demo", action="store_true", help="API 호출 없이 샘플 초안 저장")
    parser.add_argument("--check", action="store_true", help="설정 유무만 확인")
    parser.add_argument("--no-send", action="store_true", help="공개 게시·카카오 전송 없이 초안 저장")
    args = parser.parse_args()
    threads_enabled = os.environ.get('THREADS_ENABLED', '').lower() == 'true' and not args.no_send
    kakao_enabled = os.environ.get("KAKAO_ENABLED", "true").lower() == "true" and not args.no_send
    required = ["COUPANG_ACCESS_KEY", "COUPANG_SECRET_KEY", "GEMINI_API_KEY"]
    if kakao_enabled:
        required += ["KAKAO_REST_API_KEY", "KAKAO_REFRESH_TOKEN"]
    if threads_enabled:
        required += ['THREADS_ACCESS_TOKEN', 'THREADS_USER_ID', 'THREADS_TOKEN_EXPIRES_AT']
    if args.demo:
        from content_generator import DISCLOSURE_TEXT
        draft = {"demo": True, "productName": "샘플 수납용품 (실제 상품 아님)",
                 "body": DISCLOSURE_TEXT + "\n\n[테스트] 수납용품을 고를 때는 크기와 설치 공간을 먼저 확인해보세요.",
                 "comment": "테스트 데이터입니다. 제휴 링크가 아닙니다."}
        Path("artifacts").mkdir(exist_ok=True)
        Path("artifacts/draft.json").write_text(json.dumps(draft, ensure_ascii=False, indent=2), encoding="utf-8")
        print("데모 검증 완료: artifacts/draft.json (외부 API 호출 및 전송 없음)")
        return
    missing = [key for key in required if not os.environ.get(key, "").strip()]
    if missing:
        raise SystemExit("필수 설정 누락: " + ", ".join(missing))
    if args.check:
        print("필수 설정 확인 완료 (API 연결 검증은 별도)")
        return
    if threads_enabled and os.environ.get('AUTOMATION_RUN_KEY'):
        from threads_api import published_for_run
        prior_root = published_for_run(os.environ['THREADS_USER_ID'], os.environ['AUTOMATION_RUN_KEY'])
        if prior_root:
            from publication_history import History
            from threads_api import publish_pair
            record = next((r for r in History().records() if r['run_key'] == os.environ['AUTOMATION_RUN_KEY']), None)
            saved = (record or {}).get('draft') or {}
            if saved.get('publicationFormat') == 'pair' and not published_for_run(os.environ['THREADS_USER_ID'], os.environ['AUTOMATION_RUN_KEY']+':reply'):
                from content_quality import validate_threads_ready
                from content_generator import DISCLOSURE_TEXT
                validate_threads_ready(saved, DISCLOSURE_TEXT)
                result = publish_pair(saved['threadsPair'], os.environ['AUTOMATION_RUN_KEY'])
                History().update(record['id'], 'published', publication=result)
            print('이 예약 시간의 Threads 게시가 이미 완료돼 중복 실행을 건너뜁니다.')
            return
    print("1) 쿠팡 골드박스·카테고리 베스트 조회 중...")
    from publication_history import History
    from product_selection import ranked_candidates, search_fallback_candidates, apply_observed_signals, prefer_budget, editorial_candidates, MIN_PRICE_DROP_WON
    history = History()
    client = CoupangPartnersClient()
    products, keyword = ranked_candidates(client, history)
    products = editorial_candidates(products)
    if not products:
        print('계정 주제에 맞는 주방·수납·생활용품 후보가 없어 이번 발행을 보류합니다.')
        raise SystemExit(2)
    products = apply_observed_signals(products, history.path.parent/'catalog-prices.sqlite3')
    if os.environ.get('PRICE_DROP_ONLY', '').lower() == 'true':
        # Price-drop posts require an observed decrease for the same option;
        # never infer a discount from a current price without history.
        products = [p for p in products if p.get('observedFact') and
                    p.get('previousPrice', 0) - p.get('productPrice', 0) >= MIN_PRICE_DROP_WON]
        if not products:
            print('최근 관측 대비 가격이 내려간 생활용품이 없어 추가 발행을 보류합니다.')
            raise SystemExit(2)
    from growth_analytics import prefer_learned
    try:
        learning=json.loads((history.path.parent/'analytics/learning.json').read_text())
        products=prefer_learned(products,learning)
    except (OSError,ValueError):
        pass
    from catalog_guard import price_anomaly
    products=[p for p in products if not price_anomaly(p.get('productPrice'),None)]
    products = prefer_budget(products)
    history.save_candidates(products, keyword)
    history_id, product = history.reserve(products, keyword, os.environ.get('AUTOMATION_RUN_KEY'),
                                           int(os.environ.get('PRODUCT_COOLDOWN_DAYS', '3')))
    if product is None:
        print('베스트 목록 후보가 최근 이력에 있어 공식 쿠팡 검색으로 새 후보를 찾습니다...')
        fallback = search_fallback_candidates(client, {str(p.get('productId')) for p in products})
        fallback = apply_observed_signals(fallback, history.path.parent/'catalog-prices.sqlite3')
        if os.environ.get('PRICE_DROP_ONLY', '').lower() == 'true':
            fallback = [p for p in fallback if p.get('observedFact') and
                        p.get('previousPrice', 0) - p.get('productPrice', 0) >= MIN_PRICE_DROP_WON]
        fallback = [p for p in fallback if not price_anomaly(p.get('productPrice'), None)]
        fallback = prefer_budget(fallback)
        history.save_candidates(fallback, '공식 쿠팡 검색')
        history_id, product = history.reserve(fallback, '공식 쿠팡 검색',
                                               os.environ.get('AUTOMATION_RUN_KEY'),
                                               int(os.environ.get('PRODUCT_COOLDOWN_DAYS', '3')))
        if product is None:
            print('공식 검색에서도 새 기준을 통과한 상품이 없어 이번 발행을 보류합니다.')
            raise SystemExit(2)
    keyword = product['selectionSource']
    stage = 'generation'
    try:
        product_name = product.get("productName", "")
        price = f"{product.get('productPrice', ''):,}원" if product.get("productPrice") else ""

        product_id = product.get("productId")
        tracked_params = parse_qs(urlparse(product.get("productUrl", "")).query)
        item_id = tracked_params.get("itemId", [None])[0]
        vendor_item_id = tracked_params.get("vendorItemId", [None])[0]

        plain_url = f"https://www.coupang.com/vp/products/{product_id}"
        params = []
        if item_id:
            params.append(f"itemId={item_id}")
        if vendor_item_id:
            params.append(f"vendorItemId={vendor_item_id}")
        if params:
            plain_url += "?" + "&".join(params)

        print(f"   -> 선택된 상품: {product_name}")

        print("2) 딥링크 생성 중...")
        links = client.create_deeplinks([plain_url], sub_id="sallimthreads")
        if not links or not links[0].get("shortenUrl"):
            raise RuntimeError("제휴 링크 생성 실패: 일반 상품 링크로 대체하지 않습니다.")
        deeplink = links[0]["shortenUrl"]

        print("3) Gemini로 글 생성 중...")
        daily_post = hook_post = ''
        if kakao_enabled or not threads_enabled:
            daily_post = generate_daily_post(keyword, deeplink)
            hook_post = generate_hook_and_recommend(
                product_name=product_name,
                product_features='(쿠팡 '+keyword+' 목록에서 확인된 상품명·구성 기준)',
                price=price,
                deeplink=deeplink,
            )

        Path("artifacts").mkdir(exist_ok=True)
        draft = {
            "demo": False, "productId": str(product_id), "productName": product_name, "deeplink": deeplink, "keyword": keyword,
            "dailyPost": daily_post, "hookPost": hook_post,
            "productImage": product.get("productImage", ""), "productPrice": product.get("productPrice"),
            "priceCapturedAt": __import__("datetime").datetime.now(__import__("zoneinfo").ZoneInfo("Asia/Seoul")).isoformat(timespec="seconds"),
            "selectionSource": product["selectionSource"], "selectionRank": product["selectionRank"], "observedFact": product.get("observedFact", ""),
        }
        draft_path = Path('artifacts/draft.json')
        if threads_enabled:
            from price_display import add_threads_price
            draft['threadsPost'] = add_threads_price(
                generate_threads_post(product_name, deeplink, product.get('observedFact','')),
                deeplink, draft['productPrice'], draft['priceCapturedAt'])
            from content_generator import split_threads_post
            draft['threadsPair'] = split_threads_post(draft['threadsPost'], product_name)
            validate_sallim_threads_pair(draft['threadsPair'], product_name)
            # The final body line doubles as a factual buying check and a brief,
            # varied pointer to the first-reply product details.
            if '호환' in product_name:
                closing = '호환 대상은 첫 댓글 상품명에서 확인할 수 있어'
            elif any(unit in product_name for unit in ('ml', 'L', '매', '개', '롤', '팩', '세트')):
                closing = '구성은 첫 댓글 상품명에서 확인할 수 있어'
            else:
                closing = '상품명에 적힌 선택 기준은 첫 댓글에서 볼 수 있어'
            draft['threadsPair']['body'] = draft['threadsPair']['body'].rstrip() + '\n\n' + closing
            if len(draft['threadsPair']['body']) > 500:
                raise ValueError('첫 댓글 안내를 포함한 본문이 500자를 초과했습니다.')
            draft['publicationFormat'] = 'pair'
        draft_path.write_text(json.dumps(draft, ensure_ascii=False, indent=2), encoding='utf-8')
        history.update(history_id, 'draft_ready', draft=draft)
        threads_result = None
        if threads_enabled:
            from threads_api import publish_pair, ThreadsError
            from content_quality import validate_threads_ready
            from content_generator import DISCLOSURE_TEXT
            validate_threads_ready(draft, DISCLOSURE_TEXT)
            print('4) Threads 게시 중...')
            # Refresh and verify before marking a public publish attempt. An auth
            # failure here is safe to recover and must not be recorded as uncertain.
            from threads_api import ThreadsClient
            preflight = ThreadsClient()
            preflight.refresh_if_needed()
            preflight.verify_account()
            stage = 'publication'
            history.update(history_id, 'publishing')
            try:
                threads_result = publish_pair(draft['threadsPair'], os.environ.get('AUTOMATION_RUN_KEY'))
            except ThreadsError:
                if kakao_enabled:
                    send_draft_kakao('Threads 자동발행에 실패했습니다. 초안은 저장됐습니다. 게시 여부를 확인해주세요.',
                                     hook_post, product_name, deeplink)
                raise
            history.update(history_id, 'published', publication=threads_result)
            draft['threadsPublication'] = threads_result
            draft_path.write_text(json.dumps(draft, ensure_ascii=False, indent=2), encoding='utf-8')
        stage = 'notification'
        if kakao_enabled:
            print("4) 카카오톡 발송 중...")
            if threads_result:
                send_draft_kakao('Threads 발행 완료\n' + threads_result.get('permalink', ''),
                                 draft['threadsPost'], product_name, deeplink)
            else:
                send_draft_kakao(daily_post, hook_post, product_name, deeplink)
        history.update(history_id, 'published' if threads_result else ('notified' if kakao_enabled else 'draft_ready'), draft=draft)
        print("초안 생성 완료: artifacts/draft.json")

    except Exception as error:
        status = {'generation':'generation_failed', 'publication':'publication_uncertain',
                  'notification':'notification_failed'}[stage]
        history.update(history_id, status, error_type=type(error).__name__)
        raise


if __name__ == "__main__":
    run()
