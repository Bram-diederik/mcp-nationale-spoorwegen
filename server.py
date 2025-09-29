#!/usr/bin/env python3
import os
import asyncio
import logging
from typing import Dict, Any, Optional
import aiohttp
from difflib import get_close_matches
from dotenv import load_dotenv
from mcp.server.fastmcp import FastMCP

load_dotenv()

# --- Logging ---
logging.basicConfig(level=logging.DEBUG)
logger = logging.getLogger("ns_mcp")

# --- NS API Configuratie ---
NS_API_KEY = os.getenv("NS_API_KEY")
if not NS_API_KEY:
    raise ValueError("NS_API_KEY not set in environment")
    
# OUDE API (Alleen vertrektijden van één station)
# NS_DEPARTURES_URL = "https://gateway.apiportal.ns.nl/reisinformatie-api/api/v2/departures" 

# NIEUWE API (Reisplanner/Trips API - Hiermee kunnen we verbindingen zoeken tussen twee stations)
# LET OP: Dit is een VERONDERSTELDE URL voor de V3 Trips API. Controleer je documentatie!
NS_TRIPS_URL = "https://gateway.apiportal.ns.nl/reisinformatie-api/api/v3/trips" 

# --- Stations Data ---
try:
    from stations import STATIONS  # Dit importeert de dictionary uit stations.py
except ImportError:
    STATIONS = {}
    logger.warning("stations.py niet gevonden of is leeg, lege stationslijst gebruikt")

# --- MCP Server Initialisatie met FastMCP ---
mcp = FastMCP("ns-departures") 

# --- Helper Functies ---
def lookup_station(name: str) -> Optional[str]:
    """Zoekt de API code voor een station op, met fuzzy matching als fallback."""
    name_title = name.title()
    code = STATIONS.get(name_title)
    if code:
        logger.debug(f"Station exact match: '{name_title}' -> {code}")
        return code
    matches = get_close_matches(name_title, STATIONS.keys(), n=1, cutoff=0.6)
    if matches:
        code = STATIONS[matches[0]]
        logger.debug(f"Fuzzy match: '{name_title}' -> '{matches[0]}' -> {code}")
        return code
    logger.warning(f"Station '{name}' niet gevonden")
    return None

async def fetch_departures(station_code: str) -> Optional[Dict[str, Any]]:
    """Oude functie: Haalt vertrektijden op (nog steeds gebruikt door get_departures)."""
    headers = {"Ocp-Apim-Subscription-Key": NS_API_KEY}
    params = {"station": station_code}
    try:
        # We gebruiken de oude URL voor de get_departures tool
        async with aiohttp.ClientSession() as session:
            async with session.get("https://gateway.apiportal.ns.nl/reisinformatie-api/api/v2/departures", params=params, headers=headers, timeout=10) as resp:
                if resp.status != 200:
                    logger.error(f"NS API (V2 Departures) returned {resp.status}: {await resp.text()}")
                    return None
                return await resp.json()
    except Exception:
        logger.exception("Error fetching departures")
        return None

async def fetch_trip(from_code: str, to_code: str) -> Optional[Dict[str, Any]]:
    """NIEUWE functie: Haalt reisadviezen op van de NS Trips API."""
    headers = {"Ocp-Apim-Subscription-Key": NS_API_KEY}
    params = {"fromStation": from_code, "toStation": to_code} 
    try:
        async with aiohttp.ClientSession() as session:
            async with session.get(NS_TRIPS_URL, params=params, headers=headers, timeout=10) as resp:
                if resp.status != 200:
                    logger.error(f"NS API (V3 Trips) returned {resp.status}: {await resp.text()}")
                    return None
                return await resp.json()
    except Exception:
        logger.exception("Error fetching trip data")
        return None


# --- MCP Tools ---

