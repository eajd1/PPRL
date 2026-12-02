"""Real ORM matching logic with a test-only SQLite store; PostgreSQL still required for deployment tests."""
from datetime import datetime,timedelta
import hashlib
from pathlib import Path
import sys
import pytest
from sqlalchemy import select
from src.broker.models import Submission,Assessment,AuditEvent,HospitalRecord,RecordVersion
from src.broker.matching import process_submission
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'scripts'))
from evaluate_v6_local import local_sessions,repository_records,evaluate_records


def row(site,pid,positions,scheme='v6'):
    count={'v5':18,'v6':20}[scheme]
    return dict(site_id=site,local_patient_id=pid,token_version=scheme,key_id='test-key',method='hmac_sha256',
        **{f'token{i}':hashlib.sha256(str(i).encode()).hexdigest() if i in positions else '' for i in range(1,count+1)})


@pytest.fixture
def store():
    engine,sessions=local_sessions()
    yield sessions
    engine.dispose()


def submit(store,site,rows,index):
    with store.begin() as db:
        submission=Submission(site_id=site,idempotency_key=str(index),digest='a'*64,payload=rows,
            received_at=datetime(2026,1,1)+timedelta(seconds=index))
        db.add(submission);db.flush();process_submission(db,submission)
        return submission.results


@pytest.mark.parametrize('positions,score,rule',[
    ([1,2],8,'A_dual_ids_dob'),([15,16],6,'B_dual_ids_phone'),
    ([17,18],6,'C_dual_ids_email'),([10,19],5,'D_initial_dob_postcode_phone'),
    ([20],0,'E_first_phone_email')])
def test_each_fallback_links_and_records_its_real_base_score(store,positions,score,rule):
    a=submit(store,'1',[row('1','a',positions)],1)[0]
    b=submit(store,'2',[row('2','b',positions)],2)[0]
    assert a['global_patient_id']==b['global_patient_id'] and b['status']=='linked'
    with store() as db:
        assessment=db.scalar(select(Assessment))
        assert assessment.score==score and assessment.evidence['decision_basis']=='fallback_rule'
        assert assessment.evidence['fallback_rules']==[rule]
        audit=list(db.scalars(select(AuditEvent)))[-1]
        assert audit.details['fallback_rules_applied']==[rule]


def test_ambiguous_candidates_remain_pending_despite_fallback(store):
    submit(store,'1',[row('1','a',[20]),row('1','b',[20])],1)
    candidate=submit(store,'2',[row('2','c',[20])],2)[0]
    assert candidate['status']=='pending_review' and candidate['global_patient_id'] is None


def test_second_local_id_from_same_hospital_still_needs_review(store):
    submit(store,'1',[row('1','a',[20])],1)
    submit(store,'2',[row('2','b',[20])],2)
    candidate=submit(store,'2',[row('2','different-local-id',[20])],3)[0]
    assert candidate['status']=='pending_review' and candidate['global_patient_id'] is None


def test_group_disagreement_is_not_bypassed_by_one_matching_member(store):
    submit(store,'1',[row('1','a',[19,20])],1)
    submit(store,'2',[row('2','b',[20])],2)
    candidate=submit(store,'3',[row('3','c',[19])],3)[0]
    assert candidate['status']=='pending_review' and candidate['global_patient_id'] is None


def test_existing_v5_group_is_not_silently_migrated(store):
    a=submit(store,'1',[row('1','a',[1,5],'v5')],1)[0]
    submit(store,'2',[row('2','b',[1,5],'v5')],2)
    update=submit(store,'1',[row('1','a',[20])],3)[0]
    assert update['status']=='pending_review' and update['global_patient_id']==a['global_patient_id']
    with store() as db:
        record=db.scalar(select(HospitalRecord).where(HospitalRecord.site_id=='1'))
        assert db.get(RecordVersion,record.matching_version_id).token_version=='v5'
        assert db.get(RecordVersion,record.latest_version_id).token_version=='v6'


def test_supplied_data_v6_final_memberships_recover_seven_pairs(tmp_path):
    data,truth=repository_records(tmp_path, Path(__file__).parent / "fixtures/original_182")
    result=evaluate_records(data,truth,'v6')
    assert result['records']==182
    assert result['true_positives']==102 and result['false_negatives']==0 and result['false_positives']==0


def test_documented_shared_identifier_counterexample():
    from evaluate_v6_local import shared_identifiers_counterexample
    data,truth=shared_identifiers_counterexample()
    baseline=evaluate_records(data,truth,'v5')
    experiment=evaluate_records(data,truth,'v6')
    # A known experimental limitation: distinct people may share these fields,
    # and a unique candidate is not sufficient protection in this scenario.
    assert baseline['false_positives']==0
    assert experiment['false_positives']==1
