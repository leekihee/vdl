# vdl — 스트리밍 동영상 다운로더

웹페이지 주소를 넣으면 그 안에서 재생되는 스트리밍 영상 소스를 찾아 로컬에 내려받습니다.

```bash
vdl "https://example.com/watch/123"     # 명령줄
vdl-gui                                  # 창으로 쓰기
```

스트리밍 주소는 대부분 HTML에 적혀 있지 않고 JavaScript가 실행될 때 요청됩니다.
그래서 vdl은 필요하면 **진짜 브라우저를 띄워 오가는 네트워크 요청을 엿듣습니다.**
매장에서 진열대를 먼저 훑어보고, 없으면 직원이 창고에 뭘 가지러 가는지 따라가 보는 것과 같습니다.

---

## 설치

### 1. 의존성

```bash
python -m venv .venv
.venv\Scripts\python.exe -m pip install -r requirements.txt
.venv\Scripts\python.exe -m playwright install chromium
```

### 2. ffmpeg (필수)

받아온 조각들을 하나의 mp4로 합치는 데 필요합니다.

```bash
winget install --id Gyan.FFmpeg -e --source winget
```

`--source winget`을 빼면 msstore 원본과 충돌해 설치가 중단될 수 있습니다.
winget이 PATH를 고쳐도 **이미 열려 있던 터미널에는 반영되지 않으므로** 터미널을 새로 여세요.
(vdl은 winget 설치 경로도 직접 찾아보므로 대개는 그냥 동작합니다.)

### 3. vdl 명령 등록 (선택)

```bash
.venv\Scripts\python.exe -m pip install -e .
```

설치하지 않고 쓰려면 `python run.py` 로 실행하세요. 아래 예시의 `vdl`을 그대로 바꿔 읽으면 됩니다.

---

## 사용법

```bash
# 최고 화질로 바로 받기
vdl "https://example.com/watch/123"

# 탐지 후 화질을 골라서 받기
vdl "https://example.com/watch/123" --ask

# 720p로, 다른 폴더에 저장
vdl "https://example.com/watch/123" -q 720p -y -o "D:/videos"

# 무엇이 있는지만 확인하고 받지는 않기
vdl "https://example.com/watch/123" --list

# 매니페스트 주소를 이미 알고 있다면 바로 넣어도 됩니다
vdl "https://cdn.example.com/hls/master.m3u8" --best -y

# 탐지가 안 될 때 브라우저를 직접 보면서 확인
vdl "https://example.com/watch/123" --headed --wait 20

# 여러 개를 차례로 받기 (하나가 실패해도 나머지는 계속)
vdl "주소1" "주소2" -i list.txt --best -y

# 소리만 저장
vdl "https://example.com/watch/123" --audio mp3

# 한국어 자막을 .srt 로 함께 저장 (embed 면 영상 안에 포함)
vdl "https://example.com/watch/123" --subs file --sub-lang ko

# 라이브 30분 녹화 (시간을 빼면 Ctrl+C 를 누를 때까지)
vdl "https://example.com/live" --record 30m
```

### 라이브 녹화

방송 끝에서 조각 3개쯤 앞부터 따라가며 녹화합니다. 녹화 중 **Ctrl+C 를 한 번 누르면
멈추고 그때까지를 파일로 저장**하고, 한 번 더 누르면 저장하지 않고 중단합니다.

### 로그인이 필요한 사이트

```bash
vdl --login "https://example.com/login"            # 창에서 직접 로그인하고 창을 닫기
vdl "https://example.com/watch/123" --use-login    # 저장한 세션으로 받기
vdl --forget-login                                 # 저장한 세션 지우기
```

비밀번호는 vdl 이 다루지 않습니다. 대신 로그인된 상태(쿠키)가 `~/.vdl` 에 남고, 그중
일부는 **암호화되지 않습니다.** 여럿이 쓰는 PC에서는 다 쓴 뒤 `--forget-login` 을 실행하세요.
이미 가진 `cookies.txt`(Netscape 형식)가 있으면 `--cookies cookies.txt` 로 쓸 수 있습니다.
쿠키는 그 쿠키가 속한 사이트에만 보냅니다.

