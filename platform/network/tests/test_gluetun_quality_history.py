"""Consumer-probe backed VPN history and no-false-standby counterexamples."""
import json
from datetime import datetime,timedelta,timezone
import importlib.util
from pathlib import Path
import sys
import pytest

DIR=Path(__file__).resolve().parents[1]/"providers/gluetun"
sys.path.insert(0,str(DIR))
spec=importlib.util.spec_from_file_location("vpn_history",DIR/"quality_history.py")
history=importlib.util.module_from_spec(spec)
sys.modules[spec.name]=history
spec.loader.exec_module(history)

def t(h=0):return datetime(2026,11,13,15,0,tzinfo=timezone.utc)+timedelta(hours=h)

def seg(country="Japan",end_h=0):
    return history.Segment(t(end_h)-timedelta(hours=2),t(end_h),country,"192.0.2.1")

def observations(segment, values=None, delays=None):
    start = (segment.start + history.WARMUP).timestamp()
    end = (segment.end - timedelta(minutes=1)).timestamp()
    if values is None:
        values = [1.0]*int((end-start)/30)
    if delays is None:
        delays = [.12]*len(values)
    rows = []
    for metric, data in (("probe_success",values),("probe_duration_seconds",delays)):
        rows.append([{"metric":{"job":j,"__name__":metric,"instance":j},
                      "values":[[start+30*i,str(v)] for i,v in enumerate(data)]}
                     for j in history.JOBS])
    return history.paired_matrix(*rows, datetime.fromtimestamp(start,timezone.utc),
                                 datetime.fromtimestamp(end,timezone.utc))

def evidence(segment,now=t()):
    return history.qualify(segment, observations(segment),now,{"Japan","Mexico"})

def test_endpoint_catalog_and_stable_session_requires_dwell():
    raw='{"surfshark":{"servers":[{"vpn":"wireguard","ips":["192.0.2.1"],"country":"Japan"},{"vpn":"wireguard","ips":["192.0.2.2"],"country":"Mexico"}]}}'
    countries, hosts = history.endpoint_identities(raw)
    assert hosts["192.0.2.1"] == ""  # fixture does not claim a hostname
    assert countries["192.0.2.1"] == "Japan"
    rawlog=("\n".join([
     "2026-11-13T12:00:00Z INFO [wireguard] Connecting to 192.0.2.1:51820",
     "2026-11-13T12:01:00Z INFO [wireguard] Connecting to 192.0.2.2:51820",
     "2026-11-13T14:00:00Z INFO [wireguard] Connecting to 192.0.2.1:51820",
    ]))
    result = history.segments(rawlog, countries, t())
    assert len(result)==2 and result[0].country=="Mexico"
    assert result[0].minutes==119.0

def test_catalog_country_and_hostname_conflicts_are_independent():
    items = [
        {"vpn": "wireguard", "ips": ["192.0.2.1"], "country": "Japan", "hostname": "a.example"},
        {"vpn": "wireguard", "ips": ["192.0.2.1"], "country": "Japan", "hostname": "b.example"},
        {"vpn": "wireguard", "ips": ["192.0.2.2"], "country": "Japan", "hostname": "a.example"},
        {"vpn": "wireguard", "ips": ["192.0.2.2"], "country": "Malaysia", "hostname": "a.example"},
        {"vpn": "openvpn", "ips": ["192.0.2.3"], "country": "Malaysia", "hostname": "c.example"},
    ]
    countries, hosts = history.endpoint_identities(json.dumps({"surfshark": {"servers": items}}))
    assert countries == {"192.0.2.1": "Japan", "192.0.2.2": None}
    assert hosts == {"192.0.2.1": None, "192.0.2.2": "a.example"}


def test_history_does_not_promote_hot_backup():
    e=evidence(seg(),t())
    assert e["standing"]=="RECENT_HISTORICAL_CONSUMER_SUCCESS"
    assert e["qualifiedNowStandby"] is False
    assert e["consumers"][0]["medianMs"]==120
    assert evidence(seg(end_h=-30),t())["standing"]=="STALE_HISTORICAL_SUCCESS"

def test_country_forbidden_and_missing_evidence():
    assert evidence(seg("Hong Kong"),t())["standing"]=="REJECTED_NOT_ALLOWED"
    segment=history.Segment(t()-timedelta(minutes=21),t(),"Japan","192.0.2.1")
    res=history.qualify(segment, observations(segment,[1.0]*5),t(),{"Japan"})
    assert res["standing"]=="UNKNOWN_INSUFFICIENT_CONSUMER_EVIDENCE"
    y=history.qualify(segment,observations(segment,[1.0]*33+[0.0]),t(),{"Japan"})
    assert y["standing"]=="RECENT_HISTORICAL_CONSUMER_SUCCESS"
    y=history.qualify(segment,observations(segment,[1.0]*32+[0.0,0.0]),t(),{"Japan"})
    assert y["standing"]=="OBSERVED_CONSUMER_DEGRADED"
    assert y["consumers"][0]["failedProbeLatency"]["samples"] == 2


