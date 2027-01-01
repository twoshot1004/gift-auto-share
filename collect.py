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
    brand = head[0]
    product_name = " ".join(head[1:])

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
        page.wait_for_selector("a[href*='trial-campaign']", timeout=30_000)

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
    top = items[:TOP_N]
    for rank, item in enumerate(top, start=1):
        item["rank"] = rank
        del item["_sort_ratio"]
        # rank를 맨 앞에 두기 위해 순서 재정렬
        top[rank - 1] = {"rank": rank, **{k: v for k, v in item.items() if k != "rank"}}

    kst = timezone(timedelta(hours=9))
    now = datetime.now(kst).strftime("%Y-%m-%d %H:%M:%S")
    payload = {
        "updated_at": now,
        "generated_at": now,
        "items": top,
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
