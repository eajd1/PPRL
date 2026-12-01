"""Compare historical v3 to v6 and current v7 in separate EMPTY pprl_eval* databases.

Historical layouts are frozen and staged as already accepted payloads. V7 uses
the current strict CSV API and the same matching worker.
"""
import argparse
import csv
import hashlib
import hmac
import io
import itertools
import json
import os
from pathlib import Path
import random
import shutil
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0,str(ROOT / "backend"))
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, select, func
from sqlalchemy.engine import make_url
from alembic import command
from alembic.config import Config
from src.broker.api import create_app
from src.broker.config import Settings, credential_hash
from src.broker.models import Submission
from src.broker.worker import process_next
from src.hospital import pipeline, combining, token_generator
import historical_combinations
from evaluate_demo import verified_truth
from legacy_v3 import COMBINATIONS as OLD_COMBINATIONS
from pair_results import pair_rows, write_pair_results

KEY=b"evaluation-only-key-not-for-real-data" * 2


def encode_rows(cleaned, scheme):
    result=[]
    for source in cleaned:
        if scheme in {"v4", "v5", "v6", "v7"}:
            definitions = combining if scheme == "v7" else historical_combinations
            combinations=definitions.build_combination_strings(source)
            if scheme=="v4":
                combinations=dict(list(combinations.items())[:14])
            elif scheme=="v5":
                combinations=dict(list(combinations.items())[:18])
        elif scheme=="v3":
            values={k:(v or "").strip() for k,v in source.items()}
            values.update(first_initial=values.get("first_name","")[:1],
                          last_initial=values.get("last_name","")[:1],
                          middle_initial=values.get("middle_name","")[:1],
                          dob_dmy=combining._format_date(values.get("date_of_birth",""),"%d/%m/%Y"),
                          dob_mdy=combining._format_date(values.get("date_of_birth",""),"%m/%d/%Y"))
            if values.get("sex")=="U": values["sex"]=""
            combinations={name:"|".join(values.get(k,"") for k in fields) if all(values.get(k,"") for k in fields) else ""
                          for name,fields in OLD_COMBINATIONS}
        else:
            raise ValueError("Unsupported evaluation scheme")
        tokens={f"token{i}":hmac.new(KEY,"\x1f".join((scheme,name,value)).encode(),hashlib.sha256).hexdigest() if value else ""
                for i,(name,value) in enumerate(combinations.items(),1)}
        result.append(dict(site_id=source["hospital_id"],local_patient_id=source["local_patient_id"],
                           token_version=scheme,key_id="evaluation-only",method="hmac_sha256",**tokens))
    return result


def synthetic(seed):
    rng=random.Random(seed)
    data={str(s):[] for s in (1,2,3)}; truth={}
    for person in range(40):
        base=dict(first_name=f"name{chr(97+person//26)}{chr(97+person%26)}",last_name=f"family{chr(97+person//2)}",middle_name=f"middle{chr(97+person//26)}{chr(97+person%26)}",
                  date_of_birth=f"1980-01-{person//2%28+1:02d}",phone=f"+614{person//2:08d}",
                  email=f"person{person}@example.test",postcode="2000",sex="F",
                  fake_medicare_id=f"{1000000000+person//2}",private_healthcare=f"{2000000000+person//2}")
        for site in data:
            row=base.copy()
            if site!="1":
                for field in ("middle_name","phone","email","postcode"):
                    if rng.random()<0.25: row[field]=""
                if rng.random()<0.15:row["first_name"]+="typo"
                if rng.random()<0.12:row["date_of_birth"]=""
            row.update(hospital_id=site,local_patient_id=f"seed{seed}-site{site}-local{rng.randrange(1000000)}-{person}")
            data[site].append(row);truth[(site,row["local_patient_id"])]=str(person)
    return data,truth


def metrics(predictions,truth,reviews):
    tp=fp=fn=0
    for a,b in itertools.combinations(truth,2):
        if a[0]==b[0]:continue
        actual=truth[a]==truth[b]
        predicted=predictions[a] is not None and predictions[a]==predictions[b]
        tp+=actual and predicted; fp+=(not actual) and predicted; fn+=actual and not predicted
    return dict(records=len(truth),true_positives=tp,false_positives=fp,false_negatives=fn,
                precision=tp/(tp+fp) if tp+fp else None,recall=tp/(tp+fn) if tp+fn else None,
                f1=2*tp/(2*tp+fp+fn) if 2*tp+fp+fn else None,review_rate=reviews/len(truth))


