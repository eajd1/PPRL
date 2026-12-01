"""18-token export, delivery, grouping and historical-version regression checks."""
import csv
import hashlib
import hmac
import io
import json
import sys
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest
from fastapi import HTTPException

from src.hospital import token_generator, broker_client
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import historical_combinations as combining
from src.broker.config import Settings
from src.broker.record_transport import TokenRecord, accept_record
from src.broker.scoring import WeightedScorer
from src.broker.validation import COLUMNS, ValidationError, validate_csv

FIELDS = dict(first_name='alice',last_name='smith',date_of_birth='1990-02-03',
              phone='+61412345678',email='alice@example.test',postcode='2000',
              fake_medicare_id='1234567890',private_healthcare='0987654321')


def version(positions=(), scheme='v5', count=None):
    count = count if count is not None else {'v3':25,'v4':14,'v5':18,'v6':20,'v7':11}[scheme]
    return SimpleNamespace(token_version=scheme,key_id='test-key',method='hmac_sha256',
        tokens=[hashlib.sha256(str(i).encode()).hexdigest() if i in positions else '' for i in range(1,count+1)])


def encoded_row():
    v = version(range(1,12),'v7')
    return dict(site_id='1',local_patient_id='000123',token_version='v7',key_id='test-key',
                method='hmac_sha256',**{f'token{i}':token for i,token in enumerate(v.tokens,1)})


def csv_bytes(rows):
    out=io.StringIO(newline='')
    writer=csv.DictWriter(out,fieldnames=list(rows[0]));writer.writeheader();writer.writerows(rows)
    return out.getvalue().encode()


def test_fallback_order_and_preserved_tokens_8_9():
    result=combining.build_combination_strings(FIELDS)
    assert list(result)[14:18] == ['medicare_phone','private_phone','medicare_email','private_email']
    assert list(result.values())[14:18] == ['1234567890|+61412345678','0987654321|+61412345678',
                                        '1234567890|alice@example.test','0987654321|alice@example.test']
    assert list(result.values())[7:9] == ['smith|1990-02-03|2000','alice|1990-02-03|2000']
    assert len(result) == 20


@pytest.mark.parametrize('missing,blank,present',[
    ('phone',[14,15],[16,17]), ('email',[16,17],[14,15]),
    ('fake_medicare_id',[14,16],[15,17]), ('private_healthcare',[15,17],[14,16])])
def test_each_fallback_requires_all_its_fields(missing,blank,present):
    values=list(combining.build_combination_strings({**FIELDS,missing:''}).values())
    assert all(values[i]=='' for i in blank)
    assert all(values[i] for i in present)


def test_fallbacks_survive_missing_names_and_dob():
    values=combining.build_combination_strings({**FIELDS,'first_name':'','last_name':'','date_of_birth':''})
    assert all(values[name] for name in ['medicare_phone','private_phone','medicare_email','private_email'])
    assert not values['medicare_dob'] and not values['first_last_dob']


@pytest.mark.parametrize('positions,total,groups,classification',[
    ([15],6,[6,0,0,0,0],'review'),([16],6,[6,0,0,0,0],'review'),
    ([17],6,[6,0,0,0,0],'review'),([18],6,[6,0,0,0,0],'review'),
    ([15,16,17,18],6,[6,0,0,0,0],'review'),
    ([1,15,16,17,18],8,[8,0,0,0,0],'review'),
    ([15,10],11,[6,0,5,0,0],'review'),
    ([15,5,14],12,[6,5,0,0,1],'match'),
    (list(range(1,19)),24,[8,5,5,5,1],'match')])
def test_fallback_scores_and_original_group_caps(positions,total,groups,classification):
    result=WeightedScorer().score(version(range(1,19)),version(positions))
    assert result['scoring_version']=='grouped-24-v5-1'
    assert result['score']==total and result['group_scores']==groups
    assert result['classification']==classification


def test_historical_schemes_keep_their_scorers_and_cannot_cross_match():
    scorer=WeightedScorer()
    assert scorer.score(version([1,5],'v4'),version([1,5],'v4'))['scoring_version']=='grouped-24-v4-1'
    assert scorer.score(version([1,5],'v4'),version([1,5],'v4'))['score']==13
    assert scorer.score(version([15],'v3'),version([15],'v3'))['score']==2
    assert scorer.score(version([15],'v3'),version([15],'v3'))['scoring_version']=='grouped-24-v2'
    assert scorer.score(version([1],'v3',20),version([1],'v3'))['compatible']
    assert not scorer.score(version([1,5]),version([1,5],'v4'))['compatible']
    assert not scorer.score(version([1,5],count=14),version([1,5],count=14))['compatible']


