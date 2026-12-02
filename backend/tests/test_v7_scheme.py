"""The requested 11-token layout and threshold-only decisions."""
import csv
import hashlib
import hmac
import io
from pathlib import Path
from types import SimpleNamespace
import pytest
from fastapi import HTTPException
from src.hospital import combining, token_generator
from src.broker.config import Settings
from src.broker.record_transport import TokenRecord, accept_record
from src.broker.scoring import WeightedScorer
from src.broker.validation import COLUMNS, ValidationError, validate_csv

FIELDS = dict(first_name='alice', last_name='smith', date_of_birth='1990-02-03',
              postcode='2000', phone='+61412345678', email='alice@example.test',
              fake_medicare_id='1234567890', private_healthcare='0987654321')
EXPECTED = ['1234567890|a|s', '1234567890', '0987654321|alice|smith', '0987654321',
            'a|s|1990-02-03', 'alice|smith|2000', '+61412345678', 'alice@example.test',
            '2000|1990-02-03|alice', '2000|1990-02-03|smith', 'alice|smith|1990-02-03']


def version(positions=()):
    return SimpleNamespace(token_version='v7', key_id='test-key', method='hmac_sha256',
        tokens=[hashlib.sha256(str(i).encode()).hexdigest() if i in positions else '' for i in range(1, 12)])


def test_order_and_all_components():
    assert list(combining.build_combination_strings(FIELDS).values()) == EXPECTED
    assert not any(combining.build_combination_strings({}).values())
    for missing in FIELDS:
        values=list(combining.build_combination_strings({**FIELDS, missing:''}).values())
        for index, (_, fields) in enumerate(combining.COMBINATIONS):
            depends = (missing in fields or (missing=='date_of_birth' and 'dob_iso' in fields)
                       or (missing=='first_name' and 'first_initial' in fields)
                       or (missing=='last_name' and 'last_initial' in fields))
            assert values[index] == ('' if depends else EXPECTED[index])


@pytest.mark.parametrize('positions,total,groups,classification', [
    ([],0,[0,0,0,0],'below_threshold'), ([7],5,[0,0,5,0],'below_threshold'),
    ([2],7,[7,0,0,0],'review'), ([1,2,3,4],8,[8,0,0,0],'review'),
    ([2,7],12,[7,0,5,0],'match'), ([4,8],12,[7,0,0,5],'match'),
    ([1,5],12,[8,4,0,0],'match'), ([2,5],11,[7,4,0,0],'review'),
    ([7,8],10,[0,0,5,5],'review'), ([11,7],10,[0,5,5,0],'review'),
    (list(range(1,12)),23,[8,5,5,5],'match')])
def test_requested_scores(positions,total,groups,classification):
    result=WeightedScorer().score(version(range(1,12)),version(positions))
    assert (result['score'],result['group_scores'],result['classification'])==(total,groups,classification)
    assert result['max_score']==23 and result['group_labels']==['A','B','C','D']
    assert not result.get('fallback_rules')


def test_no_token_subset_can_bypass_the_threshold():
    left=version(range(1,12))
    for mask in range(1<<11):
        result=WeightedScorer().score(left,version([i+1 for i in range(11) if mask&(1<<i)]))
        assert (result['classification']=='match') == (result['score']>=12)


def test_version_key_method_and_shape_must_agree():
    left=version(range(1,12))
    for field,value in [('token_version','v6'),('key_id','other'),('method','sha256')]:
        right=version(range(1,12));setattr(right,field,value)
        result=WeightedScorer().score(left,right)
        assert not result['compatible'] and result['score']==0 and result['classification']=='below_threshold'
    right=version(range(1,12));right.tokens.append('')
    assert not WeightedScorer().score(left,right)['compatible']


def test_complete_pipeline_export_and_broker_validation(tmp_path):
    from src.hospital.pipeline import process_file
    source=tmp_path/'hospital1.csv'
    data={**FIELDS,'local_patient_id':'000123','hospital_id':'1'}
    with source.open('w',newline='') as handle:
        writer=csv.DictWriter(handle,fieldnames=list(data));writer.writeheader();writer.writerow(data)
    result=process_file(source,tmp_path/'output',key=b'x'*32)
    payload=Path(result['token_file']).read_bytes()
    rows,duplicates=validate_csv(payload,'1',Settings(key_ids=(token_generator.TOKEN_KEY_ID,)))
    assert len(COLUMNS)==16 and len(rows[0])==16 and duplicates==0
    assert rows[0]['local_patient_id']=='000123' and rows[0]['token_version']=='v7'
    assert all(rows[0][f'token{i}'] for i in range(1,12))
    expected=hmac.new(b'x'*32,b'v7\x1fmedicare\x1f1234567890',hashlib.sha256).hexdigest()
    assert rows[0]['token2']==expected
    assert 'alice' not in payload.decode() and '+61412345678' not in payload.decode()
    for invalid in [{**rows[0],'token12':''},{**rows[0],'token_version':'v6'}]:
        output=io.StringIO();w=csv.DictWriter(output,fieldnames=list(invalid));w.writeheader();w.writerow(invalid)
        with pytest.raises(ValidationError):validate_csv(output.getvalue().encode(),'1',Settings(key_ids=(token_generator.TOKEN_KEY_ID,)))


def test_older_json_layout_is_rejected_before_database_access():
    with pytest.raises(HTTPException) as exc:
        accept_record(None,Settings(key_ids=('test-key',)),'1',
                      TokenRecord(hospitalID='hospital1',patientID='001',token=''),
                      'transfer','a'*64,0,1,20,'hospital1.csv','v6','test-key','hmac_sha256')
    assert exc.value.status_code==422
