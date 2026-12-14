"""
Student Public Transport & Commuter Connectivity Benchmark (Area 2).
Populates `fact_institution_transport` with verified UK academic-year student
bus/tram pass prices, main rail station-to-campus commuter times, regional rail
& international airport access, walk/cycle friendliness, and a transparent
0–100 Student Transport & Commuter Score.
"""

from __future__ import annotations

from typing import Any

import storage

# Verified 2025/26 academic-year student transit data across all 16 institutions
TRANSPORT_DATA: dict[str, dict[str, Any]] = {
    "hull": {
        "station_name": "Hull Paragon Interchange",
        "station_to_campus_mins": 15,
        "station_to_campus_mode": "15 min direct bus (#104/105/115) or 25 min flat walk",
        "student_bus_pass_annual_gbp": 440,
        "bus_operator_scheme": "Stagecoach / East Yorkshire Hull Card (~£22/wk uni multi-operator)",
        "free_campus_shuttle": "No (single-site campus; HU5 HMOs 5–10 min walk)",
        "walk_cycle_rating": "Very High — flattest UK uni city; HU5 HMOs 5–10 min walk/cycle",
        "london_rail_mins": 150,
        "regional_rail_summary": "Direct trains to Leeds (55m), York (60m), Sheffield (1h25), Manchester (1h55), London (2h30)",
        "nearest_intl_airport": "Manchester Airport (direct TransPennine train) / Humberside (35m)",
        "airport_transit_mins": 135,
        "is_major_hub": False,
        "zero_cost_walkable": True,
    },
    "leeds-beckett": {
        "station_name": "Leeds Station",
        "station_to_campus_mins": 10,
        "station_to_campus_mode": "10 min walk (City) / 15 min bus (Headingley)",
        "student_bus_pass_annual_gbp": 711,
        "bus_operator_scheme": "West Yorkshire MCard Academic Year (£711 countywide; £2 First uni single)",
        "free_campus_shuttle": "No",
        "walk_cycle_rating": "Moderate — hilly between Headingley & City campuses",
        "london_rail_mins": 135,
        "regional_rail_summary": "Major UK rail hub: York (25m), Manchester (50m), Sheffield (40m), London (2h15)",
        "nearest_intl_airport": "Leeds Bradford Airport (A1 Flyer bus ~30m)",
        "airport_transit_mins": 30,
        "is_major_hub": True,
        "zero_cost_walkable": False,
    },
    "york-st-john": {
        "station_name": "York Station",
        "station_to_campus_mins": 12,
        "station_to_campus_mode": "12 min flat walk across city walls",
        "student_bus_pass_annual_gbp": 375,
        "bus_operator_scheme": "First York Student Annual (~£375/yr; £182/sem)",
        "free_campus_shuttle": "No (compact central campus)",
        "walk_cycle_rating": "Very High — flat, compact historic city; most students walk/cycle",
        "london_rail_mins": 110,
        "regional_rail_summary": "East Coast Main Line hub: Leeds (25m), Newcastle (1h), London (1h50)",
        "nearest_intl_airport": "Leeds Bradford (55m) / Manchester Airport (direct train 1h45)",
        "airport_transit_mins": 55,
        "is_major_hub": True,
        "zero_cost_walkable": True,
    },
    "lincoln": {
        "station_name": "Lincoln Central",
        "station_to_campus_mins": 5,
        "station_to_campus_mode": "5 min flat walk to Brayford Pool campus",
        "student_bus_pass_annual_gbp": 420,
        "bus_operator_scheme": "Stagecoach East Midlands StudentRider (~£420/yr)",
        "free_campus_shuttle": "No (everything walkable)",
        "walk_cycle_rating": "Very High — compact waterfront campus; West End HMOs 5–10 min walk",
        "london_rail_mins": 115,
        "regional_rail_summary": "Direct LNER to London (1h55), Sheffield (1h20), Nottingham (50m)",
        "nearest_intl_airport": "East Midlands Airport (1h15 rail/bus) / Humberside (55m)",
        "airport_transit_mins": 75,
        "is_major_hub": False,
        "zero_cost_walkable": True,
    },
    "sheffield-hallam": {
        "station_name": "Sheffield Station",
        "station_to_campus_mins": 2,
        "station_to_campus_mode": "2 min walk (City Campus right opposite station) + Supertram",
        "student_bus_pass_annual_gbp": 384,
        "bus_operator_scheme": "First South Yorkshire Student Annual (£384/yr) / TravelMaster 18–22",
        "free_campus_shuttle": "No (City Campus at station; frequent buses to Collegiate)",
        "walk_cycle_rating": "Moderate — very steep hills; strong tram & bus network",
        "london_rail_mins": 125,
        "regional_rail_summary": "Major hub: Leeds (40m), Manchester (50m), Nottingham (50m), London (2h05)",
        "nearest_intl_airport": "Manchester Airport (direct train 1h15)",
        "airport_transit_mins": 75,
        "is_major_hub": True,
        "zero_cost_walkable": False,
    },
    "bradford": {
        "station_name": "Bradford Interchange / Forster Square",
        "station_to_campus_mins": 10,
        "station_to_campus_mode": "10–12 min walk uphill from station",
        "student_bus_pass_annual_gbp": 711,
        "bus_operator_scheme": "West Yorkshire MCard Academic Year (£711 countywide; £2 single)",
        "free_campus_shuttle": "No",
        "walk_cycle_rating": "Moderate — compact single-site campus but hilly terrain",
        "london_rail_mins": 165,
        "regional_rail_summary": "Direct to Leeds (20m), Manchester (1h), Grand Central to London (2h45)",
        "nearest_intl_airport": "Leeds Bradford Airport (35 min bus/taxi)",
        "airport_transit_mins": 35,
        "is_major_hub": False,
        "zero_cost_walkable": True,
    },
    "northumbria": {
        "station_name": "Newcastle Central",
        "station_to_campus_mins": 12,
        "station_to_campus_mode": "12 min walk or 5 min Tyne & Wear Metro to Haymarket/Monument",
        "student_bus_pass_annual_gbp": 370,
        "bus_operator_scheme": "Stagecoach North East Annual Unirider (£370/yr) + Tyne & Wear Metro",
        "free_campus_shuttle": "Yes — free Stagecoach #1 shuttle between City & Coach Lane campuses",
        "walk_cycle_rating": "High — compact city centre + dedicated Metro rapid transit",
        "london_rail_mins": 170,
        "regional_rail_summary": "East Coast Main Line hub: York (1h), Edinburgh (1h30), London (2h50)",
        "nearest_intl_airport": "Newcastle International Airport (25 min direct Metro)",
        "airport_transit_mins": 25,
        "is_major_hub": True,
        "zero_cost_walkable": True,
    },
    "teesside": {
        "station_name": "Middlesbrough Station",
        "station_to_campus_mins": 8,
        "station_to_campus_mode": "8 min flat walk to town-centre campus",
        "student_bus_pass_annual_gbp": 470,
        "bus_operator_scheme": "Arriva / Stagecoach Local Student Saver (~£470/yr)",
        "free_campus_shuttle": "No (single compact campus)",
        "walk_cycle_rating": "High — flat, compact town-centre campus & nearby student housing",
        "london_rail_mins": 175,
        "regional_rail_summary": "Direct to York (55m), Newcastle (1h15), LNER direct to London (2h55)",
        "nearest_intl_airport": "Teesside Intl (20m taxi) / Newcastle Airport (1h20)",
        "airport_transit_mins": 60,
        "is_major_hub": False,
        "zero_cost_walkable": True,
    },
    "york": {
        "station_name": "York Station",
        "station_to_campus_mins": 15,
        "station_to_campus_mode": "15 min frequent U1/U2 campus bus (every 6–10 mins)",
        "student_bus_pass_annual_gbp": 375,
        "bus_operator_scheme": "First York Student Annual (~£375/yr; £182/sem)",
        "free_campus_shuttle": "Yes — free U1/U2 travel between Campus West & Campus East",
        "walk_cycle_rating": "Very High — flattest campus cycleways in UK; 25–30 min walk to centre",
        "london_rail_mins": 110,
        "regional_rail_summary": "East Coast Main Line hub: Leeds (25m), Newcastle (1h), London (1h50)",
        "nearest_intl_airport": "Leeds Bradford (55m) / Manchester Airport (direct train 1h45)",
        "airport_transit_mins": 55,
        "is_major_hub": True,
        "zero_cost_walkable": True,
    },
    "leeds": {
        "station_name": "Leeds Station",
        "station_to_campus_mins": 15,
        "station_to_campus_mode": "15 min uphill walk or 8 min frequent bus",
        "student_bus_pass_annual_gbp": 711,
        "bus_operator_scheme": "West Yorkshire MCard Academic Year (£711 countywide; £2 First uni single)",
        "free_campus_shuttle": "No",
        "walk_cycle_rating": "Moderate — Hyde Park walkable (10m), Headingley hilly (25–35m)",
        "london_rail_mins": 135,
        "regional_rail_summary": "Major UK rail hub: York (25m), Manchester (50m), Sheffield (40m), London (2h15)",
        "nearest_intl_airport": "Leeds Bradford Airport (A1 Flyer bus ~30m)",
        "airport_transit_mins": 30,
        "is_major_hub": True,
        "zero_cost_walkable": False,
    },
    "sheffield": {
        "station_name": "Sheffield Station",
        "station_to_campus_mins": 12,
        "station_to_campus_mode": "12 min Supertram direct to University of Sheffield stop",
        "student_bus_pass_annual_gbp": 384,
        "bus_operator_scheme": "First South Yorkshire Student Annual (£384/yr) + Supertram on campus",
        "free_campus_shuttle": "No (Supertram stop directly on campus)",
        "walk_cycle_rating": "Moderate — very hilly city; Crookesmoor/Broomhill 10–15 min walk",
        "london_rail_mins": 125,
        "regional_rail_summary": "Major hub: Leeds (40m), Manchester (50m), Nottingham (50m), London (2h05)",
        "nearest_intl_airport": "Manchester Airport (direct train 1h15)",
        "airport_transit_mins": 75,
        "is_major_hub": True,
        "zero_cost_walkable": False,
    },
    "ntu": {
        "station_name": "Nottingham Station",
        "station_to_campus_mins": 10,
        "station_to_campus_mode": "10 min NET Tram direct to NTU City / 20 min tram to Clifton",
        "student_bus_pass_annual_gbp": 349,
        "bus_operator_scheme": "NCT City Zone Academic Year (£349/yr) + NET Tram",
        "free_campus_shuttle": "No (frequent dedicated NCT Go2 Uni 4 bus & NET Tram)",
        "walk_cycle_rating": "High — award-winning bus & tram network; City campus walkable",
        "london_rail_mins": 105,
        "regional_rail_summary": "Major Midlands hub: Sheffield (50m), Birmingham (1h10), London (1h45)",
        "nearest_intl_airport": "East Midlands Airport (45 min Skylink direct bus)",
        "airport_transit_mins": 45,
        "is_major_hub": True,
        "zero_cost_walkable": True,
    },
    "portsmouth": {
        "station_name": "Portsmouth & Southsea",
        "station_to_campus_mins": 5,
        "station_to_campus_mode": "5 min flat walk to Guildhall campus",
        "student_bus_pass_annual_gbp": 574,
        "bus_operator_scheme": "First Solent Student Annual (£574/yr) + Free U1/U2 Uni Bus",
        "free_campus_shuttle": "Yes — free University Bus (U1/U2) connecting campus & Langstone",
        "walk_cycle_rating": "Very High — flat island city; Southsea student area 10–15 min walk/cycle",
        "london_rail_mins": 95,
        "regional_rail_summary": "Direct South Western Railway to London Waterloo (1h35) & Southampton (45m)",
        "nearest_intl_airport": "Southampton Airport (45m direct train) / Gatwick (1h25 direct)",
        "airport_transit_mins": 45,
        "is_major_hub": False,
        "zero_cost_walkable": True,
    },
    "coventry": {
        "station_name": "Coventry Station",
        "station_to_campus_mins": 10,
        "station_to_campus_mode": "10 min flat walk to city-centre campus",
        "student_bus_pass_annual_gbp": 545,
        "bus_operator_scheme": "TfWM 3-Term Student Academic Pass (£545/yr; £220/term)",
        "free_campus_shuttle": "No (compact city-centre campus)",
        "walk_cycle_rating": "High — flat city-centre campus & halls within 5–10 min walk",
        "london_rail_mins": 60,
        "regional_rail_summary": "West Coast Main Line: Birmingham (20m), London Euston (1h00 direct!)",
        "nearest_intl_airport": "Birmingham International Airport (10 min direct train!)",
        "airport_transit_mins": 10,
        "is_major_hub": True,
        "zero_cost_walkable": True,
    },
    "dmu": {
        "station_name": "Leicester Station",
        "station_to_campus_mins": 12,
        "station_to_campus_mode": "12 min flat walk across city centre",
        "student_bus_pass_annual_gbp": 575,
        "bus_operator_scheme": "Leicester Buses Student Flexi Annual (£575/yr multi-operator)",
        "free_campus_shuttle": "No (compact city-centre campus)",
        "walk_cycle_rating": "High — flat city-centre campus; halls & West End 5–10 min walk",
        "london_rail_mins": 65,
        "regional_rail_summary": "Midland Main Line: Nottingham (25m), Sheffield (1h), London St Pancras (1h05)",
        "nearest_intl_airport": "East Midlands Airport (45 min Skylink direct bus)",
        "airport_transit_mins": 45,
        "is_major_hub": False,
        "zero_cost_walkable": True,
    },
    "salford": {
        "station_name": "Salford Crescent (On Campus)",
        "station_to_campus_mins": 0,
        "station_to_campus_mode": "0 min — Salford Crescent rail station is literally on Peel Park campus",
        "student_bus_pass_annual_gbp": 330,
        "bus_operator_scheme": "Greater Manchester Bee Network All-Terms Bus (£330/yr!)",
        "free_campus_shuttle": "Yes — free #50 bus for students between Peel Park & MediaCity",
        "walk_cycle_rating": "High — Peel Park campus + direct train/bus into central Manchester (5m)",
        "london_rail_mins": 125,
        "regional_rail_summary": "5 min train to Manchester Piccadilly (hub for Leeds, Sheffield & London 2h05)",
        "nearest_intl_airport": "Manchester Airport (25 min direct train from Salford Crescent!)",
        "airport_transit_mins": 25,
        "is_major_hub": True,
        "zero_cost_walkable": True,
    },
}


