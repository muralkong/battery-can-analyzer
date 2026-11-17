# 배터리 CAN 통신 로그 분석기

<!-- generated-demo-preview -->
![실행 결과 미리보기](docs/preview.svg)

**실행 결과:** [예제 보고서](examples/demo/report.html) · **실행/EXE 빌드:** [BUILDING.md](BUILDING.md)

보고서는 저장소를 내려받은 뒤 브라우저로 열면 됩니다. 그림은 포함된 합성 데이터 또는 설계 예제의 실제 계산 결과입니다.
<!-- end-generated-demo-preview -->

직접 정의한 예제 CAN 규격을 바탕으로 신호를 복원하고 **메시지 ID별 수신 공백**을 확인하는 독립 실행형 Python 프로젝트입니다. 상용 BMS의 실제 통신 규격을 역공학한 결과물이 아닙니다.

## 빠른 실행

Python 3.10 이상이 필요하며 추가 패키지는 없습니다.

```bash
python app.py --demo --output output
python -m unittest discover -s tests -v
```

`output/report.html`을 브라우저에서 열면 전압·전류·SOC 그래프와 입력 오류·통신 공백을 확인할 수 있습니다. 인터넷 연결이나 웹 서버가 필요하지 않습니다.

```bash
python app.py --input sample_data/demo_can.csv --schema sample_data/demo_schema.json --output my_report
python app.py --help
```

## 데이터 형식과 복원 원리

CSV 필수 열은 `timestamp_s,can_id,data_hex`입니다. 시간은 0 이상 유한한 초 단위 값, ID는 10진수 또는 `0x`로 시작하는 16진수, 데이터는 공백을 허용하는 16진수 바이트입니다. DLC는 스키마에 지정된 길이와 정확히 같아야 합니다.

JSON 스키마는 ID마다 DLC, 기대 전송 주기, 신호 이름·시작 바이트·바이트 수·엔디언·부호·배율·오프셋·단위를 정의합니다.

`물리값 = 바이트 정수값 × scale + offset`

예제는 0x100의 little-endian 16비트 전압(0.01 V/LSB), 부호 있는 전류(0.1 A/LSB), SOC(0.5 %/LSB)를 포함합니다. 0x200은 선택한 셀 4개의 전압이며 팩의 모든 셀을 뜻하지 않습니다. 예제 전류 부호는 충전 +, 방전 -입니다.

## 통신 공백과 입력 오류 정책

- 유효한 타임스탬프의 행을 안정 정렬합니다. 시간 역전이 있었으면 보고서에 기록합니다.
- 서로 다른 메시지 ID의 간격을 섞지 않습니다.
- 같은 ID의 **유효하게 복원된** 프레임 사이 간격이 `period_s × gap_multiplier`(기본 1.5)를 초과하면 공백으로 분류합니다.
- 누락 추정값은 `max(0, floor(간격 / 기대주기 + 0.5) - 1)`입니다. 정주기 송신을 가정한 추정값으로 버스 오류의 증거는 아닙니다.
- 잘못된 DLC/시간/hex 행은 제외하고 오류를 남깁니다. 미등록 ID는 복원하지 않고 별도로 집계합니다.
- 시작 전·종료 후 누락, CAN 에러 프레임, 버스 부하, 재전송 원인, DBC의 임의 비트 필드 및 multiplexing, CAN FD는 분석하지 않습니다.

## 재현 데이터와 확인된 기대값

`sample_data`와 `--demo` 데이터는 코드로 생성한 합성 로그입니다. 정상 메시지에 전송 공백, 미등록 ID, 잘못된 DLC·hex·시간을 의도적으로 넣었습니다.

| 결과 | 데모 기대값 |
|---|---:|
| 정상 복원 프레임 | 86 |
| 형식/DLC 오류 | 3 |
| 미등록 ID 프레임 | 1 |
| 통신 공백 | 2 |
| 누락 추정 | 6 |

단위 테스트는 부호·엔디언·배율, ID별 공백, 잘못된 DLC가 타이밍을 초기화하지 않는지, 시간 정렬, 스키마 검증을 확인합니다. 실제 CAN 장비와의 송수신은 검증하지 않았습니다.

## 출력과 설계 범위

- `report.html`: 로컬 HTML/SVG 보고서
- `decoded.csv`: 시간·ID·신호·값·단위의 long-format 데이터
- `results.json`: 복원 결과, 오류, 타이밍 정책, 통계
- `demo_input/`: 데모 실행 시 사용된 CSV와 규격

핵심 코드는 `app.py`, 화면 생성은 `reporting.py`, 회귀 검증은 `tests/`에 있습니다. 특정 제조사 프로토콜을 추가하려면 공개 가능한 규격을 별도 JSON으로 정의하고 실제 캡처 로그로 교차 검증해야 합니다.

## 자동 검증과 Windows 실행 파일

`main`에 push하면 [Linux 시험·데모](https://github.com/muralkong/battery-can-analyzer/actions/workflows/test.yml)와 [Windows EXE 빌드](https://github.com/muralkong/battery-can-analyzer/actions/workflows/windows-exe.yml)가 실행됩니다. Windows 워크플로는 단위시험 → EXE 빌드 → EXE 명령줄 데모 실행을 거칩니다. 실제 성공 여부는 해당 Actions 실행 결과에서 확인합니다.

성공한 Windows 실행의 **Artifacts**에서 `battery-can-analyzer-windows` ZIP을 내려받아 전체를 압축 해제하고 `dist/run_demo_windows.bat`을 실행합니다. 결과물 보관 기간은 14일이며, 소스 실행과 직접 재빌드 방법은 [BUILDING.md](BUILDING.md)에 있습니다.
