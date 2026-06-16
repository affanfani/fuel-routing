import logging
from typing import Tuple, List, Dict, Optional, Any
import requests
import urllib.parse
from django.conf import settings
from shapely.geometry import LineString, Point
from api.models import TruckStop

logger = logging.getLogger(__name__)

# Constants
MILES_PER_GALLON = 10.0
MAX_RANGE_MILES = 500.0
METERS_TO_MILES = 0.000621371
MAX_DISTANCE_FROM_ROUTE_DEG = 0.05  # roughly 3.5 miles


def get_coordinates(location: str) -> Tuple[Optional[float], Optional[float]]:
    """
    Fetch coordinates for a given location using Nominatim API.
    """
    encoded_location = urllib.parse.quote(location)
    url = f"https://nominatim.openstreetmap.org/search?q={encoded_location}&format=json&limit=1"
    headers = {'User-Agent': 'FuelRoutingApp/1.0'}
    try:
        response = requests.get(url, headers=headers, timeout=5)
        response.raise_for_status()
        data = response.json()
        if data:
            return float(data[0]['lat']), float(data[0]['lon'])
    except requests.RequestException as e:
        logger.error(f"Error fetching coordinates for {location}: {e}")
    except (ValueError, KeyError, IndexError) as e:
        logger.error(f"Error parsing coordinates for {location}: {e}")
    return None, None


def get_osrm_route(origin_lat: float, origin_lon: float, dest_lat: float, dest_lon: float) -> Optional[Dict[str, Any]]:
    """
    Fetch routing data from OSRM.
    """
    routing_url = f"http://router.project-osrm.org/route/v1/driving/{origin_lon},{origin_lat};{dest_lon},{dest_lat}?overview=full&geometries=geojson"
    try:
        response = requests.get(routing_url, timeout=10)
        response.raise_for_status()
        data = response.json()
        if data.get('code') == 'Ok' and data.get('routes'):
            return data['routes'][0]
    except requests.RequestException as e:
        logger.error(f"Error fetching route from OSRM: {e}")
    except ValueError as e:
        logger.error(f"Error parsing OSRM response: {e}")
    return None


def find_stations_along_route(line_geom: LineString, dist_miles: float) -> List[Dict[str, Any]]:
    """
    Find truck stops near the generated route.
    """
    min_lon, min_lat, max_lon, max_lat = line_geom.bounds
    
    # Query database for stations within bounding box
    stations_in_bounds = TruckStop.objects.filter(
        lat__gte=min_lat - 0.1, lat__lte=max_lat + 0.1,
        lon__gte=min_lon - 0.1, lon__lte=max_lon + 0.1,
        lat__isnull=False, lon__isnull=False
    )

    potential_stations = []
    for station in stations_in_bounds:
        point_geom = Point(station.lon, station.lat)
        if line_geom.distance(point_geom) < MAX_DISTANCE_FROM_ROUTE_DEG:
            proj_dist = line_geom.project(point_geom, normalized=True)
            dist_on_path = proj_dist * dist_miles
            potential_stations.append({
                'id': station.opis_id,
                'name': station.name,
                'address': station.address,
                'city': station.city,
                'state': station.state,
                'price': station.retail_price,
                'lat': station.lat,
                'lon': station.lon,
                'dist': dist_on_path
            })

    # Sort potential stations by distance along the path
    potential_stations.sort(key=lambda x: x['dist'])
    return potential_stations


def calculate_optimal_fuel_stops(potential_stations: List[Dict[str, Any]], dist_miles: float) -> Tuple[float, List[Dict[str, Any]]]:
    """
    Calculate the optimal fuel stops to minimize total expense.
    """
    origin_price = potential_stations[0]['price'] if potential_stations else 0.0
    path_stations = [{'dist': 0.0, 'price': origin_price, 'id': 'origin', 'name': 'Origin'}] + potential_stations
    path_stations.append({'dist': dist_miles, 'price': 0.0, 'id': 'destination', 'name': 'Destination'})

    overall_expense = 0.0
    curr_index = 0
    remaining_fuel_range = 0.0
    chosen_stations = []

    # Check if destination is reachable
    for i in range(1, len(path_stations)):
        if path_stations[i]['dist'] - path_stations[i-1]['dist'] > MAX_RANGE_MILES:
            raise ValueError(f"Destination is unreachable. Distance between stops exceeds {MAX_RANGE_MILES} miles.")

    while curr_index < len(path_stations) - 1:
        curr_stop = path_stations[curr_index]
        next_cheaper_index = None
        
        for k in range(curr_index + 1, len(path_stations)):
            if path_stations[k]['dist'] - curr_stop['dist'] > MAX_RANGE_MILES:
                break
            if path_stations[k]['price'] < curr_stop['price']:
                next_cheaper_index = k
                break

        if next_cheaper_index is not None:
            # We found a cheaper station within range.
            # Fill up just enough to reach it.
            dist_to_cover = path_stations[next_cheaper_index]['dist'] - curr_stop['dist']
            if remaining_fuel_range < dist_to_cover:
                gallons_req = (dist_to_cover - remaining_fuel_range) / MILES_PER_GALLON
                expense = gallons_req * curr_stop['price']
                overall_expense += expense
                remaining_fuel_range = dist_to_cover
                if curr_stop['id'] != 'origin':
                    chosen_stations.append({
                        'station_id': curr_stop['id'],
                        'name': curr_stop['name'],
                        'lat': curr_stop.get('lat'),
                        'lon': curr_stop.get('lon'),
                        'gallons': round(gallons_req, 2),
                        'price': curr_stop['price'],
                        'cost': round(expense, 2),
                        'address': curr_stop.get('address'),
                        'city': curr_stop.get('city'),
                        'state': curr_stop.get('state')
                    })
            remaining_fuel_range -= dist_to_cover
            curr_index = next_cheaper_index
        else:
            # No cheaper station within range.
            # Fill up to maximum capacity to reach as far as possible towards the next stop.
            max_fuel_req = min(MAX_RANGE_MILES, dist_miles - curr_stop['dist'])
            if remaining_fuel_range < max_fuel_req:
                gallons_req = (max_fuel_req - remaining_fuel_range) / MILES_PER_GALLON
                expense = gallons_req * curr_stop['price']
                overall_expense += expense
                remaining_fuel_range = max_fuel_req
                if curr_stop['id'] != 'origin':
                    chosen_stations.append({
                        'station_id': curr_stop['id'],
                        'name': curr_stop['name'],
                        'lat': curr_stop.get('lat'),
                        'lon': curr_stop.get('lon'),
                        'gallons': round(gallons_req, 2),
                        'price': curr_stop['price'],
                        'cost': round(expense, 2),
                        'address': curr_stop.get('address'),
                        'city': curr_stop.get('city'),
                        'state': curr_stop.get('state')
                    })
            dist_to_next_stop = path_stations[curr_index + 1]['dist'] - curr_stop['dist']
            remaining_fuel_range -= dist_to_next_stop
            curr_index += 1

    return overall_expense, chosen_stations
