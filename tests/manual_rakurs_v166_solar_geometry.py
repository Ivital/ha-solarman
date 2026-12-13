"""One browser session, one annual geometry scenario, no provider calls or writes."""
from urllib.parse import urlsplit,parse_qs
from manual_rakurs_v173_derived import BASE,check,emit,main

def accept(page,_responses):
    page.goto(BASE+"/#/pv")
    page.locator(".solar-tabs").get_by_role("button",name="Оптимізація",exact=True).click()
    box=page.locator(".product-poa-history")
    box.locator("summary").first.click()
    box.get_by_label("Дата",exact=True).fill("2025-07-01")
    box.get_by_label("Оптимізація",exact=True).select_option("year")
    for label,v in [("Масив 1 · мін. нахил сценарію, °","45"),("Масив 1 · макс. нахил сценарію, °","75"),
                    ("Масив 2 · мін. нахил сценарію, °","95"),("Масив 2 · макс. нахил сценарію, °","95")]:
        box.get_by_label(label,exact=True).fill(v)
    check(box.get_by_label("Температурна модель").input_value()=="1","thermal default")
    with page.expect_response(lambda r:urlsplit(r.url).path=="/api/v1/weather/poa/optimize",timeout=120000) as capture:
        box.get_by_role("button",name="Порівняти кути сценарію").click()
    check(capture.value.status==200,"optimizer HTTP")
    d=capture.value.json()
    check(d["state"]=="available" and d["hours"]>0,"resource coverage")
    check(d["scenario"]["thermal"] is True and d["scenario"]["mechanical_range_verified"] is False,"scope")
    report=[]
    for a,p in zip(d["arrays"],d["scenario"]["arrays"]):
        bound=p["tilt_bounds"]
        angles=[c["tilt"] for c in a["candidates"]]
        check(bound["verified"] is False and all(bound["min"]<=t<=bound["max"] for t in angles),"bounds")
        check(a["fixed_refinement"]["hours"]==d["hours"] and
              bound["min"]<=a["fixed_refinement"]["tilt"]<=bound["max"],"refinement")
        if a["slot"]==2:check(angles==[95] and a["fixed_refinement"]["tilt"]==95,"fixed plane")
        report.append(dict(slot=a["slot"],bounds=bound,angles=angles,baseline=a["baseline"],
                           best=a["best_available"],fine=a["fixed_refinement"]))
    box.locator(".solar-tilt-chart svg").wait_for()
    check(box.get_by_text("локальне уточнення з кроком 1°",exact=False).count()==2,"refinement display")
    for p in d["site_strategy"]["plans"]:
        check(p["mechanical_changes_total"]==sum(a["changes"] for a in p["planes"]),"change count")
        check(p["planes"][1]["tilts"]==[95]*12,"fixed annual plane")
    emit("SOLAR_GEOMETRY",hours=d["hours"],expected=d["expected_hours"],annual_eligible=d["annual_eligible"],
         arrays=report,site_strategy=d["site_strategy"],physical_mechanical_verified=False)

if __name__=="__main__":
    main(accept)