def test_only_true_failures_and_reachable_underlay_allow_trial():
    row=evidence(seg(),t())
    opts={"now":t(),"evidence":[row],"last_switch":None}
    assert history.decision(active_healthy=True,underlay_reachable=True,**opts)["decision"]=="HOLD_WORKING_ACTIVE"
    assert history.decision(active_healthy=None,underlay_reachable=True,**opts)["decision"]=="HOLD_ACTIVE_HEALTH_UNKNOWN"
    for reach in (None,False):
        assert history.decision(active_healthy=False,underlay_reachable=reach,**opts)["decision"]=="HOLD_SHARED_UNDERLAY_OR_UNKNOWN"
    assert history.decision(active_healthy=False,underlay_reachable=True,
           now=t(),evidence=[row],last_switch=t()-timedelta(minutes=1))["decision"]=="HOLD_COOLDOWN"
    x=history.decision(active_healthy=False,underlay_reachable=True,**opts)
    assert x["decision"].startswith("TRIAL_ONLY_")
    assert x["trialCountry"]=="Japan" and x["certifiedHotStandbyCount"]==0
    assert history.decision(active_healthy=False,underlay_reachable=True,
           now=t(),evidence=[evidence(seg(end_h=-30),t())])["decision"]=="HOLD_NO_RECENT_EVIDENCE"

def test_do_not_retrial_the_same_bad_country():
    row=evidence(seg(),t())
    x=history.decision(active_healthy=False,underlay_reachable=True,
        now=t(),evidence=[row],current_country="Japan")
    assert x["decision"]=="HOLD_NO_RECENT_EVIDENCE"



def test_recent_failure_requires_three_observed_consecutive_zeros(monkeypatch):
    now=t()
    def fill(values):
        return [{"metric":{"job":job},
                 "values":[[now.timestamp()-90+i*30,str(v)] for i,v in enumerate(values)]}
                for job in history.JOBS]
    monkeypatch.setattr(history,"http_raw_samples",lambda metric,now:fill([0,0,0]))
    assert history.recent_failure_witness(now) is True
    monkeypatch.setattr(history,"http_raw_samples",lambda metric,now:fill([0,1,0]))
    assert history.recent_failure_witness(now) is False
    monkeypatch.setattr(history,"http_raw_samples",lambda metric,now:fill([0,0]))
    assert history.recent_failure_witness(now) is None


def test_sparse_query_never_becomes_success():
    start=t()-timedelta(hours=1)
    r=[{"metric":{"job":history.JOBS[0]},"values":[[start.timestamp()+10,"1"],[start.timestamp()+20,"NaN"]]}]
    assert list(history.parse_matrix(r,"probe_success",start,t())[history.JOBS[0]].samples.values())==[1.0]


def test_recovery_candidates_are_distinct_countries_sorted_by_real_consumer_quality():
    base={
        "standing":"RECENT_HISTORICAL_CONSUMER_SUCCESS",
        "worstConsumerSuccessRatio":.99,"lastObservedHoursAgo":2,
    }
    rows=[
        dict(base,catalogCountry="Japan",catalogHostname="jp-tok.one",medianOfConsumerP90Ms=800),
        dict(base,catalogCountry="Japan",catalogHostname="jp-tok.two",medianOfConsumerP90Ms=820),
        dict(base,catalogCountry="Mexico",catalogHostname="mx-qro.one",medianOfConsumerP90Ms=1200),
        dict(base,catalogCountry="Croatia",catalogHostname="hr-zag.one",medianOfConsumerP90Ms=1800),
    ]
    x=history.decision(active_healthy=False,underlay_reachable=True,now=t(),
                       current_country="Croatia",evidence=rows)
    assert x["trialCountries"]==["Japan","Mexico"]
    assert x["trialCountry"]=="Japan"


def test_last_three_samples_must_be_fresh_and_distinct(monkeypatch):
    now=t()
    def rows(stamps,values=(0,0,0),duplicate=False):
        r=[{"metric":{"job":job,"instance":"unique-"+job},
            "values":[[stamp,str(value)] for stamp,value in zip(stamps,values)]}
            for job in history.JOBS]
        return r + ([r[0]] if duplicate else [])
    fresh=[now.timestamp()-75,now.timestamp()-45,now.timestamp()-15]
    monkeypatch.setattr(history,"http_raw_samples",lambda *a:rows(fresh))
    assert history.recent_failure_witness(now) is True
    monkeypatch.setattr(history,"http_raw_samples",lambda *a:rows(fresh,values=(0,1,0)))
    assert history.recent_failure_witness(now) is False
    monkeypatch.setattr(history,"http_raw_samples",lambda *a:rows([now.timestamp()-370,now.timestamp()-310,now.timestamp()-250]))
    assert history.recent_failure_witness(now) is None
    monkeypatch.setattr(history,"http_raw_samples",lambda *a:rows([now.timestamp()-120]*3))
    assert history.recent_failure_witness(now) is None
    monkeypatch.setattr(history,"http_raw_samples",lambda *a:rows(fresh,duplicate=True))
    assert history.recent_failure_witness(now) is None


def test_bulk_history_uses_two_provider_queries_not_two_per_session(monkeypatch):
    # The historical decision must stay bounded even when 8 real sessions
    # are retained by the mature native journal / monitoring stack.
    now=t()
    segs=[history.Segment(now-timedelta(hours=n+1),
                          now-timedelta(hours=n), "Mexico", "192.0.2.2")
          for n in range(1,8)]
    queries=[]
    def query(metric,start,end):
        queries.append((metric,start,end))
        return []
    class Result:
        def __init__(self, stdout):
            self.stdout=stdout
    def run(args,**kwargs):
        if args[:2] == ["/usr/bin/podman","exec"]:
            return Result('{"surfshark":{"servers":[]}}')
        if args[0]=="/usr/bin/journalctl":
            return Result("")
        raise AssertionError("unexpected subprocess")
    monkeypatch.setattr(history.subprocess,"run",run)
    monkeypatch.setattr(history,"segments",lambda *args,**kwargs:segs)
    monkeypatch.setattr(history,"http_query",query)
    monkeypatch.setattr(history,"recent_failure_witness",lambda now:False)
    import observe_active
    monkeypatch.setattr(observe_active,"observe",lambda:{"standing":"UNKNOWN"})
    monkeypatch.setattr(history,"current_catalog_country",lambda catalog:None)
    x=history.observe(hours=48)
    assert x["recommended"]["decision"]=="HOLD_ACTIVE_HEALTH_UNKNOWN"
    assert [q[0] for q in queries]==["probe_success","probe_duration_seconds"]


