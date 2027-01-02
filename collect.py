"""카카오 선물하기 체험단 목록을 읽어 data/top30.json 을 새로 만든다.

- 로그인 없이 공개 목록 페이지(https://gift.kakao.com/page/33325)만 읽는다.
- 하루 1회 GitHub Actions에서 실행하는 것을 전제로 한다.
- 경쟁률(신청 인원 / 모집 인원)이 낮은 순으로 30개를 뽑는다.
"""

import json
import re
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

from playwright.sync_api import sync_playwright

LIST_URL = "https://gift.kakao.com/page/33325"
OUTPUT_PATH = Path("data/top30.json")
TOP_N = 30
# 예상 신청 인원 추정용: 캠페인 전체 기간을 8일로 가정한다.
ASSUMED_CAMPAIGN_DAYS = 8

RECRUIT_RE = re.compile(r"([\d,]+)\s*명\s*모집")
APPLICANT_RE = re.compile(r"([\d,]+)\s*명\s*신청")
DEADLINE_RE = re.compile(r"(오늘\s*마감|내일\s*마감|\d+\s*일\s*남음)")
CAMPAIGN_ID_RE = re.compile(r"/giftbox/trial-campaign/([0-9a-fA-F]+)")

# 식품 분류용 키워드 (상품명·브랜드에 포함되면 식품으로 본다)
# 한 글자 키워드(배·밥·햄 등)는 베이스·보조배터리·배냇저고리처럼
# 식품이 아닌 단어에도 걸리므로, 두 글자 이상의 구체적인 말만 쓴다.
FOOD_KEYWORDS = [
    "식품", "음식", "간식", "과자", "쿠키", "케이크", "식빵", "크림빵",
    "떡볶이", "젤리", "초콜릿", "사탕", "캔디", "아이스크림", "요거트",
    "치즈", "우유", "두유", "커피", "주스", "음료", "탄산", "콜라",
    "사이다", "맥주", "와인", "소주", "막걸리", "라면", "국수",
    "볶음밥", "주먹밥", "전복죽", "호박죽", "찌개", "마라탕",
    "김치", "반찬", "고기", "소고기", "돼지고기", "닭갈비", "닭볶음",
    "치킨", "슬라이스햄", "소시지", "베이컨", "계란", "달걀", "해산물",
    "생선", "새우", "오징어", "멸치", "과일", "사과", "배즙", "배도라지",
    "포도", "딸기", "감귤", "한라봉", "레드향", "천혜향", "샤인머스캣",
    "망고", "복숭아", "수박", "멜론", "바나나", "키위", "체리",
    "블루베리", "토마토", "고구마", "감자", "옥수수", "채소", "야채",
    "버섯", "견과", "아몬드", "호두", "땅콩", "꿀차", "딸기잼", "소스",
    "양념", "된장", "고추장", "간장", "식용유", "참기름", "들기름",
    "밀키트", "도시락", "샐러드", "샌드위치", "피자", "햄버거", "만두",
    "튀김", "부침", "건강식품", "영양제", "비타민", "유산균",
    "프로바이오틱스", "홍삼", "인삼", "단백질", "프로틴", "콜라겐",
    "오메가", "루테인", "마그네슘", "칼슘", "다이어트", "제로슈거",
    "무가당", "저당", "곤약", "닭가슴살", "멜라토닌", "드립백", "티백",
    "말차", "홍차", "생강차", "호지차", "화과자", "디저트", "크레이프",
]
# 식품이 아닌데 키워드가 걸리는 경우 제외
FOOD_EXCLUDE_KEYWORDS = [
    "향수", "퍼퓸", "디퓨저", "캔들", "화장품", "핸드크림", "수분크림",
    "영양크림", "로션", "샴푸", "비누", "세제", "방향제", "인형",
    "장난감", "케이스", "파우치", "가방", "쿠션", "미스트", "퍼프",
    "블러쉬", "마스카라", "파운데이션", "헤어팩", "클렌징", "두피",
    "키캡", "키링", "보조배터리", "충전기", "케이블", "배냇", "저고리",
    "태명", "다이어리", "플래너", "텀블러", "섬유", "모니터피규어",
]


def is_food(item: dict) -> bool:
    text = item["brand"] + " " + item["product_name"]
    if any(word in text for word in FOOD_EXCLUDE_KEYWORDS):
        return False
    return any(word in text for word in FOOD_KEYWORDS)