@mcp.tool()
async def get_next_departure(from_station: str, to_station: str, limit: int = 3) -> dict:
    """
    Get the next train departures from one station to another using the Trips API.
    Shows both direct connections and connections with transfers.
    """
    from_code = lookup_station(from_station)
    if not from_code:
        return {"success": False, "error": f"Vertrekstation '{from_station}' niet gevonden."}

    to_code = lookup_station(to_station)
    if not to_code:
        return {"success": False, "error": f"Bestemmingstation '{to_station}' niet gevonden."}

    # Gebruik de NIEUWE Trips API om een reisadvies op te vragen
    data = await fetch_trip(from_code, to_code)
    
    if not data or "trips" not in data or not data["trips"]:
        return {"success": False, "error": "Geen reisadviezen beschikbaar via de Trips API."}

    # Toon de eerstvolgende reizen (zowel direct als met overstappen)
    trips_to_show = data["trips"][:limit]

    if not trips_to_show:
        return {"success": True, "result": f"Geen treinen gevonden van {from_station} naar {to_station}."}

    # Opmaak van het antwoord
    result_lines = [f"Volgende treinen van {from_station} naar {to_station}:"]
    
    for i, trip in enumerate(trips_to_show):
        legs = trip.get("legs", [])
        
        if len(legs) == 1:
            # Directe trein
            leg = legs[0]
            planned_time = leg.get("origin", {}).get("plannedDateTime", "??:??")[11:16]
            arrival_time = leg.get("destination", {}).get("plannedDateTime", "??:??")[11:16]
            train_type = leg.get("product", {}).get("longCategoryName", "Trein")
            spoor = leg.get("origin", {}).get("plannedTrack", "?")
            direction = leg.get("destination", {}).get("name", to_station)
            
            result_lines.append(f"• {planned_time} (aankomst {arrival_time}) - Spoor {spoor} - {train_type} naar {direction} (direct)")
        else:
            # Reis met overstap(pen)
            first_leg = legs[0]
            last_leg = legs[-1]
            
            departure_time = first_leg.get("origin", {}).get("plannedDateTime", "??:??")[11:16]
            arrival_time = last_leg.get("destination", {}).get("plannedDateTime", "??:??")[11:16]
            spoor = first_leg.get("origin", {}).get("plannedTrack", "?")
            
            # Beschrijf de route
            route_description = []
            for j, leg in enumerate(legs):
                train_type = leg.get("product", {}).get("longCategoryName", "Trein")
                direction = leg.get("destination", {}).get("name", "onbekend")
                route_description.append(f"{train_type} naar {direction}")
            
            transfers = len(legs) - 1
            transfer_text = f"{transfers} overstap{'pen' if transfers > 1 else ''}"
            
            result_lines.append(f"• {departure_time} (aankomst {arrival_time}) - Spoor {spoor} - {' → '.join(route_description)} ({transfer_text})")

    return {"success": True, "result": "\n".join(result_lines)}


@mcp.tool()
async def get_departures(station: str, limit: int = 10) -> dict:
    """Get all departures from a specific station. (Uses the old API)."""
    station_code = lookup_station(station)
    if not station_code:
        return {"success": False, "error": f"Station '{station}' niet gevonden."}

    data = await fetch_departures(station_code)
    if not data or "payload" not in data or "departures" not in data["payload"]:
        return {"success": False, "error": "Geen vertrektijden beschikbaar of API-fout."}

    departures = data["payload"]["departures"][:limit]
    
    result_lines = [f"Vertrektijden vanaf {station}:"]
    for dep in departures:
        planned_time = dep.get("plannedDateTime", "??:??")
        direction = dep.get("direction", "Onbekend")
        train_type = dep.get("trainCategory", "")
        track = dep.get("plannedTrack", "?")
        result_lines.append(f"• {planned_time[11:16]} - Spoor {track} - {train_type} naar {direction}")
    
    return {"success": True, "result": "\n".join(result_lines)}


# --- Main entrypoint ---
async def main():
    """Start de MCP server."""
    await mcp.run_stdio_async()

if __name__ == "__main__":
    asyncio.run(main())