def test_correlated_vpn_only_outage_uses_nearby_cold_trials_after_journal_loss(monkeypatch):
    import observe_active
    class Result:
        def __init__(self,stdout):self.stdout=stdout
        returncode=0
    subprocess_calls=[]
    def run(args,**kw):
        subprocess_calls.append(args[0])
        if args[:2] == ["/usr/bin/podman","exec"]:
            return Result('{"surfshark":{"servers":['
                '{"vpn":"wireguard","country":"Singapore","ips":["192.0.2.1"]},'
                '{"vpn":"wireguard","country":"Japan","ips":["192.0.2.2"]},'
                '{"vpn":"wireguard","country":"Mexico","ips":["192.0.2.3"]}]}}')
        if args[0]=="/usr/bin/journalctl":return Result("")
        if args[0]=="/usr/bin/curl":return Result("200")
        raise AssertionError("Unexpected source call")
    monkeypatch.setattr(history.subprocess,"run",run)
    monkeypatch.setattr(history,"recent_failure_witness",lambda now:True)
    monkeypatch.setattr(history,"current_catalog_country",lambda catalog:"Malaysia")
    monkeypatch.setattr(observe_active,"observe",lambda:(_ for _ in ()).throw(
        AssertionError("Correlated failure should not do 3 more origin timeouts")))
    x=history.observe(hours=48)
    assert x["history"]==[]  # journal old successes are truly absent
    assert x["sourceTrialHints"] == []
    assert x["recommended"]["trialCountries"]==["Singapore","Japan"]
    assert x["active"]["threeLaneConsecutiveFailure"] is True
    assert "/usr/bin/curl" in subprocess_calls


def test_correlated_outage_can_try_allowed_history_even_without_kernel_endpoint(monkeypatch):
    import observe_active
    now=datetime.now(timezone.utc)
    seg=history.Segment(now-timedelta(hours=2),now-timedelta(hours=1),
                        "Japan","192.0.2.99","jp.example")
    class Result:
        def __init__(self,stdout):self.stdout=stdout
        returncode=0
    calls=[]
    def stub_run(args,**kw):
        calls.append(args[0])
        if args[:2]==["/usr/bin/podman","exec"]:
            return Result('{"surfshark":{"servers":[{"vpn":"wireguard","country":"Japan","ips":["192.0.2.99"]}]}}')
        if args[0]=="/usr/bin/journalctl":return Result("")
        if args[0]=="/usr/bin/curl":return Result("200")
        raise AssertionError("unexpected subprocess")
    monkeypatch.setattr(history.subprocess,"run",stub_run)
    monkeypatch.setattr(history,"segments",lambda *args,**kw:[seg])
    monkeypatch.setattr(history,"http_query",lambda *args:[])
    monkeypatch.setattr(history,"qualify",lambda *args:{
        "catalogCountry":"Japan","standing":"RECENT_HISTORICAL_CONSUMER_SUCCESS",
        "medianOfConsumerP90Ms":1200,"worstConsumerSuccessRatio":.99,
        "lastObservedHoursAgo":2})
    monkeypatch.setattr(history,"recent_failure_witness",lambda now:True)
    monkeypatch.setattr(history,"current_catalog_country",lambda catalog:None)
    monkeypatch.setattr(observe_active,"observe",
        lambda: (_ for _ in ()).throw(AssertionError("Do not resample 3 HTTPS failures")))
    x=history.observe(hours=24)
    assert x["active"]["catalogCountry"] is None
    assert x["recommended"]["trialCountry"]=="Japan"
    assert x["active"]["threeLaneConsecutiveFailure"] is True
    assert "/usr/bin/curl" in calls


def test_raw_failure_gate_queries_exact_job_range_vectors_not_replayed_steps(monkeypatch):
    from urllib.parse import urlsplit,parse_qs
    import io,json
    now=t()
    calls=[]
    class Wire:
        def __init__(self, job): self.job=job
        def __enter__(self):return io.BytesIO(json.dumps({"status":"success","data":{
          "resultType":"matrix","result":[{"metric":{"job":self.job},
          "values":[[now.timestamp()-90,"0"],[now.timestamp()-30,"0"]]}]}}).encode())
        def __exit__(self,*args):return False
    def fake_urlopen(url,timeout):
        calls.append((url,timeout))
        q=parse_qs(urlsplit(url).query)["query"][0]
        job=next(j for j in history.JOBS if f'job="{j}"' in q)
        return Wire(job)
    monkeypatch.setattr(history,"urlopen",fake_urlopen)
    rows=history.http_raw_samples("probe_success",now)
    assert [r["metric"]["job"] for r in rows]==list(history.JOBS)
    assert all(row["values"][-1][1]=="0" for row in rows)
    assert len(calls)==3
    for j,(url,timeout) in zip(history.JOBS,calls):
        parsed=urlsplit(url)
        q=parse_qs(parsed.query)
        assert parsed.path.endswith("/api/v1/query")
        assert q["query"]==[f'probe_success{{job="{j}"}}[7m]']
        assert q["time"]==[str(now.timestamp())]
        assert 0 < timeout <= history.RAW_SAMPLE_TIMEOUT
        assert "/query_range" not in url