def test_current_headers_and_metadata_are_strict():
    settings=Settings(key_ids=('test-key',))
    record=encoded_row()
    assert len(COLUMNS)==16 and validate_csv(csv_bytes([record]),'1',settings)[0][0]==record
    invalids=[{k:v for k,v in record.items() if k not in {f'token{i}' for i in range(9,12)}},
              {**record,'token_version':'v4'},{**record,'token21':''},{**record,'token8':'bad'}]
    for invalid in invalids:
        with pytest.raises(ValidationError):validate_csv(csv_bytes([invalid]),'1',settings)


def test_export_uses_v5_domain_separation(monkeypatch):
    monkeypatch.setattr(token_generator,"TOKEN_SCHEME_VERSION","v5")
    key=b'x'*32
    token=token_generator.make_token('medicare_phone','1234567890|+61412345678','hmac_sha256',key)
    expected=hmac.new(key,b'v5\x1fmedicare_phone\x1f1234567890|+61412345678',hashlib.sha256).hexdigest()
    assert token==expected
    assert token!=hmac.new(key,b'v4\x1fmedicare_phone\x1f1234567890|+61412345678',hashlib.sha256).hexdigest()


@pytest.mark.parametrize('count,position,scheme',[(18,1,'v7'),(11,12,'v7'),(11,1,'v5')])
def test_json_transport_rejects_wrong_layout_before_database_access(count,position,scheme):
    with pytest.raises(HTTPException) as error:
        accept_record(None,Settings(key_ids=('test-key',)),'1',
            TokenRecord(hospitalID='hospital1',patientID='000123',token=''),
            'test-transfer','a'*64,0,position,count,'hospital1.csv',scheme,'test-key','hmac_sha256')
    assert error.value.status_code==422


def test_two_patients_send_all_11_positions_with_correct_wraparound(tmp_path,monkeypatch):
    monkeypatch.setenv('PPRL_BROKER_URL','https://broker.test')
    monkeypatch.setenv('PPRL_BROKER_CREDENTIALS',json.dumps({'1':'test-service'}))
    monkeypatch.setattr(broker_client,'tls_context',lambda site:True)
    rows=[encoded_row(),{**encoded_row(),'local_patient_id':'000124'}]
    path=tmp_path/'tokens.csv';path.write_bytes(csv_bytes(rows));seen=[]
    original=httpx.Client
    def handle(request):
        index=int(request.headers['X-Record-Index']);position=index%11+1
        assert request.headers['X-Token-Index']==str(position)
        assert request.headers['X-Token-Version']=='v7' and request.headers['X-Token-Count']=='22'
        assert json.loads(request.content)==dict(hospitalID='hospital1',patientID=rows[index//11]['local_patient_id'],token=rows[index//11][f'token{position}'])
        seen.append(index)
        return httpx.Response(202,json=dict(id='saved-transfer',site_id='1',expected_count=22,
            received_count=index+1,received_at='2026-11-18T00:00:00Z',status='queued' if index==21 else 'receiving'))
    monkeypatch.setattr(broker_client.httpx,'Client',lambda **kw:original(transport=httpx.MockTransport(handle),**kw))
    assert broker_client.send(path,tmp_path/'delivery.json','1')['status']=='accepted'
    assert seen==list(range(22))


def test_comparison_script_preserves_v4_and_adds_v5():
    sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'scripts'))
    from evaluate_token_schemes import encode_rows
    row={**FIELDS,'hospital_id':'1','local_patient_id':'001'}
    old,new=encode_rows([row],'v4')[0],encode_rows([row],'v5')[0]
    assert len(old)==19 and len(new)==23
    assert old['token_version']=='v4' and new['token_version']=='v5'
    assert old['token1']!=new['token1']
    assert all(new[f'token{i}'] for i in range(15,19))


@pytest.mark.parametrize('scheme,positions,expected',[
    ('v5',[15],6),('v4',[1],8),('v3',[15],2),('v5',None,0)])
def test_group_assessment_records_the_correct_scheme(monkeypatch,scheme,positions,expected):
    import uuid
    from src.broker import matching
    from src.broker.scoring import scheme_definition
    current=version(range(1,19) if scheme=='v5' else range(1,15) if scheme=='v4' else range(1,26),scheme)
    current.id=uuid.uuid4()
    peer_version=version(positions,scheme) if positions is not None else None
    peer=SimpleNamespace(id=uuid.uuid4(),site_id='2',matching_version_id=uuid.uuid4() if peer_version else None)
    record=SimpleNamespace(id=uuid.uuid4(),site_id='1')
    saved=[]
    class Session:
        def get(self,model,identity):return peer_version
        def add(self,assessment):saved.append(assessment)
    patient_id=uuid.uuid4()
    monkeypatch.setattr(matching,'members',lambda db,identity:[peer])
    groups=matching.assess(Session(),record,current,{patient_id},WeightedScorer())
    assert saved[0].score==expected
    assert saved[0].scoring_version==scheme_definition(scheme)[2]
    assert saved[0].candidate_record_id==peer.id
    assert groups[patient_id]['relevant']==(expected>=6)
