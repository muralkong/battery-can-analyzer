#!/usr/bin/env python3
"""Decode an explicitly defined demonstration CAN protocol and examine timing."""
from __future__ import annotations

import argparse
import csv
import io
import json
import math
from pathlib import Path
from collections import defaultdict

from reporting import cards, document, esc, line_chart, table


def default_schema():
    return {
        'name': 'Portfolio demo battery protocol', 'version': '1.0',
        'origin': 'Self-defined educational messages; not an OEM protocol',
        'messages': {
            '0x100': {'name': 'Pack status', 'dlc': 8, 'period_s': 0.1, 'signals': [
                {'name': 'pack_voltage_v', 'start_byte': 0, 'length': 2, 'endian': 'little', 'signed': False, 'scale': .01, 'offset': 0, 'unit': 'V'},
                {'name': 'pack_current_a', 'start_byte': 2, 'length': 2, 'endian': 'little', 'signed': True, 'scale': .1, 'offset': 0, 'unit': 'A'},
                {'name': 'soc_pct', 'start_byte': 4, 'length': 1, 'endian': 'little', 'signed': False, 'scale': .5, 'offset': 0, 'unit': '%'},
                {'name': 'protection_flags', 'start_byte': 5, 'length': 1, 'endian': 'little', 'signed': False, 'scale': 1, 'offset': 0, 'unit': 'bitmask'},
                {'name': 'temperature_c', 'start_byte': 6, 'length': 1, 'endian': 'little', 'signed': True, 'scale': 1, 'offset': 0, 'unit': 'degC'}]},
            '0x200': {'name': 'Cell voltages (selected four cells)', 'dlc': 8, 'period_s': .2, 'signals': [
                {'name': f'cell_{i+1}_v', 'start_byte': i*2, 'length': 2, 'endian': 'little', 'signed': False, 'scale': .001, 'offset': 0, 'unit': 'V'} for i in range(4)]}
        }
    }


def parse_can_id(value):
    text = str(value).strip()
    try:
        number = int(text, 16) if text.lower().startswith('0x') else int(text, 10)
    except ValueError as exc:
        raise ValueError(f'CAN ID must be decimal or 0x-prefixed hexadecimal: {text}') from exc
    if not 0 <= number <= 0x1fffffff:
        raise ValueError('CAN ID is outside the 29-bit identifier range')
    return number


def validate_schema(schema):
    if not isinstance(schema, dict) or not isinstance(schema.get('messages'), dict) or not schema['messages']:
        raise ValueError('schema.messages must be a nonempty object')
    validated = {}
    all_names = set()
    for key, message in schema['messages'].items():
        ident = parse_can_id(key)
        if ident in validated:
            raise ValueError(f'Duplicate CAN identifier {ident}')
        if not isinstance(message, dict):
            raise ValueError('Each message must be an object')
        dlc = message.get('dlc')
        if type(dlc) is not int or not 0 <= dlc <= 8:
            raise ValueError('This analyzer supports classic CAN payload lengths 0..8')
        period = message.get('period_s', 0)
        if not isinstance(period, (int, float)) or not math.isfinite(period) or period <= 0:
            raise ValueError('period_s must be positive and finite')
        signals = message.get('signals')
        if not isinstance(signals, list) or not signals:
            raise ValueError('A message needs at least one signal')
        occupied = set()
        for signal in signals:
            name = signal.get('name', '')
            if not isinstance(name, str) or not name or name in all_names:
                raise ValueError('Signal names must be nonempty and globally unique')
            all_names.add(name)
            start, length = signal.get('start_byte'), signal.get('length')
            if type(start) is not int or type(length) is not int or start < 0 or length < 1 or start+length > dlc:
                raise ValueError(f'Out-of-bounds byte range for {name}')
            positions = set(range(start, start+length))
            if positions & occupied:
                raise ValueError(f'Overlapping signals in {key}')
            occupied |= positions
            if signal.get('endian') not in ('little', 'big') or type(signal.get('signed')) is not bool:
                raise ValueError(f'Invalid endian/signed fields for {name}')
            for field in ('scale', 'offset'):
                value = signal.get(field)
                if not isinstance(value, (int, float)) or not math.isfinite(value):
                    raise ValueError(f'{field} must be finite for {name}')
        validated[ident] = message
    return validated


