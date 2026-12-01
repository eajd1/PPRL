"""Check final memberships and review decisions with the actual matching functions."""
import hashlib
from datetime import datetime, timedelta
from pathlib import Path
import sys
import pytest
from sqlalchemy import select
from src.broker.models import Assessment, HospitalRecord, RecordVersion, ReviewCase, Submission
from src.broker.matching import process_submission
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'scripts'))
from evaluate_v6_local import local_sessions


def row(site,pid,positions,scheme='v7'):
    count=11 if scheme=='v7' else 20
    return dict(site_id=site,local_patient_id=pid,token_version=scheme,key_id='test-key',method='hmac_sha256',
                **{f'token{i}':hashlib.sha256(str(i).encode()).hexdigest() if i in positions else '' for i in range(1,count+1)})


@pytest.fixture
def store():
    engine,sessions=local_sessions()
    yield sessions
    engine.dispose()


def submit(store,site,rows,index):
    with store.begin() as db:
        s=Submission(site_id=site,idempotency_key=str(index),digest='a'*64,payload=rows,
                     received_at=datetime(2026,1,1)+timedelta(seconds=index))
        db.add(s);db.flush();process_submission(db,s)
        return s.results


def reason(store):
    with store() as db:return db.scalar(select(ReviewCase.reason).order_by(ReviewCase.created_at.desc()))


def test_id_and_phone_link_with_no_group_b(store):
    a=submit(store,'1',[row('1','a',[2,7])],1)[0]
    b=submit(store,'2',[row('2','b',[2,7])],2)[0]
    assert a['global_patient_id']==b['global_patient_id'] and b['status']=='linked'
    with store() as db:
        e=db.scalar(select(Assessment))
        assert e.score==12 and e.evidence['group_scores']==[7,0,5,0]
        assert e.evidence['decision_basis']=='weighted_score' and not e.evidence.get('fallback_rules')


def test_group_a_agreement_is_review_not_a_fallback(store):
    submit(store,'1',[row('1','a',[1,2,3,4])],1)
    b=submit(store,'2',[row('2','b',[1,2,3,4])],2)[0]
    assert b['status']=='pending_review' and b['global_patient_id'] is None
    assert reason(store)=='review_range_evidence'


def test_multiple_candidates_are_not_resolved_by_picking_one(store):
    submit(store,'1',[row('1','a',[2,7]),row('1','b',[2,7])],1)
    c=submit(store,'2',[row('2','c',[2,7])],2)[0]
    assert c['status']=='pending_review' and reason(store)=='multiple_candidate_patients'


def test_every_group_member_must_qualify(store):
    submit(store,'1',[row('1','a',[1,7,8])],1)
    submit(store,'2',[row('2','b',[1,7])],2)
    c=submit(store,'3',[row('3','c',[1,8])],3)[0]
    assert c['status']=='pending_review' and reason(store)=='group_disagreement'


def test_second_local_id_from_same_hospital_requires_review(store):
    submit(store,'1',[row('1','a',[2,7])],1)
    submit(store,'2',[row('2','b',[2,7])],2)
    c=submit(store,'2',[row('2','another-id',[2,7])],3)[0]
    assert c['status']=='pending_review' and reason(store)=='second_local_id_from_same_hospital'


def test_v6_membership_is_not_reinterpreted_as_v7(store):
    a=submit(store,'1',[row('1','a',[1,5],'v6')],1)[0]
    submit(store,'2',[row('2','b',[1,5],'v6')],2)
    update=submit(store,'1',[row('1','a',[2,7])],3)[0]
    assert update['global_patient_id']==a['global_patient_id'] and update['status']=='pending_review'
    with store() as db:
        r=db.scalar(select(HospitalRecord).where(HospitalRecord.site_id=='1'))
        assert db.get(RecordVersion,r.matching_version_id).token_version=='v6'
        assert db.get(RecordVersion,r.latest_version_id).token_version=='v7'
