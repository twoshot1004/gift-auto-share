"""리뷰노트 식품·블로그·배송형·마감임박순 목록을 읽어 data/reviewnote.json 을 만든다.

- 로그인 없이 공개 목록만 읽는다.
- 하루 1회 GitHub Actions에서 실행하는 것을 전제로 한다.
"""

import json
import re
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

from playwright.sync_api import sync_playwright

LIST_URL = (
    "https://www.reviewnote.co.kr/campaigns"
    "?channel=BLOG&sort=DELIVERY"
    "&categoryId=619741f4-0baf-4c02-87e8-64ec391d426a&s=endingSoon"
)
OUTPUT_PATH = Path("data/reviewnote.json")
TOP_N = 30

APPLY_RE = re.compile(r"신청\s*([\d,]+)\s*/\s*([\d,]+)")
DEADLINE_RE = re.compile(r"(오늘\s*선정\s*마감|오늘\s*마감|내일\s*마감|\d+\s*일\s*남음)")
CAMPAIGN_RE = re.compile(r"/campaigns/(\d+)")


def parse_item(href: str, text: str) -> dict | None:
    apply_match = APPLY_RE.search(text)
    deadline = DEADLINE_RE.search(text)
    campaign = CAMPAIGN_RE.search(href or "")
    if not (apply_match and deadline and campaign):
        return None

    lines = [line.strip() for line in text.splitlines() if line.strip()]
    # 제목 줄: [재택] 으로 시작하는 줄, 그 다음 줄이 제공 내역
    title = ""
    offer = ""
    for i, line in enumerate(lines):
        if line.startswith("["):
            title = line
            if i + 1 < len(lines):
                offer = lines[i + 1]
            break
    if not title:
        return None

    applicant_count = int(apply_match.group(1).replace(",", ""))
    recruit_count = int(apply_match.group(2).replace(",", ""))
    if recruit_count <= 0:
        return None
    deadline_label = re.sub(r"\s+", " ", deadline.group(1)).strip()
    if deadline_label.startswith("오늘"):
        remaining = 0
    elif deadline_label.startswith("내일"):
        remaining = 1
    else:
        remaining = int(re.search(r"\d+", deadline_label).group())

    return {
        "brand": title,
        "product_name": offer or title,
        "recruit_count": recruit_count,
        "applicant_count": applicant_count,
        "deadline": deadline_label,
        "current_ratio": round(applicant_count / recruit_count, 1),
        "predicted_applicants": None,
        "predicted_ratio": None,
        "product_url": "https://www.reviewnote.co.kr/campaigns/" + campaign.group(1),
        "_remaining": remaining,
    }


def collect_items() -> list[dict]:
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(headless=True)
        page = browser.new_page(viewport={"width": 1280, "height": 900}, locale="ko-KR")
        page.goto(LIST_URL, wait_until="domcontentloaded", timeout=60_000)
        page.wait_for_selector("a[href*='/campaigns/']", timeout=30_000)
        page.wait_for_timeout(3000)

        # 무한 스크롤: 카드 수가 더 늘지 않을 때까지 아래로 스크롤
        previous = 0
        for _ in range(30):
            count = page.eval_on_selector_all(
                "a[href*='/campaigns/']", "els => els.length"
            )
            if count == previous:
                break
            previous = count
            page.mouse.wheel(0, 4000)
            page.wait_for_timeout(900)

        raw_items = page.eval_on_selector_all(
            "a[href*='/campaigns/']",
            """els => els.map(el => {
                let node = el;
                let text = el.innerText || el.textContent || '';
                for (let i = 0; i < 6 && node.parentElement; i++) {
                    if (text.includes('신청') && text.includes('/')) break;
                    node = node.parentElement;
                    text = node.innerText || node.textContent || '';
                }
                return {href: el.href, text};
            })""",
        )
        browser.close()

    print(f"리뷰노트 링크 수: {len(raw_items)}개")
    for raw in raw_items[:3]:
        print("샘플:", raw.get("href"), repr((raw.get("text") or "")[:200]))

    items_by_url: dict[str, dict] = {}
    for raw in raw_items:
        item = parse_item(raw.get("href", ""), raw.get("text", ""))
        if item is not None:
            items_by_url[item["product_url"]] = item
    return list(items_by_url.values())


def main() -> int:
    items = collect_items()
    print(f"리뷰노트 수집한 항목: {len(items)}개")
    if len(items) < 5:
        print("항목이 너무 적어 기존 데이터를 유지합니다.", file=sys.stderr)
        return 1

    # 마감 임박순, 같은 마감이면 경쟁률 낮은 순
    items.sort(key=lambda item: (item["_remaining"], item["current_ratio"]))
    top = []
    for rank, item in enumerate(items[:TOP_N], start=1):
        entry = {k: v for k, v in item.items() if k != "_remaining"}
        top.append({"rank": rank, **entry})

    kst = timezone(timedelta(hours=9))
    now = datetime.now(kst).strftime("%Y-%m-%d %H:%M:%S")
    payload = {"updated_at": now, "generated_at": now, "items": top}
    OUTPUT_PATH.parent.mkdir(parents=True, exist_ok=True)
    OUTPUT_PATH.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    print(f"{OUTPUT_PATH} 갱신 완료 ({now})")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