def test_exact_job_bridge_failure_never_returns_partial_evidence(monkeypatch):
    from urllib.parse import urlsplit,parse_qs
    import io,json
    class Wire:
        def __init__(self, job):self.job=job
        def __enter__(self):
            return io.BytesIO(json.dumps({"status":"success","data":{"resultType":"matrix",
              "result":[{"metric":{"job":self.job},"values":[]}]}}).encode())
        def __exit__(self,*args):return False
    calls=[]
    def fake_urlopen(url,timeout):
        calls.append(url)
        # After a valid first lane, a mismatched second lane must not yield partial evidence.
        q=parse_qs(urlsplit(url).query)["query"][0]
        return Wire(history.JOBS[0])
    monkeypatch.setattr(history,"urlopen",fake_urlopen)
    with pytest.raises(ValueError, match="source differs"):
        history.http_raw_samples("probe_success",t())
    assert len(calls)==2




def test_fast_cadence_rejects_stale_old_failures_after_monitoring_stops(monkeypatch):
    """Actual P0 mutant: 3 old zeroes at T-195/T-165/T-135 were accepted."""
    now=t()
    def raw(last_age=135,gap=30,skew=0,values=(0,0,0)):
        return [{"metric":{"job":job},"values":[
            [now.timestamp()-last_age-extra-2*gap,str(values[0])],
            [now.timestamp()-last_age-extra-gap,str(values[1])],
            [now.timestamp()-last_age-extra,str(values[2])]]}
            for i,job in enumerate(history.JOBS)
            for extra in ([skew] if i==2 else [0])]
    def check(*args,**kwargs):
        return history.recent_failure_witness(now)
    monkeypatch.setattr(history,"http_raw_samples",lambda *a:raw())
    assert check() is None
    monkeypatch.setattr(history,"http_raw_samples",lambda *a:raw(last_age=75))
    assert check() is True
    monkeypatch.setattr(history,"http_raw_samples",lambda *a:raw(last_age=76))
    assert check() is None
    monkeypatch.setattr(history,"http_raw_samples",lambda *a:raw(last_age=15,gap=45))
    assert check() is True
    monkeypatch.setattr(history,"http_raw_samples",lambda *a:raw(last_age=15,gap=46))
    assert check() is None
    monkeypatch.setattr(history,"http_raw_samples",lambda *a:raw(last_age=15,gap=30,skew=45))
    assert check() is True
    monkeypatch.setattr(history,"http_raw_samples",lambda *a:raw(last_age=15,gap=30,skew=46))
    assert check() is None
    monkeypatch.setattr(history,"http_raw_samples",lambda *a:raw(last_age=15,gap=30,values=(0,1,0)))
    assert check() is False


def test_suspended_prometheus_scrape_with_previous_zero_is_unknown(monkeypatch):
    # PromQL query_range would evaluate the previous '0' at new step times.
    # The native range-vector returns only its ORIGINAL timestamp.
    now=t()
    frozen=now.timestamp()-240
    rows=[{"metric":{"job":job},
           "values":[[frozen-120,"0"],[frozen-60,"0"],[frozen,"0"]]}
          for job in history.JOBS]
    monkeypatch.setattr(history,"http_raw_samples",lambda *args:rows)
    assert history.recent_failure_witness(now) is None


def test_bounded_source_fallback_survives_journald_history_loss(tmp_path):
    import json
    now=datetime(2026,11,14,6,30,tzinfo=timezone.utc)
    source={
       "kind":"ordivon.network.historical-consumer-trial-hints",
       "observedAtUtc":"2026-11-13T18:56:00Z",
       "expiresAtUtc":"2026-11-20T18:56:00Z",
       "candidates":[
          {"country":"North Macedonia","worstConsumerSuccessRatio":0.99644,
           "medianOfConsumerP90Ms":1820},
          {"country":"Mexico","worstConsumerSuccessRatio":0.99153,
           "medianOfConsumerP90Ms":3732},
       ],
    }
    f=tmp_path/"hints.json"
    f.write_text(json.dumps(source))
    rows=history.source_trial_hints(now,{"Malaysia","Mexico","North Macedonia"},f)
    assert len(rows)==2
    assert all(x["qualifiedNowStandby"] is False for x in rows)
    assert all(x["standing"]=="SOURCE_TIME_BOUNDED_CONSUMER_TRIAL_HINT" for x in rows)
    plan=history.decision(active_healthy=False,underlay_reachable=True,
                          evidence=rows,now=now,current_country="Malaysia")
    assert plan["trialCountries"]==["North Macedonia","Mexico"]
    assert plan["certifiedHotStandbyCount"]==0
    assert history.decision(active_healthy=False,underlay_reachable=False,
                            evidence=rows,now=now,current_country="Malaysia")["decision"]=="HOLD_SHARED_UNDERLAY_OR_UNKNOWN"
    assert history.decision(active_healthy=True,underlay_reachable=True,
                            evidence=rows,now=now,current_country="Malaysia")["decision"]=="HOLD_WORKING_ACTIVE"
    assert history.source_trial_hints(datetime(2026,11,21,tzinfo=timezone.utc),
                                      {"Malaysia","Mexico","North Macedonia"},f)==[]
    source["candidates"][1]["country"]="Hong Kong"
    f.write_text(json.dumps(source))
    import pytest
    with pytest.raises(ValueError,match="forbidden"):
        history.source_trial_hints(now,{"Hong Kong","Mexico","North Macedonia"},f)
    source["candidates"][1]["country"]="Mexico"
    source["expiresAtUtc"]="2026-12-20T18:56:00Z"
    f.write_text(json.dumps(source))
    with pytest.raises(ValueError,match="time boundary"):
        history.source_trial_hints(now,{"Mexico","North Macedonia"},f)



