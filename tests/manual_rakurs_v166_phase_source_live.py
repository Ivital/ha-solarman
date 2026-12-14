"""One authenticated DOM parity check for the changed load/grid diagnostics."""
from decimal import Decimal as D
from manual_rakurs_v173_derived import BASE, check, emit, main

EXPECTED={"load":{(1,"load_consumption"),(1,"output"),(2,"load_consumption"),(2,"output"),(2,"ups")},
          "grid":{(2,"grid"),(2,"internal_ct")}}

def accept(page,responses):
    for route in ("load","grid"):
        page.goto(BASE+"/#/"+route)
        box=page.locator(".phase-summary .phase-diagnostics")
        box.locator("[data-phase-branch]").first.wait_for(state="attached")
        rows=box.locator("[data-phase-branch]").evaluate_all("(rows)=>rows.map(r=>({...r.dataset}))")
        check({(int(r["phaseBranch"]),r["phaseGroup"]) for r in rows}==EXPECTED[route],"branch/group scope "+route)
        if route=="load":
            check("не доказ спільного кадру" in box.inner_text(),"independent timestamp report label")
        else:
            check(box.get_attribute("data-phase-residual-state")=="available","primary frame "+route)
        for response in reversed(list(responses)):
            site=response.json().get("site_measurement") or {}
            if site.get("state")!="available":
                continue
            by={d["slot"]:d for d in site["devices"]}
            if not all(r.get("phaseState")=="available" and
                       by.get(int(r["phaseBranch"]),{}).get("groups",{}).get(r["phaseGroup"],{}).get("total",{}).get("observed_at_utc")==r.get("phaseAt")
                       for r in rows):
                continue
            for row in rows:
                g=by[int(row["phaseBranch"])]["groups"][row["phaseGroup"]]
                check(g["same_frame"] is True and g["physical_boundary_verified"] is False,"source")
                expected=D(str(g["phase_sum_w"]))/1000
                total=D(str(g["total"]["value"]))/1000
                check(abs(D(row["phaseSum"])-expected)<D("0.000000001"),"phase sum")
                check(abs(D(row["phaseTotal"])-total)<D("0.000000001"),"phase total")
                check(abs(D(row["phaseResidual"])-(expected-total))<D("0.000000001"),"phase residual")
            emit("PHASE_BRANCH_DOM",route=route,rows=len(rows),same_frame=True,batch=site["batch_id"],physical_verified=False)
            break
        else:
            raise ValueError("No matching site report for "+route)

if __name__=="__main__":
    main(accept)
    print("V166_PHASE_SOURCE_LIVE=PASS G7=OPEN")