def parse_item(href: str, text: str) -> dict | None:
    """항목 하나의 링크와 표시 텍스트에서 필요한 값을 뽑는다."""
    recruit = RECRUIT_RE.search(text)
    applicant = APPLICANT_RE.search(text)
    deadline = DEADLINE_RE.search(text)
    campaign = CAMPAIGN_ID_RE.search(href or "")
    if not (recruit and applicant and deadline and campaign):
        return None

    lines = [line.strip() for line in text.splitlines() if line.strip()]
    # 모집 인원이 나오는 줄 앞까지가 브랜드 + 상품명이다.
    head = []
    for line in lines:
        if RECRUIT_RE.search(line):
            break
        head.append(line)
    if len(head) < 2:
        return None
    # 카카오 목록 텍스트는 "브랜드명 : 코자아 , 상품명 : ..."처럼
    # 라벨이 섞여 들어올 수 있어, 라벨을 떼고 실제 값만 남긴다.
    head_text = " ".join(head)
    labeled = re.search(
        r"브랜드명\s*:\s*(.*?)\s*,\s*상품명\s*:\s*(.+)$", head_text
    )
    if labeled:
        brand = labeled.group(1).strip()
        product_name = labeled.group(2).strip()
    else:
        brand = re.sub(r"^브랜드명\s*:\s*", "", head[0]).strip()
        product_name = re.sub(
            r"^상품명\s*:\s*", "", " ".join(head[1:])
        ).strip()
    if not brand or not product_name:
        return None

    recruit_count = int(recruit.group(1).replace(",", ""))
    applicant_count = int(applicant.group(1).replace(",", ""))
    if recruit_count <= 0:
        return None
    deadline_label = re.sub(r"\s+", " ", deadline.group(1)).strip()

    current_ratio = round(applicant_count / recruit_count, 1)

    # 남은 일수: 오늘 마감 0, 내일 마감 1, N일 남음 N
    if deadline_label.startswith("오늘"):
        remaining = 0
    elif deadline_label.startswith("내일"):
        remaining = 1
    else:
        remaining = int(re.search(r"\d+", deadline_label).group())

    predicted_applicants = None
    predicted_ratio = None
    if remaining <= 5:
        elapsed = max(ASSUMED_CAMPAIGN_DAYS - remaining, 1)
        predicted_applicants = round(
            applicant_count * ASSUMED_CAMPAIGN_DAYS / elapsed
        )
        predicted_ratio = round(predicted_applicants / recruit_count, 1)

    return {
        "brand": brand,
        "product_name": product_name,
        "recruit_count": recruit_count,
        "applicant_count": applicant_count,
        "deadline": deadline_label,
        "current_ratio": current_ratio,
        "predicted_applicants": predicted_applicants,
        "predicted_ratio": predicted_ratio,
        "product_url": (
            "https://gift.kakao.com/giftbox/trial-campaign/"
            + campaign.group(1)
        ),
        "_sort_ratio": predicted_ratio if predicted_ratio is not None else current_ratio,
    }


def collect_items() -> list[dict]:
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(headless=True)
        page = browser.new_page(
            viewport={"width": 420, "height": 900},
            locale="ko-KR",
        )
        page.goto(LIST_URL, wait_until="domcontentloaded", timeout=60_000)
        try:
            page.wait_for_selector("a[href*='trial-campaign']", timeout=30_000)
        except Exception:
            print(f"페이지 제목: {page.title()}")
            print(f"현재 주소: {page.url}")
            print(page.inner_text("body")[:500])
            raise

        # '더보기' 버튼이 '전체 접기'로 바뀔 때까지 눌러 전 항목을 펼친다.
        for _ in range(40):
            button = page.get_by_role("button", name="더보기", exact=True)
            if button.count() == 0:
                break
            button.first.click()
            page.wait_for_timeout(800)

        raw_items = page.eval_on_selector_all(
            "a[href*='trial-campaign']",
            "els => els.map(el => ({href: el.href, text: el.innerText}))",
        )
        browser.close()

    items_by_url: dict[str, dict] = {}
    for raw in raw_items:
        item = parse_item(raw.get("href", ""), raw.get("text", ""))
        if item is not None:
            items_by_url[item["product_url"]] = item
    return list(items_by_url.values())


def main() -> int:
    items = collect_items()
    print(f"수집한 항목: {len(items)}개")
    if len(items) < TOP_N:
        print("항목이 너무 적어 기존 데이터를 유지합니다.", file=sys.stderr)
        return 1

    items.sort(key=lambda item: item["_sort_ratio"])

    def ranked(selected: list[dict]) -> list[dict]:
        result = []
        for rank, item in enumerate(selected, start=1):
            entry = {k: v for k, v in item.items() if k != "_sort_ratio"}
            result.append({"rank": rank, **entry})
        return result

    top = ranked(items[:TOP_N])
    food_top = ranked([item for item in items if is_food(item)][:TOP_N])
    print(f"식품 항목: {len(food_top)}개")

    kst = timezone(timedelta(hours=9))
    now = datetime.now(kst).strftime("%Y-%m-%d %H:%M:%S")
    payload = {
        "updated_at": now,
        "generated_at": now,
        "items": top,
        "food_items": food_top,
    }
    OUTPUT_PATH.parent.mkdir(parents=True, exist_ok=True)
    OUTPUT_PATH.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    print(f"{OUTPUT_PATH} 갱신 완료 ({now})")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
