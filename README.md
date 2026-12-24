# 매일 오전 7시 시장 리서치

GitHub Actions가 무료 공개 데이터를 수집하고, 한국어 표와 핵심 관찰을 작성한 뒤 Gmail SMTP로 `ykhan@dacpole.com`에 발송합니다. 유료 시세 API나 유료 AI API는 사용하지 않습니다. 개인 리서치용 구성입니다.

## 먼저 알아둘 범위

- 원자재 선물 8개, 여러 국가의 주식 16개, 산업 ETF 8개의 관찰 목록을 점검합니다. 전 세계 모든 종목에서의 절대 순위를 의미하지 않습니다.
- 원자재는 최근월 연속선물이며, 은·구리·옥수수·밀은 거래가 가장 많은 결제월의 선물입니다. 연속선물을 쓰는 품목은 계약 교체 효과가 수익률에 영향을 줄 수 있습니다. 산업 지표는 명시된 ETF입니다.
- 무료 시세는 일봉 기준이며 실시간 피드가 아닙니다. 마지막 완료 세션과 출처를 표시합니다.
- 기사 수는 Google News RSS 검색에서 실제로 수집한 최근 7일 고유 기사 수입니다. 전체 인터넷의 언급량이 아닙니다. 검색당 통상 최대 100개 범위여서 상한·샘플링 여부를 표시하고 같은 출처끼리만 비교합니다.
- 각 범주에서 수익률·거래량·뉴스가 모두 검증된 항목이 3개 이상이어야 정상 리포트를 발송합니다. 누락값을 0으로 채우지 않습니다.
- 무료 데이터의 정확성·가용성은 보장되지 않습니다. 이 코드는 검증 가능한 범위와 제외 사유를 기록합니다. 금융 자문이나 거래 집행을 하지 않습니다.

## 글로벌 주식 섹터

11개 섹터를 미국 상장 글로벌 ETF로 비교합니다. ETF의 달러 기준 조정 종가로 1주 수익률을 계산하며, 동일한 거래일부터 거래일까지 집계한 경우 세계 주식 ETF인 ACWI 대비 차이를 %p로 표시합니다. 부동산은 글로벌 리츠 ETF인 REET로 측정합니다.

섹터별로 ETF 거래량과 마지막 거래일 수익률, 최근 7일 관련 보도의 링크를 표시합니다. 주간 수익률이 절대값 3% 이상, ACWI 대비 차이가 절대값 2%p 이상, 거래량이 직전 20거래일 평균의 1.5배 이상이면 특이사항으로 강조합니다. 기준을 하나라도 충족한 항목에 빨간색을 적용하고 이메일의 특이사항 제목 옆에서 GIF가 한 번 재생됩니다. 메일 앱이 이미지를 정지하거나 차단해도 빨간 글자와 배경으로 구분할 수 있습니다.

값이 부족한 섹터도 표에 남기고 확인하지 못한 값은 별도로 표시합니다. 관련 보도는 Google News RSS 표본에서 가져옵니다.

## 무료 이메일 발송 설정

발신 Gmail은 연결된 계정 `royhan88888@gmail.com`을 기준으로 준비했습니다. 다른 Gmail을 쓰려면 `SMTP_USERNAME`도 함께 바꾸세요.

