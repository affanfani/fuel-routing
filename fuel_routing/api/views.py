import json
import logging
from django.http import JsonResponse, HttpRequest
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_POST, require_GET
from django.shortcuts import render
from shapely.geometry import LineString

from api.services import (
    get_coordinates, 
    get_osrm_route, 
    find_stations_along_route, 
    calculate_optimal_fuel_stops,
    METERS_TO_MILES
)

logger = logging.getLogger(__name__)

@csrf_exempt
@require_POST
def compute_fuel_route(request: HttpRequest) -> JsonResponse:
    """
    Calculate the optimal fuel stops for a given origin and destination.
    Expects a JSON payload with 'origin' and 'destination' strings.
    """
    try:
        payload = json.loads(request.body)
        origin_loc = payload.get('origin')
        destination_loc = payload.get('destination')

        if not origin_loc or not destination_loc:
            return JsonResponse({'error': 'Origin and destination locations are required'}, status=400)

        origin_lat, origin_lon = get_coordinates(origin_loc)
        dest_lat, dest_lon = get_coordinates(destination_loc)

        if origin_lat is None or origin_lon is None or dest_lat is None or dest_lon is None:
            return JsonResponse({'error': 'Could not get coordinates for one or both locations'}, status=400)

        # Get route from OSRM
        path_data = get_osrm_route(origin_lat, origin_lon, dest_lat, dest_lon)
        if not path_data:
            return JsonResponse({'error': 'Could not generate path between the provided locations'}, status=400)

        path_geometry = path_data['geometry']
        dist_meters = path_data['distance']
        dist_miles = dist_meters * METERS_TO_MILES

        line_geom = LineString(path_geometry['coordinates'])
        
        # Find stations near route
        potential_stations = find_stations_along_route(line_geom, dist_miles)

        # Optimal routing algorithm
        try:
            overall_expense, chosen_stations = calculate_optimal_fuel_stops(potential_stations, dist_miles)
        except ValueError as e:
            return JsonResponse({'error': str(e)}, status=400)

        return JsonResponse({
            'route': path_geometry,
            'dist_miles': round(dist_miles, 2),
            'overall_expense': round(overall_expense, 2),
            'chosen_stations': chosen_stations
        })
        
    except json.JSONDecodeError:
        return JsonResponse({'error': 'Invalid JSON payload'}, status=400)
    except Exception as e:
        logger.exception("Unexpected error computing fuel route")
        return JsonResponse({'error': 'An unexpected error occurred'}, status=500)


@require_GET
def home_view(request: HttpRequest):
    """
    Render the home page.
    """
    return render(request, 'index.html')
