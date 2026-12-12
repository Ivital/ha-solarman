"""Read-only historical resource comparison and shadow factor validation.

The historical resource kernel uses CAMS irradiance + NASA POWER temperature.
A fitted ratio is only a diagnostic of this retrospective scenario; it is
never treated as a commissioned PR or applied to forecasts or controls.
"""
from datetime import datetime,timedelta
import math
import sqlite3
from . import pv_topology_forecast as tf
from . import mppt_forecast_accuracy as accuracy

MIN_TRAIN_DAYS=7
MIN_VALIDATION_DAYS=3
MIN_TRAIN_HOURS=24
MIN_VALIDATION_HOURS=12
DAYLIGHT_KWH_PER_KWP=.05
MIN_FACTOR=.5
MAX_FACTOR=1.2
MIN_RELATIVE_IMPROVEMENT=.05

def local_day(stamp):
    return datetime.fromtimestamp(stamp,accuracy.ZONE).date()

def shadow_candidate(pairs,kwp):
    """Input (UTC start, actual, model); split by complete local calendar days.

    Selection uses modeled energy, never actual residuals. Candidate remains
    diagnostic even if it improves an independent later period: curtailment
    and historical orientation are not established by these data.
    """
    rows=sorted((s,a,p) for s,a,p in pairs if p>=DAYLIGHT_KWH_PER_KWP*kwp)
    days=sorted({local_day(s) for s,_,_ in rows})
    out={"state":"insufficient_sample","daylight_hours":len(rows),"local_days":len(days),
         "factor":None,"applied":False}
    if len(days)<MIN_TRAIN_DAYS+MIN_VALIDATION_DAYS:return out
    holdout=set(days[-MIN_VALIDATION_DAYS:])
    train=[(a,p) for s,a,p in rows if local_day(s) not in holdout]
    validation=[(a,p) for s,a,p in rows if local_day(s) in holdout]
    out.update(training_days=len(days)-MIN_VALIDATION_DAYS,validation_days=MIN_VALIDATION_DAYS,
               training_hours=len(train),validation_hours=len(validation),
               training_through=days[-MIN_VALIDATION_DAYS-1].isoformat(),
               validation_from=days[-MIN_VALIDATION_DAYS].isoformat())
    if len(train)<MIN_TRAIN_HOURS or len(validation)<MIN_VALIDATION_HOURS:return out
    train_actual=math.fsum(a for a,p in train)
    train_model=math.fsum(p for a,p in train)
    if train_actual<=0 or train_model<=0 or math.fsum(a for a,p in validation)<=0:
        return {**out,"state":"insufficient_energy"}
    factor=train_actual/train_model
    baseline=accuracy.metrics(validation)
    corrected=accuracy.metrics([(a,p*factor) for a,p in validation])
    out.update(validation_baseline=baseline,validation_corrected=corrected)
    if not MIN_FACTOR<=factor<=MAX_FACTOR:
        return {**out,"state":"factor_outside_bounds"}
    if baseline["mae_kwh"]<=0 or corrected["mae_kwh"]>baseline["mae_kwh"]*(1-MIN_RELATIVE_IMPROVEMENT) or corrected["rmse_kwh"]>baseline["rmse_kwh"]:
        return {**out,"state":"independent_validation_not_improved"}
    return {**out,"state":"shadow_candidate_validated","factor":factor}