def test_expired_quality_hints_keep_bounded_catalog_only_cold_trials(tmp_path):
    """The previous fallback becomes deterministically impossible on Nov 20."""
    import json
    src={
        "kind":"ordivon.network.historical-consumer-trial-hints",
        "observedAtUtc":"2026-11-13T18:56:00Z",
        "expiresAtUtc":"2026-11-20T18:56:00Z",
        "candidates":[
          {"country":"North Macedonia","worstConsumerSuccessRatio":.99644,
           "medianOfConsumerP90Ms":1820},
          {"country":"Mexico","worstConsumerSuccessRatio":.99153,
           "medianOfConsumerP90Ms":3732}],
        "coldTrialCountries":["North Macedonia","Mexico"],
    }
    f=tmp_path/"source-hints.json"
    f.write_text(json.dumps(src))
    allowed={"Malaysia","North Macedonia","Mexico"}
    future=datetime(2026,11,22,tzinfo=timezone.utc)
    assert history.source_trial_hints(future,allowed,f)==[]
    catalog=json.dumps({"surfshark":{"servers":[
      {"vpn":"wireguard","country":"North Macedonia","ips":["192.0.2.20"]},
      {"vpn":"wireguard","country":"Mexico","ips":["192.0.2.21"]},
      {"vpn":"wireguard","country":"Hong Kong","ips":["192.0.2.22"]},
      {"vpn":"wireguard","country":"Malaysia","ips":["192.0.2.23"]}]}})
    cold=history.catalog_cold_trials(catalog,allowed,f)
    assert [r["catalogCountry"] for r in cold]==["North Macedonia","Mexico"]
    assert all(r["standing"]=="SOURCE_CATALOG_COLD_TRIAL_UNVERIFIED" for r in cold)
    assert all(r["qualifiedNowStandby"] is False for r in cold)
    plan=history.decision(active_healthy=False,underlay_reachable=True,
           evidence=cold,now=future,current_country="Malaysia")
    assert plan["trialCountries"]==["North Macedonia","Mexico"]
    assert plan["trialEvidenceStandings"]==[
      "SOURCE_CATALOG_COLD_TRIAL_UNVERIFIED",
      "SOURCE_CATALOG_COLD_TRIAL_UNVERIFIED"]
    assert plan["certifiedHotStandbyCount"]==0
    assert history.decision(active_healthy=None,underlay_reachable=True,
        evidence=cold,now=future,current_country="Malaysia")["decision"]=="HOLD_ACTIVE_HEALTH_UNKNOWN"
    assert history.decision(active_healthy=True,underlay_reachable=True,
        evidence=cold,now=future,current_country="Malaysia")["decision"]=="HOLD_WORKING_ACTIVE"
    for underlay in (None,False):
        assert history.decision(active_healthy=False,underlay_reachable=underlay,
        evidence=cold,now=future,current_country="Malaysia")["decision"]=="HOLD_SHARED_UNDERLAY_OR_UNKNOWN"
    assert history.decision(active_healthy=False,underlay_reachable=True,
        evidence=cold,now=future,current_country="North Macedonia")["trialCountries"]==["Mexico"]
    assert history.catalog_cold_trials(
        json.dumps({"surfshark":{"servers":[]}}),allowed,f)==[]
    src["coldTrialCountries"]=["Hong Kong","Mexico"]
    f.write_text(json.dumps(src))
    import pytest
    with pytest.raises(ValueError,match="forbidden"):
        history.catalog_cold_trials(catalog,allowed,f)
    src["coldTrialCountries"]=["North Macedonia","North Macedonia"]
    f.write_text(json.dumps(src))
    with pytest.raises(ValueError,match="Invalid"):
        history.source_trial_hints(future,allowed,f)


def test_recent_real_quality_trumps_catalog_only_country_preference():
    now=t()
    real={"catalogCountry":"Japan","standing":"RECENT_HISTORICAL_CONSUMER_SUCCESS",
          "medianOfConsumerP90Ms":1900,"worstConsumerSuccessRatio":.99,
          "lastObservedHoursAgo":1}
    cold=[{"catalogCountry":c,"standing":"SOURCE_CATALOG_COLD_TRIAL_UNVERIFIED",
           "coldTrialRank":i,"qualifiedNowStandby":False}
          for i,c in enumerate(("Mexico","North Macedonia"))]
    out=history.decision(active_healthy=False,underlay_reachable=True,
         evidence=cold+[real],now=now,current_country="Malaysia")
    assert out["trialCountries"]==["Japan","Mexico"]
    assert out["trialEvidenceStandings"]==[
      "RECENT_HISTORICAL_CONSUMER_SUCCESS",
      "SOURCE_CATALOG_COLD_TRIAL_UNVERIFIED"]
    assert out["certifiedHotStandbyCount"]==0