---

## GUI

```bash
vdl-gui            # pip install -e . 를 했다면
python run_gui.py  # 설치 없이
```

### 바탕화면 바로가기

```bash
.venv\Scripts\python.exe tools\make_icon.py assets\vdl.ico
powershell -ExecutionPolicy Bypass -File tools\make_shortcut.ps1
```

바탕화면에 **vdl 동영상 다운로더** 바로가기가 생깁니다. 콘솔 창 없이 GUI만 뜹니다.

바로가기는 `.venv\Scripts\vdl-gui.exe` 를 가리키므로 **프로젝트 폴더를 옮기면 다시 만들어야 합니다.**
`make_shortcut.ps1` 을 다시 실행하면 됩니다.

> `WScript.Shell` 은 경로를 시스템 ANSI 코드페이지로 변환합니다. 바탕화면 폴더 이름이
> 한글인데 ANSI 코드페이지가 한국어가 아니면(예: cp1252) 저장이 실패하므로,
> 스크립트는 ASCII 임시 경로에 만든 뒤 .NET 으로 옮깁니다.

주소를 넣고 **추가**를 누르면 목록에 쌓이고 위에서부터 받습니다. 한 번에 몇 개를 받을지는
설정의 **동시 작업 수**(기본 1, 최대 5)로 정합니다. **여러 개…** 를 누르면 글을 통째로
붙여넣어도 주소만 골라 추가합니다. 옆의 목록에서 영상 대신 소리(m4a, mp3)만 받을 수 있습니다.

| 화질 선택 | 동작 |
|---|---|
| 최고 화질 / 최저 화질 / 720p 등 | 탐지가 끝나면 묻지 않고 바로 받습니다 |
| 고를게요 (탐지 후 선택) | 탐지 후 **화질 선택 필요** 상태로 멈춥니다. 아래 표에서 고르고 `이 화질로 받기`. 소스가 여러 개면 표 위의 **소스** 목록에서 바꿔볼 수 있습니다 |

- **취소** — 진행 중인 작업을 멈춥니다. 받아둔 조각은 남습니다.
- **재시도** — 실패하거나 취소한 작업을 다시 큐에 넣습니다. 이미 받은 조각은 건너뜁니다.
- **일시정지 / 시작** — 새 작업 시작을 멈추거나 다시 시작합니다. 진행 중인 것은 끝까지 갑니다.
- **녹화 저장** — 라이브 녹화를 멈추고 그때까지를 파일로 만듭니다. `취소`는 저장하지 않습니다.
- **로그인…** — 열리는 창에서 로그인하고 닫으면 세션을 저장합니다.
- **완료 정리** — 끝난 작업을 목록에서 치웁니다.
- **로그 탭** — 작업별 탐지·다운로드 기록. 실패 원인이 여기 남습니다.
- **설정** — 저장 폴더와 형식(mp4/mkv), 자막, 동시 작업 수, 속도 제한, 라이브 녹화 시간, 쿠키 파일 등.

설정과 끝나지 않은 작업은 `~/.vdl/gui.json` 에 저장되어 창을 닫았다 열어도 남습니다.
되살아난 작업은 저절로 시작하지 않으니 **시작**을 누르세요.

다운로드는 전부 별도 스레드의 asyncio 루프에서 돌고 화면은 이벤트만 받아 그립니다.
그래서 받는 중에도 창이 멈추지 않고 다른 작업을 추가하거나 취소할 수 있습니다.

---

## 동작 원리

비용이 싼 단계부터 차례로 시도합니다.

| 단계 | 방법 | 걸리는 시간 |
|---|---|---|
| 0 | 입력이 이미 `.m3u8` / `.mpd` / `.mp4` 면 그대로 사용 | 즉시 |
| 1 | HTML을 받아 `<video>`, `og:video`, 인라인 JS/JSON 스캔 | 약 1초 |
| 2 | 못 찾으면 `<iframe>`을 따라 들어가 다시 스캔 (최대 2단계) | 약 2초 |
| 3 | 그래도 없으면 Chromium을 띄워 네트워크 요청을 감시 | 5~15초 |