def decode_payload(data, message):
    if len(data) != message['dlc']:
        raise ValueError(f"Expected DLC {message['dlc']}, received {len(data)}")
    values = {}
    for signal in message['signals']:
        start = signal['start_byte']
        raw = int.from_bytes(data[start:start+signal['length']], signal['endian'], signed=signal['signed'])
        values[signal['name']] = raw*signal['scale']+signal['offset']
    return values


def read_frames(path):
    frames, issues = [], []
    with Path(path).open(encoding='utf-8-sig', newline='') as handle:
        reader = csv.DictReader(handle)
        if not {'timestamp_s', 'can_id', 'data_hex'}.issubset(reader.fieldnames or []):
            raise ValueError('CSV requires timestamp_s, can_id, data_hex columns')
        for number, row in enumerate(reader, 2):
            try:
                timestamp = float(row['timestamp_s'])
                if not math.isfinite(timestamp) or timestamp < 0:
                    raise ValueError('Timestamp must be finite and nonnegative')
                ident = parse_can_id(row['can_id'])
                data = bytes.fromhex(row['data_hex'])
                if len(data) > 8:
                    raise ValueError('Classic CAN frame exceeds 8 bytes')
                frames.append({'timestamp_s': timestamp, 'can_id': ident, 'data': data, 'line': number})
            except (ValueError, TypeError) as exc:
                issues.append({'line': number, 'kind': 'malformed_row', 'detail': str(exc)})
    reorder = any(frames[i]['timestamp_s'] < frames[i-1]['timestamp_s'] for i in range(1, len(frames)))
    if reorder:
        issues.append({'line': 0, 'kind': 'out_of_order', 'detail': 'Valid rows were stable-sorted by timestamp before per-ID timing analysis.'})
    frames.sort(key=lambda frame: frame['timestamp_s'])
    return frames, issues


def analyze(path, schema, gap_multiplier=1.5):
    if not math.isfinite(gap_multiplier) or gap_multiplier <= 1:
        raise ValueError('gap_multiplier must be greater than 1')
    messages = validate_schema(schema)
    frames, issues = read_frames(path)
    previous, decoded, gaps = {}, [], []
    unknown_count = 0
    valid_counts = defaultdict(int)
    for frame in frames:
        ident = frame['can_id']
        if ident not in messages:
            unknown_count += 1
            issues.append({'line': frame['line'], 'kind': 'unknown_id', 'detail': f'No schema for 0x{ident:X}; skipped.'})
            continue
        message = messages[ident]
        try:
            values = decode_payload(frame['data'], message)
        except ValueError as exc:
            issues.append({'line': frame['line'], 'kind': 'invalid_dlc', 'detail': str(exc)})
            continue
        timestamp = frame['timestamp_s']
        if ident in previous:
            elapsed = timestamp-previous[ident]
            if elapsed == 0:
                issues.append({'line': frame['line'], 'kind': 'duplicate_time', 'detail': f'Duplicate timestamp for 0x{ident:X}.'})
            elif elapsed > message['period_s']*gap_multiplier + 1e-9:
                gaps.append({'can_id': f'0x{ident:X}', 'start_s': previous[ident], 'end_s': timestamp, 'interval_s': round(elapsed, 9), 'expected_period_s': message['period_s'], 'estimated_missing_frames': max(0, int(math.floor(elapsed/message['period_s']+.5))-1)})
        previous[ident] = timestamp
        valid_counts[ident] += 1
        units = {signal['name']: signal.get('unit', '') for signal in message['signals']}
        decoded.append({'timestamp_s': timestamp, 'can_id': f'0x{ident:X}', 'message': message.get('name', ''), 'values': values, 'units': units})
    signals = defaultdict(list)
    for frame in decoded:
        for name, value in frame['values'].items():
            signals[name].append((frame['timestamp_s'], value))
    return {
        'schema_name': schema.get('name', ''), 'input': str(path),
        'statistics': {'parsed_frames': len(frames), 'decoded_frames': len(decoded), 'unknown_frames': unknown_count,
                       'malformed_frames': sum(issue['kind'] in ('malformed_row', 'invalid_dlc') for issue in issues),
                       'gap_events': len(gaps), 'estimated_missing_frames': sum(gap['estimated_missing_frames'] for gap in gaps),
                       'valid_frames_by_id': {f'0x{key:X}': value for key,value in sorted(valid_counts.items())}},
        'timing_policy': 'Stable-sort valid rows by time; compare valid decoded frames independently per CAN identifier. Missing count is a periodic-traffic estimate, not proof of bus loss.',
        'gap_multiplier': gap_multiplier, 'decoded': decoded, 'signals': dict(signals), 'gaps': gaps, 'issues': issues
    }