def test_prefer_current_real_histories_over_source_trial_hints():
    now=t()
    hints=[
      {"catalogCountry":"Mexico","standing":"SOURCE_TIME_BOUNDED_CONSUMER_TRIAL_HINT",
       "medianOfConsumerP90Ms":400,"worstConsumerSuccessRatio":1,"lastObservedHoursAgo":2},
      {"catalogCountry":"Japan","standing":"RECENT_HISTORICAL_CONSUMER_SUCCESS",
       "medianOfConsumerP90Ms":2000,"worstConsumerSuccessRatio":.98,"lastObservedHoursAgo":1},
    ]
    x=history.decision(active_healthy=False,underlay_reachable=True,
                        evidence=hints,now=now,current_country="Malaysia")
    assert x["trialCountries"]==["Japan","Mexico"]


def test_direct_underlay_two_origin_tri_state_including_all_missing_and_mixed():
    from itertools import product
    for left, right in product((True, False, None), repeat=2):
        result=history.direct_underlay_evidence((left,right))
        expected=True if left is True and right is True else (
                 False if left is False and right is False else None)
        assert result is expected, (left,right,result)
    assert history.DIRECT_UNDERLAY_HTTPS == (
        "https://example.com/",
        "https://www.apple.com/library/test/success.html",
    )


def test_direct_underlay_real_curl_observer_uses_exact_no_proxy_two_origins(monkeypatch):
    from subprocess import TimeoutExpired
    class Reply:
        def __init__(self, good):
            self.returncode=0 if good else 28
            self.stdout="200" if good else "000"
    receipts=[]
    answers=[Reply(True),Reply(True)]
    def run(args,**kwargs):
        assert args[:4]==["/usr/bin/curl","-q","--noproxy","*"]
        assert args[4]=="-4" and args[-1] in history.DIRECT_UNDERLAY_HTTPS
        assert kwargs["timeout"]==9 and kwargs["capture_output"]
        receipts.append(args[-1])
        selected=answers[len(receipts)-1]
        if selected is None: raise TimeoutExpired(args,9)
        return selected
    monkeypatch.setattr(history.subprocess,"run",run)
    for pairs,expected in (
        ((True,True),True),
        ((False,False),False),
        ((True,False),None),
        ((False,True),None),
        ((True,None),None),
        ((None,True),None),
        ((None,None),None),
    ):
        receipts.clear()
        answers=[Reply(x) if x is not None else None for x in pairs]
        assert history.direct_underlay_witness() is expected
        assert receipts==list(history.DIRECT_UNDERLAY_HTTPS)


def test_vpn_failure_cannot_authorize_country_trial_on_mixed_direct_paths(monkeypatch):
    import observe_active
    import json
    class Reply:
        returncode=0
        def __init__(self,stdout):self.stdout=stdout
    seen=[]
    def run(args,**kwargs):
        seen.append(args)
        if args[:2]==["/usr/bin/podman","exec"]:
            return Reply(json.dumps({"surfshark":{"servers":[]}}))
        if args[0]=="/usr/bin/journalctl":return Reply("")
        if args[0]=="/usr/bin/curl":
            return Reply("200" if args[-1]==history.DIRECT_UNDERLAY_HTTPS[0] else "503")
        raise AssertionError("unexpected run: "+str(args))
    monkeypatch.setattr(history.subprocess,"run",run)
    monkeypatch.setattr(history,"recent_failure_witness",lambda now:True)
    monkeypatch.setattr(history,"current_catalog_country",lambda cat:"Malaysia")
    monkeypatch.setattr(observe_active,"observe",lambda: (_ for _ in ()).throw(AssertionError("no redundant failed probes")))
    plan=history.observe(hours=48)
    assert plan["active"]["threeLaneConsecutiveFailure"] is True
    assert plan["recommended"]["decision"]=="HOLD_SHARED_UNDERLAY_OR_UNKNOWN"
    assert plan["sourceTrialHints"]==[] and plan["sourceCatalogColdTrials"]==[]
    assert [a[-1] for a in seen if a[0]=="/usr/bin/curl"]==list(history.DIRECT_UNDERLAY_HTTPS)


def test_recent_slow_country_cannot_return_as_cold_or_from_old_fast_session():
    fresh = "RECENT_HISTORICAL_CONSUMER_SUCCESS"
    cold = "SOURCE_CATALOG_COLD_TRIAL_UNVERIFIED"
    def sample(country, ms, standing=fresh):
        return {"catalogCountry": country, "standing": standing,
                "medianOfConsumerP90Ms": ms}
    rows = history.recovery_evidence(
        [sample("Japan", 900), sample("Malaysia", 1500),
         sample("Japan", 1501), sample("Mexico", 300)],
        [sample("Japan", 1200, "SOURCE_TIME_BOUNDED_CONSUMER_TRIAL_HINT")],
        [{"catalogCountry": country, "standing": cold, "coldTrialRank": rank}
         for rank, country in enumerate(("Japan", "Singapore", "Malaysia"))],
        {"Japan", "Singapore", "Malaysia"},
    )
    plan = history.decision(active_healthy=False, underlay_reachable=True,
                            evidence=rows, now=t())
    assert plan["trialCountries"] == ["Malaysia", "Singapore"]

def test_history_duplicate_roles_never_choose_last_series():
    start = t() - timedelta(hours=1)
    job = history.JOBS[0]
    a = {"metric": {"job": job, "instance": "a"},
         "values": [[start.timestamp()+30*i, "0"] for i in range(1,13)]}
    b = {"metric": {"job": job, "instance": "b"},
         "values": [[start.timestamp()+30*i, "1"] for i in range(1,13)]}
    for rows in ([a,b], [b,a]):
        assert not history.parse_matrix(rows, "probe_success", start, t()).get(job)


