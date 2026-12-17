# 로컬 lm이 주기에 맞춰 자동으로 크롤링을 수행한다.
## 주기 간격은 공무원 주기에 맞춰서 진행한다.
## 주요 수집 대상은 전국 시 도 자치구의 공무원 채용 공고이다.
### 공무원은 다음과 같다.
#### - 국가로부터 공직 임용을 받아 근로하는 사람
#### - 공공의 이익과 목적을 달성하기 위해 종사하는 직무에서 근로하는 사람.

import argparse
import json
import re
import time
import traceback
from datetime import datetime, timedelta
from pathlib import Path

import requests
from bs4 import BeautifulSoup

BASE_URL = "https://www.gojobs.go.kr"
LIST_URL = f"{BASE_URL}/apmList.do?menuNo=401&mngrMenuYn=N"
# 목록의 링크는 javascript:fn_apmView('020', '401522') 형태다.
VIEW_LINK_RE = re.compile(r"fn_apmView\('([^']*)',\s*'([^']*)'\)")
# fn_apmView가 구분 코드에 따라 고르는 상세 페이지 (apmListNew.js 기준)
VIEW_PAGES = {"060": "smbView.do", "INJAE": "apmViewNew.do"}
# 목록의 구분 표시는 국가/지자체/공공/교육 네 가지다. 공무원 공고는 국가와 지자체다.
CIVIL_SERVANT_CATEGORIES = ("국가", "지자체")
# 국가/지자체 공고 중에도 공무원이 아닌 채용이 섞여 있다. 제목에 이 단어가 있으면 뺀다.
NON_CIVIL_SERVANT_KEYWORDS = ("무기계약", "기간제", "파견", "공무직", "별정우체국", "근로자", "대학회계")
# 수집한 공고를 저장하는 파일. 이 스크립트 옆의 data 폴더에 둔다.
DEFAULT_OUTPUT = Path(__file__).parent / "data" / "notices.json"


class AutoController:
    def __init__(self, max_pages=5, delay=1.0, categories=CIVIL_SERVANT_CATEGORIES,
                 exclude_keywords=NON_CIVIL_SERVANT_KEYWORDS, output_path=DEFAULT_OUTPUT):
        self.output_path = Path(output_path)
        self.data = self.load()  # 공고 번호(empmnsn) -> 공고 정보. 이전 실행 결과에 이어 붙인다.
        self.categories = set(categories)  # 이 구분의 공고만 저장한다.
        self.exclude_keywords = tuple(exclude_keywords)  # 제목에 있으면 저장하지 않는다.
        self.seen = set()  # 걸러진 공고까지 포함해 이미 본 공고 번호
        self.max_pages = max_pages
        self.delay = delay  # 요청 사이 대기 시간(초)
        self.session = requests.Session()
        self.session.headers["User-Agent"] = "Mozilla/5.0 (totomo crawler)"

    def main(self, interval_hours=None):
        # interval_hours를 주면 그 간격으로 계속 반복하고, 없으면 한 번만 수집한다.
        try:
            while True:
                print(f"[{datetime.now():%Y-%m-%d %H:%M}] 수집 시작")
                try:
                    self.start()
                except Exception:
                    # 한 번 실패해도 반복은 멈추지 않는다. 다음 주기에 다시 시도한다.
                    traceback.print_exc()
                self.save()  # 주기마다 저장해 두어, 중간에 꺼져도 모은 공고가 남게 한다.
                if interval_hours is None:
                    break
                next_run = datetime.now() + timedelta(hours=interval_hours)
                print(f"다음 수집: {next_run:%Y-%m-%d %H:%M} (Ctrl+C로 종료)")
                time.sleep(interval_hours * 3600)
        except KeyboardInterrupt:
            print("사용자가 중지함")
        finally:
            self.stop()

    def start(self):
        # 크롤링 시작: 나라일터 일반채용 공고 목록을 앞 페이지부터 수집한다.
        for page in range(1, self.max_pages + 1):
            notices = self.fetch_page(page)
            new = [n for n in notices if n["id"] not in self.seen]
            self.seen.update(n["id"] for n in new)
            kept = [n for n in new if self.is_civil_servant(n) and n["id"] not in self.data]
            for notice in kept:
                self.data[notice["id"]] = notice
            print(f"{page}페이지: {len(notices)}건 중 새 공고 {len(new)}건, 저장 {len(kept)}건")
            if not new:  # 빈 페이지거나 이미 본 공고뿐이면 멈춘다.
                break
            time.sleep(self.delay)

    def is_civil_servant(self, notice):
        if notice["category"] not in self.categories:
            return False
        return not any(word in notice["title"] for word in self.exclude_keywords)

    def fetch_page(self, page):
        res = self.session.post(LIST_URL, data={"pageIndex": page}, timeout=15)
        res.raise_for_status()
        soup = BeautifulSoup(res.text, "html.parser")

        notices = []
        for row in soup.select("#apmTbl tbody tr"):
            cells = row.find_all("td")
            link = row.find("a", href=VIEW_LINK_RE)
            if len(cells) < 6 or link is None:
                continue  # "검색 결과 없음" 같은 행
            jobsecode, empmnsn = VIEW_LINK_RE.search(link["href"]).groups()
            category = row.find("img")
            view_page = VIEW_PAGES.get(jobsecode, "apmView.do")
            notices.append({
                "id": empmnsn,
                "title": link.get_text(strip=True),
                "category": category["alt"] if category else "",  # 국가/지방 등
                "agency": cells[2].get_text(strip=True),
                "posted": cells[3].get_text(strip=True),
                "deadline": cells[4].get_text(strip=True),
                "url": f"{BASE_URL}/{view_page}?empmnsn={empmnsn}"
                       f"&searchJobsecode={jobsecode}&menuNo=401",
            })
        return notices

    def stop(self):
        # 크롤링 종료
        self.session.close()
        self.save()
        print(f"수집 종료: 총 {len(self.data)}건 -> {self.output_path}")

    def load(self):
        if not self.output_path.exists():
            return {}
        notices = json.loads(self.output_path.read_text(encoding="utf-8"))
        return {n["id"]: n for n in notices}

    def save(self):
        # 최근 게시일이 위로 오게 정렬해 저장한다.
        notices = sorted(self.data.values(), key=lambda n: (n["posted"], n["id"]), reverse=True)
        self.output_path.parent.mkdir(parents=True, exist_ok=True)
        # 임시 파일에 다 쓴 뒤 바꿔치기해서, 쓰다가 멈춰도 기존 파일이 깨지지 않게 한다.
        tmp = self.output_path.with_suffix(".tmp")
        tmp.write_text(json.dumps(notices, ensure_ascii=False, indent=2), encoding="utf-8")
        tmp.replace(self.output_path)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="나라일터 공무원 채용 공고 수집")
    parser.add_argument("--every", type=float, metavar="HOURS",
                        help="이 시간 간격으로 계속 반복 수집한다. 없으면 한 번만 수집한다.")
    parser.add_argument("--pages", type=int, default=5, help="한 번에 읽을 최대 페이지 수 (기본 5)")
    args = parser.parse_args()
    AutoController(max_pages=args.pages).main(interval_hours=args.every)