def demo_rows():
    rows = []
    for tick in range(61):
        timestamp = tick/10
        if tick not in range(20, 25):
            voltage = round((26.2-.035*timestamp)*100)
            current = round((-5.0-1.5*math.sin(timestamp))*10)
            if timestamp >= 4.5:
                current = 30
            payload = voltage.to_bytes(2, 'little') + current.to_bytes(2, 'little', signed=True) + bytes([round(154-timestamp), 0, 25+tick//20, 0])
            rows.append({'timestamp_s': f'{timestamp:.3f}', 'can_id': '0x100', 'data_hex': payload.hex(' ').upper()})
        if tick % 2 == 0 and tick != 30:
            payload = b''.join(round((3.28-.004*timestamp+i*.006)*1000).to_bytes(2, 'little') for i in range(4))
            rows.append({'timestamp_s': f'{timestamp:.3f}', 'can_id': '0x200', 'data_hex': payload.hex(' ').upper()})
    rows += [
        {'timestamp_s': '2.250', 'can_id': '0x100', 'data_hex': '01 02'},
        {'timestamp_s': '3.150', 'can_id': '0x777', 'data_hex': '00 00'},
        {'timestamp_s': 'nan', 'can_id': '0x100', 'data_hex': '00 00 00 00 00 00 00 00'},
        {'timestamp_s': '3.350', 'can_id': '0x100', 'data_hex': 'ZZ'}]
    return rows


def write_demo(directory):
    directory = Path(directory); directory.mkdir(parents=True, exist_ok=True)
    path = directory/'demo_can.csv'
    with path.open('w', encoding='utf-8', newline='') as handle:
        writer = csv.DictWriter(handle, fieldnames=['timestamp_s', 'can_id', 'data_hex'])
        writer.writeheader(); writer.writerows(demo_rows())
    (directory/'demo_schema.json').write_text(json.dumps(default_schema(), ensure_ascii=False, indent=2), encoding='utf-8')
    return path


def write_outputs(result, output, synthetic):
    output = Path(output); output.mkdir(parents=True, exist_ok=True)
    result['data_origin'] = 'Synthetic demonstration data with intentional faults' if synthetic else 'User-supplied CSV; source not independently verified'
    (output/'results.json').write_text(json.dumps(result, ensure_ascii=False, indent=2, allow_nan=False), encoding='utf-8')
    with (output/'decoded.csv').open('w', encoding='utf-8-sig', newline='') as handle:
        writer = csv.writer(handle); writer.writerow(['timestamp_s','can_id','signal','value','unit'])
        for frame in result['decoded']:
            for name,value in frame['values'].items():
                writer.writerow([frame['timestamp_s'], frame['can_id'], name, f'{value:.9g}', frame['units'][name]])
    stats=result['statistics']
    body='<p class="note">'+esc(result['data_origin'])+' · 직접 정의한 예제 메시지 규격이며 상용 BMS 프로토콜이 아닙니다.</p>'
    body+=cards([('디코딩 완료', stats['decoded_frames'], '유효한 알려진 메시지'), ('형식 / DLC 오류', stats['malformed_frames'], '이상 행은 계산에서 제외'), ('통신 공백', stats['gap_events'], 'ID별 기대 주기와 비교'), ('누락 추정', stats['estimated_missing_frames'], '주기적 전송 가정')])
    body+='<section><h2>신호 복원</h2><p class="small">바이트 순서·부호·배율을 적용한 값입니다. 선은 수신 표본을 연결하며 공백 구간의 실측을 의미하지 않습니다.</p>'
    preferred=['pack_voltage_v','pack_current_a','soc_pct']
    names=[name for name in preferred if name in result['signals']]
    names += [name for name in result['signals'] if name not in preferred][:max(0,3-len(names))]
    for name in names:
        unit=next((frame['units'][name] for frame in result['decoded'] if name in frame['units']), '')
        body+=f'<h3>{esc(name)}</h3>'+line_chart([(name,result['signals'][name], '#167caa')], unit)
    body+='</section><section><h2>ID별 수신 요약</h2>'+table(['CAN ID','유효 프레임'], stats['valid_frames_by_id'].items())+'</section>'
    body+='<section><h2>통신 공백 상세</h2><p>같은 ID의 유효한 프레임 간격이 기대 주기의 '+esc(result['gap_multiplier'])+'배를 초과하면 표시합니다. 로그 구간 앞뒤의 미수신이나 실제 버스 손실 원인은 판정하지 않습니다.</p>'
    body+=table(['CAN ID','시작 (s)','종료 (s)','실제 간격 (s)','기대 주기 (s)','누락 추정'], [(g['can_id'],g['start_s'],g['end_s'],g['interval_s'],g['expected_period_s'],g['estimated_missing_frames']) for g in result['gaps']])+'</section>'
    body+='<section><h2>입력 검사 기록</h2>'+table(['CSV 행','유형','내용'], [(i['line'],i['kind'],i['detail']) for i in result['issues']])+'</section>'
    body+='<section><h2>재현 가능한 출력</h2><p><a href="decoded.csv">decoded.csv</a> · <a href="results.json">results.json</a></p><p class="small">클래식 CAN, 바이트 정렬 신호를 지원합니다. DBC bit numbering, CAN FD, multiplexing은 포함되지 않습니다.</p></section>'
    (output/'report.html').write_text(document('배터리 CAN 로그 분석', '신호 복원 · ID별 주기 분석 · 잘못된 입력의 명시적 처리', body), encoding='utf-8')


def main(argv=None):
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--demo',action='store_true',help='Generate and analyze deterministic synthetic data (default without --input).')
    parser.add_argument('--input',type=Path,help='Input CSV: timestamp_s,can_id,data_hex')
    parser.add_argument('--schema',type=Path,help='JSON message schema; defaults to the included demonstration protocol')
    parser.add_argument('--output',type=Path,default=Path('output'))
    parser.add_argument('--gap-multiplier',type=float,default=1.5)
    args=parser.parse_args(argv)
    if args.demo and args.input:
        parser.error('--demo and --input are mutually exclusive')
    try:
        args.output.mkdir(parents=True, exist_ok=True)
        synthetic=args.input is None
        source=write_demo(args.output/'demo_input') if synthetic else args.input
        schema=json.loads(args.schema.read_text(encoding='utf-8-sig')) if args.schema else default_schema()
        result=analyze(source,schema,args.gap_multiplier)
        write_outputs(result,args.output,synthetic)
    except (OSError,ValueError,TypeError,KeyError) as exc:
        parser.exit(2,f'Error: {exc}\n')
    print(f'Report: {(args.output/"report.html").resolve()}')
    print(json.dumps(result['statistics'],ensure_ascii=False))
    return 0


if __name__=='__main__':
    raise SystemExit(main())