1. 발신 Google 계정에서 [앱 비밀번호](https://myaccount.google.com/apppasswords)를 발급합니다. Google 2단계 인증이 필요하며 계정 정책에 따라 사용하지 못할 수도 있습니다. 일반 Google 비밀번호를 입력하면 안 됩니다.
2. 저장소 **Settings → Secrets and variables → Actions → New repository secret**에서 `SMTP_PASSWORD`라는 이름으로 앱 비밀번호를 저장합니다. 앱 비밀번호를 채팅·코드·로그에 적지 마세요.
3. **Actions → Daily market research → Run workflow**에서 `send_email`을 켜고 실행합니다. 검증된 리포트의 SMTP 접수 상태와 `Message-ID`를 확인합니다.
4. 실제 수신까지 확인한 뒤 **Settings → Secrets and variables → Actions → Variables**에서 `REPORT_ENABLED`를 `true`로 바꿉니다.

`SMTP_USERNAME`과 `REPORT_TO`는 초기 설정 시 저장합니다. 예약은 `REPORT_ENABLED=true`일 때만 발송하므로 비밀번호를 준비하기 전에 불완전한 리포트가 매일 발송되지 않습니다.

## 실행 시각과 비용

- 매일 UTC 22:00, 한국 시간 다음 날 07:00에 예약됩니다. GitHub의 실행 대기열로 실제 시작·도착이 늦어질 수 있습니다. 오전 7시 정각 수신을 보장하지 않습니다.
- 표준 Ubuntu 러너, 실행당 최대 10분, artifact 보관 7일을 사용합니다. 하루 1회면 최대 월 약 310분입니다. 비공개 저장소는 계정의 Actions 무료 제공량을 다른 저장소와 공유합니다. 무료 한도를 초과하는 유료 사용이나 결제를 이 프로젝트가 활성화하지 않습니다. 계정 전체의 기존 예산은 별도로 확인하세요.
- Gmail은 이 규모의 하루 1통 발송에 별도의 발송 서비스 구독이 필요하지 않습니다. Google 계정별 전송 한도와 정책은 적용됩니다.

## 데이터 처리

1. Yahoo Finance 공개 일봉에서 완료 세션의 OHLCV를 수집합니다. API 실패는 최초 호출 후 최대 2회 재시도합니다.
2. 최근 7일 수익률과 거래량 비율을 계산합니다. 거래량 비율은 최근 주간 일평균 거래량을 그 이전 20개 완료 세션의 일평균으로 나눕니다. 거래량이 0으로 기록된 날은 양쪽 평균에서 뺍니다. 은·구리·옥수수·밀 선물은 Yahoo 연속선물이 만기가 임박한 계약을 따라가므로, 거래가 가장 많은 결제월의 종가와 거래량을 씁니다. 수익률은 현지 통화 기준입니다.
3. 범주별 수익률·거래량 백분위 점수가 높은 5개 후보에 Google News RSS 기사 수를 조회하고, 세 지표를 동일 가중으로 평가합니다. 게시일을 확인하고 GUID·링크가 중복된 기사는 한 번만 셉니다. 뉴스만 급증한 종목을 놓칠 수 있는 2단계 선별입니다.
4. HTML·Markdown·JSON 보고서와 단계별 상태를 저장하고, 검증을 통과한 경우에만 발송합니다. API 재시도가 끝나면 최초 실패 알림을 보내며, 이후 오류는 동일 실행 로그에 모읍니다.

미완료 세션, 누락·잘못된 OHLCV, 비교 구간 내 주식분할, 오래된 시세, 불완전한 뉴스 집계는 제외합니다. 최근 7일 중 거래량이 기록된 날이 이틀 미만이거나 수익률 계산에 쓸 종가가 확정되지 않은 종목도 제외합니다. 미국 주식·ETF와 원자재 선물에는 공개된 2026~2028년 미국 휴장일을 적용합니다. 주식·ETF의 마지막 완료 세션 일봉이 비어 있거나 거래량이 없거나 값이 맞지 않으면 같은 응답에 담긴 장 마감 시세의 종가와 거래량을 씁니다. 원자재 선물은 마지막 일봉이 비어 있으면 직전 세션까지 집계합니다. 그 밖의 거래소에서는 휴장일의 종목이 보수적으로 제외될 수 있습니다.

## 결과와 로그

각 Actions 실행의 **Artifacts**에 다음 파일이 저장됩니다.

| 파일 | 내용 |
|---|---|
| `report.html` | 이메일용 보고서 |
| `report.md` | 읽기 쉬운 텍스트 보고서 |
| `report.json` | 출처·시점·지표·제외 사유 |
| `state.json` | 수집·검증·초안·발송 단계 상태 |
| `events.jsonl` | 단계별 진행 로그 |
| `delivery-receipt.json` | 접수·결과 불명 발송의 재발송 차단 이력 |

SMTP 서버가 수락한 경우에만 `email_server_accepted`를 기록합니다. 이는 수신함 최종 배달과 다릅니다. DATA 전송 후 연결이 끊겨 결과가 모호하면 중복 발송을 막기 위해 자동 재시도하지 않습니다. SMTP 설정 자체가 잘못되어 실패 알림도 보내지 못하는 경우에는 Actions 실패 상태와 로그로 확인합니다.

## 로컬 실행

Python 3.12를 사용합니다. Ubuntu Actions에는 시간대 자료가 있으므로 외부 패키지 설치가 필요 없습니다. Windows에서는 먼저 `python -m pip install -r requirements.txt`를 실행하세요.

```powershell
$env:PYTHONPATH = 'src'
python -m unittest discover -s tests -v
python run.py
```

기본 실행은 보고서만 작성하며 이메일을 보내지 않습니다. 환경변수 `SMTP_USERNAME`, `SMTP_PASSWORD`, 필요시 `REPORT_TO`를 설정하고 `python run.py --send`로 발송합니다. 동일 결과 폴더에 이미 접수되거나 결과가 모호한 발송 기록이 있으면 재발송하지 않습니다. GitHub의 별도 수동 실행·재실행까지 전역으로 중복 제거하는 구성은 아닙니다.

관찰 목록과 검색식은 `config/universe.json`에서 수정할 수 있습니다. `contract`는 결제월별 종목 코드 형식이며, 3·5·7·9·12월물로 거래되는 선물에만 지정합니다.

## 공식 참고 자료

- [GitHub Actions 요금과 무료 제공량](https://docs.github.com/en/billing/concepts/product-billing/github-actions)
- [GitHub 예약 실행의 지연 가능성](https://docs.github.com/en/actions/reference/workflows-and-actions/events-that-trigger-workflows#schedule)
- [Google 앱 비밀번호](https://support.google.com/accounts/answer/185833)
- [Gmail SMTP](https://developers.google.com/workspace/gmail/imap/imap-smtp)
- [MSCI 글로벌 산업 분류](https://www.msci.com/indexes/index-resources/gics) · [iShares 글로벌 섹터 ETF](https://www.ishares.com/us/literature/presentation/ishares-sector-and-industry-etfs.pdf)
- [NYSE 휴장일과 거래 시간](https://www.nyse.com/trade/hours-calendars) · [Nasdaq 거래 일정](https://www.nasdaqtrader.com/Trader.aspx?id=Calendar)
- [Yahoo 데이터 출처·지연·이용 범위](https://help.yahoo.com/kb/SLN2310.html)
- [GDELT 기사 수 집계](https://blog.gdeltproject.org/gdelt-2-0-api-now-supports-raw-result-counts/)
- [Google News RSS 검색 예시](https://news.google.com/rss/search?q=gold%20futures%20when%3A7d&hl=en-US&gl=US&ceid=US%3Aen)

Yahoo 공개 피드는 공식 개발자용 API가 아니어서 변경·차단될 수 있습니다. 데이터의 공개 재배포나 다른 용도로 확장하려면 출처별 이용 조건과 권한을 확인해야 합니다. 보고서·실행 로그·메일 계정 설정을 보호하기 위해 이 저장소는 비공개로 생성합니다.

GDELT `TimelineVolRaw`도 선택 가능한 수집기로 남겨두었습니다(`NEWS_PROVIDER=gdelt`). 초기 실연결 시험에서 HTTP 429가 세 번 발생해 기본 출처를 정상 응답한 Google News RSS로 변경했습니다. 서로 다른 출처의 기사 수를 섞어서 순위를 계산하지 않습니다. Google News RSS도 완전한 기사 목록이나 무중단 제공을 보장하는 유료 API가 아닙니다.