3단계에서는 재생 버튼을 자동으로 찾아 누릅니다. 많은 플레이어가 사용자가 재생을
누르기 전에는 매니페스트를 요청하지 않기 때문입니다.

찾은 뒤에는:

1. **헤더를 함께 보관** — 403의 대부분은 `Referer`/`Cookie` 누락이 원인입니다.
   소스를 발견한 바로 그 요청의 헤더를 이후 모든 세그먼트 요청에 재사용합니다.
2. **매니페스트 분석** — HLS 마스터에서 화질별 variant를, DASH MPD에서 Representation을 뽑습니다.
   화질마다 m3u8 이 따로 있으면 길이가 같은 것끼리 비교해 요청한 화질(기본 최고)의 것을 고릅니다.
3. **병렬 다운로드** — 세그먼트를 임시 폴더에 개별 파일로 받습니다. 기본 동시 8개.
4. **병합** — ffmpeg으로 컨테이너만 mp4로 바꿉니다. 재인코딩이 아니라 포장지만 바꾸는
   작업이라 빠르고 화질 손실이 없습니다.

### 이어받기

중간에 끊겨도 이미 받은 조각은 임시 폴더에 그대로 남습니다. **같은 명령을 다시 실행하면
받은 것은 건너뛰고 빠진 것만 받습니다.** 이삿짐을 박스 단위로 옮기는 것과 같아서
몇 박스 옮기다 멈춰도 처음부터 다시 하지 않습니다.

단, 받을 때마다 조각 주소가 바뀌는 사이트(서명된 URL)는 같은 영상인지 확신할 수 없어
처음부터 다시 받습니다. 라이브 녹화도 이어받지 못합니다.

---

## 옵션

### 선택

| 옵션 | 설명 |
|---|---|
| `-q, --quality` | `best` / `worst` / `720p` 등. 정확히 없으면 그 이하 중 최고 화질 |
| `--best` | `-q best` 와 같음 |
| `--ask` | 탐지한 화질 목록에서 직접 선택 (기본은 묻지 않고 최고 화질) |
| `-n, --number` | 화질 목록의 번호로 선택 |
| `-s, --source` | 소스가 여러 개일 때 번호로 선택 (기본 1번) |
| `--lang` | 오디오 언어 (`ko`, `en` 등) |

### 출력

| 옵션 | 설명 |
|---|---|
| `-o, --output` | 저장 폴더 (기본 `./downloads`) |
| `--name` | 저장할 파일 이름 |
| `--container` | 최종 컨테이너 (기본 `.mp4`) |

### 오디오 / 자막 / 라이브

| 옵션 | 설명 |
|---|---|
| `--audio` | `m4a` / `mp3`. 소리만 저장 |
| `--subs` | `none`(기본) / `file`(.srt 저장) / `embed`(영상에 포함) |
| `--sub-lang` | 받을 자막 언어, 쉼표로 구분 (기본 전부) |
| `--record` | 라이브 녹화 시간. `30m`, `1h20m`, `01:30:00` (기본: 중지할 때까지) |

### 로그인

| 옵션 | 설명 |
|---|---|
| `--login` | 브라우저 창에서 직접 로그인해 세션을 저장 (받지는 않음) |
| `--use-login` | 저장한 세션으로 받기 |
| `--forget-login` | 저장한 세션 지우기 |
| `--cookies` | Netscape 형식 `cookies.txt` 사용 |

### 동작

| 옵션 | 설명 |
|---|---|
| `-i, --input-file` | 주소 목록 파일 (한 줄에 하나, `#` 은 주석) |
| `-l, --list` | 탐지 결과만 보고 받지 않음 |
| `-y, --yes` | 묻지 않고 진행 |
| `--browser` | 정적 분석을 건너뛰고 바로 브라우저 사용 |
| `--no-browser` | 브라우저를 절대 쓰지 않음 |
| `--headed` | 브라우저 창을 띄워서 보여줌 (디버깅용) |
| `--quiet` | 진행 표시 최소화 |