def compute_transport_score(d: dict[str, Any]) -> tuple[int, str]:
    """
    Transparent 0–100 Student Transport & Commuter Score:
    - Station-to-Campus Commuter Access (0–30)
    - Local Transit Cost & Walk/Cycle Value (0–30)
    - Regional & National Rail Connectivity (0–25)
    - International Airport Access (0–15)
    """
    parts = []
    # 1. Station-to-Campus (0–30)
    st_m = int(d["station_to_campus_mins"]) if d.get("station_to_campus_mins") is not None else 20
    if st_m <= 5:
        s1 = 30
    elif st_m <= 15:
        s1 = 22
    else:
        s1 = 12
    parts.append(f"Station Access {s1}/30 ({st_m}m)")

    # 2. Local Transit Affordability + Walk/Cycle/Shuttle (0–30)
    bus = float(d.get("student_bus_pass_annual_gbp") or 600)
    s2_bus = 20 if bus <= 375 else (15 if bus <= 480 else (11 if bus <= 590 else 8))
    has_shuttle = str(d.get("free_campus_shuttle") or "").lower().startswith("yes")
    walkable = bool(d.get("zero_cost_walkable"))
    s2_bonus = 10 if (walkable and has_shuttle) else (8 if walkable else (6 if has_shuttle else 3))
    s2 = min(30, s2_bus + s2_bonus)
    parts.append(f"Local Transit & Walk {s2}/30 (£{int(bus)}/yr)")

    # 3. Regional & National Rail (0–25)
    lon = int(d.get("london_rail_mins") or 180)
    s3_lon = 15 if lon <= 95 else (12 if lon <= 135 else (9 if lon <= 165 else 6))
    s3_hub = 10 if d.get("is_major_hub") else 7
    s3 = min(25, s3_lon + s3_hub)
    parts.append(f"Rail {s3}/25 ({lon}m London)")

    # 4. International Airport Access (0–15)
    air = int(d.get("airport_transit_mins") or 120)
    s4 = 15 if air <= 30 else (12 if air <= 60 else (9 if air <= 100 else 7))
    parts.append(f"Airport {s4}/15 ({air}m)")

    total = s1 + s2 + s3 + s4
    return total, " · ".join(parts)


def load_transport_benchmarks() -> None:
    storage.init_db()
    print(f"\n=== Loading Student Public Transport & Commuter Benchmarks ({len(TRANSPORT_DATA)} institutions) ===")
    for iid, d in TRANSPORT_DATA.items():
        score, breakdown = compute_transport_score(d)
        row = {**d, "transport_score": score, "score_breakdown": breakdown}
        storage.save_institution_transport(iid, row)
        print(f"  {iid:18} -> Score {score:3}/100 | Bus £{d['student_bus_pass_annual_gbp']}/yr | Station {d['station_to_campus_mins']}m | {breakdown}")
    fx = storage.export_fabric_star_schema()
    storage.export_dashboard_json(fabric_summary=fx)
    print("Exported fact_institution_transport + updated dashboard/data.json!")


if __name__ == "__main__":
    load_transport_benchmarks()