def evaluate(url,scheme,cohorts,pair_output=None):
    parsed=make_url(url)
    if parsed.drivername!="postgresql+psycopg" or not parsed.database.startswith("pprl_eval"):
        raise ValueError("Evaluation requires dedicated PostgreSQL pprl_eval* databases")
    os.environ["BROKER_DATABASE_URL"]=url
    command.upgrade(Config(str(ROOT/"backend/alembic.ini")),"head")
    settings=Settings(database_url=url,admin_hash=credential_hash("evaluation-admin"),
                      hospitals={s:credential_hash("evaluation-"+s) for s in ("1","2","3")},key_ids=tuple("evaluation-"+name for name in cohorts))
    reports={}
    with TestClient(create_app(settings,start_worker=False)) as client:
        with client.app.state.sessions() as db:
            if db.scalar(select(func.count()).select_from(Submission)):
                raise ValueError("Evaluation database is not empty; refusing to reuse or clear it")
        for name,(data,truth) in cohorts.items():
            predictions={};reviews=0;statuses={}
            for site,cleaned in data.items():
                rows=encode_rows(cleaned,scheme)
                # Isolate cohorts so repeated synthetic identifiers cannot cross-link across seeds.
                for row in rows: row["key_id"]="evaluation-"+name
                if scheme in {"v3", "v4", "v5", "v6"}:
                    with client.app.state.sessions.begin() as db:
                        sub=Submission(site_id=site,idempotency_key=name,digest=hashlib.sha256(json.dumps(rows).encode()).hexdigest(),
                                       payload=rows,row_count=len(rows));db.add(sub);db.flush();sid=str(sub.id)
                else:
                    output=io.StringIO(newline="");writer=csv.DictWriter(output,fieldnames=list(rows[0]));writer.writeheader();writer.writerows(rows)
                    response=client.post("/api/v1/submissions",headers={"Authorization":"Bearer evaluation-"+site,"Idempotency-Key":name},
                                         files={"file":("tokens.csv",output.getvalue().encode(),"text/csv")})
                    response.raise_for_status();sid=response.json()["id"]
                assert process_next(client.app.state.sessions)
                offset=0
                while True:
                    response=client.get(f"/api/v1/submissions/{sid}/results?offset={offset}&limit=100",headers={"Authorization":"Bearer evaluation-"+site})
                    response.raise_for_status();body=response.json()
                    if body["status"]!="processed":raise RuntimeError("Evaluation submission did not process")
                    for item in body["items"]:
                        predictions[(site,item["local_patient_id"])]=item["global_patient_id"]
                        statuses[(site,item["local_patient_id"])]=item["status"]
                        reviews+=item["status"]=="pending_review"
                    offset+=len(body["items"])
                    if offset>=body["total"]:break
            assert set(predictions)==set(truth)
            reports[name]=metrics(predictions,truth,reviews)
            if pair_output is not None:
                reports[name]["pair_rows"]=write_pair_results(pair_output, pair_rows(
                    predictions,truth,scheme=scheme,cohort=name,statuses=statuses),include_header=False)
    return reports


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--v3-url",required=True);parser.add_argument("--v4-url",required=True);parser.add_argument("--output",type=Path,required=True)
    parser.add_argument("--v5-url",help="Optional separate empty pprl_eval database for v5")
    parser.add_argument("--v6-url",help="Optional separate empty database for the historical 20-token scheme")
    parser.add_argument("--v7-url",help="Optional separate empty database for current 11-token scoring")
    args=parser.parse_args()
    schemes=[("v3",args.v3_url),("v4",args.v4_url)]
    if args.v5_url: schemes.append(("v5",args.v5_url))
    if args.v6_url: schemes.append(("v6",args.v6_url))
    if args.v7_url: schemes.append(("v7",args.v7_url))
    if len({url for _,url in schemes}) != len(schemes):
        raise ValueError("Use separate databases for each scheme")
    files,truth=verified_truth(ROOT/"backend/dataset")
    cohorts={}
    with tempfile.TemporaryDirectory() as tmp:
        data={}
        for path in files:
            report=pipeline.prepare_file(path,Path(tmp),overwrite=True)
            clean=Path(tmp)/"linkage_patients"/f"{path.stem}_linkage_patients.csv"
            with clean.open(newline="",encoding="utf-8-sig") as source:data[str(report["hospital_id"])]=list(csv.DictReader(source))
        # This comparison deliberately leaves unresolved ties blank; no operator
        # choices are simulated. All schemes use the same consolidated rows.
        cohorts["verified_repository_dataset"]=(data,truth)
    for seed in (1729,2718,31415):cohorts[f"held_out_seed_{seed}_shared_family_ids"]=synthetic(seed)
    pair_path=args.output.with_name(args.output.stem+"_pairs.csv")
    # Buffer on disk until both evaluations succeed, rather than publishing partial results.
    with tempfile.TemporaryFile(mode="w+",newline="",encoding="utf-8") as pairs:
        write_pair_results(pairs,())
        results={scheme:evaluate(url,scheme,cohorts,pairs) for scheme,url in schemes}
        args.output.parent.mkdir(parents=True,exist_ok=True)
        pairs.seek(0)
        with pair_path.open("w",newline="",encoding="utf-8") as destination:
            shutil.copyfileobj(pairs,destination)
    report=dict(pair_results_csv=str(pair_path),thresholds={"match":12,"review":6},results=results,
                note="Unresolved consolidation ties left blank in the same inputs for every scheme. Provisional fixed weights; no tuning on these seeds. Shared family IDs, DOB and phone are deliberate stress cases. No clinical accuracy claim.",
                dataset_sha256={p.name:hashlib.sha256(p.read_bytes()).hexdigest() for p in [*files,ROOT/"backend/dataset/ground_truth.csv"]})
    args.output.parent.mkdir(parents=True,exist_ok=True);args.output.write_text(json.dumps(report,indent=2),encoding="utf-8")
    print(json.dumps(report,indent=2))

if __name__=="__main__":main()