### 세부 설정

| 옵션 | 기본값 | 설명 |
|---|---|---|
| `-c, --concurrency` | 8 | 동시 다운로드 수 |
| `--limit-rate` | 없음 | 전체 속도 제한 (`2M`, `500K`, 초당) |
| `--retries` | 4 | 실패 시 재시도 횟수 |
| `--timeout` | 30 | 요청 제한시간(초) |
| `--wait` | 8 | 브라우저 탐지 대기시간(초) |
| `--ffmpeg` | 자동 탐지 | ffmpeg 실행파일 경로 |
| `--keep-temp` | 끔 | 임시 세그먼트 폴더 유지 |
| `--insecure` | 끔 | TLS 인증서 검증 건너뛰기 |

환경변수로도 지정할 수 있습니다: `VDL_OUTPUT_DIR`, `VDL_CONCURRENCY`, `VDL_TIMEOUT`,
`VDL_RETRIES`, `VDL_BROWSER_WAIT`, `VDL_USER_AGENT`, `VDL_FFMPEG_PATH`.
로그인 세션과 GUI 상태를 두는 폴더(`~/.vdl`)는 `VDL_HOME` 으로 바꿉니다.

---

## 다루지 않는 것

**DRM으로 보호된 스트림은 받을 수 없습니다.** Widevine, PlayReady, FairPlay가 적용된
경우 vdl은 명시적으로 거부합니다. 복호화 키 우회는 이 도구의 범위가 아닙니다.
Netflix, Disney+, 웨이브, 티빙 등 주요 상용 OTT가 여기 해당합니다.

표준 HLS의 `EXT-X-KEY METHOD=AES-128`(키가 평문 URL로 공개 제공되는 경우)은
DRM이 아니라 HLS 규격의 일부이므로 정상 처리합니다.

### 그 밖의 한계

- **라이브 녹화는 HLS 만** 됩니다. DASH 라이브는 지금 목록에 있는 구간까지만 받습니다.
- **라이브 녹화에는 자막이 들어가지 않습니다.**
- **mp4 로 포장된 자막**(stpp, wvtt)과, 여러 구간(Period)으로 나뉜 DASH 의 자막은 받지 못합니다.
- **mp4 같은 단일 파일**은 받은 그대로 저장하므로 저장 형식 설정이 적용되지 않습니다.
- **재생 시간 표시**: HLS 마스터 플레이리스트만으로는 전체 길이를 알 수 없어
  화질 목록 단계에서 "알 수 없음"으로 나옵니다.
- **로그인**: 자동화된 브라우저의 로그인을 막는 사이트가 있습니다. 그때는 `--cookies` 를 쓰세요.

---

## 문제 해결

### `CERTIFICATE_VERIFY_FAILED` 가 납니다

백신이나 기업용 프록시가 TLS를 가로채는 환경입니다(예: Norton의 `wscert.pem`).
vdl은 `truststore`로 **Windows 인증서 저장소를 직접 사용**하므로 대개 자동 해결됩니다.
그래도 안 되면 `--insecure`로 검증을 끌 수 있지만, 신뢰할 수 있는 네트워크에서만 쓰세요.

### 403 Forbidden 이 납니다

주소가 만료되었을 가능성이 큽니다. 서명된 URL은 보통 수 분~수 시간만 유효합니다.
페이지를 다시 탐지하세요. `--browser`로 강제 탐지하면 최신 헤더까지 새로 확보합니다.

### 소스를 못 찾습니다

```bash
vdl "주소" --headed --wait 20
```

브라우저 창이 뜹니다. 재생이 시작되는지 직접 보고, 로그인이나 추가 클릭이
필요한지 확인하세요. vdl이 자동으로 누르지 못하는 재생 버튼이 있을 수 있습니다.

### ffmpeg을 찾을 수 없다고 나옵니다

