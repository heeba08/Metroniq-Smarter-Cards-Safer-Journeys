"""Bengaluru Namma Metro station catalog and simulated fare ordering."""

STATIONS_BY_LINE = {
    "Purple Line": (
        "Whitefield (Kadugodi)",
        "Hopefarm Channasandra",
        "ITPL",
        "Pattandur Agrahara",
        "Hoodi",
        "Garudacharpalya",
        "Mahadevapura",
        "KR Pura",
        "Benniganahalli",
        "Baiyappanahalli",
        "Indiranagar",
        "Halasuru",
        "Trinity",
        "MG Road",
        "Cubbon Park",
        "Vidhana Soudha",
        "Central College",
        "Majestic",
        "City Railway Station",
        "Vijayanagara",
        "Attiguppe",
        "Deepanjali Nagar",
        "Mysuru Road",
        "Kengeri",
    ),
    "Green Line": (
        "Madavara",
        "Chikkabidarakallu",
        "Manjunathanagara",
        "Nagasandra",
        "Dasarahalli",
        "Jalahalli",
        "Peenya Industry",
        "Peenya",
        "Goraguntepalya",
        "Yeshwanthpur",
        "Sandal Soap Factory",
        "Mahalakshmi",
        "Rajajinagar",
        "Mahakavi Kuvempu Road",
        "Srirampura",
        "Mantri Square Sampige Road",
        "Majestic",
        "Chickpete",
        "Krishna Rajendra Market",
        "National College",
        "Lalbagh",
        "South End Circle",
        "Jayanagar",
        "RV Road",
        "Banashankari",
        "JP Nagar",
        "Yelachenahalli",
        "Konanakunte Cross",
        "Doddakallasandra",
        "Vajarahalli",
        "Thalaghattapura",
        "Silk Institute",
    ),
}

STATIONS = tuple(dict.fromkeys(
    station
    for line_stations in STATIONS_BY_LINE.values()
    for station in line_stations
))
STATION_ORDER = {station: position for position, station in enumerate(STATIONS)}
MINIMUM_SIMULATED_FARE = 20


def calculate_simulated_fare(from_station, to_station):
    """Apply the existing minimum-fare/order-difference simulation, not a route fare."""
    return max(
        MINIMUM_SIMULATED_FARE,
        abs(STATION_ORDER[from_station] - STATION_ORDER[to_station]),
    )
