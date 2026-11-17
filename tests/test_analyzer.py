import copy
import csv
import tempfile
import unittest
from pathlib import Path
import sys

sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
import app


class CANTests(unittest.TestCase):
    def write_csv(self, root, rows):
        path=Path(root)/'input.csv'
        with path.open('w',newline='',encoding='utf-8') as handle:
            writer=csv.writer(handle);writer.writerow(['timestamp_s','can_id','data_hex']);writer.writerows(rows)
        return path

    def test_signed_current_and_scaling(self):
        payload=(2567).to_bytes(2,'little')+(-125).to_bytes(2,'little',signed=True)+bytes([150,0,26,0])
        values=app.decode_payload(payload,app.default_schema()['messages']['0x100'])
        self.assertAlmostEqual(values['pack_voltage_v'],25.67)
        self.assertEqual(values['pack_current_a'],-12.5)
        self.assertEqual(values['soc_pct'],75)

    def test_big_endian_negative_temperature(self):
        message={'dlc':2,'signals':[{'name':'temp','start_byte':0,'length':2,'endian':'big','signed':True,'scale':.1,'offset':2}]}
        self.assertEqual(app.decode_payload(bytes.fromhex('FF 9C'),message)['temp'],-8)

    def test_gaps_are_per_id_not_global(self):
        a='00 00 00 00 00 00 00 00'
        rows=[(0,'0x100',a),(0,'0x200',a),(.1,'0x100',a),(.2,'0x200',a),(.2,'0x100',a),(.4,'0x100',a),(.4,'0x200',a)]
        with tempfile.TemporaryDirectory() as tmp:
            result=app.analyze(self.write_csv(tmp,rows),app.default_schema())
        self.assertEqual(len(result['gaps']),1)
        self.assertEqual(result['gaps'][0]['can_id'],'0x100')
        self.assertEqual(result['gaps'][0]['estimated_missing_frames'],1)

    def test_dlc_error_cannot_reset_timing(self):
        a='00 00 00 00 00 00 00 00'
        with tempfile.TemporaryDirectory() as tmp:
            result=app.analyze(self.write_csv(tmp,[(0,'0x100',a),(.1,'0x100','00'),(.2,'0x100',a)]),app.default_schema())
        self.assertEqual(result['statistics']['malformed_frames'],1)
        self.assertEqual(result['statistics']['estimated_missing_frames'],1)

    def test_invalid_and_out_of_order_rows(self):
        a='00 00 00 00 00 00 00 00'
        with tempfile.TemporaryDirectory() as tmp:
            result=app.analyze(self.write_csv(tmp,[(.1,'0x100',a),(0,'0x100',a),('nan','0x100',a),(.2,'0x100','GG'),(.3,'0x777','00')]),app.default_schema())
        self.assertEqual(result['statistics']['malformed_frames'],2)
        self.assertEqual(result['statistics']['unknown_frames'],1)
        self.assertEqual(result['decoded'][0]['timestamp_s'],0)
        self.assertIn('out_of_order',[i['kind'] for i in result['issues']])

    def test_schema_rejects_overlapping_signals(self):
        schema=app.default_schema();schema['messages']['0x100']['signals'][1]['start_byte']=1
        with self.assertRaises(ValueError):app.validate_schema(schema)

    def test_demo_expected_faults(self):
        with tempfile.TemporaryDirectory() as tmp:
            result=app.analyze(app.write_demo(tmp),app.default_schema())
        self.assertEqual(result['statistics']['decoded_frames'],86)
        self.assertEqual(result['statistics']['malformed_frames'],3)
        self.assertEqual(result['statistics']['gap_events'],2)
        self.assertEqual(result['statistics']['estimated_missing_frames'],6)


if __name__=='__main__':unittest.main()