터미널을 새로 열어보세요. winget이 PATH를 고쳐도 기존 터미널에는 반영되지 않습니다.
그래도 안 되면 `--ffmpeg "C:\path\to\ffmpeg.exe"`로 직접 지정하세요.

---

## 개발

```bash
# 테스트 (실제 Chromium 과 ffmpeg 을 쓰는 것 포함)
.venv\Scripts\python.exe -m pytest tests/

# 커버리지
.venv\Scripts\python.exe -m pytest tests/ --cov=src/vdl --cov-report=term-missing
```

### 구조

```
src/vdl/
├─ models.py          불변 도메인 모델 (MediaSource, Variant, Segment ...)
├─ errors.py          예외 계층
├─ config.py          설정과 검증
├─ http_client.py     공용 HTTP 클라이언트 (truststore 주입, 재시도)
├─ naming.py          안전한 파일명 생성
├─ ffmpeg_setup.py    ffmpeg 탐색
├─ progress.py        콘솔 출력과 진행률
├─ pipeline.py        전체 흐름 조립
├─ transfer.py        VOD / 라이브 / 단일 파일 받기
├─ subtitles.py       VTT, TTML -> SRT 변환
├─ cookies.py         쿠키 전송 규칙, cookies.txt
├─ ratelimit.py       전체 속도 제한
├─ units.py           "30m", "2M" 같은 값 해석
├─ paths.py           사용자 데이터 폴더
├─ cli.py             명령줄 인터페이스
├─ detect/
│  ├─ patterns.py     미디어 URL/MIME 판별
│  ├─ static_scan.py  정적 HTML 스캔
│  ├─ browser_sniff.py Playwright 네트워크 감시
│  ├─ browser_session.py 브라우저 실행, 로그인 세션
│  ├─ playback.py     재생 버튼 누르기 (iframe 포함)
│  └─ orchestrator.py 하이브리드 탐지 제어
├─ manifest/
│  ├─ hls.py          m3u8 파싱
│  ├─ dash.py         MPD 파싱
│  ├─ dash_segments.py DASH 조각 목록 계산
│  ├─ select.py       화질/오디오 선택
│  └─ loader.py       세 종류를 하나의 인터페이스로
├─ download/
│  ├─ segments.py     병렬 다운로더 + 이어받기
│  ├─ direct.py       단일 파일 분할 다운로드
│  ├─ live.py         HLS 라이브 녹화
│  ├─ subtitle_files.py 자막 받아 저장
│  ├─ decrypt.py      AES-128 복호화
│  └─ mux.py          ffmpeg 병합
└─ gui/
   ├─ jobs.py         작업 큐 상태 (위젯과 무관한 순수 로직)
   ├─ bridge.py       Tk 메인루프 <-> asyncio 스레드 연결
   ├─ reporter.py     Reporter 를 이벤트 발행으로 구현
   ├─ runner.py       작업 실행 + 화질 선택 대기
   ├─ settings.py     설정값, 설정과 작업 목록 저장
   ├─ settings_dialog.py 설정 창
   ├─ layout.py       메인 창 위젯 배치
   └─ app.py          메인 창 제어

tools/
├─ make_icon.py       바로가기 아이콘(.ico) 생성 — 외부 라이브러리 없이 직접 그림
└─ make_shortcut.ps1  바탕화면 바로가기 생성
assets/vdl.ico        생성된 아이콘
```

CLI 와 GUI 는 `pipeline.py` 의 `inspect()` / `run_download()` 를 공유합니다.
차이는 `Reporter` 구현뿐입니다 — CLI 는 콘솔에 찍고, GUI 는 이벤트를 큐에 넣습니다.

---

## 법적 고지

이 도구는 **본인이 접근 권한을 가진 콘텐츠**를 내려받는 용도로 만들어졌습니다.
저작권이 있는 자료를 무단으로 복제·배포하는 것은 불법입니다.
각 사이트의 이용약관과 관련 법률을 확인하고 책임 하에 사용하세요.