def historical_assessment(config,reports,expected,now,*,loader=None,operating_context=None):
    """Join same full UTC hours without treating missing irradiance as zero."""
    loader=loader or tf.historical_model
    actual=accuracy.actual_hours(reports,expected,now)
    today=local_day(now)
    actual={s:r for s,r in actual.items() if local_day(s)<today}
    days=sorted({local_day(s) for s in actual})
    if len(days)>30:raise ValueError("Historical validation day limit")
    modeled={}; unavailable=[]; available_days=[]
    for day in days:
        lo=int(datetime.combine(day,datetime.min.time(),accuracy.ZONE).timestamp())
        hi=int(datetime.combine(day+timedelta(days=1),datetime.min.time(),accuracy.ZONE).timestamp())
        try:
            r=loader(config["topology"],config["profile"],
                     {"latitude":config["latitude"],"longitude":config["longitude"]},lo,hi)
            if r.get("state")!="available":
                unavailable.append(day.isoformat());continue
            if r.get("resource_basis")!="historical_resource_estimate" or r.get("method")!=tf.MODEL:
                raise ValueError("Unexpected historical resource model")
            records={}
            for h in r["hours"]:
                s=accuracy.utc_hour(h["start_utc"])
                if not lo<=s<hi or accuracy.utc_hour(h["end_utc"])!=s+3600 or s in records:
                    raise ValueError("Invalid historical time axis")
                if h.get("state")!="available":
                    records[s]=None;continue
                tracks=h["trackers"]
                values={(t["slot"],t["mppt"]):accuracy.number(t["estimated_kwh"]) for t in tracks}
                capacities={(t["slot"],t["mppt"]):accuracy.number(t["kwp"]) for t in tracks}
                if len(tracks)!=len(expected) or capacities!=expected or any(v is None for v in values.values()):
                    raise ValueError("Invalid historical tracker inventory")
                records[s]=values
            modeled.update({s:v for s,v in records.items() if v is not None})
            available_days.append(day.isoformat())
        except (OSError,ValueError,TypeError,KeyError,sqlite3.Error,ArithmeticError):
            unavailable.append(day.isoformat())
    matched=sorted(actual.keys() & modeled.keys())
    groups={}
    for s in matched:groups.setdefault(actual[s]["signature"],[]).append(s)
    from .mppt_operating_context import describe
    result=[]
    for sig,starts in groups.items():
        tracks=[]
        for key in sorted(expected):
            pairs=[(s,actual[s]["values"][key],modeled[s][key]) for s in starts]
            tracks.append({"slot":key[0],"mppt":key[1],"kwp":expected[key],
                           **accuracy.metrics([(a,p) for _,a,p in pairs]),
                           "shadow_validation":shadow_candidate(pairs,expected[key])})
        result.append({"source_signature":sig,"trackers":tracks,
                       "site":accuracy.metrics([(sum(actual[s]["values"].values()),sum(modeled[s].values())) for s in starts]),
                       "local_days":len({local_day(s) for s in starts}),
                       "operating_context":describe(starts,actual,modeled,operating_context or {},sum(expected.values())),
                       "daylight_comparison_hours":[{"start_utc":accuracy.pf.iso(s),
                           "site_flow_state":(operating_context or {}).get(s,{}).get("state","missing_full_site_context"),
                           "site_signature":(operating_context or {}).get(s,{}).get("site_signature"),
                           "trackers":[{"slot":key[0],"mppt":key[1],"kwp":expected[key],
                                        "actual_kwh":actual[s]["values"][key],"model_kwh":modeled[s][key]}
                                       for key in sorted(expected)]}
                           for s in starts if math.fsum(modeled[s].values())>=DAYLIGHT_KWH_PER_KWP*sum(expected.values())]})
    return {"state":"available" if matched else "no_matched_resource_hours",
            "basis":"CAMS_NASA_historical_resource_estimate","not_a_forecast":True,
            "actual_completed_day_hours":len(actual),"resource_available_hours":len(modeled),
            "matched_hours":len(matched),"resource_available_days":available_days,
            "resource_unavailable_days":unavailable,"measurement_groups":result,
            "current_orientation_state":config["topology"].get("orientation_state"),
            "historical_geometry_verified":False,"curtailment_verified":False,
            "calibration_applied":False,"physical_model_promotion":"blocked",
            "shadow_policy":{"minimum_training_days":MIN_TRAIN_DAYS,"minimum_validation_days":MIN_VALIDATION_DAYS,
                             "minimum_training_hours":MIN_TRAIN_HOURS,"minimum_validation_hours":MIN_VALIDATION_HOURS,
                             "daylight_kwh_per_kwp":DAYLIGHT_KWH_PER_KWP,"factor_bounds":[MIN_FACTOR,MAX_FACTOR],
                             "minimum_relative_mae_improvement":MIN_RELATIVE_IMPROVEMENT}}