def test_history_duplicate_timestamps_and_nonbinary_samples_are_not_evidence():
    start = t() - timedelta(hours=1)
    job = history.JOBS[0]
    for samples in (
        [[start.timestamp()+30, "1"]]*12,
        [[start.timestamp()+30*i, "2"] for i in range(1,13)],
    ):
        rows = [{"metric":{"job":job}, "values":samples}]
        assert not history.parse_matrix(rows,"probe_success",start,t()).get(job)


def test_history_reads_original_range_vector_not_evaluation_grid(monkeypatch):
    from urllib.parse import urlsplit, parse_qs
    import io, json
    start = t() - timedelta(hours=1)
    calls = []
    class Wire:
        def __enter__(self):
            return io.BytesIO(json.dumps({"status":"success","data":{
                "resultType":"matrix","result":[]}}).encode())
        def __exit__(self,*args): return False
    def fake_urlopen(url, timeout):
        calls.append(url)
        return Wire()
    monkeypatch.setattr(history,"urlopen",fake_urlopen)
    assert history.http_query("probe_success",start,t()) == []
    assert len(calls) == len(history.JOBS)
    for job, url in zip(history.JOBS, calls):
        parsed = urlsplit(url)
        assert parsed.path.endswith("/api/v1/query")
        q = parse_qs(parsed.query)
        assert "step" not in q and "time" in q
        assert q["query"][0].startswith(f'probe_success{{job="{job}"}}[')
        assert q["query"][0].endswith("s]")

def test_historical_pairing_preserves_identity_and_exact_scrape_coordinates():
    start = t() - timedelta(hours=1)
    job = history.JOBS[0]
    def row(metric, instance="a", offset=0):
        return {"metric":{"__name__":metric,"job":job,"instance":instance},
                "values":[[start.timestamp()+30*i+offset,
                            "1" if metric=="probe_success" else ".1"]
                          for i in range(1,13)]}
    successes = [row("probe_success")]
    good = [row("probe_duration_seconds")]
    paired = history.paired_matrix(successes,good,start,t())[job]
    assert [s.success for s in paired.samples] == [1.0]*12
    assert [s.duration for s in paired.samples] == [.1]*12
    assert [s.timestamp for s in paired.samples] == [start.timestamp()+30*i for i in range(1,13)]
    for bad in ([row("probe_duration_seconds",instance="b")],
                [row("probe_duration_seconds",offset=1)],
                [{"metric":good[0]["metric"],"values":good[0]["values"][:-1]}]):
        assert job not in history.paired_matrix(successes,bad,start,t())


def test_history_duplicate_nan_coordinate_and_outside_segment_identity():
    start = t() - timedelta(hours=1)
    job = history.JOBS[0]
    current = {"metric":{"job":job,"instance":"a"},
               "values":[[start.timestamp()+30*i,"1"] for i in range(1,13)]}
    outside = {"metric":{"job":job,"instance":"b"},
               "values":[[start.timestamp()-30,"0"]]}
    assert len(history.parse_matrix([outside,current],"probe_success",start,t())[job].samples)==12
    bad = {"metric":current["metric"],"values":[
        [start.timestamp()+30,"NaN"],*current["values"]]}
    assert job not in history.parse_matrix([bad],"probe_success",start,t())

def test_native_promql_raw_and_grid_evaluation_are_not_equivalent():
    import shutil
    import subprocess
    import pytest
    promtool = shutil.which("promtool")
    if promtool is None:
        pytest.skip("native Prometheus oracle unavailable")
    fixture = Path(__file__).resolve().parent / "fixtures/historical-observation.test.yml"
    result = subprocess.run([promtool,"test","rules",str(fixture)],
                            capture_output=True,text=True,timeout=30)
    assert result.returncode == 0, result.stdout+result.stderr


def test_bunched_history_cannot_certify_whole_session():
    segment = seg()
    start = segment.start + history.WARMUP
    end = segment.end - timedelta(minutes=1)
    # 32 genuine, correctly paired scrapes, but only the first 16 minutes
    # of the 116-minute eligible window were observed.
    def rows(metric):
        return [{"metric":{"job":j,"__name__":metric,"instance":j},
                 "values":[[start.timestamp()+30*i,
                            "1" if metric=="probe_success" else ".12"]
                           for i in range(32)]} for j in history.JOBS]
    paired = history.paired_matrix(rows("probe_success"),rows("probe_duration_seconds"),start,end)
    result = history.qualify(segment,paired,t(),{"Japan"})
    assert result["standing"] == "UNKNOWN_INSUFFICIENT_TEMPORAL_COVERAGE"


