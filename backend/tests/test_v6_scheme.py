"""Experimental fallbacks retain the original weighted score and historical rules."""
import hashlib
import hmac
from types import SimpleNamespace
import pytest
from src.hospital import token_generator
from pathlib import Path
import sys
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import historical_combinations as combining
from src.broker.scoring import WeightedScorer

FIELDS=dict(first_name='alice',last_name='smith',date_of_birth='1990-02-03',
    postcode='2000',phone='+61412345678',email='alice@example.test',
    fake_medicare_id='1234567890',private_healthcare='0987654321')

def version(positions=(),scheme='v6',count=None):
    count=count or {'v3':25,'v4':14,'v5':18,'v6':20}[scheme]
    return SimpleNamespace(token_version=scheme,key_id='test-key',method='hmac_sha256',
        tokens=[hashlib.sha256(str(i).encode()).hexdigest() if i in positions else '' for i in range(1,count+1)])


def test_new_combinations_and_original_positions():
    values=combining.build_combination_strings(FIELDS)
    assert len(values)==20
    assert list(values)[18:]==['first_initial_dob_postcode_phone','first_phone_email']
    assert list(values.values())[18:]==['a|1990-02-03|2000|+61412345678','alice|+61412345678|alice@example.test']
    assert combining.COMBINATIONS[7]==('last_dob_postcode',('last_name','dob_iso','postcode'))
    assert combining.COMBINATIONS[8]==('first_dob_postcode',('first_name','dob_iso','postcode'))


@pytest.mark.parametrize('missing,blank,nonblank',[
    ('first_name',[18,19],[]),('date_of_birth',[18],[19]),('postcode',[18],[19]),
    ('phone',[18,19],[]),('email',[19],[18])])
def test_new_patterns_require_every_component(missing,blank,nonblank):
    values=list(combining.build_combination_strings({**FIELDS,missing:''}).values())
    assert all(values[i]=='' for i in blank)
    assert all(values[i] for i in nonblank)


@pytest.mark.parametrize('positions,base,weighted,classification,rules,basis',[
    ([1,2],8,'review','match',['A_dual_ids_dob'],'fallback_rule'),
    ([15,16],6,'review','match',['B_dual_ids_phone'],'fallback_rule'),
    ([17,18],6,'review','match',['C_dual_ids_email'],'fallback_rule'),
    ([19],0,'below_threshold','match',['D_initial_dob_postcode_phone'],'fallback_rule'),
    ([10,19],5,'below_threshold','match',['D_initial_dob_postcode_phone'],'fallback_rule'),
    ([20],0,'below_threshold','match',['E_first_phone_email'],'fallback_rule'),
    ([1],8,'review','review',[],'insufficient_evidence'),
    ([15],6,'review','review',[],'insufficient_evidence'),
    ([],0,'below_threshold','below_threshold',[],'insufficient_evidence'),
    ([1,5],13,'match','match',[],'weighted_score')])
def test_fallback_decisions_do_not_inflate_weighted_score(positions,base,weighted,classification,rules,basis):
    result=WeightedScorer().score(version(range(1,21)),version(positions))
    assert result['score']==base and sum(result['group_scores'])==base
    assert result['weighted_classification']==weighted and result['classification']==classification
    assert result['fallback_rules']==rules and result['decision_basis']==basis
    assert result['scoring_version']=='grouped-24-v6-experimental-1'


def test_full_agreement_still_caps_at_24():
    result=WeightedScorer().score(version(range(1,21)),version(range(1,21)))
    assert result['score']==24 and result['group_scores']==[8,5,5,5,1]
    assert result['decision_basis']=='weighted_score' and len(result['fallback_rules'])==5


@pytest.mark.parametrize('scheme,positions', [('v4',[1,2]),('v5',[15,16]),('v3',[19])])
def test_historical_versions_do_not_acquire_v6_fallbacks(scheme,positions):
    result=WeightedScorer().score(version(positions,scheme),version(positions,scheme))
    assert result['fallback_rules']==[] and result['classification']=='review'


def test_fallbacks_require_compatible_version_key_method_and_shape():
    scorer=WeightedScorer()
    left=version([20])
    for peer in [version([20],count=18),version([1,2],'v5')]:
        result=scorer.score(left,peer)
        assert not result['compatible'] and not result['fallback_rules'] and result['classification']!='match'
    for name,value in [('key_id','other-key'),('method','sha256')]:
        peer=version([20]);setattr(peer,name,value)
        assert scorer.score(left,peer)['fallback_rules']==[]


def test_historical_v6_hmac_namespace(monkeypatch):
    monkeypatch.setattr(token_generator, "TOKEN_SCHEME_VERSION", "v6")
    key=b'x'*32
    expected=hmac.new(key,b'v6\x1ffirst_phone_email\x1falice|+61412345678|alice@example.test',hashlib.sha256).hexdigest()
    assert token_generator.make_token('first_phone_email','alice|+61412345678|alice@example.test','hmac_sha256',key)==expected