@pytest.mark.parametrize("failed", ["journal", "duration"])
@pytest.mark.parametrize("catalog_eligible", [True, False])
def test_optional_history_failure_does_not_veto_live_cold_plan(monkeypatch, failed, catalog_eligible):
    """Diagnostic failure does not turn known outage into UNKNOWN or grant a candidate."""
    import json
    import subprocess
    from datetime import datetime, timedelta, timezone

    now = datetime.now(timezone.utc)
    catalog = json.dumps({"surfshark": {"servers": [
        {"vpn": "wireguard", "country": "Singapore" if catalog_eligible else "Malaysia",
         "ips": ["192.0.2.1"]},
    ]}})

    def run(args, **kwargs):
        if args[0] == "/usr/bin/podman":
            return subprocess.CompletedProcess(args, 0, catalog, "")
        assert args[0] == "/usr/bin/journalctl"
        if failed == "journal":
            raise subprocess.TimeoutExpired(args, kwargs["timeout"])
        stamp = (now - timedelta(minutes=60)).isoformat().replace("+00:00", "Z")
        return subprocess.CompletedProcess(args, 0, stamp + " [wireguard] Connecting to 192.0.2.1:9", "")

    def query(metric, start, end):
        if failed == "duration" and metric == "probe_duration_seconds":
            raise ValueError("Malformed optional duration envelope")
        return []

    monkeypatch.setattr(history.subprocess, "run", run)
    monkeypatch.setattr(history, "http_query", query)
    monkeypatch.setattr(history, "recent_failure_witness", lambda now: True)
    monkeypatch.setattr(history, "direct_underlay_witness", lambda: True)
    monkeypatch.setattr(history, "current_catalog_country", lambda raw: "Malaysia")
    # A time-bounded source hint cannot bypass the absent official catalog entry.
    hint = {"standing": "SOURCE_TIME_BOUNDED_CONSUMER_TRIAL_HINT",
            "catalogCountry": "Singapore", "medianOfConsumerP90Ms": 800}
    monkeypatch.setattr(history, "source_trial_hints", lambda *args: [] if catalog_eligible else [hint])
    receipt = history.observe(hours=48)
    assert receipt["historyStanding"] == "UNAVAILABLE"
    assert receipt["active"]["threeLaneConsecutiveFailure"] is True
    assert (receipt["recommended"]["decision"] ==
            "TRIAL_ONLY_REQUIRES_NATIVE_AUTH_AND_POST_SWITCH_CONSUMER_PROOF") is catalog_eligible
    if catalog_eligible:
        assert receipt["recommended"]["trialCountries"] == ["Singapore"]
    assert receipt["certifiedHotStandbyCount"] == 0


@pytest.mark.parametrize(("offsets", "values", "expected"), [
    ((1, 2, 3), (1, 1, 1), "PASS"),
    ((0, 2, 3), (1, 1, 1), "UNKNOWN"),
    ((-1, 2, 3), (1, 1, 1), "UNKNOWN"),
    ((1, 2, 3), (None, 1, 1), "UNKNOWN"),
    ((1, 2, 3), (1, 0, 1), "FAIL"),
    ((1, 2, 3), (1, 2, 1), "UNKNOWN"),
    ((1, 2, 48), (1, 1, 1), "UNKNOWN"),
])
def test_recovery_requires_aligned_post_readback_samples_from_all_outage_lanes(
    monkeypatch, offsets, values, expected,
):
    from datetime import timedelta

    after = t()
    now = after + timedelta(seconds=65)
    rows = [{"metric": {"job": job, "instance": job},
             "values": [[after.timestamp()+offset, str(value)]]}
            for job, offset, value in zip(history.JOBS, offsets, values)
            if value is not None]
    def raw(metric, end):
        assert metric == "probe_success"
        assert end == now
        return rows
    monkeypatch.setattr(history, "http_raw_samples", raw)
    assert history.recovery_lane_sample(after, now) == expected


def test_native_prometheus_source_is_explicit_and_loopback_only(monkeypatch):
    monkeypatch.delenv(history.PROMETHEUS_PORT_ENV, raising=False)
    assert history.prometheus_endpoint() == "http://127.0.0.1:29090"
    monkeypatch.setenv(history.PROMETHEUS_PORT_ENV, "39090")
    assert history.prometheus_endpoint() == "http://127.0.0.1:39090"
    for invalid in ("", "29091", "39090/path", "https://example.invalid"):
        monkeypatch.setenv(history.PROMETHEUS_PORT_ENV, invalid)
        with pytest.raises(ValueError):
            history.prometheus_endpoint()


def test_native_observer_file_is_one_strict_port_key(tmp_path, monkeypatch):
    import os
    p=tmp_path/"observer.env"
    read=lambda: history.read_prometheus_port_file(p, owner_uid=os.getuid())
    assert read() is None
    p.write_text("ORDIVON_NETWORK_PROMETHEUS_PORT=39090\n")
    assert read()=="39090"
    monkeypatch.setattr(history,"read_prometheus_port_file",lambda: "39090")
    monkeypatch.delenv(history.PROMETHEUS_PORT_ENV,raising=False)
    assert history.prometheus_endpoint()=="http://127.0.0.1:39090"
    monkeypatch.setenv(history.PROMETHEUS_PORT_ENV,"29090")
    with pytest.raises(ValueError,match="differs"):
        history.prometheus_endpoint()


def test_observer_file_rejects_foreign_keys_values_and_writable(tmp_path):
    import os
    p=tmp_path/"observer.env"
    for raw in ("OTHER=39090", "ORDIVON_NETWORK_PROMETHEUS_PORT=39091",
                "ORDIVON_NETWORK_PROMETHEUS_PORT=39090\nOTHER=1"):
        p.write_text(raw)
        with pytest.raises(ValueError):
            history.read_prometheus_port_file(p,owner_uid=os.getuid())
    p.write_text("ORDIVON_NETWORK_PROMETHEUS_PORT=29090")
    p.chmod(0o666)
    with pytest.raises(ValueError,match="Unsafe"):
        history.read_prometheus_port_file(p,owner_uid=os.getuid())
